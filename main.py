from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from egxpy.download import get_EGXdata, get_EGX_intraday_data, get_OHLCV_data

app = FastAPI(
    title="EGXPy Bridge API",
    version="0.2.0",
    description="Standalone VPS-ready FastAPI wrapper around egxpy for EGX quotes, history, and market overview data."
)

origins = [origin.strip() for origin in os.getenv("CORS_ALLOW_ORIGINS", "*").split(",") if origin.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins or ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.getLogger("tvDatafeed.main").setLevel(logging.ERROR)

CACHE_TTL_SECONDS = int(os.getenv("EGXPY_CACHE_TTL", "180"))
MAX_BATCH_TICKERS = int(os.getenv("EGXPY_MAX_BATCH_TICKERS", "25"))
DEFAULT_MARKET_TICKERS = [
    symbol.strip().upper()
    for symbol in os.getenv(
        "EGXPY_DEFAULT_TICKERS",
        "COMI,ETEL,FWRY,HRHO,TMGH,ABUK,SWDY,ORAS,EAST,JUFO"
    ).split(",")
    if symbol.strip()
]
SOURCE_LABEL = "egxpy -> tvDatafeed -> TradingView (nologin mode)"
_cache: dict[tuple[Any, ...], dict[str, Any]] = {}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _to_float(value: Any, fallback: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return fallback
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _parse_date(value: str | None, fallback: date) -> date:
    if not value:
        return fallback
    return date.fromisoformat(value)


def _parse_tickers(raw: str | None) -> list[str]:
    symbols = [symbol.strip().upper() for symbol in (raw or "").split(",") if symbol.strip()]
    if not symbols:
        symbols = list(DEFAULT_MARKET_TICKERS)
    if len(symbols) > MAX_BATCH_TICKERS:
        raise HTTPException(
            status_code=400,
            detail=f"Too many tickers. Maximum allowed per request is {MAX_BATCH_TICKERS}."
        )
    return symbols


def _cached(key: tuple[Any, ...], loader, refresh: bool = False):
    if refresh:
        value = loader()
        _cache[key] = {"ts": time.time(), "value": value}
        return value, False

    now = time.time()
    cached_item = _cache.get(key)
    if cached_item and (now - cached_item["ts"] < CACHE_TTL_SECONDS):
        return cached_item["value"], True

    value = loader()
    _cache[key] = {"ts": now, "value": value}
    return value, False


def _normalize_record(record: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in record.items():
        if hasattr(value, "isoformat"):
            normalized[key] = value.isoformat()
        elif isinstance(value, float):
            normalized[key] = round(value, 6)
        elif isinstance(value, int):
            normalized[key] = value
        elif value is None:
            normalized[key] = None
        else:
            normalized[key] = str(value)
    return normalized


def _build_quote_from_frame(symbol: str, interval: str, df) -> dict[str, Any]:
    if df is None or df.empty:
        raise HTTPException(status_code=404, detail=f"No data found for ticker {symbol}")

    frame = df.tail(max(2, len(df)))
    latest = frame.iloc[-1]
    previous_close = _to_float(frame.iloc[-2].get("close"), _to_float(latest.get("open"), _to_float(latest.get("close")))) if len(frame) > 1 else _to_float(latest.get("open"), _to_float(latest.get("close")))
    current_price = _to_float(latest.get("close"))
    price_change = round(current_price - previous_close, 6)
    price_change_percent = round(((price_change / previous_close) * 100), 6) if previous_close else 0.0

    return {
        "ticker": symbol,
        "exchange": "EGX",
        "interval": interval,
        "trading_symbol": str(latest.get("symbol") or f"EGX:{symbol}"),
        "current_price": round(current_price, 6),
        "previous_close": round(previous_close, 6),
        "open_price": round(_to_float(latest.get("open"), current_price), 6),
        "high_price": round(_to_float(latest.get("high"), current_price), 6),
        "low_price": round(_to_float(latest.get("low"), current_price), 6),
        "volume": int(_to_float(latest.get("volume"), 0)),
        "price_change": price_change,
        "price_change_percent": price_change_percent,
        "last_update": latest.name.isoformat() if hasattr(latest.name, "isoformat") else str(latest.name),
        "source": SOURCE_LABEL,
    }


def _serialize_ohlcv_rows(df, limit: int | None = None) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []

    rows: list[dict[str, Any]] = []
    frame = df.tail(limit) if limit else df
    for idx, row in frame.iterrows():
        rows.append({
            "date": idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx).split("T")[0],
            "timestamp": idx.isoformat() if hasattr(idx, "isoformat") else str(idx),
            "open": round(_to_float(row.get("open")), 6),
            "high": round(_to_float(row.get("high")), 6),
            "low": round(_to_float(row.get("low")), 6),
            "close": round(_to_float(row.get("close")), 6),
            "volume": int(_to_float(row.get("volume"), 0)),
        })
    return rows


def _calculate_history_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {
            "points": 0,
            "change": 0.0,
            "change_percent": 0.0,
            "high": 0.0,
            "low": 0.0,
            "average_volume": 0,
        }

    first_close = _to_float(rows[0].get("close"))
    last_close = _to_float(rows[-1].get("close"))
    change = round(last_close - first_close, 6)
    change_percent = round(((change / first_close) * 100), 6) if first_close else 0.0
    high = round(max(_to_float(row.get("high")) for row in rows), 6)
    low = round(min(_to_float(row.get("low")) for row in rows), 6)
    avg_volume = int(sum(_to_float(row.get("volume"), 0) for row in rows) / len(rows)) if rows else 0

    return {
        "points": len(rows),
        "change": change,
        "change_percent": change_percent,
        "high": high,
        "low": low,
        "average_volume": avg_volume,
        "from": rows[0].get("date"),
        "to": rows[-1].get("date"),
    }


def _load_quote_frame(symbol: str, interval: str, bars: int, refresh: bool = False):
    return _cached(
        ("quote", symbol, interval, bars),
        lambda: get_OHLCV_data(symbol, "EGX", interval, max(2, bars)),
        refresh=refresh,
    )


def _collect_batch_quotes(symbols: list[str], interval: str, refresh: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for symbol in symbols:
        try:
            df, from_cache = _load_quote_frame(symbol, interval, 2, refresh=refresh)
            payload = _build_quote_from_frame(symbol, interval, df)
            payload["cached"] = from_cache
            results.append(payload)
        except Exception as exc:
            errors.append({"ticker": symbol, "detail": str(exc)})

    return results, errors


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "EGXPy Bridge API",
        "docs": "/docs",
        "health": "/health",
        "meta": "/api/meta",
        "source": SOURCE_LABEL,
    }


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "healthy",
        "service": "egxpy-bridge",
        "timestamp": _utc_now_iso(),
        "source": SOURCE_LABEL,
        "cache_ttl_seconds": CACHE_TTL_SECONDS,
        "max_batch_tickers": MAX_BATCH_TICKERS,
        "default_market_tickers": DEFAULT_MARKET_TICKERS,
        "warning": "This library uses TradingView through tvDatafeed in nologin mode, so bulk/high-frequency requests may be rate-limited.",
    }


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    return {
        "service": "EGXPy Bridge API",
        "version": "0.2.0",
        "source": SOURCE_LABEL,
        "default_market_tickers": DEFAULT_MARKET_TICKERS,
        "limits": {
            "cache_ttl_seconds": CACHE_TTL_SECONDS,
            "max_batch_tickers": MAX_BATCH_TICKERS,
        },
        "capabilities": [
            "/api/quote/{ticker}",
            "/api/stocks/{ticker}",
            "/api/history/{ticker}",
            "/api/stocks/{ticker}/history",
            "/api/intraday/{ticker}",
            "/api/stocks/quotes?tickers=COMI,ETEL",
            "/api/market/overview?tickers=COMI,ETEL,FWRY",
        ],
    }


@app.get("/api/quote/{ticker}")
def quote(
    ticker: str,
    interval: Literal["Daily", "Weekly", "Monthly"] = Query("Daily"),
    bars: int = Query(2, ge=1, le=500),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    symbol = ticker.upper().strip()

    try:
        df, from_cache = _load_quote_frame(symbol, interval, bars, refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"egxpy quote request failed: {exc}") from exc

    if df is None or df.empty:
        raise HTTPException(status_code=404, detail=f"No data found for ticker {symbol}")

    latest = df.tail(1).reset_index().iloc[0].to_dict()
    return {
        "ticker": symbol,
        "interval": interval,
        "bars": bars,
        "source": SOURCE_LABEL,
        "cached": from_cache,
        "data": _normalize_record(latest),
        "normalized_quote": _build_quote_from_frame(symbol, interval, df),
    }


@app.get("/api/stocks/quotes")
def stock_quotes(
    tickers: str = Query(..., description="Comma-separated EGX tickers, e.g. COMI,ETEL,FWRY"),
    interval: Literal["Daily", "Weekly", "Monthly"] = Query("Daily"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    symbols = _parse_tickers(tickers)
    results, errors = _collect_batch_quotes(symbols, interval, refresh=refresh)

    return {
        "success": True,
        "total_requested": len(symbols),
        "count": len(results),
        "failed": len(errors),
        "source": SOURCE_LABEL,
        "data": results,
        "errors": errors,
    }


@app.get("/api/stocks/{ticker}")
def stock_quote(
    ticker: str,
    interval: Literal["Daily", "Weekly", "Monthly"] = Query("Daily"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    symbol = ticker.upper().strip()

    try:
        df, from_cache = _load_quote_frame(symbol, interval, 2, refresh=refresh)
        payload = _build_quote_from_frame(symbol, interval, df)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"egxpy stock request failed: {exc}") from exc

    return {
        "data": payload,
        "cached": from_cache,
        "source": SOURCE_LABEL,
    }


@app.get("/api/history/{ticker}")
def history(
    ticker: str,
    interval: Literal["Daily", "Weekly", "Monthly"] = Query("Daily"),
    start: str | None = Query(None, description="YYYY-MM-DD"),
    end: str | None = Query(None, description="YYYY-MM-DD"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    symbol = ticker.upper().strip()
    end_date = _parse_date(end, date.today())
    start_date = _parse_date(start, end_date - timedelta(days=30))

    def load():
        return get_EGXdata([symbol], interval, start_date, end_date)

    try:
        df, from_cache = _cached(("history", symbol, interval, start_date.isoformat(), end_date.isoformat()), load, refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"egxpy history request failed: {exc}") from exc

    if df is None or df.empty:
        raise HTTPException(status_code=404, detail=f"No history found for ticker {symbol}")

    column = symbol if symbol in df.columns else df.columns[0]
    rows = [
        {"date": idx.strftime("%Y-%m-%d"), "close": round(float(value), 6)}
        for idx, value in df[column].dropna().items()
    ]

    return {
        "ticker": symbol,
        "interval": interval,
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
        "count": len(rows),
        "source": SOURCE_LABEL,
        "cached": from_cache,
        "data": rows,
    }


@app.get("/api/stocks/{ticker}/history")
def stock_history(
    ticker: str,
    days: int = Query(30, ge=1, le=365),
    interval: Literal["Daily", "Weekly", "Monthly"] = Query("Daily"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    symbol = ticker.upper().strip()
    bars = max(days, 5)

    try:
        df, from_cache = _load_quote_frame(symbol, interval, bars, refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"egxpy stock history request failed: {exc}") from exc

    rows = _serialize_ohlcv_rows(df, limit=days)
    if not rows:
        raise HTTPException(status_code=404, detail=f"No history found for ticker {symbol}")

    return {
        "success": True,
        "ticker": symbol,
        "days": days,
        "interval": interval,
        "source": SOURCE_LABEL,
        "cached": from_cache,
        "data": rows,
        "summary": _calculate_history_summary(rows),
    }


@app.get("/api/intraday/{ticker}")
def intraday(
    ticker: str,
    interval: Literal["1 Minute", "5 Minute", "30 Minute"] = Query("5 Minute"),
    start: str | None = Query(None, description="YYYY-MM-DD"),
    end: str | None = Query(None, description="YYYY-MM-DD"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    symbol = ticker.upper().strip()
    end_date = _parse_date(end, date.today())
    start_date = _parse_date(start, end_date - timedelta(days=2))

    def load():
        return get_EGX_intraday_data([symbol], interval, start_date, end_date)

    try:
        df, from_cache = _cached(("intraday", symbol, interval, start_date.isoformat(), end_date.isoformat()), load, refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"egxpy intraday request failed: {exc}") from exc

    if df is None or df.empty:
        raise HTTPException(status_code=404, detail=f"No intraday data found for ticker {symbol}")

    column = symbol if symbol in df.columns else df.columns[0]
    rows = [
        {"timestamp": idx.isoformat(), "close": round(float(value), 6)}
        for idx, value in df[column].dropna().items()
    ]

    return {
        "ticker": symbol,
        "interval": interval,
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
        "count": len(rows),
        "source": SOURCE_LABEL,
        "cached": from_cache,
        "data": rows,
    }


@app.get("/api/batch/quotes")
def batch_quotes(
    tickers: str = Query(..., description="Comma-separated EGX tickers, e.g. COMI,ETEL,FWRY"),
    interval: Literal["Daily", "Weekly", "Monthly"] = Query("Daily"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    symbols = _parse_tickers(tickers)
    results, errors = _collect_batch_quotes(symbols, interval, refresh=refresh)

    return {
        "count": len(results),
        "failed": len(errors),
        "source": SOURCE_LABEL,
        "results": results,
        "errors": errors,
    }


@app.get("/api/market/overview")
def market_overview(
    tickers: str | None = Query(None, description="Optional comma-separated EGX tickers. If omitted, default tracked symbols are used."),
    interval: Literal["Daily", "Weekly", "Monthly"] = Query("Daily"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    symbols = _parse_tickers(tickers)
    quotes, errors = _collect_batch_quotes(symbols, interval, refresh=refresh)

    if not quotes:
        raise HTTPException(status_code=502, detail={
            "message": "No market quotes could be loaded from egxpy",
            "errors": errors,
        })

    gainers = sum(1 for item in quotes if item["price_change_percent"] > 0)
    losers = sum(1 for item in quotes if item["price_change_percent"] < 0)
    unchanged = len(quotes) - gainers - losers

    positive_quotes = [item for item in quotes if item["price_change_percent"] > 0]
    negative_quotes = [item for item in quotes if item["price_change_percent"] < 0]

    top_gainers = sorted(positive_quotes if positive_quotes else quotes, key=lambda item: item["price_change_percent"], reverse=True)[:5]
    top_losers = sorted(negative_quotes, key=lambda item: item["price_change_percent"])[:5]
    most_active = sorted(quotes, key=lambda item: item["volume"], reverse=True)[:5]
    avg_change = round(sum(item["price_change_percent"] for item in quotes) / len(quotes), 6) if quotes else 0.0

    return {
        "market_status": {
            "is_trading_day": date.today().weekday() not in (4, 5),
            "note": "This service summarizes tracked EGX tickers only. Auth, portfolio logic, and AI stay in the Node backend.",
        },
        "summary": {
            "total_stocks": len(quotes),
            "gainers": gainers,
            "losers": losers,
            "unchanged": unchanged,
            "average_change_percent": avg_change,
        },
        "top_gainers": top_gainers,
        "top_losers": top_losers,
        "most_active": most_active,
        "quotes": quotes,
        "errors": errors,
        "source": SOURCE_LABEL,
        "last_updated": _utc_now_iso(),
    }
