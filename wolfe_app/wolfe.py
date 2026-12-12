"""Wolfe Wave detection: find charts that are in the 5th wave right now.

Bullish (buy) setup           Bearish (sell) setup is the exact mirror image
  1  FIRST low of a down move   1  FIRST high of an up move
  2  swing high                 2  swing low
  3  lower low than 1           3  higher high than 1
  4  high below 2, above 1      4  low above 2, below 1
  5  drops to / through the     5  rallies to / through the
     line drawn from 1 to 3        line drawn from 1 to 3

The move starts at a top (bullish) or bottom (bearish) before point 1, and
point 2 does not get back to it. Lines 1-3 and 2-4 must converge. The target (EPA) is the line from 1 to 4.

All the logic is written for the bullish case. Bearish charts are handled by
flipping prices upside down, scanning, and flipping the answers back.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

APPROACHING = "Approaching"
IN_ZONE = "In zone"
TURNING = "Turning"
STATUS_RANK = {APPROACHING: 0, IN_ZONE: 1, TURNING: 2}

BULLISH = "Bullish"
BEARISH = "Bearish"


@dataclass
class Params:
    pivot_sizes: tuple[int, ...] = (3, 5, 8, 13)  # bars needed each side of a swing point
    directions: tuple[str, ...] = (BULLISH, BEARISH)
    include_approaching: bool = True
    zone_tolerance_atr: float = 0.35   # this close to the 1-3 line counts as "in zone"
    max_overshoot: float = 0.50        # deeper than this fraction of the pattern = broken
    max_bars_since_5: int = 5          # point 5 must be this recent
    max_target_progress: float = 0.35  # skip if this much of the move to target is done
    min_approach: float = 0.50         # "approaching": share of the 4-to-line drop covered
    min_height_atr: float = 3.0        # ignore tiny, noisy patterns
    symmetry: float = 2.5              # waves 1-2 and 3-4 may differ in length by this factor
    max_span: int = 300                # bars from point 1 to today


@dataclass
class Setup:
    ticker: str
    direction: str
    status: str
    score: float
    points: list[tuple[int, float]]  # (bar index, price) for 1, 2, 3, 4 and, if reached, 5
    close: float
    line13: float                    # value of the 1-3 line on the latest bar
    target: float                    # value of the 1-4 (EPA) line on the latest bar
    entry: float
    stop: float
    reward_risk: float
    distance_pct: float              # >0: still short of the 1-3 line, <0: beyond it
    bars_since_5: int | None
    eta_bars: int                    # bars until lines 1-3 and 2-4 would meet
    pivot_size: int
    start: tuple[int, float]         # the top/bottom the move began from, before point 1
    dates: list[str] = field(default_factory=list)


def average_true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> float:
    prev = np.concatenate(([close[0]], close[:-1]))
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev), np.abs(low - prev)))
    return float(np.mean(tr[-period:]))


def swing_points(high: np.ndarray, low: np.ndarray, k: int) -> list[tuple[int, str]]:
    """Alternating swing highs ("H") and lows ("L"), each confirmed by k bars on both sides."""
    raw: list[tuple[int, str]] = []
    for i in range(k, len(high) - k):
        is_high = high[i] >= high[i - k:i].max() and high[i] > high[i + 1:i + k + 1].max()
        is_low = low[i] <= low[i - k:i].min() and low[i] < low[i + 1:i + k + 1].min()
        kinds = [c for c, ok in (("H", is_high), ("L", is_low)) if ok]
        if len(kinds) == 2 and raw and raw[-1][1] == "H":
            kinds.reverse()
        raw.extend((i, c) for c in kinds)

    out: list[tuple[int, str]] = []
    for i, kind in raw:
        if out and out[-1][1] == kind:
            j = out[-1][0]
            if (kind == "H" and high[i] >= high[j]) or (kind == "L" and low[i] <= low[j]):
                out[-1] = (i, kind)
        else:
            out.append((i, kind))
    return out


def _line(i_a: int, p_a: float, i_b: int, p_b: float):
    slope = (p_b - p_a) / (i_b - i_a)
    return slope, lambda t: p_a + slope * (t - i_a)


def _ratio(a: float, b: float) -> float:
    return min(a, b) / max(a, b) if max(a, b) > 0 else 0.0


def _check(high, low, close, atr, i0, idx, params: Params) -> dict | None:
    """Test four swing points (low, high, low, high) as a bullish Wolfe wave in wave 5.

    i0 is the swing high just before point 1.
    """
    i1, i2, i3, i4 = idx
    p1, p2, p3, p4 = low[i1], high[i2], low[i3], high[i4]
    last = len(close) - 1

    # Price rules for points 1-4.
    if not (p2 > p1 and p3 < p1 and p1 < p4 < p2):
        return None
    # Point 1 is the FIRST low of a down move. The move started at a top above
    # point 2, and that top is not just a lower high inside an older decline.
    p0 = high[i0]
    if p0 <= p2 or low[i0:i1 + 1].min() < p1:
        return None
    if high[max(0, i0 - (i4 - i1)):i0 + 1].max() > p0 + atr:
        return None
    # Each point must really be the extreme of its wave.
    if low[i1:i2 + 1].min() < p1 or high[i1:i3 + 1].max() > p2:
        return None
    if low[i2:i4 + 1].min() < p3 or high[i3:i4 + 1].max() > p4:
        return None

    m13, line13 = _line(i1, p1, i3, p3)
    m24, line24 = _line(i2, p2, i4, p4)
    if m24 >= m13:  # lines must converge going forward
        return None

    height = p2 - p3
    if height < params.min_height_atr * atr or last - i1 > params.max_span:
        return None
    len12, len34 = i2 - i1, i4 - i3
    if _ratio(len12, len34) < 1.0 / params.symmetry:
        return None

    # Wave 5 is whatever has happened since point 4.
    if i4 >= last or high[i4 + 1:].max() > p4:
        return None
    if last - i4 > params.symmetry * max(len12, len34):
        return None
    apex = (line24(0) - line13(0)) / (m13 - m24)
    if last >= apex:
        return None

    after = np.arange(i4 + 1, last + 1)
    i5 = int(after[np.argmin(low[after])])
    p5 = low[i5]
    overshoot = float(np.max(line13(after) - low[after]))  # >0 means price went through the line
    if overshoot > params.max_overshoot * height:
        return None

    _, epa = _line(i1, p1, i4, p4)
    target = epa(last)
    now = close[last]
    in_zone = p5 < p3 and overshoot >= -params.zone_tolerance_atr * atr

    if in_zone:
        if last - i5 > params.max_bars_since_5:
            return None
        if (now - p5) / (target - p5) > params.max_target_progress:
            return None
        turned = overshoot > 0 and now > line13(last) and now - p5 >= 0.5 * atr
        status = TURNING if turned else IN_ZONE
        entry = now
        stop = p5 - 0.5 * atr
    else:
        if not params.include_approaching:
            return None
        drop = p4 - line13(i5)
        if drop <= 0 or (p4 - p5) / drop < params.min_approach:
            return None
        if now - p5 > 0.4 * (p4 - p5) or now <= line13(last):  # bounced away: not heading there
            return None
        status = APPROACHING
        entry = line13(last)
        stop = entry - 1.5 * atr

    if target <= entry or entry <= stop or now >= target:
        return None
    reward_risk = (target - entry) / (entry - stop)

    # Quality score, 0-100: a ranking aid, not a probability.
    fit = max(0.0, 1.0 - abs(overshoot / atr - 0.5) / 3.0) if in_zone else 0.3
    score = (25 * _ratio(len12, len34)
             + 15 * _ratio(p2 - p1, p4 - p3)
             + 25 * fit
             + {TURNING: 20, IN_ZONE: 14, APPROACHING: 5}[status]
             + 15 * min(reward_risk, 4.0) / 4.0)

    points = [(i1, p1), (i2, p2), (i3, p3), (i4, p4)]
    if in_zone:
        points.append((i5, p5))
    return dict(
        start=(i0, p0), status=status, score=score, points=points, close=now, line13=line13(last),
        target=target, entry=entry, stop=stop, reward_risk=reward_risk,
        distance=now - line13(last), bars_since_5=(last - i5) if in_zone else None,
        eta_bars=int(round(apex - last)),
    )


def find_setups(ticker: str, df: pd.DataFrame, params: Params | None = None) -> list[Setup]:
    """Best current wave-5 setup per direction for one ticker (an empty list if none)."""
    params = params or Params()
    if df is None:
        return []
    df = df.dropna(subset=["High", "Low", "Close"])
    if len(df) < 40:
        return []
    results: list[Setup] = []

    for direction in params.directions:
        sign = 1.0 if direction == BULLISH else -1.0
        high = df["High"].to_numpy(float)
        low = df["Low"].to_numpy(float)
        if sign < 0:
            high, low = -low, -high
        close = df["Close"].to_numpy(float) * sign
        atr = average_true_range(high, low, close)
        if not atr > 0:
            continue

        best: tuple[tuple[int, float], int, dict] | None = None
        for k in params.pivot_sizes:
            swings = swing_points(high, low, k)
            for s in range(1, len(swings) - 3):
                quad = swings[s:s + 4]
                if [kind for _, kind in quad] != ["L", "H", "L", "H"]:
                    continue
                found = _check(high, low, close, atr, swings[s - 1][0], [i for i, _ in quad], params)
                if found:
                    rank = (STATUS_RANK[found["status"]], found["score"])
                    if best is None or rank > best[0]:
                        best = (rank, k, found)
        if best is None:
            continue

        _, k, f = best
        points = [(i, float(p * sign)) for i, p in f["points"]]
        results.append(Setup(
            ticker=ticker, direction=direction, status=f["status"],
            score=round(float(f["score"]), 1), points=points,
            close=float(f["close"] * sign), line13=float(f["line13"] * sign),
            target=float(f["target"] * sign), entry=float(f["entry"] * sign),
            stop=float(f["stop"] * sign), reward_risk=round(float(f["reward_risk"]), 2),
            distance_pct=round(float(f["distance"] / abs(f["close"]) * 100), 2),
            bars_since_5=f["bars_since_5"], eta_bars=f["eta_bars"], pivot_size=k,
            start=(f["start"][0], float(f["start"][1] * sign)),
            dates=[str(df.index[i]) for i, _ in points],
        ))
    return results


def passes_liquidity(df: pd.DataFrame, min_price: float, min_avg_volume: float) -> bool:
    if df is None or df.empty:
        return False
    if float(df["Close"].iloc[-1]) < min_price:
        return False
    if min_avg_volume > 0 and "Volume" in df and float(df["Volume"].tail(20).mean()) < min_avg_volume:
        return False
    return True
