"""Deterministic analyzers for Taiwan stock Market Regime, VCP, and Bottom Reversal."""

from __future__ import annotations

from typing import Any

# Status tokens match the Muse UI convention:
# pass = 合格 (white dot), warn = 警戒 (amber #FF9F0A), fail = 剔除 (hollow gray)
PASS = "pass"
WARN = "warn"
FAIL = "fail"


def _sma(values: list[float], period: int, idx: int | None = None) -> float | None:
    if idx is None:
        idx = len(values) - 1
    if idx < period - 1 or period <= 0:
        return None
    window = values[idx - period + 1 : idx + 1]
    return sum(window) / period


def _sma_series(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    running = sum(values[:period])
    out[period - 1] = running / period
    for i in range(period, len(values)):
        running += values[i] - values[i - period]
        out[i] = running / period
    return out


def _grade(scores: dict[str, str], market_tailwind: bool) -> str:
    vals = list(scores.values())
    if FAIL in vals:
        return "剔除"
    passes = vals.count(PASS)
    if passes == 4:
        g = "A"
    elif passes == 3:
        g = "B"
    else:
        g = "C"
    # When market is not in tailwind, cap grade at B (never full A score)
    if not market_tailwind and g == "A":
        g = "B"
    return g


def analyze_market_regime(taiex_bars: list[dict[str, Any]]) -> dict[str, Any]:
    """Determine TAIEX market regime using 20MA (月線) and 60MA (季線)."""
    if len(taiex_bars) < 60:
        latest = taiex_bars[-1] if taiex_bars else {}
        return {
            "taiex": round(latest.get("close", 0.0), 2) if latest else None,
            "ma20": None,
            "ma60": None,
            "regime": "資料不足",
            "tailwind": False,
        }

    closes = [b["close"] for b in taiex_bars]
    c = closes[-1]
    ma20 = _sma(closes, 20)
    ma60 = _sma(closes, 60)
    assert ma20 is not None and ma60 is not None

    if c >= ma20 and c >= ma60 and ma20 >= ma60:
        regime = "多頭順風"
        tailwind = True
    elif c >= ma60:
        regime = "震盪警戒"
        tailwind = False
    else:
        regime = "空頭修正"
        tailwind = False

    return {
        "taiex": round(c, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2),
        "regime": regime,
        "tailwind": tailwind,
    }


def _find_swing_lows(lows: list[float], left: int = 2, right: int = 2) -> list[int]:
    """Return indices of local swing lows."""
    pivots: list[int] = []
    for i in range(left, len(lows) - right):
        val = lows[i]
        if all(val <= lows[i - k] for k in range(1, left + 1)) and all(
            val <= lows[i + k] for k in range(1, right + 1)
        ):
            pivots.append(i)
    return pivots


def _find_swing_highs(highs: list[float], left: int = 2, right: int = 2) -> list[int]:
    """Return indices of local swing highs."""
    pivots: list[int] = []
    for i in range(left, len(highs) - right):
        val = highs[i]
        if all(val >= highs[i - k] for k in range(1, left + 1)) and all(
            val >= highs[i + k] for k in range(1, right + 1)
        ):
            pivots.append(i)
    return pivots


def _compact_bars(bars: list[dict[str, Any]], tail: int = 120) -> list[dict[str, Any]]:
    subset = bars[-tail:]
    return [
        {
            "d": b["date"],
            "o": round(b["open"], 2),
            "h": round(b["high"], 2),
            "l": round(b["low"], 2),
            "c": round(b["close"], 2),
            "v": int(b["volume"]),
        }
        for b in subset
    ]


def _has_liquidity_filter(bars: list[dict[str, Any]], min_avg_vol: int = 300_000) -> bool:
    """Filter out extremely illiquid penny stocks (avg 20d volume < 300張)."""
    if len(bars) < 20:
        return False
    avg_v20 = sum(b["volume"] for b in bars[-20:]) / 20
    return avg_v20 >= min_avg_vol and bars[-1]["close"] >= 10.0


def score_vcp(
    symbol: str,
    name: str,
    market: str,
    bars: list[dict[str, Any]],
    market_info: dict[str, Any],
) -> dict[str, Any] | None:
    """Evaluate a stock against the 4 deterministic VCP momentum rules."""
    if len(bars) < 220 or not _has_liquidity_filter(bars):
        return None

    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [float(b["volume"]) for b in bars]
    n = len(bars)

    ma50 = _sma(closes, 50)
    ma150 = _sma(closes, 150)
    ma200 = _sma(closes, 200)
    ma200_prev = _sma(closes, 200, n - 21)
    vol50 = _sma(vols, 50)
    if None in (ma50, ma150, ma200, ma200_prev, vol50) or vol50 <= 0:
        return None
    assert ma50 is not None and ma150 is not None and ma200 is not None and ma200_prev is not None and vol50 is not None

    c = closes[-1]
    o = bars[-1]["open"]
    h = highs[-1]
    l = lows[-1]
    v = vols[-1]

    # --- 1. 前置趨勢與旗桿 ---
    ma_aligned = c > ma50 > ma150 > ma200 and ma200 > ma200_prev
    # Look back 15..55 bars to find the consolidation high (flagpole top) and flagpole base
    peak_window_start = max(0, n - 45)
    peak_idx = max(range(peak_window_start, n - 4), key=lambda i: highs[i])
    base_window_start = max(0, peak_idx - 20)
    base_idx = min(range(base_window_start, peak_idx), key=lambda i: lows[i]) if peak_idx > base_window_start else peak_idx

    pole_gain_pct = ((highs[peak_idx] - lows[base_idx]) / lows[base_idx] * 100) if lows[base_idx] > 0 else 0.0
    # Check max single-day drop inside flagpole (<= 3% = clean surge)
    pole_drops = [
        (closes[i] - closes[i - 1]) / closes[i - 1] * 100
        for i in range(base_idx + 1, peak_idx + 1)
        if closes[i - 1] > 0
    ]
    clean_pole = all(d >= -3.0 for d in pole_drops) if pole_drops else False

    if ma_aligned and pole_gain_pct >= 18.0 and clean_pole:
        s_trend = PASS
    elif ma_aligned and pole_gain_pct >= 12.0:
        s_trend = WARN
    else:
        s_trend = FAIL

    # --- 2. 波動收縮結構 (VCP) ---
    base_len = n - 1 - peak_idx
    contractions: list[float] = []
    # Split consolidation into 3 equal segments to measure left-to-right contraction depths
    if base_len >= 6:
        seg_size = max(2, base_len // 3)
        seg_ranges = [
            (peak_idx, min(n - 1, peak_idx + seg_size)),
            (min(n - 1, peak_idx + seg_size), min(n - 1, peak_idx + 2 * seg_size)),
            (min(n - 1, peak_idx + 2 * seg_size), n - 1),
        ]
        for a, b in seg_ranges:
            if b <= a:
                continue
            seg_h = max(highs[a:b])
            seg_l = min(lows[a:b])
            depth = ((seg_h - seg_l) / seg_h * 100) if seg_h > 0 else 0.0
            contractions.append(round(depth, 1))

    is_contracting = (
        len(contractions) == 3
        and contractions[0] > contractions[1] > contractions[2]
        and contractions[2] <= 8.0
    )
    is_mild_contracting = (
        len(contractions) == 3
        and contractions[0] >= contractions[2]
        and contractions[2] <= 12.0
    )
    if 5 <= base_len <= 25 and is_contracting:
        s_vcp = PASS
    elif 5 <= base_len <= 35 and is_mild_contracting:
        s_vcp = WARN
    else:
        s_vcp = FAIL

    # --- 3. 成交量枯竭特徵 ---
    tail_vol_5 = sum(vols[-6:-1]) / 5 if n >= 6 else vols[-1]
    dry_ratio = tail_vol_5 / vol50
    heavy_down_days = sum(
        1
        for i in range(max(peak_idx, n - 20), n - 1)
        if closes[i] < bars[i]["open"] and vols[i] > vol50 * 1.5
    )
    if dry_ratio <= 0.55 and heavy_down_days == 0:
        s_vol = PASS
    elif dry_ratio <= 0.80 and heavy_down_days <= 1:
        s_vol = WARN
    else:
        s_vol = FAIL

    # --- 4. 突破與停損確認 ---
    last_seg_start = max(peak_idx, n - max(5, base_len // 3 + 1))
    pivot = max(highs[last_seg_start : n - 1]) if n - 1 > last_seg_start else highs[-2]
    stop = min(lows[last_seg_start : n - 1]) * 0.99 if n - 1 > last_seg_start else lows[-2] * 0.99
    vol_ratio = v / vol50
    chase_pct = ((c - pivot) / pivot * 100) if pivot > 0 else 0.0
    risk_pct = ((c - stop) / c * 100) if c > 0 else 0.0
    body = abs(c - o)
    upper_wick = h - max(o, c)
    is_solid_bull = c > o and upper_wick <= max(body * 1.2, c * 0.01)

    if c > pivot and is_solid_bull and vol_ratio >= 1.5 and 0 <= chase_pct <= 5.0 and risk_pct <= 7.0:
        s_brk = PASS
    elif (-3.0 <= chase_pct <= 0.5) and risk_pct <= 8.0 and dry_ratio <= 0.75:
        # Tightly coiled near pivot (待突破)
        s_brk = WARN
    elif c > pivot and is_solid_bull and 1.4 <= vol_ratio < 1.5 and chase_pct <= 5.0:
        s_brk = WARN
    else:
        s_brk = FAIL

    scores = {
        "trend": s_trend,
        "vcp": s_vcp,
        "volume": s_vol,
        "breakout": s_brk,
    }

    flags: list[str] = []
    # Liquidity hunt / fakeout detection
    if h > pivot and c <= pivot and vol_ratio >= 2.0 and upper_wick >= max(body * 1.5, c * 0.015):
        flags.append("流動性獵殺警示")
    if not market_info.get("tailwind", False):
        flags.append("大盤逆風")

    grade = _grade(scores, market_info.get("tailwind", False))
    # Keep only actionable candidates (skip pure failures unless flagged as fakeout near pivot)
    if grade == "剔除" and "流動性獵殺警示" not in flags:
        return None

    return {
        "symbol": symbol,
        "name": name,
        "market": market,
        "close": round(c, 2),
        "change_pct": round((c - closes[-2]) / closes[-2] * 100, 2) if closes[-2] > 0 else 0.0,
        "grade": grade,
        "scores": scores,
        "flags": flags,
        "ma50": round(ma50, 2),
        "ma150": round(ma150, 2),
        "ma200": round(ma200, 2),
        "vol50": int(vol50),
        "vol_ratio": round(vol_ratio, 2),
        "dry_ratio": round(dry_ratio, 2),
        "flagpole": {
            "start": bars[base_idx]["date"],
            "end": bars[peak_idx]["date"],
            "gain_pct": round(pole_gain_pct, 1),
        },
        "contractions": contractions,
        "base_days": base_len,
        "pivot": round(pivot, 2),
        "stop": round(stop, 2),
        "risk_pct": round(risk_pct, 2),
        "chase_pct": round(chase_pct, 2),
        "status_label": (
            "流動性獵殺警示"
            if "流動性獵殺警示" in flags
            else ("帶量突破" if c > pivot and vol_ratio >= 1.5 else "VCP 待突破")
        ),
        "bars": _compact_bars(bars, tail=120),
    }


def score_bottom_reversal(
    symbol: str,
    name: str,
    market: str,
    bars: list[dict[str, Any]],
    market_info: dict[str, Any],
) -> dict[str, Any] | None:
    """Evaluate a stock against the 4 deterministic Bottom Reversal (底部翻多觀察) rules."""
    if len(bars) < 120 or not _has_liquidity_filter(bars):
        return None

    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [float(b["volume"]) for b in bars]
    n = len(bars)

    ma5 = _sma(closes, 5)
    ma20 = _sma(closes, 20)
    ma20_prev = _sma(closes, 20, n - 6)
    ma60 = _sma(closes, 60)
    ma60_prev = _sma(closes, 60, n - 6)
    ma200 = _sma(closes, 200) if n >= 200 else None
    vol20 = _sma(vols, 20)
    if None in (ma5, ma20, ma20_prev, ma60, ma60_prev, vol20) or vol20 <= 0:
        return None
    assert ma5 is not None and ma20 is not None and ma20_prev is not None and ma60 is not None and ma60_prev is not None and vol20 is not None

    c = closes[-1]
    o = bars[-1]["open"]
    h = highs[-1]
    v = vols[-1]
    vol_ratio20 = v / vol20

    # --- 1. 前置下跌與築底 ---
    lookback = max(0, n - 120)
    hi_120 = max(highs[lookback:])
    lo_60 = min(lows[max(0, n - 60) :])
    drawdown_pct = ((hi_120 - lo_60) / hi_120 * 100) if hi_120 > 0 else 0.0
    above_200 = ((c - ma200) / ma200 * 100) if ma200 and ma200 > 0 else 0.0
    is_already_vcp_trend = ma200 is not None and c > ma60 > ma200 and above_200 > 12.0

    if lows[-1] <= min(lows[max(0, n - 60) : -1]) or is_already_vcp_trend:
        s_base = FAIL
    elif drawdown_pct >= 20.0 and c < hi_120:
        s_base = PASS
    elif drawdown_pct >= 15.0 and c < hi_120 * 1.05:
        s_base = WARN
    else:
        s_base = FAIL

    # --- 2. 低點墊高 (LL -> HL) ---
    recent_start = max(0, n - 45)
    sw_lows = _find_swing_lows(lows[recent_start:], left=2, right=2)
    sw_lows = [idx + recent_start for idx in sw_lows]
    if len(sw_lows) < 2:
        return None

    ll_idx = sw_lows[-2]
    hl_idx = sw_lows[-1]
    ll_val = lows[ll_idx]
    hl_val = lows[hl_idx]
    hl_diff_pct = ((hl_val - ll_val) / ll_val * 100) if ll_val > 0 else 0.0

    if hl_diff_pct >= 2.0 and c >= ma20:
        s_hl = PASS
    elif -1.0 <= hl_diff_pct < 2.0 or (hl_diff_pct >= 2.0 and c >= ma20 * 0.985):
        s_hl = WARN
    else:
        s_hl = FAIL

    # --- 3. 帶量過前高 (頸線) ---
    if hl_idx <= ll_idx + 1:
        return None
    neckline_idx = max(range(ll_idx, hl_idx + 1), key=lambda i: highs[i])
    neckline = highs[neckline_idx]
    neck_dist_pct = ((c - neckline) / neckline * 100) if neckline > 0 else 0.0
    body = abs(c - o)
    upper_wick = h - max(o, c)
    is_solid_bull = c > o and upper_wick <= max(body * 1.5, c * 0.015)

    if c > neckline and is_solid_bull and vol_ratio20 >= 1.5:
        s_neck = PASS
    elif -2.0 <= neck_dist_pct <= 2.0 or (c > neckline and 1.2 <= vol_ratio20 < 1.5):
        s_neck = WARN
    else:
        s_neck = FAIL

    # --- 4. 均線翻揚與停損空間 ---
    stop = hl_val * 0.985
    risk_pct = ((c - stop) / c * 100) if c > 0 else 0.0
    ma20_rising = ma20 >= ma20_prev
    ma60_falling_close = ma60 < ma60_prev and c < ma60 and ((ma60 - c) / c * 100) < 5.0

    if risk_pct > 12.0 or ma60_falling_close:
        s_ma = FAIL
    elif ma5 > ma20 and ma20_rising and risk_pct <= 8.0:
        s_ma = PASS
    else:
        s_ma = WARN

    scores = {
        "downtrend_base": s_base,
        "higher_low": s_hl,
        "neckline_breakout": s_neck,
        "ma_and_risk": s_ma,
    }

    flags: list[str] = []
    # Failed reversal trap: spike high >= 2.5x vol with long upper wick, or broke neckline and closed back below
    if h > neckline and c < neckline and vol_ratio20 >= 2.5 and upper_wick >= body * 1.5:
        flags.append("反轉失敗警示")
    if not market_info.get("tailwind", False):
        flags.append("大盤逆風")

    grade = _grade(scores, market_info.get("tailwind", False))
    if grade == "剔除" and "反轉失敗警示" not in flags:
        return None

    return {
        "symbol": symbol,
        "name": name,
        "market": market,
        "close": round(c, 2),
        "change_pct": round((c - closes[-2]) / closes[-2] * 100, 2) if closes[-2] > 0 else 0.0,
        "grade": grade,
        "scores": scores,
        "flags": flags,
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2),
        "ma200": round(ma200, 2) if ma200 is not None else None,
        "vol20": int(vol20),
        "vol_ratio": round(vol_ratio20, 2),
        "drawdown_pct": round(drawdown_pct, 1),
        "ll": {"date": bars[ll_idx]["date"], "price": round(ll_val, 2)},
        "hl": {"date": bars[hl_idx]["date"], "price": round(hl_val, 2)},
        "hl_diff_pct": round(hl_diff_pct, 2),
        "neckline": {"date": bars[neckline_idx]["date"], "price": round(neckline, 2)},
        "stop": round(stop, 2),
        "risk_pct": round(risk_pct, 2),
        "status_label": (
            "反轉失敗警示"
            if "反轉失敗警示" in flags
            else ("帶量過頸線" if c > neckline and vol_ratio20 >= 1.5 else "墊高待突破")
        ),
        "bars": _compact_bars(bars, tail=120),
    }
