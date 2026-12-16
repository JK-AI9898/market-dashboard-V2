#!/usr/bin/env python3
"""
Standalone Morning Market Dashboard Generator
- Fetches US, Macro, SGX, Bursa Malaysia, and RSS/Market News independently.
- Caches last successful data per panel in cache.json (renders as STALE on failure).
- Writes a single self-contained dashboard.html (no external JS/CSS/API calls).
- Run `python morning_dashboard.py --probe` to print raw responses from each source.
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import feedparser
import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

try:
    from zoneinfo import ZoneInfo

    SGT = ZoneInfo("Asia/Singapore")
except Exception:
    SGT = timezone(timedelta(hours=8))


# ==============================================================================
# USER CONFIG SECTION (EDIT WATCHLISTS, RSS FEEDS, AND OPTIONS HERE)
# ==============================================================================

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_HTML = BASE_DIR / "dashboard.html"
CACHE_FILE = BASE_DIR / "cache.json"

HTTP_TIMEOUT_SEC = 15
FINNHUB_DELAY_SEC = 1.15   # Safe margin under Finnhub's 60 calls/min free limit
STOOQ_DELAY_SEC = 1.25     # Polite delay for unofficial Stooq CSV downloads
ITICK_DELAY_SEC = 0.60     # Polite delay if optional iTick key is configured
RSS_DELAY_SEC = 0.30

# If True, US panel tries Stooq daily closes first for raw index/spot levels
# (^spx, ^ndq, ^dji, xauusd) and uses Finnhub ETF proxies as backup.
# If False (default), Finnhub ETF proxies are primary and Stooq is backup.
US_PREFER_STOOQ_RAW = False

# US Instruments: Finnhub ETF proxy + Stooq EOD backup symbol
US_INSTRUMENTS = [
    {"label": "S&P 500", "finnhub_proxy": "SPY", "stooq_symbol": "^spx", "unit": ""},
    {"label": "Nasdaq 100 / Comp", "finnhub_proxy": "QQQ", "stooq_symbol": "^ndq", "unit": ""},
    {"label": "Dow Jones", "finnhub_proxy": "DIA", "stooq_symbol": "^dji", "unit": ""},
    {"label": "US Dollar Index (DXY)", "finnhub_proxy": "UUP", "stooq_symbol": "dx.f", "unit": ""},
    {"label": "Gold (XAU/USD)", "finnhub_proxy": "GLD", "stooq_symbol": "xauusd", "unit": "USD"},
]

# FRED Macro Series (verified series IDs)
FRED_SERIES = [
    {"id": "DGS2", "label": "US 2Y Treasury Yield", "unit": "%", "frequency": "Daily"},
    {"id": "DGS10", "label": "US 10Y Treasury Yield", "unit": "%", "frequency": "Daily"},
    {"id": "FEDFUNDS", "label": "Fed Funds Effective Rate", "unit": "%", "frequency": "Monthly"},
]

# SGX Watchlist (local SGX codes)
SGX_STI_STOOQ_SYMBOL = "^sti"  # UNVERIFIED on Stooq — verify with --probe
SGX_WATCHLIST = [
    {"code": "D05", "name": "DBS Group"},
    {"code": "O39", "name": "OCBC Bank"},
    {"code": "U11", "name": "UOB"},
    {"code": "Z74", "name": "Singtel"},
    {"code": "U96", "name": "Sembcorp Ind"},
]

# SGX unofficial endpoint field mapping (UNVERIFIED — adjust after running --probe)
SGX_FIELD_MAP = {
    "code": ["nc", "code", "symbol"],
    "name": ["n", "name"],
    "price": ["lt", "last", "c", "price"],
    "change": ["c", "chg", "change"],
    "pct_change": ["p", "pct", "changePercent"],
    "volume": ["vl", "vol", "volume"],
}

# Bursa Malaysia Watchlist
# `short_name` is used by iTick (region=MY); `code` is the 4-digit Bursa stock code.
BURSA_KLCI_STOOQ_SYMBOL = "^klci"  # UNVERIFIED on Stooq — verify with --probe
BURSA_WATCHLIST = [
    {"code": "1155", "short_name": "MAYBANK", "name": "Malayan Banking"},
    {"code": "1295", "short_name": "PBBANK", "name": "Public Bank"},
    {"code": "5347", "short_name": "TENAGA", "name": "Tenaga Nasional"},
    {"code": "1023", "short_name": "CIMB", "name": "CIMB Group"},
    {"code": "5102", "short_name": "GCB", "name": "Guan Chong"},
]

# RSS Feeds (edit freely)
US_RSS_FEEDS = [
    {"name": "CNBC Finance", "url": "https://www.cnbc.com/id/10000664/device/rss/rss.html"},
    {"name": "CNBC Business", "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10001147"},
    {"name": "CNBC Economy", "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"},
    {"name": "MarketWatch Top", "url": "https://feeds.marketwatch.com/marketwatch/topstories"},
]

SGMY_RSS_FEEDS = [
    {"name": "CNA Business", "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6936"},
    {"name": "CNA Singapore", "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=10416"},
    {"name": "CNA Asia", "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6511"},
    {"name": "Straits Times Biz", "url": "https://www.straitstimes.com/news/business/rss.xml"},
    {"name": "Malay Mail MY", "url": "https://www.malaymail.com/feed/rss/malaysia"},
]

# News Ranking Keywords (transparent scoring for top-10 filtering)
NEWS_POSITIVE_KEYWORDS = {
    "us": [
        "fed", "fomc", "powell", "warsh", "rate", "rates", "treasury", "yield",
        "cpi", "pce", "inflation", "jobs", "payroll", "gdp", "recession", "tariff",
        "s&p", "nasdaq", "dow", "wall street", "earnings", "guidance", "sec",
        "dollar", "gold", "oil", "china", "chip", "ai", "semiconductor", "credit",
        "bond", "bank", "merger", "acquisition", "ipo", "sanction",
    ],
    "sgmy": [
        "sgx", "sti", "bursa", "klci", "mas", "bnm", "opr", "singapore", "malaysia",
        "ringgit", "myr", "sgd", "dbs", "ocbc", "uob", "maybank", "cimb", "tenaga",
        "singtel", "reit", "dividend", "earnings", "profit", "revenue", "ipo",
        "gdp", "inflation", "cpi", "export", "trade", "tariff", "semiconductor",
        "data centre", "data center", "palm oil", "johor", "js-sez", "petronas",
        "bank", "property", "budget", "central bank", "asean", "fed",
    ],
}

NEWS_NEGATIVE_KEYWORDS = [
    "horoscope", "celebrity", "k-pop", "taylor swift", "podcast", "quiz",
    "recipe", "travel guide", "best credit cards", "lottery", "toto", "4d",
    "football", "premier league", "badminton", "movie review", "lifestyle",
]

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


# ==============================================================================
# HELPERS: TIME, SECRET REDACTION, CACHE, SAFE FORMATTING
# ==============================================================================

def now_sgt() -> datetime:
    return datetime.now(SGT)


def fmt_sgt(dt: datetime | None = None) -> str:
    dt = dt or now_sgt()
    return dt.astimezone(SGT).strftime("%Y-%m-%d %H:%M SGT")


def get_secret(env_name: str) -> str:
    return os.environ.get(env_name, "").strip()


def redact_secrets(text: str) -> str:
    """Prevent API keys from ever appearing in error messages or HTML output."""
    if not text:
        return ""
    sanitized = str(text)
    for var in ("FINNHUB_API_KEY", "FRED_API_KEY", "ITICK_API_KEY"):
        val = get_secret(var)
        if val:
            sanitized = sanitized.replace(val, "[REDACTED]")
    sanitized = re.sub(r"(api_key|token)=([^&\s]+)", r"\1=[REDACTED]", sanitized, flags=re.I)
    return sanitized


def load_cache() -> dict[str, Any]:
    if not CACHE_FILE.exists():
        return {}
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cache(cache: dict[str, Any]) -> None:
    try:
        CACHE_FILE.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        print(f"[WARN] Could not write cache file: {exc}", file=sys.stderr)


def safe_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "").replace("%", "")
    if not s or s in {".", "-", "N/A", "null", "None"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def pick_first(d: dict[str, Any], keys: list[str]) -> Any:
    for k in keys:
        if k in d and d[k] is not None and d[k] != "":
            return d[k]
    return None


def fmt_num(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "—"
    return f"{val:,.{decimals}f}"


def fmt_signed(val: float | None, decimals: int = 2, suffix: str = "") -> str:
    if val is None:
        return "—"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:,.{decimals}f}{suffix}"


def fmt_vol(val: float | None) -> str:
    if val is None:
        return "—"
    if val >= 1_000_000_000:
        return f"{val / 1_000_000_000:.2f}B"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.2f}M"
    if val >= 1_000:
        return f"{val / 1_000:.1f}K"
    return f"{int(val):,}"


def change_class(val: float | None) -> str:
    if val is None or val == 0:
        return "flat"
    return "up" if val > 0 else "down"


# ==============================================================================
# LOW-LEVEL FETCHERS
# ==============================================================================

def fetch_stooq_latest(symbol: str) -> dict[str, Any]:
    """
    Fetch last two daily closes from Stooq CSV download:
      https://stooq.com/q/d/l/?s={symbol}&i=d&d1={start}&d2={end}
    """
    end_d = datetime.now(timezone.utc).date()
    start_d = end_d - timedelta(days=20)
    url = "https://stooq.com/q/d/l/"
    params = {
        "s": symbol.lower(),
        "i": "d",
        "d1": start_d.strftime("%Y%m%d"),
        "d2": end_d.strftime("%Y%m%d"),
    }
    resp = requests.get(url, params=params, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
    resp.raise_for_status()
    body = resp.text.strip()

    if not body or "Exceeded" in body or "No data" in body or not body.lower().startswith("date,"):
        snippet = body[:120].replace("\n", " ")
        raise ValueError(f"Stooq returned non-CSV/empty payload for '{symbol}': {snippet!r}")

    rows = list(csv.DictReader(io.StringIO(body)))
    valid_rows = [r for r in rows if safe_float(r.get("Close")) is not None]
    if not valid_rows:
        raise ValueError(f"Stooq CSV had no valid Close rows for '{symbol}'")

    latest = valid_rows[-1]
    prev = valid_rows[-2] if len(valid_rows) >= 2 else None

    close_val = safe_float(latest.get("Close"))
    prev_close = safe_float(prev.get("Close")) if prev else None
    chg = (close_val - prev_close) if (close_val is not None and prev_close is not None) else None
    pct = ((chg / prev_close) * 100.0) if (chg is not None and prev_close) else None
    vol = safe_float(latest.get("Volume"))

    return {
        "symbol": symbol,
        "price": close_val,
        "change": chg,
        "pct_change": pct,
        "volume": vol,
        "as_of": latest.get("Date", ""),
        "source": "Stooq CSV",
        "delayed": True,
        "tag": "EOD",
    }


def fetch_finnhub_quote(symbol: str, api_key: str) -> dict[str, Any]:
    """
    Official Finnhub /api/v1/quote endpoint.
    Verified fields: c (current), d (change), dp (% change), pc (prev close), t (epoch).
    """
    url = "https://finnhub.io/api/v1/quote"
    headers = {"X-Finnhub-Token": api_key}
    resp = requests.get(url, params={"symbol": symbol}, headers=headers, timeout=HTTP_TIMEOUT_SEC)
    resp.raise_for_status()
    data = resp.json()

    price = safe_float(data.get("c"))
    if price is None or price == 0:
        raise ValueError(f"Finnhub returned empty/zero quote for '{symbol}': {data}")

    ts = data.get("t")
    as_of = ""
    if isinstance(ts, (int, float)) and ts > 0:
        as_of = fmt_sgt(datetime.fromtimestamp(ts, tz=timezone.utc))

    return {
        "symbol": symbol,
        "price": price,
        "change": safe_float(data.get("d")),
        "pct_change": safe_float(data.get("dp")),
        "volume": None,  # Finnhub /quote does not return volume
        "as_of
