#!/usr/bin/env python3
"""
Morning Market Brief — Streamlined 10-Instrument Fetcher
Tracks ONLY: S&P 500, Nasdaq, DJI, XAU/USD, DXY, VIX, Cocoa, FCPO, WTI, US 10Y Yield
+ Top 10 World & Macro News (optional panel in index.html).
"""

import argparse
import json
import math
import os
import re
import time
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple

import feedparser
import requests
import yfinance as yf
from bs4 import BeautifulSoup

MYT = timezone(timedelta(hours=8))
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

INSTRUMENTS = [
    {"id": "sp500",  "symbol": "^GSPC",    "name": "S&P 500",               "unit": "pts",     "decimals": 2, "yahoo": "^GSPC",    "link": "https://finance.yahoo.com/quote/%5EGSPC"},
    {"id": "nasdaq", "symbol": "^IXIC",    "name": "Nasdaq Composite",      "unit": "pts",     "decimals": 2, "yahoo": "^IXIC",    "link": "https://finance.yahoo.com/quote/%5EIXIC"},
    {"id": "dow",    "symbol": "^DJI",     "name": "Dow Jones Industrial",  "unit": "pts",     "decimals": 2, "yahoo": "^DJI",     "link": "https://finance.yahoo.com/quote/%5EDJI"},
    {"id": "xauusd", "symbol": "XAU/USD",  "name": "Spot Gold (XAU/USD)",   "unit": "USD/oz",  "decimals": 2, "yahoo": None,       "link": "https://www.moomoo.com/currency/XAUUSD-FX"},
    {"id": "dxy",    "symbol": "DX-Y.NYB", "name": "US Dollar Index (DXY)", "unit": "idx",     "decimals": 2, "yahoo": "DX-Y.NYB", "link": "https://finance.yahoo.com/quote/DX-Y.NYB"},
    {"id": "vix",    "symbol": "^VIX",     "name": "CBOE Volatility Index", "unit": "idx",     "decimals": 2, "yahoo": "^VIX",     "link": "https://finance.yahoo.com/quote/%5EVIX"},
    {"id": "cocoa",  "symbol": "COCOA",    "name": "US Cocoa Futures",      "unit": "USD/MT",  "decimals": 2, "yahoo": "CC=F",     "link": "https://tradingeconomics.com/commodity/cocoa"},
    {"id": "fcpo",   "symbol": "FCPO",     "name": "Crude Palm Oil (FCPO)", "unit": "MYR/MT",  "decimals": 2, "yahoo": None,       "link": "https://tradingeconomics.com/commodity/palm-oil"},
    {"id": "wti",    "symbol": "CL=F",     "name": "WTI Crude Oil",         "unit": "USD/bbl", "decimals": 2, "yahoo": "CL=F",     "link": "https://finance.yahoo.com/quote/CL%3DF"},
    {"id": "us10y",  "symbol": "^TNX",     "name": "US 10Y Bond Yield",     "unit": "%",       "decimals": 3, "yahoo": "^TNX",     "link": "https://finance.yahoo.com/quote/%5ETNX"},
]

WORLD_RSS = [
    "https://news.google.com/rss/search?q=(S%26P+500+OR+Nasdaq+OR+%22Federal+Reserve%22+OR+%22Treasury+yield%22+OR+%22gold+price%22+OR+%22crude+oil%22+OR+cocoa+OR+%22palm+oil%22)+when:2d&hl=en-US&gl=US&ceid=US:en",
    "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
]


def now_myt_str() -> str:
    return datetime.now(MYT).strftime("%Y-%m-%d %H:%M:%S MYT")


def is_valid_num(val: Any) -> bool:
    try:
        f = float(val)
        return not math.isnan(f) and not math.isinf(f) and f > 0
    except (TypeError, ValueError):
        return False


def load_existing() -> Dict[str, Any]:
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"markets": {}, "news": [], "meta": {}}


def fetch_yfinance_quote(symbol: str) -> Optional[Dict[str, Any]]:
    try:
        tk = yf.Ticker(symbol)
        hist = tk.history(period="10d", interval="1d", auto_adjust=False)
        if hist is None or hist.empty or "Close" not in hist.columns:
            return None

        daily_closes: List[Tuple[str, float]] = []
        seen_days: Dict[str, int] = {}
        for idx, row in hist.iterrows():
            c = row["Close"]
            if not is_valid_num(c):
                continue
            day_key = idx.strftime("%Y-%m-%d")
            val = float(c)
            if day_key in seen_days:
                daily_closes[seen_days[day_key]] = (day_key, val)
            else:
                seen_days[day_key] = len(daily_closes)
                daily_closes.append((day_key, val))

        if len(daily_closes) < 2:
            return None

        price = daily_closes[-1][1]
        prev_close = daily_closes[-2][1]
        return {
            "price": price,
            "prevClose": prev_close,
            "spark": [round(v, 4) for _, v in daily_closes[-7:]],
            "asOfDate": daily_closes[-1][0],
            "source": f"yfinance ({symbol})",
        }
    except Exception as exc:
        print(f"[WARN] yfinance failed for {symbol}: {exc}")
        return None


def fetch_spot_gold() -> Optional[Dict[str, Any]]:
    try:
        r = requests.get("https://data-asg.goldprice.org/dbXRates/USD", headers=HEADERS, timeout=12)
        if r.status_code == 200:
            items = r.json().get("items") or []
            if items and is_valid_num(items[0].get("xauPrice")) and is_valid_num(items[0].get("xauClose")):
                price = float(items[0]["xauPrice"])
                prev_close = float(items[0]["xauClose"])
                return {
                    "price": price,
                    "prevClose": prev_close,
                    "spark": [prev_close, price],
                    "asOfDate": datetime.now(MYT).strftime("%Y-%m-%d"),
                    "source": "GoldPrice Spot XAU/USD",
                }
    except Exception as exc:
        print(f"[WARN] GoldPrice spot failed: {exc}")

    q = fetch_yfinance_quote("XAUUSD=X")
    if q:
        q["source"] = "Yahoo Spot (XAUUSD=X)"
        return q
    return None


def fetch_trading_economics(url: str, label: str) -> Optional[Dict[str, Any]]:
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            print(f"[WARN] Trading Economics HTTP {r.status_code} for {label}")
            return None
        html = r.text
        soup = BeautifulSoup(html, "html.parser")

        price = None
        pct = None

        p_el = soup.find(id="p")
        if p_el:
            txt = p_el.get_text(strip=True).replace(",", "")
            if is_valid_num(txt):
                price = float(txt)

        pch_el = soup.find(id="pch")
        if pch_el:
            m = re.search(r"([+-]?[0-9]+(?:\.[0-9]+)?)", pch_el.get_text(strip=True))
            if m:
                pct = float(m.group(1))

        if price is None:
            m_price = re.search(
                r"(?:rose to|fell to|traded at|increased to|decreased to)\s+([0-9,]+(?:\.[0-9]+)?)",
                html,
                re.IGNORECASE,
            )
            if m_price:
                val = m_price.group(1).replace(",", "")
                if is_valid_num(val):
                    price = float(val)

        if pct is None:
            m_pct = re.search(
                r"(up|down)\s+([0-9]+(?:\.[0-9]+)?)%\s+from the previous day",
                html,
                re.IGNORECASE,
            )
            if m_pct:
                sign = -1.0 if m_pct.group(1).lower() == "down" else 1.0
                pct = sign * float(m_pct.group(2))

        if not is_valid_num(price):
            return None

        prev_close = round(price / (1.0 + pct / 100.0), 2) if (pct is not None and abs(pct) < 40) else price
        return {
            "price": price,
            "prevClose": prev_close,
            "spark": [prev_close, price],
            "asOfDate": datetime.now(MYT).strftime("%Y-%m-%d"),
            "source": label,
        }
    except Exception as exc:
        print(f"[WARN] Trading Economics failed for {label}: {exc}")
        return None


def sync_markets(existing: Dict[str, Any]) -> Tuple[Dict[str, Any], int, List[str]]:
    updated = {}
    ok_count = 0
    errors: List[str] = []
    ts_myt = now_myt_str()

    for inst in INSTRUMENTS:
        iid = inst["id"]
        quote = None

        if iid == "xauusd":
            quote = fetch_spot_gold()
        elif iid == "fcpo":
            quote = fetch_trading_economics("https://tradingeconomics.com/commodity/palm-oil", "Trading Economics (FCPO)")
        elif iid == "cocoa":
            quote = fetch_yfinance_quote("CC=F")
            if quote is None:
                quote = fetch_trading_economics("https://tradingeconomics.com/commodity/cocoa", "Trading Economics (Cocoa)")
        elif inst["yahoo"]:
            quote = fetch_yfinance_quote(inst["yahoo"])

        if quote and is_valid_num(quote["price"]) and is_valid_num(quote["prevClose"]):
            dec = inst["decimals"]
            price = round(float(quote["price"]), dec)
            prev_close = round(float(quote["prevClose"]), dec)
            abs_change = round(price - prev_close, dec)
            pct_change = round(((price - prev_close) / prev_close) * 100.0, 2)

            updated[iid] = {
                "id": iid,
                "symbol": inst["symbol"],
                "name": inst["name"],
                "unit": inst["unit"],
                "decimals": dec,
                "link": inst["link"],
                "price": price,
                "prevClose": prev_close,
                "absChange": abs_change,
                "pctChange": pct_change,
                "spark": quote.get("spark", [prev_close, price]),
                "asOfDate": quote.get("asOfDate", ""),
                "source": quote["source"],
                "status": "LIVE",
                "updatedAt": ts_myt,
            }
            ok_count += 1
        else:
            errors.append(f"{iid}:fetch_failed")
            prev_rec = dict(existing.get(iid, {}))
            if prev_rec:
                prev_rec["status"] = "FETCH_ERR"
                prev_rec["lastErrorAt"] = ts_myt
                updated[iid] = prev_rec
            else:
                updated[iid] = {
                    "id": iid,
                    "symbol": inst["symbol"],
                    "name": inst["name"],
                    "unit": inst["unit"],
                    "decimals": inst["decimals"],
                    "link": inst["link"],
                    "price": None,
                    "prevClose": None,
                    "absChange": None,
                    "pctChange": None,
                    "spark": [],
                    "source": "Unavailable",
                    "status": "FETCH_ERR",
                    "updatedAt": ts_myt,
                }

    return updated, ok_count, errors


def classify_impact(title: str) -> str:
    t = title.lower()
    if re.search(r"(fed|fomc|cpi|pce|inflation|rate cut|rate hike|gdp|recession|tariff|war|crash|surge|plunge|gold|oil|cocoa|palm oil|yield|vix|dollar)", t):
        return "HIGH"
    if re.search(r"(bond|china|earnings|tech|nasdaq|s&p|dow|commodity|opec)", t):
        return "MEDIUM"
    return "WATCH"


def parse_pub_iso(entry: Any) -> Tuple[str, float]:
    raw = entry.get("published") or entry.get("updated") or ""
    if raw:
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_utc = dt.astimezone(timezone.utc)
            return dt_utc.isoformat().replace("+00:00", "Z"), dt_utc.timestamp()
        except Exception:
            pass
    now_utc = datetime.now(timezone.utc)
    return now_utc.isoformat().replace("+00:00", "Z"), now_utc.timestamp()


def fetch_world_news(limit: int = 10) -> List[Dict[str, Any]]:
    seen = set()
    collected = []
    for url in WORLD_RSS:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=12)
            if resp.status_code != 200:
                continue
            feed = feedparser.parse(resp.content)
            for entry in feed.entries:
                raw_title = (entry.get("title") or "").strip()
                link = (entry.get("link") or "").strip()
                if not raw_title or not link:
                    continue
                source_name = (entry.get("source", {}).get("title") or "").strip() if isinstance(entry.get("source"), dict) else ""
                title = raw_title
                if " - " in raw_title:
                    parts = raw_title.rsplit(" - ", 1)
                    if len(parts[0]) > 22:
                        title = parts[0].strip()
                        if not source_name:
                            source_name = parts[1].strip()
                source_name = source_name or "Market News"
                norm = re.sub(r"[^a-z0-9]", "", title.lower())[:55]
                if not norm or norm in seen:
                    continue
                seen.add(norm)
                pub_iso, pub_ts = parse_pub_iso(entry)
                dt_myt = datetime.fromtimestamp(pub_ts, tz=MYT).strftime("%d %b, %H:%M MYT")
                collected.append({
                    "title": title,
                    "source": source_name,
                    "publishedAt": pub_iso,
                    "ts": pub_ts,
                    "link": link,
                    "takeaway": f"{source_name} • {dt_myt}",
                    "impact": classify_impact(title),
                })
        except Exception as exc:
            print(f"[WARN] RSS error: {exc}")

    collected.sort(key=lambda x: x["ts"], reverse=True)
    out = []
    for i, item in enumerate(collected[:limit], start=1):
        item.pop("ts", None)
        item["rank"] = i
        out.append(item)
    return out


def main():
    parser = argparse.ArgumentParser(description="Fetch 10-Instrument Morning Market Brief")
    parser.add_argument("--lane", default="all", choices=["all", "data", "news"])
    parser.add_argument("--trigger", default="manual")
    args = parser.parse_args()

    t0 = time.time()
    existing = load_existing()
    markets = existing.get("markets", {})
    news = existing.get("news", [])
    errors: List[str] = []
    ok_tickers = 0

    if args.lane in ("all", "data"):
        markets, ok_tickers, m_errs = sync_markets(markets)
        errors.extend(m_errs)

    if args.lane in ("all", "news"):
        fresh_news = fetch_world_news(10)
        if fresh_news:
            news = fresh_news
        else:
            errors.append("news:0_items")

    now_myt = now_myt_str()
    payload = {
        "schemaVersion": "2.0-10-tickers",
        "meta": {
            "syncedAtUTC": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "syncedAtMYT": now_myt,
            "lastLane": args.lane,
            "trigger": args.trigger,
            "durationMs": int((time.time() - t0) * 1000),
            "errors": errors,
        },
        "markets": markets,
        "news": news,
    }

    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, DATA_FILE)
    print(f"[OK] lane={args.lane} | tickers_ok={ok_tickers}/10 | news={len(news)} | errors={len(errors)}")


if __name__ == "__main__":
    main()
