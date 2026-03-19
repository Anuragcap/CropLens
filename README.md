# 🌾 CropLens — Sentinel-2 Farm Intelligence

AI-powered crop analytics using real Sentinel-2 satellite imagery via Google Earth Engine and Claude AI.

## What it does

1. Click any field on the interactive map
2. GEE pulls 90 days of Sentinel-2 imagery, masks clouds, computes NDVI / EVI / NDWI / LAI
3. Claude interprets the time series → crop ID, growth stage, yield estimate, recommendations
4. Dashboard renders index charts, a 90-day trend, growth bars, and a full agronomist report

---

## Stack

| Layer | Tech |
|---|---|
| Frontend | HTML + Leaflet.js + Chart.js |
| Backend | Python Flask |
| Satellite data | Sentinel-2 SR via Google Earth Engine |
| AI | Anthropic Claude (claude-sonnet-4-20250514) |

---

## Part 1 — Google Earth Engine Setup

### Step 1: Create a Google account
https://accounts.google.com/signup (skip if you have one)

### Step 2: Register for Earth Engine
1. Go to https://earthengine.google.com → **Get started**
2. Choose **Unpaid usage** → **Academia or Research** (or Individual)
3. Create a new Cloud project e.g. `croplens-gee`
4. Accept terms → Submit — approval is usually instant

### Step 3: Enable the Earth Engine API
1. Go to https://console.cloud.google.com
2. Select your project → **APIs & Services → Library**
3. Search **Earth Engine API** → **Enable**

### Step 4: Create a Service Account
1. **IAM & Admin → Service Accounts → Create Service Account**
   - Name: `croplens-backend`
2. Grant role: **Earth Engine Resource Viewer**
3. Click **Done**

### Step 5: Download the JSON key
1. Click your service account → **Keys → Add Key → Create new key → JSON**
2. Download → rename to `gee-key.json`
3. Move it into the `croplens/` project folder
4. ⚠️ Never commit this file — it is already in `.gitignore`

### Step 6: Register the service account with Earth Engine
1. Go to https://signup.earthengine.google.com/#!/service_accounts
2. Enter your service account email (found in `gee-key.json` as `"client_email"`)
3. Submit — usually approved within a few minutes

---

## Part 2 — Local Setup

### Prerequisites
- Python 3.10+

### 1. Clone and enter the project
```bash
git clone https://github.com/YOUR_USERNAME/croplens.git
cd croplens
```

### 2. Create a virtual environment
```bash
python -m venv venv
source venv/bin/activate        # Mac / Linux
venv\Scripts\activate           # Windows
```

### 3. Install dependencies
```bash
pip install -r requirements.txt
```

### 4. Configure environment variables
```bash
cp .env.example .env
```
Edit `.env`:
```
ANTHROPIC_API_KEY=sk-ant-your-key-here
GEE_SERVICE_ACCOUNT=croplens-backend@croplens-gee-XXXXXX.iam.gserviceaccount.com
GEE_KEY_FILE=gee-key.json
PORT=5000
```
Get your Anthropic key at: https://console.anthropic.com

### 5. Run
```bash
python app.py
# → http://localhost:5000
```

---

## Quick test (no service account yet)

If you just want to verify GEE works before setting up a service account:
```bash
earthengine authenticate   # opens browser OAuth once
python app.py              # uses your personal credentials
```

---

## Project Structure

```
croplens/
├── app.py              # Flask backend — GEE queries + Claude analysis
├── index.html          # Frontend — map + charts + report panel
├── requirements.txt    # Python deps
├── gee-key.json        # ← your service account key  (NOT in git)
├── .env                # ← your API keys             (NOT in git)
├── .env.example        # template
├── .gitignore
└── README.md
```

---

## API

### POST /api/analyze
```json
{ "lat": 42.2626, "lon": -71.8023 }
```
Returns:
```json
{
  "timeSeries": [{ "date": "2026-01-10", "NDVI": 0.72, "EVI": 0.54, "NDWI": -0.12, "LAI": 3.1 }],
  "analysis": { "cropName": "Winter Wheat", "currentStage": "Vegetative", "daysToHarvest": 68, "yieldEstimate": "5.2 t/ha" },
  "thumbnailUrl": "https://earthengine.googleapis.com/...",
  "imageCount": 14,
  "latestDate": "2026-03-15"
}
```

### GET /api/health
```json
{ "status": "ok", "gee": "connected" }
```

---

## Sentinel-2 Indices

| Index | Range | Healthy crop value |
|---|---|---|
| NDVI | -1 to 1 | > 0.6 |
| EVI | -1 to 1 | 0.4 – 0.7 |
| NDWI | -1 to 1 | > -0.1 (no water stress) |
| LAI | 0 to 8 m²/m² | > 3 (dense canopy) |

---

## Troubleshooting

**`Not signed up for Earth Engine`** — service account not yet approved; wait a few minutes or use interactive auth.

**`No cloud-free imagery found`** — try increasing `days=90` to `days=120` in `app.py → fetch_time_series()`.

**`Invalid credentials`** — check that `GEE_SERVICE_ACCOUNT` in `.env` matches `client_email` in `gee-key.json` exactly.

---

## License
MIT
