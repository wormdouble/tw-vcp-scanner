#!/usr/bin/env python3
"""Daily full-market Taiwan stock scanner for VCP & Bottom Reversal.

Usage:
  python3 scanner.py --update             # Daily incremental update (2-3 HTTP requests) + scan
  python3 scanner.py --backfill 260       # One-time backfill of past N trading days (TWSE/TPEx)
  python3 scanner.py --scan-only          # Re-run screeners on existing SQLite DB
  python3 scanner.py --demo               # Generate synthetic market data and verify output JSON
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import random
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from analyzers import analyze_market_regime, score_bottom_reversal, score_vcp
from data_sources import (
    fetch_taiex_finmind,
    fetch_taiex_month,
    fetch_tpex_by_date,
    fetch_tpex_latest,
    fetch_twse_by_date,
    fetch_twse_latest,
)

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "market.db"
OUT_PATH = BASE_DIR / "docs" / "picks.json"
MAX_KEEP_DAYS = 320


def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_bars (
            symbol TEXT NOT NULL,
            name TEXT NOT NULL,
            market TEXT NOT NULL,
            date TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume INTEGER NOT NULL,
            PRIMARY KEY (symbol, date)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_daily_date ON daily_bars(date)")
    conn.commit()
    return conn


def upsert_bars(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    conn.executemany(
        """
        INSERT INTO daily_bars (symbol, name, market, date, open, high, low, close, volume)
        VALUES (:symbol, :name, :market, :date, :open, :high, :low, :close, :volume)
        ON CONFLICT(symbol, date) DO UPDATE SET
            name = excluded.name,
            market = excluded.market,
            open = excluded.open,
            high = excluded.high,
            low = excluded.low,
            close = excluded.close,
            volume = excluded.volume
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def prune_old_bars(conn: sqlite3.Connection, keep_days: int = MAX_KEEP_DAYS) -> None:
    cur = conn.execute("SELECT DISTINCT date FROM daily_bars ORDER BY date DESC LIMIT ?", (keep_days,))
    dates = [r[0] for r in cur.fetchall()]
    if len(dates) >= keep_days:
        cutoff = dates[-1]
        conn.execute("DELETE FROM daily_bars WHERE date < ?", (cutoff,))
        conn.commit()


def cmd_update(conn: sqlite3.Connection) -> str | None:
    """Fetch today's latest TWSE, TPEx, and TAIEX closing quotes."""
    print("[update] Fetching TWSE STOCK_DAY_ALL ...")
    twse_date, twse_rows = fetch_twse_latest()
    print(f"  -> {len(twse_rows)} listed stocks (date={twse_date})")

    print("[update] Fetching TPEx daily close quotes ...")
    tpex_date, tpex_rows = fetch_tpex_latest()
    print(f"  -> {len(tpex_rows)} OTC stocks (date={tpex_date})")

    n_saved = upsert_bars(conn, twse_rows + tpex_rows)
    asof = max((d for d in (twse_date, tpex_date) if d), default=None)

    # TAIEX index (try FinMind token first if provided, else TWSE official monthly endpoint)
    finmind_token = os.environ.get("FINMIND_TOKEN", "").strip()
    taiex_rows: list[dict[str, Any]] = []
    if finmind_token:
        try:
            start = (dt.date.today() - dt.timedelta(days=120)).isoformat()
            taiex_rows = fetch_taiex_finmind(start, finmind_token)
            print(f"[update] FinMind TAIEX -> {len(taiex_rows)} rows")
        except Exception as exc:  # noqa: BLE001
            print(f"[update] FinMind TAIEX failed ({exc}), falling back to TWSE")

    if not taiex_rows:
        today = dt.date.today()
        for offset in range(4):
            y = today.year
            m = today.month - offset
            while m <= 0:
                m += 12
                y -= 1
            try:
                taiex_rows.extend(fetch_taiex_month(y, m))
                time.sleep(0.4)
            except Exception as exc:  # noqa: BLE001
                print(f"[update] TWSE TAIEX {y}-{m:02d} failed: {exc}")
        print(f"[update] TWSE TAIEX -> {len(taiex_rows)} rows")

    upsert_bars(conn, taiex_rows)
    prune_old_bars(conn)
    print(f"[update] Saved {n_saved} stock bars. latest asof={asof}")
    return asof


def cmd_backfill(
    conn: sqlite3.Connection,
    target_trading_days: int = 260,
    chunk_size: int = 40,
    sleep_sec: float = 0.4,
    max_minutes: float = 18.0,
) -> None:
    """Chunked, resumable backfill of past N trading days using TWSE/TPEx per-date endpoints."""
    start_ts = time.monotonic()
    deadline_ts = start_ts + max_minutes * 60.0

    twse_dates = {
        r[0] for r in conn.execute("SELECT DISTINCT date FROM daily_bars WHERE market = 'TWSE'").fetchall()
    }
    tpex_dates = {
        r[0] for r in conn.execute("SELECT DISTINCT date FROM daily_bars WHERE market = 'TPEx'").fetchall()
    }
    complete_dates = twse_dates & tpex_dates
    print(
        f"[backfill] Existing TWSE={len(twse_dates)}, TPEx={len(tpex_dates)}, "
        f"complete={len(complete_dates)}, target={target_trading_days}, "
        f"chunk_size={chunk_size}, sleep={sleep_sec}s, max_minutes={max_minutes}",
        flush=True,
    )
    if len(complete_dates) >= target_trading_days:
        print("[backfill] Target already reached for both TWSE and TPEx. Nothing to backfill.", flush=True)
        return

    # Backfill only TAIEX months that have fewer than 10 bars already stored
    today = dt.date.today()
    months_needed = max(6, math.ceil(target_trading_days / 18) + 2)
    taiex_month_counts = dict(
        conn.execute(
            "SELECT substr(date, 1, 7) AS ym, COUNT(*) FROM daily_bars WHERE symbol='TAIEX' GROUP BY ym"
        ).fetchall()
    )
    for offset in range(months_needed):
        if time.monotonic() >= deadline_ts:
            print("[backfill] Time budget reached during TAIEX sync; stopping cleanly.", flush=True)
            return
        y = today.year
        m = today.month - offset
        while m <= 0:
            m += 12
            y -= 1
        ym = f"{y:04d}-{m:02d}"
        if offset > 0 and taiex_month_counts.get(ym, 0) >= 10:
            continue
        try:
            idx_rows = fetch_taiex_month(y, m)
            upsert_bars(conn, idx_rows)
            print(f"[backfill] TAIEX {ym}: {len(idx_rows)} rows", flush=True)
            time.sleep(0.3)
        except Exception as exc:  # noqa: BLE001
            print(f"[backfill] TAIEX {ym} warn: {exc}", flush=True)

    collected = len(complete_dates)
    added_this_run = 0
    cursor = today
    checked = 0
    consecutive_errors = 0
    max_calendar_days = int(target_trading_days * 1.8) + 40

    while collected < target_trading_days and added_this_run < chunk_size and checked < max_calendar_days:
        if time.monotonic() >= deadline_ts:
            print(
                f"[backfill] Reached soft time limit ({max_minutes}m) after updating {added_this_run} days. "
                "Stopping cleanly so DB can be committed.",
                flush=True,
            )
            break
        if cursor.weekday() < 5:  # Mon..Fri
            d_iso = cursor.isoformat()
            need_twse = d_iso not in twse_dates
            need_tpex = d_iso not in tpex_dates
            if need_twse or need_tpex:
                try:
                    tw: list[dict[str, Any]] = []
                    tp: list[dict[str, Any]] = []
                    if need_twse:
                        tw = fetch_twse_by_date(d_iso)
                        time.sleep(sleep_sec)
                    if need_tpex:
                        tp = fetch_tpex_by_date(d_iso)
                        time.sleep(sleep_sec)
                    if tw or tp:
                        upsert_bars(conn, tw + tp)
                        if tw:
                            twse_dates.add(d_iso)
                        if tp:
                            tpex_dates.add(d_iso)
                        complete_dates = twse_dates & tpex_dates
                        collected = len(complete_dates)
                        added_this_run += 1
                        consecutive_errors = 0
                        print(
                            f"[backfill] {d_iso}: "
                            f"TWSE={'skip' if not need_twse else len(tw)} "
                            f"TPEx={'skip' if not need_tpex else len(tp)} "
                            f"(run +{added_this_run}/{chunk_size}, complete {collected}/{target_trading_days})",
                            flush=True,
                        )
                    else:
                        print(f"[backfill] {d_iso}: holiday/no data", flush=True)
                except Exception as exc:  # noqa: BLE001
                    consecutive_errors += 1
                    print(f"[backfill] {d_iso}: error ({consecutive_errors}): {exc}", flush=True)
                    if consecutive_errors >= 8:
                        print("[backfill] Too many consecutive errors; stopping cleanly to save progress.", flush=True)
                        break
                    time.sleep(sleep_sec * 2)
        cursor -= dt.timedelta(days=1)
        checked += 1

    prune_old_bars(conn)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"[backfill] Chunk finished in {elapsed:.1f}m. Updated={added_this_run}, "
        f"TWSE={len(twse_dates)}, TPEx={len(tpex_dates)}, complete={len(complete_dates)}/{target_trading_days}",
        flush=True,
    )


def _load_all_series(conn: sqlite3.Connection) -> tuple[str | None, list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    cur = conn.execute("SELECT MAX(date) FROM daily_bars WHERE market != 'INDEX'")
    asof = cur.fetchone()[0]

    taiex_bars: list[dict[str, Any]] = []
    stocks: dict[str, list[dict[str, Any]]] = {}

    cur = conn.execute(
        """
        SELECT symbol, name, market, date, open, high, low, close, volume
        FROM daily_bars
        ORDER BY symbol ASC, date ASC
        """
    )
    for sym, name, market, d, o, h, l, c, v in cur.fetchall():
        bar = {
            "name": name,
            "market": market,
            "date": d,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v,
        }
        if sym == "TAIEX":
            taiex_bars.append(bar)
        else:
            stocks.setdefault(sym, []).append(bar)
    return asof, taiex_bars, stocks


def _grade_sort_key(item: dict[str, Any]) -> tuple[int, float]:
    order = {"A": 0, "B": 1, "C": 2, "剔除": 3}
    return (order.get(item.get("grade", "C"), 9), -float(item.get("vol_ratio", 0.0)))


def run_scan(
    conn: sqlite3.Connection,
    out_path: Path = OUT_PATH,
    is_demo: bool = False,
    max_per_list: int = 80,
) -> dict[str, Any]:
    asof, taiex_bars, stocks = _load_all_series(conn)
    market_info = analyze_market_regime(taiex_bars)

    vcp_list: list[dict[str, Any]] = []
    bottom_list: list[dict[str, Any]] = []

    for sym, bars in stocks.items():
        name = bars[-1]["name"]
        market = bars[-1]["market"]
        vcp = score_vcp(sym, name, market, bars, market_info)
        if vcp:
            vcp_list.append(vcp)
        br = score_bottom_reversal(sym, name, market, bars, market_info)
        if br:
            bottom_list.append(br)

    vcp_list.sort(key=_grade_sort_key)
    bottom_list.sort(key=_grade_sort_key)

    payload = {
        "asof": asof or dt.date.today().isoformat(),
        "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
        "is_demo": is_demo,
        "universe_count": len(stocks),
        "market": market_info,
        "counts": {
            "vcp": len(vcp_list),
            "bottom_reversal": len(bottom_list),
        },
        "vcp": vcp_list[:max_per_list],
        "bottom_reversal": bottom_list[:max_per_list],
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(
        f"[scan] Wrote {out_path} | asof={payload['asof']} | universe={len(stocks)} | "
        f"market={market_info['regime']} | VCP={len(vcp_list)} | BottomRev={len(bottom_list)}"
    )
    return payload


def _generate_demo_db() -> sqlite3.Connection:
    """Create an in-memory DB with realistic synthetic stocks to test both screeners."""
    rng = random.Random(42)
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE daily_bars (
            symbol TEXT NOT NULL,
            name TEXT NOT NULL,
            market TEXT NOT NULL,
            date TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume INTEGER NOT NULL,
            PRIMARY KEY (symbol, date)
        )
        """
    )

    # 240 trading dates ending 2026-12-24
    dates: list[str] = []
    d = dt.date(2026, 12, 24)
    while len(dates) < 240:
        if d.weekday() < 5:
            dates.append(d.isoformat())
        d -= dt.timedelta(days=1)
    dates.reverse()

    rows: list[dict[str, Any]] = []

    # TAIEX (bullish uptrend)
    px = 19500.0
    for i, ds in enumerate(dates):
        px *= 1.0008 + rng.uniform(-0.005, 0.006)
        rows.append(
            {
                "symbol": "TAIEX",
                "name": "加權指數",
                "market": "INDEX",
                "date": ds,
                "open": px * 0.998,
                "high": px * 1.004,
                "low": px * 0.996,
                "close": px,
                "volume": 0,
            }
        )

    # Demo stock 1: VCP breakout candidate (9901 示意VCP突破)
    px = 60.0
    for i, ds in enumerate(dates):
        base_v = 2_000_000
        if i < 210:
            px *= 1.0028 + rng.uniform(-0.006, 0.007)
            vol = int(base_v * rng.uniform(0.8, 1.2))
        elif i < 222:
            # Flagpole surge ~28% with no drop > 3%
            px *= 1.021
            vol = int(base_v * rng.uniform(1.6, 2.2))
        elif i < 228:
            # Contraction 1 (~10%)
            wave = -0.025 if i % 2 == 0 else 0.015
            px *= 1.0 + wave
            vol = int(base_v * 0.9)
        elif i < 234:
            # Contraction 2 (~5%)
            wave = -0.012 if i % 2 == 0 else 0.010
            px *= 1.0 + wave
            vol = int(base_v * 0.65)
        elif i < 239:
            # Contraction 3 (~2.5%, volume dry-up)
            wave = -0.004 if i % 2 == 0 else 0.004
            px *= 1.0 + wave
            vol = int(base_v * 0.40)
        else:
            # Breakout day: solid bull candle, 2.1x volume
            px *= 1.032
            vol = int(base_v * 2.1)
        o = px * (0.985 if i == 239 else 0.996)
        h = max(o, px) * 1.004
        l = min(o, px) * 0.994
        rows.append(
            {
                "symbol": "9901",
                "name": "示意VCP突破",
                "market": "TWSE",
                "date": ds,
                "open": o,
                "high": h,
                "low": l,
                "close": px,
                "volume": vol,
            }
        )

    # Demo stock 2: Bottom reversal candidate (9902 示意底部翻多)
    px = 120.0
    for i, ds in enumerate(dates):
        base_v = 1_800_000
        if i < 120:
            px *= 1.0005 + rng.uniform(-0.008, 0.008)
            vol = int(base_v * rng.uniform(0.8, 1.2))
        elif i < 205:
            # Downtrend -32%
            px *= 0.9955 + rng.uniform(-0.005, 0.005)
            vol = int(base_v * rng.uniform(0.7, 1.1))
        elif i < 214:
            # Drop to LL (~76)
            px *= 0.992
            vol = int(base_v * 1.3)
        elif i < 224:
            # Bounce to neckline (~84)
            px *= 1.011
            vol = int(base_v * 1.0)
        elif i < 231:
            # Pullback to HL (~79.5, higher low > LL by ~4.5%)
            px *= 0.992
            vol = int(base_v * 0.65)
        elif i < 239:
            # Curl up toward neckline
            px *= 1.006
            vol = int(base_v * 0.85)
        else:
            # Volume breakout above neckline
            px *= 1.038
            vol = int(base_v * 2.0)
        o = px * (0.98 if i == 239 else 0.995)
        h = max(o, px) * 1.005
        l = min(o, px) * 0.993
        rows.append(
            {
                "symbol": "9902",
                "name": "示意底部翻多",
                "market": "TPEx",
                "date": ds,
                "open": o,
                "high": h,
                "low": l,
                "close": px,
                "volume": vol,
            }
        )

    upsert_bars(conn, rows)
    return conn


def main() -> int:
    parser = argparse.ArgumentParser(description="Taiwan Stock VCP & Bottom Reversal Daily Scanner")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--update", action="store_true", help="Daily incremental update + scan (default)")
    group.add_argument("--backfill", type=int, metavar="DAYS", help="One-time backfill of past N trading days")
    group.add_argument("--scan-only", action="store_true", help="Run scan on existing DB only")
    group.add_argument("--demo", action="store_true", help="Run with synthetic data to test JSON output")
    parser.add_argument("--chunk-size", type=int, default=40, help="Max new trading days to fetch per backfill run")
    parser.add_argument("--sleep", type=float, default=0.4, help="Seconds to sleep between requests during backfill")
    parser.add_argument("--max-minutes", type=float, default=18.0, help="Soft time budget for a backfill run")
    parser.add_argument("--out", type=Path, default=OUT_PATH, help="Output picks.json path")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="SQLite DB path")
    args = parser.parse_args()

    if args.demo:
        conn = _generate_demo_db()
        run_scan(conn, out_path=args.out, is_demo=True)
        return 0

    conn = init_db(args.db)
    try:
        if args.backfill:
            cmd_backfill(
                conn,
                target_trading_days=args.backfill,
                chunk_size=args.chunk_size,
                sleep_sec=args.sleep,
                max_minutes=args.max_minutes,
            )
            run_scan(conn, out_path=args.out)
        elif args.scan_only:
            run_scan(conn, out_path=args.out)
        else:
            cmd_update(conn)
            run_scan(conn, out_path=args.out)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
