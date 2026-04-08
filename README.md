# EGXPy Bridge Service

Standalone Python datasource API for the current investment platform. It wraps [`egxpy`](https://egxlytics.github.io/egxpy/index.html) and exposes the **stock quote, history, batch, and market overview** endpoints that the main Node.js app can consume from another VPS.

---

## Why this service exists

The main app is hosted on Node.js only. This bridge lets you run `egxpy` separately on a VPS and then connect the Hostinger Node backend to it over HTTPS.

```text
Hostinger Node app  --->  VPS FastAPI egxpy_service  --->  egxpy/tvDatafeed/TradingView
```

---

## Verified data quality (checked on 2026-04-08)

`egxpy` data looked **real and current** in fresh checks:

- `COMI` → `127.75` on `2026-04-08`
- `ETEL` → `91.00` on `2026-04-08`
- `FWRY` → `18.70`
- `HRHO` → `26.60`
- `TMGH`, `ABUK`, `SWDY`, `ORAS`, `EAST`, `JUFO` also matched the project DB exactly during sample verification

So the feed is **not fake**, but it is still **unofficial and rate-limited**.

---

## Important caveat

The library internally uses:

- `egxpy`
- `tvDatafeed`
- TradingView in **`nologin` mode**

That means:

- ✅ good for live-ish quotes and historical bars
- ✅ useful as a VPS microservice / fallback datasource
- ⚠️ not ideal as the only source for very heavy high-frequency bulk requests

Warnings seen during bulk tests:

- `you are using nologin method, data you access may be limited`
- `Connection timed out`
- `Connection to remote host was lost`

---

## Endpoints

### Health / metadata
- `GET /health`
- `GET /api/meta`

### Single stock
- `GET /api/quote/{ticker}`
- `GET /api/stocks/{ticker}`
- `GET /api/history/{ticker}`
- `GET /api/stocks/{ticker}/history?days=30`
- `GET /api/intraday/{ticker}`

### Batch / market snapshot
- `GET /api/batch/quotes?tickers=COMI,ETEL,FWRY`
- `GET /api/stocks/quotes?tickers=COMI,ETEL,FWRY`
- `GET /api/market/overview?tickers=COMI,ETEL,FWRY,HRHO`

---

## Environment variables

Create a `.env` file on the VPS if needed:

```env
CORS_ALLOW_ORIGINS=*
EGXPY_CACHE_TTL=180
EGXPY_MAX_BATCH_TICKERS=25
EGXPY_DEFAULT_TICKERS=COMI,ETEL,FWRY,HRHO,TMGH,ABUK,SWDY,ORAS,EAST,JUFO
```

---

## Local run

```bash
cd egxpy_service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8010
```

Then open:

- `http://127.0.0.1:8010/health`
- `http://127.0.0.1:8010/docs`
- `http://127.0.0.1:8010/api/stocks/COMI`
- `http://127.0.0.1:8010/api/market/overview`

---

## Example response

### `GET /api/stocks/COMI`

```json
{
  "data": {
    "ticker": "COMI",
    "exchange": "EGX",
    "interval": "Daily",
    "trading_symbol": "EGX:COMI",
    "current_price": 127.75,
    "previous_close": 122.0,
    "open_price": 122.0,
    "high_price": 128.17,
    "low_price": 122.0,
    "volume": 6673099,
    "price_change": 5.75,
    "price_change_percent": 4.713115,
    "last_update": "2026-04-08T10:00:00",
    "source": "egxpy -> tvDatafeed -> TradingView (nologin mode)"
  },
  "cached": false,
  "source": "egxpy -> tvDatafeed -> TradingView (nologin mode)"
}
```

---

## VPS deployment

### Option A — plain Ubuntu VPS

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx
cd /opt
sudo mkdir -p egxpy_service
sudo chown $USER:$USER egxpy_service
# upload project files into /opt/egxpy_service
cd /opt/egxpy_service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8010
```

### Option B — systemd service

A ready service template is included in `egxpy-bridge.service`.

---

## How the Node app will use it later

On Hostinger Node hosting, you will only set something like:

```env
EGXPY_SERVICE_URL=https://your-vps-domain-or-ip
```

Then the Node backend can call:

- `${EGXPY_SERVICE_URL}/api/stocks/COMI`
- `${EGXPY_SERVICE_URL}/api/stocks/COMI/history?days=30`
- `${EGXPY_SERVICE_URL}/api/stocks/quotes?tickers=COMI,ETEL,FWRY`

---

## Recommendation

Use this bridge as:

- ✅ a standalone VPS datasource
- ✅ a sync/fallback backend for your main app
- ⚠️ with caching, retry logic, and DB persistence on the Node side

When you deploy it and send the link, the next step will be connecting the current Node backend to it automatically.
