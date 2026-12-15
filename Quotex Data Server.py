import os
import time
import asyncio
from typing import Optional, List, Dict, Any
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import numpy as np

load_dotenv()

app = FastAPI(title="Quotex Sniper V6 Data Server (Multi-User)", version="6.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={"detail": f"Server error: {type(exc).__name__}: {str(exc)}"},
        headers={"Access-Control-Allow-Origin": "*"},
    )


session_pool: Dict[str, Any] = {}
session_locks: Dict[str, asyncio.Lock] = {}
pool_guard = asyncio.Lock()

POPULAR_ASSETS = [
    "EURUSD_otc", "GBPUSD_otc", "USDJPY_otc", "AUDUSD_otc", "USDCAD_otc",
    "USDINR_otc", "USDPKR_otc", "USDBRL_otc", "XAUUSD_otc", "BTCUSD_otc",
    "EURUSD", "GBPUSD", "USDJPY", "EURJPY", "AUDCAD", "GBPJPY"
]


class CandleRequest(BaseModel):
    asset: str = "EURUSD_otc"
    timeframe: int = 60
    count: int = 120
    email: Optional[str] = None
    password: Optional[str] = None
    host: Optional[str] = None


def compute_ema(values: List[float], period: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    ema = [values[0]]
    for v in values[1:]:
        ema.append(v * k + ema[-1] * (1 - k))
    return ema


def compute_rsi(closes: List[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(float(100.0 - (100.0 / (1.0 + rs))), 2)


def compute_indicators(candles: List[Dict[str, Any]]) -> Dict[str, Any]:
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]

    ema5 = compute_ema(closes, 5)[-1]
    ema12 = compute_ema(closes, 12)[-1]
    ema21 = compute_ema(closes, 21)[-1]
    ema50 = compute_ema(closes, min(50, len(closes)))[-1]

    rsi7 = compute_rsi(closes, 7)
    rsi14 = compute_rsi(closes, 14)

    e_fast = compute_ema(closes, 5)
    e_slow = compute_ema(closes, 13)
    macd_line = [f - s for f, s in zip(e_fast, e_slow)]
    signal_line = compute_ema(macd_line, 4)
    macd_hist = macd_line[-1] - signal_line[-1]

    bb_window = closes[-20:] if len(closes) >= 20 else closes
    bb_mid = float(np.mean(bb_window))
    bb_std = float(np.std(bb_window))
    bb_upper = bb_mid + 2 * bb_std
    bb_lower = bb_mid - 2 * bb_std

    trs = []
    for i in range(1, len(candles)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    atr14 = float(np.mean(trs[-14:])) if trs else 0.0

    bull_pts = 0
    bear_pts = 0
    if ema5 > ema12 > ema21:
        bull_pts += 25
    elif ema5 < ema12 < ema21:
        bear_pts += 25

    if closes[-1] > ema50:
        bull_pts += 15
    else:
        bear_pts += 15

    if 52 <= rsi7 <= 72:
        bull_pts += 20
    elif 28 <= rsi7 <= 48:
        bear_pts += 20

    if macd_hist > 0:
        bull_pts += 20
    elif macd_hist < 0:
        bear_pts += 20

    if closes[-1] <= bb_lower * 1.001:
        bull_pts += 20
    elif closes[-1] >= bb_upper * 0.999:
        bear_pts += 20

    signal = "WAIT"
    score = max(bull_pts, bear_pts)
    if bull_pts >= 70 and bull_pts - bear_pts >= 25:
        signal = "CALL"
    elif bear_pts >= 70 and bear_pts - bull_pts >= 25:
        signal = "PUT"

    return {
        "signal": signal,
        "score": score,
        "ema5": round(ema5, 6),
        "ema12": round(ema12, 6),
        "ema21": round(ema21, 6),
        "ema50": round(ema50, 6),
        "rsi7": rsi7,
        "rsi14": rsi14,
        "macd_hist": round(macd_hist, 6),
        "bb_upper": round(bb_upper, 6),
        "bb_mid": round(bb_mid, 6),
        "bb_lower": round(bb_lower, 6),
        "atr14": round(atr14, 6),
    }


async def get_client_for_user(
    email: Optional[str] = None,
    password: Optional[str] = None,
    host: Optional[str] = None,
):
    resolved_email = (email or os.getenv("QUOTEX_EMAIL", "")).strip()
    resolved_pass = (password or os.getenv("QUOTEX_PASSWORD", "")).strip()
    resolved_host = (host or os.getenv("QUOTEX_HOST", "qxbroker.io")).strip()

    if not resolved_email or not resolved_pass:
        raise HTTPException(
            status_code=400,
            detail="Provide Quotex email & password in the app, or set default QUOTEX_EMAIL/QUOTEX_PASSWORD on server.",
        )

    async with pool_guard:
        if resolved_email not in session_locks:
            session_locks[resolved_email] = asyncio.Lock()
        user_lock = session_locks[resolved_email]

    async with user_lock:
        if resolved_email in session_pool:
            return session_pool[resolved_email]
        try:
            from pyquotex.stable_api import Quotex
        except ImportError as exc:
            raise HTTPException(status_code=500, detail=f"pyquotex is not installed: {exc}")

        client = Quotex(email=resolved_email, password=resolved_pass, lang="en", host=resolved_host)
        try:
            check, reason = await asyncio.wait_for(client.connect(), timeout=25.0)
        except asyncio.TimeoutError:
            raise HTTPException(
                status_code=504,
                detail="Quotex login timed out (likely Cloudflare block or Email PIN/2FA required on this cloud IP). Use Screen Vision tab instead.",
            )
        except BaseException as exc:
            raise HTTPException(status_code=502, detail=f"Quotex connect error: {exc}")

        if not check:
            raise HTTPException(status_code=502, detail=f"Quotex login failed: {reason}")
        session_pool[resolved_email] = client
        return client


async def fetch_and_score(client, asset: str, timeframe: int, count: int):
    count = max(20, min(500, count))
    end_from_time = time.time()
    offset = timeframe * count
    try:
        raw_candles = await asyncio.wait_for(
            client.get_candles(asset, end_from_time, offset, timeframe),
            timeout=20.0,
        )
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="Timed out waiting for Quotex candles.")
    except BaseException as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch candles: {exc}")

    if not raw_candles:
        raise HTTPException(status_code=404, detail=f"No candle data returned for {asset}")

    normalized = []
    for c in raw_candles[-count:]:
        normalized.append({
            "time": c.get("time"),
            "open": float(c.get("open", 0)),
            "high": float(c.get("high", c.get("max", 0))),
            "low": float(c.get("low", c.get("min", 0))),
            "close": float(c.get("close", 0)),
        })

    analysis = compute_indicators(normalized)
    return {
        "asset": asset,
        "timeframe_sec": timeframe,
        "candle_count": len(normalized),
        "candles": normalized,
        "analysis": analysis,
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "multi_user": True,
        "active_sessions": len(session_pool),
        "server": "Quotex Sniper V6 Data Server",
    }


@app.get("/api/assets")
async def list_assets():
    return {"assets": POPULAR_ASSETS}


@app.get("/api/candles")
async def get_candles_default(
    asset: str = Query("EURUSD_otc"),
    timeframe: int = Query(60),
    count: int = Query(120, ge=20, le=500),
):
    client = await get_client_for_user()
    return await fetch_and_score(client, asset, timeframe, count)


@app.post("/api/candles")
async def post_candles_multi_user(req: CandleRequest):
    client = await get_client_for_user(req.email, req.password, req.host)
    return await fetch_and_score(client, req.asset, req.timeframe, req.count)


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("quotex_data_server:app", host="0.0.0.0", port=port, reload=False)