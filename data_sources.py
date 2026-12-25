"""TWSE / TPEx / FinMind data fetchers using only Python standard library."""

from __future__ import annotations

import datetime as dt
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _ssl_context() -> ssl.SSLContext:
    """Create SSL context; TWSE/TPEx occasionally use intermediate certs."""
    ctx = ssl.create_default_context()
    return ctx


def _http_get_json(url: str, timeout: int = 25, retries: int = 3) -> Any:
    """Fetch URL and parse JSON with simple retry backoff."""
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"HTTP GET failed for {url}: {last_err}")


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "").replace("+", "")
    if s in ("", "-", "--", "---", "除息", "除權", "除權息", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _to_int(val: Any) -> int | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if s in ("", "-", "--", "---"):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _roc_to_iso(roc_date: str) -> str | None:
    """Convert ROC date like '115/12/24' or '1151224' to '2026-12-24'."""
    s = roc_date.strip()
    m = re.match(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", s)
    if m:
        year = int(m.group(1)) + 1911
        return f"{year:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.match(r"^(\d{3})(\d{2})(\d{2})$", s)
    if m:
        year = int(m.group(1)) + 1911
        return f"{year:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return None


def _is_common_stock(symbol: str) -> bool:
    """Keep 4-digit Taiwan common stocks (exclude ETFs 00xx, warrants, DRs)."""
    return bool(re.match(r"^[1-9]\d{3}$", symbol.strip()))


def fetch_twse_latest() -> tuple[str | None, list[dict[str, Any]]]:
    """Fetch latest daily closing prices for all TWSE listed stocks (1 request)."""
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    data = _http_get_json(url)
    if not isinstance(data, list) or not data:
        return None, []

    rows: list[dict[str, Any]] = []
    asof: str | None = None
    for item in data:
        sym = str(item.get("Code", "")).strip()
        if not _is_common_stock(sym):
            continue
        d = _roc_to_iso(str(item.get("Date", "")))
        if d and not asof:
            asof = d
        o = _to_float(item.get("OpeningPrice"))
        h = _to_float(item.get("HighestPrice"))
        l = _to_float(item.get("LowestPrice"))
        c = _to_float(item.get("ClosingPrice"))
        v = _to_int(item.get("TradeVolume"))
        if None in (d, o, h, l, c, v) or c <= 0:
            continue
        rows.append(
            {
                "symbol": sym,
                "name": str(item.get("Name", "")).strip(),
                "market": "TWSE",
                "date": d,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
        )
    return asof, rows


def fetch_tpex_latest() -> tuple[str | None, list[dict[str, Any]]]:
    """Fetch latest daily closing prices for all TPEx OTC stocks (1 request)."""
    url = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
    data = _http_get_json(url)
    if not isinstance(data, list) or not data:
        return None, []

    rows: list[dict[str, Any]] = []
    asof: str | None = None
    for item in data:
        sym = str(item.get("SecuritiesCompanyCode", "")).strip()
        if not _is_common_stock(sym):
            continue
        d = _roc_to_iso(str(item.get("Date", "")))
        if d and not asof:
            asof = d
        o = _to_float(item.get("Open"))
        h = _to_float(item.get("High"))
        l = _to_float(item.get("Low"))
        c = _to_float(item.get("Close"))
        v = _to_int(item.get("TradingShares"))
        if None in (d, o, h, l, c, v) or c <= 0:
            continue
        rows.append(
            {
                "symbol": sym,
                "name": str(item.get("CompanyName", "")).strip(),
                "market": "TPEx",
                "date": d,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
        )
    return asof, rows


def fetch_twse_by_date(date_iso: str) -> list[dict[str, Any]]:
    """Fetch all TWSE listed stocks for a specific YYYY-MM-DD date (1 request)."""
    ymd = date_iso.replace("-", "")
    url = (
        "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
        f"?response=json&date={ymd}&type=ALLBUT0999"
    )
    data = _http_get_json(url)
    if not isinstance(data, dict) or data.get("stat") != "OK":
        return []

    tables = data.get("tables", [])
    target = None
    for t in tables:
        title = str(t.get("title", ""))
        if "每日收盤行情" in title and "全部" in title:
            target = t
            break
    if not target:
        return []

    rows: list[dict[str, Any]] = []
    for rec in target.get("data", []):
        if len(rec) < 9:
            continue
        sym = str(rec[0]).strip()
        if not _is_common_stock(sym):
            continue
        name = str(rec[1]).strip()
        v = _to_int(rec[2])
        o = _to_float(rec[5])
        h = _to_float(rec[6])
        l = _to_float(rec[7])
        c = _to_float(rec[8])
        if None in (o, h, l, c, v) or c <= 0:
            continue
        rows.append(
            {
                "symbol": sym,
                "name": name,
                "market": "TWSE",
                "date": date_iso,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
        )
    return rows


def fetch_tpex_by_date(date_iso: str) -> list[dict[str, Any]]:
    """Fetch all TPEx OTC stocks for a specific YYYY-MM-DD date (1 request)."""
    d = dt.date.fromisoformat(date_iso)
    roc_date = f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"
    params = urllib.parse.urlencode({"l": "zh-tw", "d": roc_date, "se": "EW", "o": "json"})
    url = f"https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?{params}"
    data = _http_get_json(url)
    if not isinstance(data, dict) or data.get("stat") != "ok":
        return []

    tables = data.get("tables", [])
    if not tables:
        return []
    recs = tables[0].get("data", [])
    rows: list[dict[str, Any]] = []
    for rec in recs:
        if len(rec) < 9:
            continue
        sym = str(rec[0]).strip()
        if not _is_common_stock(sym):
            continue
        name = str(rec[1]).strip()
        c = _to_float(rec[2])
        o = _to_float(rec[4])
        h = _to_float(rec[5])
        l = _to_float(rec[6])
        v = _to_int(rec[7])  # TPEx new JSON API reports shares in col 7
        if None in (o, h, l, c, v) or c <= 0:
            continue
        rows.append(
            {
                "symbol": sym,
                "name": name,
                "market": "TPEx",
                "date": date_iso,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
        )
    return rows


def fetch_taiex_month(year: int, month: int) -> list[dict[str, Any]]:
    """Fetch TAIEX daily OHLC for a given month from TWSE FMTQIK."""
    ymd = f"{year:04d}{month:02d}01"
    url = f"https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?response=json&date={ymd}"
    data = _http_get_json(url)
    if not isinstance(data, dict) or data.get("stat") != "OK":
        return []
    rows: list[dict[str, Any]] = []
    for rec in data.get("data", []):
        if len(rec) < 5:
            continue
        d = _roc_to_iso(str(rec[0]))
        o = _to_float(rec[1])
        h = _to_float(rec[2])
        l = _to_float(rec[3])
        c = _to_float(rec[4])
        if None in (d, o, h, l, c):
            continue
        rows.append(
            {
                "symbol": "TAIEX",
                "name": "加權指數",
                "market": "INDEX",
                "date": d,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 0,
            }
        )
    return rows


def fetch_taiex_finmind(start_date: str, token: str = "") -> list[dict[str, Any]]:
    """Optional FinMind TAIEX fallback."""
    params = {
        "dataset": "TaiwanStockPrice",
        "data_id": "TAIEX",
        "start_date": start_date,
    }
    if token:
        params["token"] = token
    url = f"https://api.finmindtrade.com/api/v4/data?{urllib.parse.urlencode(params)}"
    data = _http_get_json(url)
    if not isinstance(data, dict) or data.get("status") != 200:
        return []
    rows: list[dict[str, Any]] = []
    for item in data.get("data", []):
        rows.append(
            {
                "symbol": "TAIEX",
                "name": "加權指數",
                "market": "INDEX",
                "date": str(item["date"]),
                "open": float(item["open"]),
                "high": float(item["max"]),
                "low": float(item["min"]),
                "close": float(item["close"]),
                "volume": int(item.get("Trading_Volume", 0)),
            }
        )
    return rows
