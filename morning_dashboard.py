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
        "as_of": as_of,
        "source": "Finnhub",
        "delayed": False,
        "tag": "PROXY",
    }


# ==============================================================================
# PANEL FETCHERS (EACH ISOLATED WITH CACHE FALLBACK)
# ==============================================================================

def run_panel_with_cache(
    panel_key: str,
    fetcher_fn,
    cache: dict[str, Any],
) -> dict[str, Any]:
    """Execute a panel fetcher safely; fall back to cached payload if it fails."""
    try:
        result = fetcher_fn()
        result["status"] = "ok"
        result["stale"] = False
        result["error"] = None
        result["fetched_at"] = fmt_sgt()
        cache[panel_key] = result
        return result
    except Exception as exc:
        err_msg = redact_secrets(f"{type(exc).__name__}: {exc}")
        cached = cache.get(panel_key)
        if cached:
            stale_copy = dict(cached)
            stale_copy["status"] = "stale"
            stale_copy["stale"] = True
            stale_copy["error"] = err_msg
            return stale_copy
        return {
            "status": "error",
            "stale": False,
            "error": err_msg,
            "source": "Unavailable",
            "delayed": False,
            "fetched_at": fmt_sgt(),
            "items": [],
        }


def fetch_us_markets_panel() -> dict[str, Any]:
    finnhub_key = get_secret("FINNHUB_API_KEY")
    items = []
    errors = []
    sources_used = set()

    for inst in US_INSTRUMENTS:
        label = inst["label"]
        fh_sym = inst["finnhub_proxy"]
        sq_sym = inst["stooq_symbol"]

        order = ["stooq", "finnhub"] if US_PREFER_STOOQ_RAW else ["finnhub", "stooq"]
        row = None
        row_errs = []

        for provider in order:
            try:
                if provider == "finnhub":
                    if not finnhub_key:
                        raise RuntimeError("FINNHUB_API_KEY not set")
                    q = fetch_finnhub_quote(fh_sym, finnhub_key)
                    time.sleep(FINNHUB_DELAY_SEC)
                    row = {
                        "label": label,
                        "ticker": fh_sym,
                        "price": q["price"],
                        "change": q["change"],
                        "pct_change": q["pct_change"],
                        "as_of": q["as_of"],
                        "source": "Finnhub",
                        "tag": f"PROXY ({fh_sym})",
                        "delayed": False,
                    }
                    sources_used.add("Finnhub (ETF Proxies)")
                    break
                else:
                    q = fetch_stooq_latest(sq_sym)
                    time.sleep(STOOQ_DELAY_SEC)
                    row = {
                        "label": label,
                        "ticker": sq_sym,
                        "price": q["price"],
                        "change": q["change"],
                        "pct_change": q["pct_change"],
                        "as_of": q["as_of"],
                        "source": "Stooq CSV",
                        "tag": "EOD BACKUP",
                        "delayed": True,
                    }
                    sources_used.add("Stooq CSV (EOD)")
                    break
            except Exception as exc:
                row_errs.append(f"{provider}: {redact_secrets(str(exc))}")

        if row:
            items.append(row)
        else:
            errors.append(f"{label} ({'; '.join(row_errs)})")
            items.append({
                "label": label,
                "ticker": fh_sym,
                "price": None,
                "change": None,
                "pct_change": None,
                "as_of": "",
                "source": "Unavailable",
                "tag": "ERR",
                "delayed": False,
                "row_error": "; ".join(row_errs),
            })

    if all(i["price"] is None for i in items):
        raise RuntimeError("All US instruments failed: " + " | ".join(errors[:2]))

    return {
        "source": " + ".join(sorted(sources_used)),
        "delayed": any(i["delayed"] for i in items),
        "items": items,
        "partial_errors": errors,
    }


def fetch_macro_panel() -> dict[str, Any]:
    fred_key = get_secret("FRED_API_KEY")
    if not fred_key:
        raise RuntimeError("FRED_API_KEY environment variable is not set")

    url = "https://api.stlouisfed.org/fred/series/observations"
    items = []
    latest_map: dict[str, float] = {}

    for spec in FRED_SERIES:
        params = {
            "series_id": spec["id"],
            "sort_order": "desc",
            "limit": 10,
            "api_key": fred_key,
            "file_type": "json",
        }
        resp = requests.get(url, params=params, timeout=HTTP_TIMEOUT_SEC)
        resp.raise_for_status()
        payload = resp.json()
        obs = payload.get("observations", [])

        valid = []
        for o in obs:
            v = safe_float(o.get("value"))
            if v is not None:
                valid.append((o.get("date", ""), v))

        if not valid:
            raise ValueError(f"FRED series {spec['id']} returned no numeric observations")

        curr_date, curr_val = valid[0]
        prev_val = valid[1][1] if len(valid) >= 2 else None
        diff_bps = ((curr_val - prev_val) * 100.0) if prev_val is not None else None
        latest_map[spec["id"]] = curr_val

        items.append({
            "id": spec["id"],
            "label": spec["label"],
            "value": curr_val,
            "change_bps": diff_bps,
            "as_of": curr_date,
            "frequency": spec["frequency"],
            "unit": spec["unit"],
        })
        time.sleep(0.25)

    spread = None
    if "DGS10" in latest_map and "DGS2" in latest_map:
        spread = latest_map["DGS10"] - latest_map["DGS2"]

    return {
        "source": "FRED (Federal Reserve Bank of St. Louis)",
        "delayed": True,
        "items": items,
        "spread_10y_2y": spread,
    }


def fetch_sgx_panel() -> dict[str, Any]:
    notes = []
    index_data = None
    stocks_rows = []
    sources_used = []

    try:
        q = fetch_stooq_latest(SGX_STI_STOOQ_SYMBOL)
        time.sleep(STOOQ_DELAY_SEC)
        index_data = {
            "name": "Straits Times Index (STI)",
            "code": SGX_STI_STOOQ_SYMBOL,
            "price": q["price"],
            "change": q["change"],
            "pct_change": q["pct_change"],
            "volume": q["volume"],
            "as_of": q["as_of"],
            "tag": "EOD (Stooq)",
        }
        sources_used.append("Stooq CSV (STI EOD)")
    except Exception as exc:
        notes.append(f"STI backup failed: {redact_secrets(str(exc))}")

    sgx_url = "https://api.sgx.com/securities/v1.1/stocks"
    sgx_headers = {
        **BROWSER_HEADERS,
        "Referer": "https://www.sgx.com/securities/securities-prices",
        "Origin": "https://www.sgx.com",
    }
    try:
        resp = requests.get(sgx_url, headers=sgx_headers, timeout=HTTP_TIMEOUT_SEC)
        resp.raise_for_status()
        payload = resp.json()

        raw_list = payload.get("data", [])
        if isinstance(raw_list, dict):
            raw_list = raw_list.get("prices", []) or raw_list.get("items", [])
        if not isinstance(raw_list, list) or not raw_list:
            raise ValueError("Unexpected SGX JSON structure (run --probe to inspect)")

        by_code: dict[str, dict[str, Any]] = {}
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            code = str(pick_first(entry, SGX_FIELD_MAP["code"]) or "").upper()
            if code:
                by_code[code] = entry

        for item in SGX_WATCHLIST:
            code = item["code"].upper()
            match = by_code.get(code)
            if match:
                stocks_rows.append({
                    "code": code,
                    "name": str(pick_first(match, SGX_FIELD_MAP["name"]) or item["name"]),
                    "price": safe_float(pick_first(match, SGX_FIELD_MAP["price"])),
                    "change": safe_float(pick_first(match, SGX_FIELD_MAP["change"])),
                    "pct_change": safe_float(pick_first(match, SGX_FIELD_MAP["pct_change"])),
                    "volume": safe_float(pick_first(match, SGX_FIELD_MAP["volume"])),
                    "tag": "DELAYED",
                })
            else:
                stocks_rows.append({
                    "code": code,
                    "name": item["name"],
                    "price": None,
                    "change": None,
                    "pct_change": None,
                    "volume": None,
                    "tag": "NOT FOUND",
                })
        sources_used.append("SGX Unofficial JSON (Delayed)")
    except Exception as exc:
        notes.append(
            f"SGX JSON endpoint failed ({redact_secrets(str(exc))}). "
            "Run --probe to inspect HTTP status/schema."
        )

    if index_data is None and not stocks_rows:
        raise RuntimeError(" | ".join(notes))

    return {
        "source": " + ".join(sources_used) if sources_used else "SGX",
        "delayed": True,
        "index": index_data,
        "items": stocks_rows,
        "notes": notes,
    }


def fetch_bursa_panel() -> dict[str, Any]:
    notes = []
    index_data = None
    stocks_rows = []
    sources_used = []

    try:
        q = fetch_stooq_latest(BURSA_KLCI_STOOQ_SYMBOL)
        time.sleep(STOOQ_DELAY_SEC)
        index_data = {
            "name": "FBM KLCI",
            "code": BURSA_KLCI_STOOQ_SYMBOL,
            "price": q["price"],
            "change": q["change"],
            "pct_change": q["pct_change"],
            "volume": q["volume"],
            "as_of": q["as_of"],
            "tag": "EOD (Stooq)",
        }
        sources_used.append("Stooq CSV (KLCI EOD)")
    except Exception as exc:
        notes.append(f"KLCI Stooq backup failed: {redact_secrets(str(exc))}")

    itick_key = get_secret("ITICK_API_KEY")
    if itick_key:
        itick_url = "https://api.itick.org/stock/quote"
        for item in BURSA_WATCHLIST:
            try:
                resp = requests.get(
                    itick_url,
                    params={"region": "MY", "code": item["short_name"]},
                    headers={"accept": "application/json", "token": itick_key},
                    timeout=HTTP_TIMEOUT_SEC,
                )
                resp.raise_for_status()
                payload = resp.json()
                d = payload.get("data", payload) if isinstance(payload, dict) else {}
                if not isinstance(d, dict):
                    raise ValueError(f"Unexpected iTick payload: {payload}")

                price = safe_float(pick_first(d, ["ld", "last", "c", "p", "price"]))
                chg = safe_float(pick_first(d, ["ch", "chg", "d", "change"]))
                pct = safe_float(pick_first(d, ["chp", "dp", "pct", "changePercent"]))
                vol = safe_float(pick_first(d, ["v", "vol", "volume"]))

                stocks_rows.append({
                    "code": f"{item['code']} ({item['short_name']})",
                    "name": item["name"],
                    "price": price,
                    "change": chg,
                    "pct_change": pct,
                    "volume": vol,
                    "tag": "DELAYED/API",
                })
                time.sleep(ITICK_DELAY_SEC)
            except Exception as exc:
                notes.append(f"{item['short_name']}: {redact_secrets(str(exc))}")
                stocks_rows.append({
                    "code": f"{item['code']} ({item['short_name']})",
                    "name": item["name"],
                    "price": None,
                    "change": None,
                    "pct_change": None,
                    "volume": None,
                    "tag": "ERR",
                })
        if any(r["price"] is not None for r in stocks_rows):
            sources_used.append("iTick REST (MY)")
    else:
        notes.append(
            "Watchlist skipped: no free official Bursa quote API exists and "
            "ITICK_API_KEY is not set. Set ITICK_API_KEY (free tier) or plug in a "
            "verified Bursa source."
        )

    if index_data is None and not any(r.get("price") is not None for r in stocks_rows):
        raise RuntimeError(" | ".join(notes))

    return {
        "source": " + ".join(sources_used) if sources_used else "Bursa Malaysia",
        "delayed": True,
        "index": index_data,
        "items": stocks_rows,
        "notes": notes,
    }


# ==============================================================================
# NEWS & RSS AUTO-FILTERING (TOP 10 US, TOP 10 SG & MY)
# ==============================================================================

def parse_entry_timestamp(entry: Any) -> float:
    for attr in ("published_parsed", "updated_parsed"):
        parsed = getattr(entry, attr, None)
        if parsed:
            try:
                return time.mktime(parsed)
            except Exception:
                pass
    for attr in ("published", "updated"):
        raw = entry.get(attr)
        if raw:
            try:
                return parsedate_to_datetime(raw).timestamp()
            except Exception:
                pass
    return 0.0


def score_headline(title: str, summary: str, ts: float, region: str) -> float:
    text = f"{title} {summary}".lower()
    score = 0.0
    for kw in NEWS_POSITIVE_KEYWORDS[region]:
        if kw in text:
            score += 3.0 if kw in title.lower() else 1.5
    for neg in NEWS_NEGATIVE_KEYWORDS:
        if neg in text:
            score -= 6.0

    if ts > 0:
        age_hours = max(0.0, (time.time() - ts) / 3600.0)
        if age_hours <= 6:
            score += 4.0
        elif age_hours <= 18:
            score += 2.5
        elif age_hours <= 36:
            score += 1.0
        else:
            score -= 2.0
    return score


def deduplicate_and_rank(articles: list[dict[str, Any]], region: str, limit: int = 10) -> list[dict[str, Any]]:
    for a in articles:
        a["score"] = score_headline(a["title"], a.get("summary", ""), a.get("ts", 0.0), region)

    articles.sort(key=lambda x: (x["score"], x.get("ts", 0.0)), reverse=True)

    selected: list[dict[str, Any]] = []
    seen_token_sets: list[set[str]] = []

    for a in articles:
        tokens = set(re.findall(r"[a-z0-9]{4,}", a["title"].lower()))
        if not tokens:
            continue
        is_dup = False
        for prev in seen_token_sets:
            overlap = len(tokens & prev) / max(1, min(len(tokens), len(prev)))
            if overlap >= 0.65:
                is_dup = True
                break
        if not is_dup:
            seen_token_sets.append(tokens)
            selected.append(a)
        if len(selected) >= limit:
            break

    return selected


def fetch_rss_list(feed_defs: list[dict[str, str]]) -> tuple[list[dict[str, Any]], list[str]]:
    articles = []
    errors = []
    for fdef in feed_defs:
        try:
            resp = requests.get(fdef["url"], headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
            for entry in parsed.entries[:25]:
                title = (entry.get("title") or "").strip()
                link = (entry.get("link") or "").strip()
                if not title or not link:
                    continue
                ts = parse_entry_timestamp(entry)
                pub_str = fmt_sgt(datetime.fromtimestamp(ts, tz=timezone.utc)) if ts > 0 else ""
                articles.append({
                    "title": title,
                    "url": link,
                    "source": fdef["name"],
                    "summary": (entry.get("summary") or "")[:300],
                    "ts": ts,
                    "published_sgt": pub_str,
                })
            time.sleep(RSS_DELAY_SEC)
        except Exception as exc:
            errors.append(f"{fdef['name']}: {redact_secrets(str(exc))}")
    return articles, errors


def fetch_us_news_panel() -> dict[str, Any]:
    articles, errors = fetch_rss_list(US_RSS_FEEDS)
    sources_used = ["RSS (CNBC/MarketWatch)"]

    finnhub_key = get_secret("FINNHUB_API_KEY")
    if finnhub_key:
        try:
            resp = requests.get(
                "https://finnhub.io/api/v1/news",
                params={"category": "general"},
                headers={"X-Finnhub-Token": finnhub_key},
                timeout=HTTP_TIMEOUT_SEC,
            )
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list):
                for item in data[:40]:
                    title = (item.get("headline") or "").strip()
                    link = (item.get("url") or "").strip()
                    if not title or not link:
                        continue
                    ts = float(item.get("datetime") or 0)
                    pub_str = fmt_sgt(datetime.fromtimestamp(ts, tz=timezone.utc)) if ts > 0 else ""
                    articles.append({
                        "title": title,
                        "url": link,
                        "source": item.get("source") or "Finnhub",
                        "summary": (item.get("summary") or "")[:300],
                        "ts": ts,
                        "published_sgt": pub_str,
                    })
                sources_used.append("Finnhub Market News")
            time.sleep(FINNHUB_DELAY_SEC)
        except Exception as exc:
            errors.append(f"Finnhub News: {redact_secrets(str(exc))}")

    if not articles:
        raise RuntimeError("No US news fetched: " + "; ".join(errors))

    top10 = deduplicate_and_rank(articles, region="us", limit=10)
    return {
        "source": " + ".join(sources_used),
        "delayed": False,
        "items": top10,
        "notes": errors,
    }


def fetch_sgmy_news_panel() -> dict[str, Any]:
    articles, errors = fetch_rss_list(SGMY_RSS_FEEDS)
    if not articles:
        raise RuntimeError("No SG/MY RSS headlines fetched: " + "; ".join(errors))

    top10 = deduplicate_and_rank(articles, region="sgmy", limit=10)
    return {
        "source": "RSS (CNA / Straits Times / Malay Mail)",
        "delayed": False,
        "items": top10,
        "notes": errors,
    }


# ==============================================================================
# DIAGNOSTIC PROBE (--probe) TO VERIFY LIVE ENDPOINTS & RAW PAYLOADS
# ==============================================================================

def probe_endpoints() -> None:
    """Print raw HTTP status & truncated response bodies so you can verify schemas."""
    print("=== ENDPOINT PROBE (RAW RESPONSES) ===\n")
    end_d = datetime.now(timezone.utc).date()
    start_d = end_d - timedelta(days=20)
    d1, d2 = start_d.strftime("%Y%m%d"), end_d.strftime("%Y%m%d")

    tests = [
        ("Finnhub /quote (SPY)", "https://finnhub.io/api/v1/quote", {"symbol": "SPY"},
         {"X-Finnhub-Token": get_secret("FINNHUB_API_KEY")}, bool(get_secret("FINNHUB_API_KEY"))),
        ("FRED /series/observations (DGS10)", "https://api.stlouisfed.org/fred/series/observations",
         {"series_id": "DGS10", "sort_order": "desc", "limit": 2, "file_type": "json", "api_key": get_secret("FRED_API_KEY")},
         {}, bool(get_secret("FRED_API_KEY"))),
        ("Stooq CSV (^spx)", "https://stooq.com/q/d/l/", {"s": "^spx", "i": "d", "d1": d1, "d2": d2},
         BROWSER_HEADERS, True),
        ("Stooq CSV (xauusd)", "https://stooq.com/q/d/l/", {"s": "xauusd", "i": "d", "d1": d1, "d2": d2},
         BROWSER_HEADERS, True),
        ("Stooq CSV (^sti - UNVERIFIED)", "https://stooq.com/q/d/l/", {"s": SGX_STI_STOOQ_SYMBOL, "i": "d", "d1": d1, "d2": d2},
         BROWSER_HEADERS, True),
        ("Stooq CSV (^klci - UNVERIFIED)", "https://stooq.com/q/d/l/", {"s": BURSA_KLCI_STOOQ_SYMBOL, "i": "d", "d1": d1, "d2": d2},
         BROWSER_HEADERS, True),
        ("Stooq CSV (dx.f - UNVERIFIED)", "https://stooq.com/q/d/l/", {"s": "dx.f", "i": "d", "d1": d1, "d2": d2},
         BROWSER_HEADERS, True),
        ("SGX Unofficial JSON (/securities/v1.1/stocks)", "https://api.sgx.com/securities/v1.1/stocks", {},
         {**BROWSER_HEADERS, "Referer": "https://www.sgx.com/securities/securities-prices"}, True),
        ("iTick MY Quote (MAYBANK - UNVERIFIED SCHEMA)", "https://api.itick.org/stock/quote",
         {"region": "MY", "code": "MAYBANK"},
         {"accept": "application/json", "token": get_secret("ITICK_API_KEY")}, bool(get_secret("ITICK_API_KEY"))),
    ]

    for name, url, params, headers, enabled in tests:
        print(f"--- {name} ---")
        if not enabled:
            print("SKIPPED (required API key env var not set)\n")
            continue
        try:
            r = requests.get(url, params=params, headers=headers, timeout=HTTP_TIMEOUT_SEC)
            print(f"HTTP {r.status_code} | Content-Type: {r.headers.get('Content-Type', '')}")
            print("Body (first 400 chars):")
            print(redact_secrets(r.text[:400]))
        except Exception as exc:
            print(f"ERROR: {redact_secrets(str(exc))}")
        print()
        time.sleep(0.5)


# ==============================================================================
# HTML RENDERING (STANDALONE, LIGHT/DARK MODE, MOBILE-FRIENDLY)
# ==============================================================================

def render_panel_header(title: str, panel: dict[str, Any]) -> str:
    badges = []
    if panel.get("delayed"):
        badges.append('<span class="badge badge-warn">DELAYED / EOD</span>')
    if panel.get("stale"):
        badges.append('<span class="badge badge-stale">STALE (CACHED)</span>')
    if panel.get("status") == "error":
        badges.append('<span class="badge badge-err">UNAVAILABLE</span>')

    source = html.escape(str(panel.get("source", "Unknown")))
    updated = html.escape(str(panel.get("fetched_at", "—")))

    return f"""
    <div class="panel-head">
      <div class="panel-title-row">
        <h3>{html.escape(title)}</h3>
        <div class="badges">{''.join(badges)}</div>
      </div>
      <div class="panel-meta">
        <span>Source: <strong>{source}</strong></span>
        <span>Last updated: {updated}</span>
      </div>
    </div>
    """


def render_error_banner(panel: dict[str, Any]) -> str:
    blocks = []
    if panel.get("status") == "error":
        err = html.escape(str(panel.get("error") or "Unknown error"))
        blocks.append(f'<div class="alert alert-err"><strong>Data unavailable:</strong> {err}</div>')
    elif panel.get("stale"):
        err = html.escape(str(panel.get("error") or "Fetch failed"))
        blocks.append(
            f'<div class="alert alert-warn"><strong>Showing cached (stale) data.</strong> '
            f'Latest refresh failed: {err}</div>'
        )
    for note in (panel.get("notes") or []) + (panel.get("partial_errors") or []):
        blocks.append(f'<div class="alert alert-info">{html.escape(str(note))}</div>')
    return "".join(blocks)


def render_us_markets_html(panel: dict[str, Any]) -> str:
    body = render_error_banner(panel)
    if panel.get("status") != "error":
        cards = []
        for it in panel.get("items", []):
            cls = change_class(it.get("change"))
            tag = html.escape(str(it.get("tag") or ""))
            as_of = html.escape(str(it.get("as_of") or ""))
            cards.append(f"""
            <div class="metric-card">
              <div class="metric-top">
                <span class="metric-label">{html.escape(it['label'])}</span>
                <span class="mini-tag">{tag}</span>
              </div>
              <div class="metric-val">{fmt_num(it.get('price'))}</div>
              <div class="metric-chg {cls}">
                {fmt_signed(it.get('change'))} ({fmt_signed(it.get('pct_change'), suffix='%')})
              </div>
              <div class="metric-sub">{as_of}</div>
            </div>
            """)
        body += f'<div class="cards-grid">{"".join(cards)}</div>'
    return f'<section class="panel">{render_panel_header("US Markets & Commodities", panel)}{body}</section>'


def render_macro_html(panel: dict[str, Any]) -> str:
    body = render_error_banner(panel)
    if panel.get("status") != "error":
        cards = []
        for it in panel.get("items", []):
            bps = it.get("change_bps")
            cls = change_class(bps)
            cards.append(f"""
            <div class="metric-card">
              <div class="metric-top">
                <span class="metric-label">{html.escape(it['label'])}</span>
                <span class="mini-tag">{html.escape(it['id'])} · {html.escape(it['frequency'])}</span>
              </div>
              <div class="metric-val">{fmt_num(it.get('value'))}%</div>
              <div class="metric-chg {cls}">{fmt_signed(bps, decimals=1, suffix=' bps')} vs prior</div>
              <div class="metric-sub">Obs date: {html.escape(it.get('as_of', ''))}</div>
            </div>
            """)
        spread = panel.get("spread_10y_2y")
        if spread is not None:
            s_cls = "down" if spread < 0 else "up"
            status_txt = "Inverted" if spread < 0 else "Normal"
            cards.append(f"""
            <div class="metric-card">
              <div class="metric-top">
                <span class="metric-label">10Y – 2Y Spread</span>
                <span class="mini-tag">COMPUTED</span>
              </div>
              <div class="metric-val {s_cls}">{fmt_signed(spread, decimals=2, suffix='%')}</div>
              <div class="metric-chg {s_cls}">{status_txt} ({fmt_signed(spread * 100, decimals=0, suffix=' bps')})</div>
              <div class="metric-sub">DGS10 minus DGS2</div>
            </div>
            """)
        body += f'<div class="cards-grid">{"".join(cards)}</div>'
    return f'<section class="panel">{render_panel_header("US Macro & Yields", panel)}{body}</section>'


def render_equity_panel_html(title: str, currency: str, panel: dict[str, Any]) -> str:
    body = render_error_banner(panel)
    if panel.get("status") != "error":
        idx = panel.get("index")
        if idx:
            cls = change_class(idx.get("change"))
            body += f"""
            <div class="index-banner">
              <div>
                <div class="index-name">{html.escape(idx['name'])} <span class="mini-tag">{html.escape(idx.get('tag', ''))}</span></div>
                <div class="metric-sub">As of: {html.escape(str(idx.get('as_of', '')))}</div>
              </div>
              <div class="index-nums">
                <div class="index-val">{fmt_num(idx.get('price'))}</div>
                <div class="metric-chg {cls}">{fmt_signed(idx.get('change'))} ({fmt_signed(idx.get('pct_change'), suffix='%')})</div>
              </div>
            </div>
            """

        rows = panel.get("items", [])
        if rows:
            trs = []
            for r in rows:
                cls = change_class(r.get("change"))
                trs.append(f"""
                <tr>
                  <td><strong>{html.escape(str(r['code']))}</strong><br><span class="tbl-sub">{html.escape(str(r['name']))}</span></td>
                  <td class="num">{fmt_num(r.get('price'), decimals=3 if currency == 'MYR' else 2)}</td>
                  <td class="num {cls}">{fmt_signed(r.get('change'), decimals=3 if currency == 'MYR' else 2)}</td>
                  <td class="num {cls}">{fmt_signed(r.get('pct_change'), suffix='%')}</td>
                  <td class="num">{fmt_vol(r.get('volume'))}</td>
                </tr>
                """)
            body += f"""
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Counter</th>
                    <th class="num">Price ({currency})</th>
                    <th class="num">Chg</th>
                    <th class="num">% Chg</th>
                    <th class="num">Volume</th>
                  </tr>
                </thead>
                <tbody>{"".join(trs)}</tbody>
              </table>
            </div>
            """
    return f'<section class="panel">{render_panel_header(title, panel)}{body}</section>'


def render_news_html(title: str, panel: dict[str, Any]) -> str:
    body = render_error_banner(panel)
    if panel.get("status") != "error":
        lis = []
        for idx, it in enumerate(panel.get("items", []), start=1):
            t = html.escape(it["title"])
            u = html.escape(it["url"])
            src = html.escape(it["source"])
            pub = html.escape(it.get("published_sgt") or "")
            lis.append(f"""
            <li class="news-item">
              <span class="news-rank">{idx:02d}</span>
              <div class="news-body">
                <a href="{u}" target="_blank" rel="noopener noreferrer">{t}</a>
                <div class="news-meta">{src}{(' · ' + pub) if pub else ''}</div>
              </div>
            </li>
            """)
        body += f'<ol class="news-list">{"".join(lis)}</ol>'
    return f'<section class="panel">{render_panel_header(title, panel)}{body}</section>'


def build_html(data: dict[str, Any]) -> str:
    generated_at = html.escape(fmt_sgt())

    us_col = (
        render_us_markets_html(data["us_markets"])
        + render_macro_html(data["macro"])
        + render_news_html("Top 10 US Market Headlines", data["us_news"])
    )
    sgmy_col = (
        render_equity_panel_html("SGX — Singapore", "SGD", data["sgx"])
        + render_equity_panel_html("Bursa Malaysia", "MYR", data["bursa"])
        + render_news_html("Top 10 SG & MY Headlines", data["sgmy_news"])
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Morning Market Brief — {generated_at}</title>
<style>
  :root {{
    --bg: #f4f6f9;
    --surface: #ffffff;
    --surface-2: #f8fafc;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #64748b;
    --up: #15803d;
    --down: #b91c1c;
    --warn-bg: #fef3c7;
    --warn-fg: #92400e;
    --err-bg: #fee2e2;
    --err-fg: #991b1b;
    --info-bg: #eff6ff;
    --info-fg: #1e40af;
    --accent: #2563eb;
  }}
  @media (prefers-color-scheme: dark) {{
    :root:not([data-theme="light"]) {{
      --bg: #0b1120;
      --surface: #111827;
      --surface-2: #1e293b;
      --border: #263244;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --up: #4ade80;
      --down: #f87171;
      --warn-bg: #451a03;
      --warn-fg: #fcd34d;
      --err-bg: #450a0a;
      --err-fg: #fca5a5;
      --info-bg: #172554;
      --info-fg: #93c5fd;
      --accent: #60a5fa;
    }}
  }}
  :root[data-theme="dark"] {{
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1e293b;
    --border: #263244;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --up: #4ade80;
    --down: #f87171;
    --warn-bg: #451a03;
    --warn-fg: #fcd34d;
    --err-bg: #450a0a;
    --err-fg: #fca5a5;
    --info-bg: #172554;
    --info-fg: #93c5fd;
    --accent: #60a5fa;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }}
  header {{
    position: sticky;
    top: 0;
    z-index: 10;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 20px;
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
  }}
  header h1 {{ margin: 0; font-size: 1.2rem; letter-spacing: -0.01em; }}
  .header-right {{ display: flex; align-items: center; gap: 12px; font-size: 0.85rem; color: var(--muted); }}
  .theme-btn {{
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
    padding: 5px 10px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 0.8rem;
  }}
  main {{
    max-width: 1440px;
    margin: 0 auto;
    padding: 18px 16px 40px;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 20px;
  }}
  @media (max-width: 960px) {{
    main {{ grid-template-columns: 1fr; }}
  }}
  .region-title {{
    margin: 0 0 12px;
    font-size: 0.9rem;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--muted);
    border-bottom: 2px solid var(--border);
    padding-bottom: 6px;
  }}
  .panel {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
    margin-bottom: 18px;
  }}
  .panel-head {{ margin-bottom: 12px; }}
  .panel-title-row {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }}
  .panel-head h3 {{ margin: 0; font-size: 1.02rem; }}
  .panel-meta {{
    margin-top: 4px;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: 0.78rem;
    color: var(--muted);
  }}
  .badges {{ display: flex; gap: 6px; flex-wrap: wrap; }}
  .badge {{
    font-size: 0.68rem;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
    letter-spacing: 0.03em;
  }}
  .badge-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
  .badge-stale {{ background: var(--warn-bg); color: var(--warn-fg); border: 1px solid currentColor; }}
  .badge-err {{ background: var(--err-bg); color: var(--err-fg); }}
  .mini-tag {{
    font-size: 0.68rem;
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--muted);
    font-weight: 600;
  }}
  .alert {{
    font-size: 0.82rem;
    padding: 9px 11px;
    border-radius: 7px;
    margin-bottom: 10px;
    word-break: break-word;
  }}
  .alert-err {{ background: var(--err-bg); color: var(--err-fg); }}
  .alert-warn {{ background: var(--warn-bg); color: var(--warn-fg); }}
  .alert-info {{ background: var(--info-bg); color: var(--info-fg); }}
  .cards-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(175px, 1fr));
    gap: 10px;
  }}
  .metric-card {{
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 11px;
  }}
  .metric-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 6px; }}
  .metric-label {{ font-size: 0.8rem; color: var(--muted); font-weight: 600; }}
  .metric-val {{ font-size: 1.28rem; font-weight: 700; margin-top: 6px; font-variant-numeric: tabular-nums; }}
  .metric-chg {{ font-size: 0.84rem; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums; }}
  .metric-sub {{ font-size: 0.72rem; color: var(--muted); margin-top: 4px; }}
  .up {{ color: var(--up); }}
  .down {{ color: var(--down); }}
  .flat {{ color: var(--muted); }}
  .index-banner {{
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    margin-bottom: 12px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
  }}
  .index-name {{ font-weight: 700; font-size: 0.95rem; }}
  .index-nums {{ text-align: right; }}
  .index-val {{ font-size: 1.35rem; font-weight: 700; font-variant-numeric: tabular-nums; }}
  .table-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.86rem; }}
  th, td {{ padding: 8px 6px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ font-size: 0.75rem; text-transform: uppercase; color: var(--muted); }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .tbl-sub {{ font-size: 0.75rem; color: var(--muted); }}
  .news-list {{ list-style: none; padding: 0; margin: 0; }}
  .news-item {{
    display: flex;
    gap: 10px;
    padding: 9px 0;
    border-bottom: 1px solid var(--border);
  }}
  .news-item:last-child {{ border-bottom: none; }}
  .news-rank {{ font-size: 0.78rem; font-weight: 700; color: var(--muted); min-width: 22px; padding-top: 2px; }}
  .news-body a {{ color: var(--text); text-decoration: none; font-weight: 500; font-size: 0.9rem; }}
  .news-body a:hover {{ color: var(--accent); text-decoration: underline; }}
  .news-meta {{ font-size: 0.74rem; color: var(--muted); margin-top: 3px; }}
  footer {{
    text-align: center;
    font-size: 0.76rem;
    color: var(--muted);
    padding: 12px 16px 28px;
  }}
</style>
</head>
<body>
<header>
  <h1>Morning Market Brief</h1>
  <div class="header-right">
    <span>Generated: <strong>{generated_at}</strong></span>
    <button class="theme-btn" id="themeToggle" type="button">Toggle Light/Dark</button>
  </div>
</header>
<main>
  <div class="region-col">
    <h2 class="region-title">United States &amp; Macro</h2>
    {us_col}
  </div>
  <div class="region-col">
    <h2 class="region-title">Singapore &amp; Malaysia</h2>
    {sgmy_col}
  </div>
</main>
<footer>
  Static snapshot generated offline. No live API calls or API keys are embedded in this file.
</footer>
<script>
  (function () {{
    var root = document.documentElement;
    var btn = document.getElementById("themeToggle");
    var saved = localStorage.getItem("brief-theme");
    if (saved) root.setAttribute("data-theme", saved);
    btn.addEventListener("click", function () {{
      var dark = root.getAttribute("data-theme") === "dark" ||
        (!root.getAttribute("data-theme") && window.matchMedia("(prefers-color-scheme: dark)").matches);
      var next = dark ? "light" : "dark";
      root.setAttribute("data-theme", next);
      localStorage.setItem("brief-theme", next);
    }});
  }})();
</script>
</body>
</html>
"""


# ==============================================================================
# MAIN ENTRYPOINT
# ==============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(description="Generate standalone morning market dashboard HTML.")
    parser.add_argument(
        "--probe",
        action="store_true",
        help="Print raw HTTP status and response snippets from each endpoint to verify schemas/tickers.",
    )
    args = parser.parse_args()

    if args.probe:
        probe_endpoints()
        return

    cache = load_cache()
    print(f"[{fmt_sgt()}] Fetching market data...")

    data = {
        "us_markets": run_panel_with_cache("us_markets", fetch_us_markets_panel, cache),
        "macro": run_panel_with_cache("macro", fetch_macro_panel, cache),
        "sgx": run_panel_with_cache("sgx", fetch_sgx_panel, cache),
        "bursa": run_panel_with_cache("bursa", fetch_bursa_panel, cache),
        "us_news": run_panel_with_cache("us_news", fetch_us_news_panel, cache),
        "sgmy_news": run_panel_with_cache("sgmy_news", fetch_sgmy_news_panel, cache),
    }

    save_cache(cache)
    html_output = build_html(data)
    OUTPUT_HTML.write_text(html_output, encoding="utf-8")

    for k, v in data.items():
        print(f"  - {k:12s}: {v['status']} ({v.get('source', '')})")
    print(f"\nWrote standalone dashboard to: {OUTPUT_HTML}")


if __name__ == "__main__":
    main()
