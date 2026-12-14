# Quotex Sniper V6 — Data Server Setup

This server fetches **200+ historical and live Quotex candles** (both Real and OTC pairs) via `pyquotex` and exposes a CORS-enabled REST API for **Quotex Sniper V6 Pro**.

## 1. Local / PC Setup
```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env with a secondary Quotex account email & password
python quotex_data_server.py
```

## 2. Deploy Free on Render (HTTPS)
1. Push `quotex_data_server.py` and `requirements.txt` to a private GitHub repo.
2. Create a new **Web Service** on Render (`pip install -r requirements.txt`, start command: `uvicorn quotex_data_server:app --host 0.0.0.0 --port $PORT`).
3. Add `QUOTEX_EMAIL`, `QUOTEX_PASSWORD`, and `QUOTEX_HOST=qxbroker.io` in Render Environment Variables.
4. Paste your Render HTTPS URL into **Quotex Sniper V6 Pro -> Backend URL** to stream 120–200+ OTC/Real candles directly into the app!
