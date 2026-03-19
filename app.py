
import os
import json
import requests
from datetime import datetime, timedelta, timezone
from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
CORS(app)

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
GEE_SERVICE_ACCOUNT = os.getenv("GEE_SERVICE_ACCOUNT")
GEE_KEY_FILE        = os.getenv("GEE_KEY_FILE", "gee-key.json")


# ── GEE INIT ──────────────────────────────────────────────────────────────────

gee_available = False

def init_gee():
    global gee_available
    try:
        import ee
        if GEE_SERVICE_ACCOUNT and os.path.exists(GEE_KEY_FILE):
            credentials = ee.ServiceAccountCredentials(GEE_SERVICE_ACCOUNT, GEE_KEY_FILE)
            ee.Initialize(credentials)
        else:
            ee.Initialize()
        gee_available = True
        print("✅ GEE initialised")
    except Exception as e:
        print(f"⚠️  GEE init failed: {e}")
        print("   Run `earthengine authenticate` to set up credentials.")

init_gee()


# ── SENTINEL-2 HELPERS ────────────────────────────────────────────────────────

def mask_s2_clouds(image):
    import ee
    qa = image.select("QA60")
    cloud_bit_mask  = 1 << 10
    cirrus_bit_mask = 1 << 11
    mask = qa.bitwiseAnd(cloud_bit_mask).eq(0).And(
           qa.bitwiseAnd(cirrus_bit_mask).eq(0))
    # copyProperties preserves system:time_start after divide() strips it
    return image.updateMask(mask).divide(10000).copyProperties(image, image.propertyNames())


def compute_indices(image):
    import ee
    nir   = image.select("B8")
    red   = image.select("B4")
    blue  = image.select("B2")
    green = image.select("B3")

    ndvi = nir.subtract(red).divide(nir.add(red)).rename("NDVI")
    evi  = image.expression(
        "2.5 * ((NIR - RED) / (NIR + 6 * RED - 7.5 * BLUE + 1))",
        {"NIR": nir, "RED": red, "BLUE": blue}
    ).rename("EVI")
    ndwi = green.subtract(nir).divide(green.add(nir)).rename("NDWI")
    lai  = ndvi.multiply(-1).add(0.69).divide(0.59) \
               .log().multiply(-1).divide(0.91) \
               .clamp(0, 8).rename("LAI")

    return image.addBands([ndvi, evi, ndwi, lai])


def fetch_time_series(lat, lon, days=90):
    import ee
    end      = datetime.now(timezone.utc)
    start    = end - timedelta(days=days)
    geometry = ee.Geometry.Point([lon, lat]).buffer(500)

    collection = (
        ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
          .filterBounds(geometry)
          .filterDate(start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"))
          .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 60))
          .filter(ee.Filter.notNull(["system:time_start"]))
          .filter(ee.Filter.notNull(["CLOUDY_PIXEL_PERCENTAGE"]))
          .map(mask_s2_clouds, True)
          .map(compute_indices, True)
    )

    def image_to_row(image):
        stats = image.select(["NDVI","EVI","NDWI","LAI"]).reduceRegion(
            reducer=ee.Reducer.mean(), geometry=geometry, scale=20, maxPixels=1e9)
        # system:index is always present (e.g. "20260310T...") — use it as date source
        index = ee.String(image.get("system:index"))
        date = index.slice(0, 8)  # first 8 chars = YYYYMMDD
        date_fmt = ee.String(date.slice(0,4)).cat("-").cat(date.slice(4,6)).cat("-").cat(date.slice(6,8))
        return ee.Feature(None, {"date": date_fmt,
            "NDVI": stats.get("NDVI"), "EVI": stats.get("EVI"),
            "NDWI": stats.get("NDWI"), "LAI": stats.get("LAI")})

    count = collection.size().getInfo()
    print(f'[GEE] Collection size for ({lat},{lon}) over {days} days: {count}')
    if count == 0:
        return []

    # Process one image at a time — skips individual bad tiles cleanly
    image_list = collection.toList(count)
    rows = []
    skipped = 0
    for i in range(count):
        try:
            image = ee.Image(image_list.get(i))
            feature = image_to_row(image).getInfo()
            p = feature.get("properties", {})
            date = p.get("date", "")
            if not date or date == "1970-01-01":
                skipped += 1
                continue
            if any(p.get(k) is not None for k in ["NDVI","EVI","NDWI","LAI"]):
                rows.append({
                    "date": date,
                    "NDVI": round(p["NDVI"], 4) if p.get("NDVI") is not None else None,
                    "EVI":  round(p["EVI"],  4) if p.get("EVI")  is not None else None,
                    "NDWI": round(p["NDWI"], 4) if p.get("NDWI") is not None else None,
                    "LAI":  round(p["LAI"],  4) if p.get("LAI")  is not None else None,
                })
        except Exception as e:
            skipped += 1
            continue

    print(f'[GEE] Done: {len(rows)} valid rows, {skipped} skipped')
    rows.sort(key=lambda r: r["date"])

    # Deduplicate by date — keep the row with most non-null values per date
    seen = {}
    for r in rows:
        d = r["date"]
        if d not in seen:
            seen[d] = r
        else:
            # prefer row with more non-null index values
            existing_score = sum(1 for k in ["NDVI","EVI","NDWI","LAI"] if seen[d].get(k) is not None)
            new_score      = sum(1 for k in ["NDVI","EVI","NDWI","LAI"] if r.get(k) is not None)
            if new_score > existing_score:
                seen[d] = r

    deduped = sorted(seen.values(), key=lambda r: r["date"])
    print(f'[GEE] After dedup: {len(deduped)} unique dates')
    return deduped



def get_latest_thumbnail_url(lat, lon):
    import ee
    end      = datetime.now(timezone.utc)
    start    = end - timedelta(days=180)
    geometry = ee.Geometry.Point([lon, lat]).buffer(1000)
    image = (
        ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
          .filterBounds(geometry)
          .filterDate(start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"))
          .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 60))
          .filter(ee.Filter.notNull(["system:time_start"]))
          .map(mask_s2_clouds, True)
          .median()
    )
    return image.select(["B4","B3","B2"]).getThumbURL({
        "min": 0, "max": 0.3, "dimensions": 512,
        "region": geometry, "format": "png"
    })


# ── CLAUDE ANALYSIS ───────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are an expert agronomist specializing in remote sensing and crop analysis.
You will be given Sentinel-2 satellite vegetation index data for a farm field.
Your task is to analyze the data and respond with a single valid JSON object.

Rules:
- Output ONLY the JSON object. No explanation, no markdown, no backticks, no extra text.
- Fill every field with real analysis based on the actual index values provided.
- Do not copy or repeat the field descriptions — write real content.
- Infer the crop type from the NDVI/LAI values and geographic location.
- The fullAnalysis must be 3 real paragraphs of agronomic insight, not placeholder text.

The JSON must follow this exact structure (replace all values with your real analysis):
{
  "cropName": "<actual crop name e.g. Winter Wheat>",
  "cropVariety": "<variety if determinable, else Unknown>",
  "confidence": "<high, medium, or low>",
  "currentStage": "<actual growth stage e.g. Tillering, Vegetative, Flowering>",
  "daysToHarvest": <integer number of days>,
  "yieldEstimate": "<e.g. 3.1 t/ha>",
  "yieldRange": "<e.g. 2.8-3.4 t/ha>",
  "fieldHealth": "<Excellent, Good, Fair, or Poor>",
  "stressFlags": ["<real stress observation if any, or empty array>"],
  "growthStages": [
    {"name": "Germination", "progress": <0-100>},
    {"name": "Vegetative", "progress": <0-100>},
    {"name": "Reproductive", "progress": <0-100>},
    {"name": "Ripening", "progress": <0-100>}
  ],
  "insights": [
    {"icon": "🌿", "title": "NDVI Status", "body": "<real 1-2 sentence insight about NDVI value>"},
    {"icon": "💧", "title": "Water Status", "body": "<real 1-2 sentence insight about NDWI value>"},
    {"icon": "🌱", "title": "Canopy Density", "body": "<real 1-2 sentence insight about LAI value>"},
    {"icon": "⚠️", "title": "Action Required", "body": "<specific recommendation for this field>"}
  ],
  "fullAnalysis": "<Paragraph 1: crop identification rationale based on actual index values and location. Paragraph 2: growth trend analysis from the time series data. Paragraph 3: specific actionable recommendations for this farmer.>"
}"""


def analyze_with_claude(lat, lon, time_series):
    latest = time_series[-1] if time_series else {}
    trend  = time_series[-20:] if len(time_series) > 20 else time_series

    prompt = f"""You are an expert agronomist. Analyze this Sentinel-2 satellite data and return ONLY a JSON object — no markdown, no backticks, no explanation before or after.

Field location: {lat}°N, {lon}°E
Analysis date: {datetime.now(timezone.utc).strftime('%Y-%m-%d')}

CURRENT FIELD CONDITIONS (latest cloud-free image):
  NDVI = {latest.get('NDVI', 'N/A')}  — Normalized Difference Vegetation Index (healthy dense crop > 0.6, sparse 0.2-0.4, bare soil < 0.2)
  EVI  = {latest.get('EVI',  'N/A')}  — Enhanced Vegetation Index (similar to NDVI but better for dense canopy)
  NDWI = {latest.get('NDWI', 'N/A')}  — Water Index (> 0 = water present, < -0.3 = water stressed)
  LAI  = {latest.get('LAI',  'N/A')}  — Leaf Area Index in m2/m2 (dense crop > 3, thin < 1)

HISTORICAL TREND (last {len(trend)} cloud-free dates):
{json.dumps(trend, indent=2)}

Based on these real index values, identify the most likely crop for this New England location in March, assess its growth stage, and estimate yield. Fill the JSON with real analysis — do not use placeholder text.

Respond with this JSON (fill all values based on the data above):
{{
  "cropName": "your crop identification here",
  "cropVariety": "specific variety or Unknown",
  "confidence": "high or medium or low",
  "currentStage": "specific growth stage name",
  "daysToHarvest": 0,
  "yieldEstimate": "X.X t/ha",
  "yieldRange": "X.X-X.X t/ha",
  "fieldHealth": "Excellent or Good or Fair or Poor",
  "stressFlags": [],
  "growthStages": [
    {{"name": "Germination", "progress": 0}},
    {{"name": "Vegetative", "progress": 0}},
    {{"name": "Reproductive", "progress": 0}},
    {{"name": "Ripening", "progress": 0}}
  ],
  "insights": [
    {{"icon": "🌿", "title": "NDVI Status", "body": "your real insight"}},
    {{"icon": "💧", "title": "Water Status", "body": "your real insight"}},
    {{"icon": "🌱", "title": "Canopy Density", "body": "your real insight"}},
    {{"icon": "⚠️", "title": "Action Required", "body": "your real recommendation"}}
  ],
  "fullAnalysis": "Paragraph 1 about crop ID. Paragraph 2 about growth trend. Paragraph 3 with recommendations."
}}"""

    ollama_host  = os.getenv("OLLAMA_HOST", "http://localhost:11434")
    ollama_model = os.getenv("OLLAMA_MODEL", "llama3.2")

    print(f'[Ollama] Sending to {ollama_model} at {ollama_host}')
    resp = requests.post(
        f"{ollama_host}/api/generate",
        json={
            "model": ollama_model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {
                "temperature": 0.2,
                "num_predict": 2000,
            }
        },
        timeout=120
    )
    if not resp.ok:
        print(f'[Ollama] Error {resp.status_code}: {resp.text}')
        resp.raise_for_status()

    raw = resp.json().get("response", "")
    print(f'[Ollama] Response length: {len(raw)} chars')
    result = json.loads(raw.replace("```json","").replace("```","").strip())

    # ── Post-process: fix common Ollama weaknesses ──────────────────────────

    # 1. Growth stage progress — derive from NDVI if model gives garbage values
    ndvi = latest.get('NDVI') or 0
    lai  = latest.get('LAI')  or 0
    stages = result.get('growthStages', [])
    all_near_zero = all(s.get('progress', 0) < 10 for s in stages)
    if all_near_zero:
        # Estimate progress from NDVI (0=bare, 1=peak crop)
        # In March in New England: likely dormant/early growth
        veg_pct  = min(100, int(ndvi * 150))   # 0.3 NDVI → 45%
        germ_pct = 100 if ndvi > 0.1 else int(ndvi * 500)
        repro    = max(0, int((ndvi - 0.5) * 200)) if ndvi > 0.5 else 0
        ripen    = max(0, int((ndvi - 0.7) * 300)) if ndvi > 0.7 else 0
        result['growthStages'] = [
            {"name": "Germination",  "progress": min(100, germ_pct)},
            {"name": "Vegetative",   "progress": min(100, veg_pct)},
            {"name": "Reproductive", "progress": repro},
            {"name": "Ripening",     "progress": ripen},
        ]
        print(f'[Post] Fixed growth stages from NDVI={ndvi:.3f}')

    # 2. Fix daysToHarvest = 0 or missing
    if not result.get('daysToHarvest') or int(result.get('daysToHarvest', 0)) < 1:
        # rough estimate: low NDVI in March → ~90-120 days to harvest
        result['daysToHarvest'] = 90 if ndvi < 0.3 else 60 if ndvi < 0.5 else 30
        print(f'[Post] Fixed daysToHarvest → {result["daysToHarvest"]}')

    # 3. Fix NDVI description accuracy
    for ins in result.get('insights', []):
        if 'NDVI' in ins.get('title','') and ndvi < 0.4 and 'healthy dense' in ins.get('body','').lower():
            ins['body'] = f'NDVI of {ndvi:.3f} indicates sparse to moderate vegetation — typical for early growth or stressed crop. Values above 0.6 indicate healthy dense canopy.'
            print(f'[Post] Fixed inaccurate NDVI description')

    return result


# ── ROUTES ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    """Serve the frontend."""
    return send_file(os.path.join(os.path.dirname(__file__), "index.html"))


@app.route("/api/analyze", methods=["POST"])
def analyze():
    if not gee_available:
        return jsonify({"error": "Google Earth Engine is not initialised. Run `earthengine authenticate` then restart the server."}), 503

    body = request.get_json()
    if not body or "lat" not in body or "lon" not in body:
        return jsonify({"error": "Request must include lat and lon"}), 400

    lat = float(body["lat"])
    lon = float(body["lon"])

    try:
        time_series = fetch_time_series(lat, lon, days=180)

        if not time_series:
            return jsonify({"error": "No Sentinel-2 imagery found in the last 180 days for this location. The area may have persistent cloud cover — try clicking a different field."}), 404

        try:
            thumbnail_url = get_latest_thumbnail_url(lat, lon)
        except Exception:
            thumbnail_url = None

        analysis = analyze_with_claude(lat, lon, time_series)

        return jsonify({
            "timeSeries":   time_series,
            "analysis":     analysis,
            "thumbnailUrl": thumbnail_url,
            "imageCount":   len(time_series),
            "latestDate":   time_series[-1]["date"] if time_series else None,
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@app.route("/api/debug")
def debug():
    """Quick GEE diagnostic — hit this in the browser to check imagery availability."""
    import ee
    from datetime import datetime, timedelta, timezone
    lat, lon = 42.52559, -71.81488
    end   = datetime.now(timezone.utc)
    start = end - timedelta(days=180)
    geom  = ee.Geometry.Point([lon, lat]).buffer(500)

    results = {}
    # Test 1: no cloud filter
    c1 = ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")            .filterBounds(geom)            .filterDate(start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"))
    results["total_images_180d"] = c1.size().getInfo()

    # Test 2: 80% cloud threshold
    c2 = c1.filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 80))
    results["under_80pct_cloud"] = c2.size().getInfo()

    # Test 3: 60% cloud threshold
    c3 = c1.filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 60))
    results["under_60pct_cloud"] = c3.size().getInfo()

    # Test 4: list first few image dates and cloud %
    sample = c1.sort("system:time_start", False).limit(5)
    def get_info(img):
        return ee.Feature(None, {
            "date": ee.Date(img.get("system:time_start")).format("YYYY-MM-dd"),
            "cloud_pct": img.get("CLOUDY_PIXEL_PERCENTAGE")
        })
    sample_info = sample.map(get_info).getInfo()
    results["recent_images"] = [f["properties"] for f in sample_info.get("features",[])]
    results["location"] = {"lat": lat, "lon": lon}
    results["date_range"] = {"start": start.strftime("%Y-%m-%d"), "end": end.strftime("%Y-%m-%d")}
    return jsonify(results)


@app.route("/api/health")
def health():
    return jsonify({"status": "ok", "gee": "connected" if gee_available else "not initialised"})


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    print(f"\n🌾 CropLens running at http://localhost:{port}\n")
    app.run(debug=True, port=port)