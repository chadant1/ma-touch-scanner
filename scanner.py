"""Moving-average math and the "touched / came close" scan.

This module has no GUI or network code so it can be tested on its own.
Every price frame is a pandas DataFrame indexed by date with the columns
Open, High, Low, Close, Volume (oldest row first).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable

import numpy as np
import pandas as pd

from market_data import INTRADAY_TIMEFRAMES

# ---------------------------------------------------------------------------
# Moving averages
# ---------------------------------------------------------------------------

MA_TYPES = ["SMA", "EMA", "WMA", "HMA", "VWMA", "DEMA", "TEMA"]

MA_DESCRIPTIONS = {
    "SMA": "Simple moving average - plain average of the last N closes",
    "EMA": "Exponential moving average - weights recent closes more",
    "WMA": "Weighted moving average - linear weights, newest close heaviest",
    "HMA": "Hull moving average - fast, low-lag (built from WMAs)",
    "VWMA": "Volume-weighted moving average - closes weighted by volume",
    "DEMA": "Double exponential moving average - less lag than EMA",
    "TEMA": "Triple exponential moving average - even less lag",
}


def sma(close: pd.Series, n: int) -> pd.Series:
    return close.rolling(n, min_periods=n).mean()


def ema(close: pd.Series, n: int) -> pd.Series:
    return close.ewm(span=n, adjust=False, min_periods=n).mean()


def wma(close: pd.Series, n: int) -> pd.Series:
    values = close.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    if n >= 1 and len(values) >= n:
        weights = np.arange(1, n + 1, dtype=float)
        # np.convolve flips the kernel, so reversing it puts weight n on the newest bar.
        out[n - 1:] = np.convolve(values, weights[::-1], mode="valid") / weights.sum()
    return pd.Series(out, index=close.index)


def hma(close: pd.Series, n: int) -> pd.Series:
    half = max(1, n // 2)
    root = max(1, int(round(np.sqrt(n))))
    raw = 2 * wma(close, half) - wma(close, n)
    return wma(raw, root)


def vwma(close: pd.Series, volume: pd.Series, n: int) -> pd.Series:
    vol = volume.astype(float)
    pv = (close * vol).rolling(n, min_periods=n).sum()
    vs = vol.rolling(n, min_periods=n).sum()
    out = pv / vs.replace(0, np.nan)
    # Fall back to a simple average where volume is missing/zero.
    return out.fillna(sma(close, n)).where(sma(close, n).notna())


def dema(close: pd.Series, n: int) -> pd.Series:
    e1 = ema(close, n)
    e2 = ema(e1, n)
    return 2 * e1 - e2


def tema(close: pd.Series, n: int) -> pd.Series:
    e1 = ema(close, n)
    e2 = ema(e1, n)
    e3 = ema(e2, n)
    return 3 * e1 - 3 * e2 + e3


def compute_ma(df: pd.DataFrame, ma_type: str, period: int) -> pd.Series:
    """Return the moving average of df['Close'] (same index as df)."""
    close = df["Close"].astype(float)
    t = ma_type.upper()
    if t == "SMA":
        return sma(close, period)
    if t == "EMA":
        return ema(close, period)
    if t == "WMA":
        return wma(close, period)
    if t == "HMA":
        return hma(close, period)
    if t == "VWMA":
        vol = df["Volume"] if "Volume" in df else pd.Series(1.0, index=df.index)
        return vwma(close, vol, period)
    if t == "DEMA":
        return dema(close, period)
    if t == "TEMA":
        return tema(close, period)
    raise ValueError(f"Unknown moving-average type: {ma_type}")


# ---------------------------------------------------------------------------
# Scan configuration and results
# ---------------------------------------------------------------------------

DEFAULT_MAS = [
    (10, "EMA"),
    (21, "EMA"),
    (50, "SMA"),
    (100, "SMA"),
    (200, "SMA"),
]


@dataclass
class MASpec:
    period: int
    ma_type: str = "SMA"
    enabled: bool = True

    @property
    def label(self) -> str:
        return f"{self.ma_type} {self.period}"


PRICE_BASIS = {
    "range": "High / Low (intraday wicks)",
    "close": "Closing price only",
}

TIMEFRAMES = {
    "1h": "1 hour",
    "4h": "4 hour",
    "1d": "Daily",
    "1wk": "Weekly",
    "1mo": "Monthly",
}
INTRADAY = frozenset(INTRADAY_TIMEFRAMES)
# Trading days per bar, used to show average volume per day on any timeframe.
# A US session is 7 hourly bars, or about 2 four-hour bars (9:30-13:30, 13:30-16:00).
DAYS_PER_BAR = {"1d": 1, "1wk": 5, "1mo": 21, "1h": 1 / 7, "4h": 1 / 2}
BAR_UNITS = {
    "1d": ("day", "days", "d"), "1wk": ("week", "weeks", "w"), "1mo": ("month", "months", "mo"),
    "1h": ("hour", "hours", "h"), "4h": ("4-hour bar", "4-hour bars", "4h"),
}
# Bars in a year, for the 52-week high and relative strength (daily bars for intraday scans).
PER_YEAR = {"1d": 252, "1wk": 52, "1mo": 12}


def bars_ago_text(n: int, timeframe: str) -> str:
    if timeframe in INTRADAY:
        return "Latest bar" if n == 0 else f"{n} bars ago"
    if n == 0:
        return {"1d": "Today", "1wk": "This week", "1mo": "This month"}.get(timeframe, "Latest")
    return f"{n}{BAR_UNITS.get(timeframe, BAR_UNITS['1d'])[2]} ago"


def bar_label(ts: pd.Timestamp, timeframe: str) -> str:
    """Bar date for alerts and exports; intraday bars also show the time."""
    return ts.strftime("%Y-%m-%d %H:%M" if timeframe in INTRADAY else "%Y-%m-%d")


SIDES = {
    "any": "Any side",
    "above": "Price above MA (support test)",
    "below": "Price below MA (resistance test)",
}


@dataclass
class ScanConfig:
    mas: list[MASpec] = field(default_factory=lambda: [MASpec(p, t) for p, t in DEFAULT_MAS])
    timeframe: str = "1d"           # "1d" daily, "1wk" weekly, "1mo" monthly bars
    lookback_days: int = 3          # 1..10 most recent bars (days/weeks/months), latest included
    tolerance_pct: float = 1.0      # how close counts as "near", as % of the MA value
    price_basis: str = "range"      # "range" or "close"
    side: str = "any"               # "any", "above", "below"
    min_price: float = 5.0
    min_avg_volume: float = 300_000
    min_bars_away: int = 5          # bars clear of the MA before a touch counts as a new touch

    def enabled_mas(self) -> list[MASpec]:
        return [m for m in self.mas if m.enabled]

    def max_period(self) -> int:
        periods = [m.period for m in self.enabled_mas()]
        return max(periods) if periods else 0


@dataclass
class Hit:
    ticker: str
    ma_label: str
    ma_type: str
    period: int
    status: str            # "Touched", "Crossed", or "Near"
    days_ago: int          # bars ago; 0 = most recent bar
    bar_date: pd.Timestamp
    ma_value: float        # MA on the most recent bar
    last_close: float
    change_pct: float      # last close vs previous close
    distance_pct: float    # (last close - MA) / MA, signed
    closest_pct: float     # smallest gap between price and MA inside the lookback window
    side: str              # "Above" or "Below" (where the last close is now)
    hits_in_window: int    # how many bars in the window qualified
    avg_volume: float      # average shares per trading day
    timeframe: str = "1d"
    # --- first-touch analysis ---
    event: str = ""        # e.g. "1st touch", "Approaching 1st touch", "Crossed above"
    touch_number: int = 0  # 1 = first touch since price crossed to this side; 0 = none yet
    first: bool = False    # first touch, or approaching the first touch
    approach: str = ""     # "From above" or "From below"
    bars_on_side: int = 0  # bars since price crossed to the side it came from
    heading: str = ""      # "Toward MA" or "Away from MA" (last few bars)
    run_start: pd.Timestamp | None = None   # bar where the current side began (cross)
    history_limited: bool = False           # side began before the downloaded history
    touch_index: int = 0   # numbered touch this bar is (or is about to be); 0 = none yet
    clean_bars: int = 0    # clear bars on this side just before the touch (or now, if approaching)
    # --- stock metrics (used by the instant result filters) ---
    adr_pct: float = float("nan")        # average daily range %, last 20 days
    dollar_volume: float = float("nan")  # average daily $ volume, last 20 days
    vol_ratio: float = float("nan")      # last 5 days' avg volume / prior 50 days' avg
    off_high_pct: float = float("nan")   # % below the 52-week high
    rs_score: float = float("nan")       # weighted 3/6/9/12-month return
    rs_rank: int = 0                     # 1-99 percentile of rs_score among scanned stocks (0 = n/a)
    ma_slope_pct: float = float("nan")   # % change of the touched MA over the last 5 bars
    above_trend_ma: int = 0              # +1 above its 200 SMA, -1 below, 0 not enough history
    stacked: str = ""                    # "up" (shorter MAs above longer), "down", or ""
    dist_adr: float = float("nan")       # distance from the MA in average daily ranges
    name: str = ""
    sector: str = ""
    indexes: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.ticker, self.ma_label)

    @property
    def is_first_touch(self) -> bool:
        return self.first and self.touch_number == 1 and self.status == "Touched"

    @property
    def is_approaching_first(self) -> bool:
        return self.first and self.status == "Near"


def clamp_lookback(days: int) -> int:
    return int(min(10, max(1, days)))


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def clean_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Keep rows with a close and make sure High/Low/Volume exist."""
    if df is None or df.empty or "Close" not in df:
        return pd.DataFrame()
    out = df.dropna(subset=["Close"]).copy()
    for col in ("High", "Low"):
        if col not in out:
            out[col] = out["Close"]
        out[col] = out[col].fillna(out["Close"])
    if "Volume" not in out:
        out["Volume"] = np.nan
    return out


def _bar_gap(lo: float, hi: float, m: float) -> tuple[bool, float]:
    """(touched, gap%) of a bar's price range [lo, hi] against MA value m."""
    if lo <= m <= hi:
        return True, 0.0
    if lo > m:
        return False, (lo - m) / m * 100.0
    return False, (m - hi) / m * 100.0


# ---------------------------------------------------------------------------
# Touch history: which touch number is this since price crossed the MA?
# ---------------------------------------------------------------------------

@dataclass
class TouchHistory:
    """Per-bar arrays describing the price's relationship with one moving average.

    A *run* starts when the close crosses to the other side of the MA. Inside a run,
    a bar "touches" when it reaches the MA. A touch only counts as a new, numbered
    touch once price has spent at least `min_bars_away` bars clear of the MA, so a
    stock that sits on the MA for several bars is one touch, and bars still hugging
    the MA right after a cross are not counted.
    """
    gap: np.ndarray          # % distance between the bar and the MA (0 if touching)
    touch: np.ndarray        # bar reached the MA
    cross: np.ndarray        # close crossed to the other side on this bar
    new_touch: np.ndarray    # bar started a new numbered touch
    count: np.ndarray        # numbered touches in the current run, after this bar
    side: np.ndarray         # +1 close above MA, -1 below, 0 unknown
    run_start: np.ndarray    # index of the bar where the current run started
    away: np.ndarray         # consecutive bars clear of the MA, after this bar
    first_valid: int         # first bar with an MA value
    clean: np.ndarray        # on a touch bar: consecutive clear bars just before it


def touch_history(lows, highs, closes, ma, basis: str, tol: float, min_away: int) -> TouchHistory:
    n = len(ma)
    gap = np.full(n, np.nan)
    touch = np.zeros(n, bool)
    cross = np.zeros(n, bool)
    new_touch = np.zeros(n, bool)
    count = np.zeros(n, int)
    side_arr = np.zeros(n, int)
    run_start = np.full(n, -1)
    away = np.zeros(n, int)
    clean = np.zeros(n, int)
    min_away = max(1, int(min_away))

    side = 0
    cnt = 0
    streak = 0
    start = -1
    first_valid = -1
    for i in range(n):
        m = ma[i]
        if not np.isfinite(m) or m <= 0:
            continue
        if first_valid < 0:
            first_valid = i
        c = closes[i]
        if basis == "close":
            g = abs(c - m) / m * 100.0
            t = g <= tol
        else:
            t, g = _bar_gap(lows[i], highs[i], m)
        gap[i] = g
        touch[i] = t
        s = 1 if c > m else (-1 if c < m else (side or 1))

        if side == 0:                      # first bar with an MA value
            side, start, cnt = s, i, 0
            streak = 0 if t else 1
        elif s != side:                    # close crossed the MA: a new run begins
            cross[i] = True
            side, start, cnt, streak = s, i, 0, 0
        elif t:                            # back at the MA
            clean[i] = streak
            if streak >= min_away:
                cnt += 1
                new_touch[i] = True
            streak = 0
        else:                              # clear of the MA
            streak += 1
        side_arr[i] = side
        run_start[i] = start
        count[i] = cnt
        away[i] = streak
    return TouchHistory(gap, touch, cross, new_touch, count, side_arr, run_start, away, first_valid, clean)


def describe_bar(h: TouchHistory, i: int, status: str, min_away: int) -> dict:
    """Label a qualifying bar: which touch it is, and which side price came from."""
    side = int(h.side[i])
    start = int(h.run_start[i])
    out = {
        "touch_number": 0, "first": False, "touch_index": 0,
        "approach": "From above" if side > 0 else "From below",
        "bars_on_side": max(0, i - start),
        "run_start": start,
        "history_limited": start == h.first_valid,
        "clean_bars": 0,
    }
    if status == "Crossed":
        out["event"] = "Crossed above" if side > 0 else "Crossed below"
        out["approach"] = "From below" if side > 0 else "From above"
        prev_start = int(h.run_start[i - 1]) if i > 0 and h.run_start[i - 1] >= 0 else start
        out["bars_on_side"] = max(0, i - prev_start)
        out["history_limited"] = prev_start == h.first_valid
        return out
    n = int(h.count[i])
    if status == "Touched":
        out["clean_bars"] = int(h.clean[i])
        if n == 0:
            out["event"] = "Retest after cross"
        else:
            out["event"] = f"{ordinal(n)} touch"
            out["touch_number"] = n
            out["touch_index"] = n
            out["first"] = n == 1
        return out
    # Near: price is close to the MA but has not reached it.
    if int(h.away[i]) >= min_away:
        nxt = n + 1
        out["event"] = f"Approaching {ordinal(nxt)} touch"
        out["touch_number"] = 0
        out["first"] = nxt == 1
        out["next_touch"] = nxt
        out["touch_index"] = nxt
        out["clean_bars"] = int(h.away[i])
    elif n == 0:
        out["event"] = "Near, just crossed"
    else:
        out["event"] = f"Near, after {ordinal(n)} touch"
    return out


# ---------------------------------------------------------------------------
# Stock metrics for filtering
# ---------------------------------------------------------------------------

ADR_DAYS = 20
SLOPE_BARS = 5
TREND_MA = 200


def daily_metrics(daily: pd.DataFrame | None) -> dict:
    """ADR %, average $ volume and recent-volume ratio from *daily* bars."""
    out = {"adr_pct": float("nan"), "dollar_volume": float("nan"), "vol_ratio": float("nan")}
    d = clean_frame(daily) if daily is not None else pd.DataFrame()
    if len(d) < 2:
        return out
    tail = d.tail(ADR_DAYS)
    lows = tail["Low"].replace(0, np.nan)
    out["adr_pct"] = float(((tail["High"] / lows - 1.0) * 100.0).mean())
    if d["Volume"].notna().any():
        out["dollar_volume"] = float((tail["Close"] * tail["Volume"]).mean())
        vol = d["Volume"].astype(float)
        if len(vol) >= 20:
            recent = vol.tail(5).mean()
            prior = vol.iloc[:-5].tail(50).mean()
            if prior and np.isfinite(prior):
                out["vol_ratio"] = float(recent / prior)
    return out


def rs_score(df: pd.DataFrame, timeframe: str) -> float:
    """IBD-style weighted return: 40% last 3 months + 20% each for 6, 9 and 12 months."""
    d = clean_frame(df)
    per_year = PER_YEAR.get(timeframe, 252)
    closes = d["Close"].to_numpy(dtype=float) if len(d) else np.array([])
    q = per_year // 4
    if len(closes) <= q:
        return float("nan")
    weights = [(q, 0.4), (2 * q, 0.2), (3 * q, 0.2), (4 * q, 0.2)]
    total, wsum = 0.0, 0.0
    for bars, w in weights:
        if len(closes) > bars and closes[-1 - bars] > 0:
            total += w * (closes[-1] / closes[-1 - bars] - 1.0)
            wsum += w
    return total / wsum * 100.0 if wsum else float("nan")


def rank_percentiles(scores: dict[str, float]) -> dict[str, int]:
    """Map each score to a 1-99 percentile rank among the valid scores."""
    valid = {k: v for k, v in scores.items() if np.isfinite(v)}
    if not valid:
        return {}
    ser = pd.Series(valid)
    if len(ser) == 1:
        return {ser.index[0]: 50}
    pct = ser.rank(pct=True, method="average")
    lo, hi = pct.min(), pct.max()
    scaled = 1 + (pct - lo) / (hi - lo) * 98 if hi > lo else pct * 0 + 50
    return {k: int(round(v)) for k, v in scaled.items()}


def scan_symbol(ticker: str, df: pd.DataFrame, cfg: ScanConfig,
                daily: pd.DataFrame | None = None) -> list[Hit]:
    """Return one Hit per enabled MA the stock touched or came close to.

    `daily` is daily data for ADR / $ volume when the scan timeframe is weekly or
    monthly; on the daily timeframe `df` itself is used.
    """
    df = clean_frame(df)
    if len(df) < 2:
        return []

    closes = df["Close"].to_numpy(dtype=float)
    last_close = float(closes[-1])
    prev_close = float(closes[-2])
    change_pct = (last_close / prev_close - 1.0) * 100.0 if prev_close else 0.0
    # Average volume per trading day over roughly the last 50 days, whatever the bar size.
    per_bar = DAYS_PER_BAR.get(cfg.timeframe, 1)
    lookback_bars = max(2, int(round(50 / per_bar)))
    avg_volume = (float(df["Volume"].tail(lookback_bars).mean()) / per_bar
                  if df["Volume"].notna().any() else float("nan"))

    if last_close < cfg.min_price:
        return []
    if cfg.min_avg_volume > 0 and not (avg_volume >= cfg.min_avg_volume):
        return []

    n = clamp_lookback(cfg.lookback_days)
    tol = max(0.0, float(cfg.tolerance_pct))
    # With closes only, a close within the tolerance is the touch, and within twice
    # the tolerance counts as near.
    near_tol = tol * 2 if cfg.price_basis == "close" else tol
    min_away = max(1, int(cfg.min_bars_away))
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    dates = df.index

    # Stock-level metrics (shared by every MA row of this stock). Intraday scans
    # measure the 52-week high and relative strength on daily bars.
    intraday = cfg.timeframe in INTRADAY
    metrics = daily_metrics(daily if (intraday or cfg.timeframe != "1d") else df)
    if intraday and daily is None:
        ref, ref_tf = None, "1d"
    else:
        ref, ref_tf = (clean_frame(daily) if intraday else df), ("1d" if intraday else cfg.timeframe)
    if ref is not None and len(ref):
        ref_highs = ref["High"].to_numpy(dtype=float)
        high_52w = float(np.nanmax(ref_highs[-PER_YEAR.get(ref_tf, 252):]))
        metrics["off_high_pct"] = (high_52w - last_close) / high_52w * 100.0 if high_52w > 0 else float("nan")
        metrics["rs_score"] = rs_score(ref, ref_tf)
    else:
        metrics["off_high_pct"] = float("nan")
        metrics["rs_score"] = float("nan")
    above_trend = 0
    if len(df) >= TREND_MA:
        trend_ma = float(df["Close"].tail(TREND_MA).mean())
        above_trend = 1 if last_close > trend_ma else -1
    ma_cache = {spec.label: compute_ma(df, spec.ma_type, spec.period).to_numpy(dtype=float)
                for spec in cfg.enabled_mas() if 1 <= spec.period <= len(df)}
    stacked = ""
    ordered = sorted((s for s in cfg.enabled_mas() if s.label in ma_cache), key=lambda s: s.period)
    last_vals = [ma_cache[s.label][-1] for s in ordered]
    if len(last_vals) >= 2 and all(np.isfinite(last_vals)):
        if all(a > b for a, b in zip(last_vals, last_vals[1:])):
            stacked = "up"
        elif all(a < b for a, b in zip(last_vals, last_vals[1:])):
            stacked = "down"

    adr_price = last_close * metrics["adr_pct"] / 100.0 if metrics["adr_pct"] > 0 else float("nan")

    hits: list[Hit] = []
    for spec in cfg.enabled_mas():
        if spec.label not in ma_cache:
            continue
        ma = ma_cache[spec.label]
        ma_last = ma[-1]
        if not np.isfinite(ma_last) or ma_last <= 0:
            continue

        side = "Above" if last_close >= ma_last else "Below"
        if cfg.side == "above" and side != "Above":
            continue
        if cfg.side == "below" and side != "Below":
            continue

        hist = touch_history(lows, highs, closes, ma, cfg.price_basis, tol, min_away)

        best_gap = float("inf")
        # Newest bar that actually touched/crossed, and newest bar that was only near.
        recent_touch: tuple[int, str] | None = None
        recent_near: tuple[int, str] | None = None
        count = 0
        for days_ago in range(min(n, len(df))):
            i = len(df) - 1 - days_ago
            if not np.isfinite(hist.gap[i]):
                continue
            gap = float(hist.gap[i])
            if hist.cross[i]:
                status, gap = "Crossed", 0.0
            elif hist.touch[i]:
                status = "Touched"
            elif gap <= near_tol:
                status = "Near"
            else:
                best_gap = min(best_gap, gap)
                continue
            best_gap = min(best_gap, gap)
            count += 1
            if status == "Near":
                if recent_near is None:
                    recent_near = (days_ago, status)
            elif recent_touch is None:
                recent_touch = (days_ago, status)

        # A real touch inside the window outranks a later near-miss.
        recent = recent_touch or recent_near
        if recent is None:
            continue
        days_ago, status = recent
        i = len(df) - 1 - days_ago
        info = describe_bar(hist, i, status, min_away)

        # Is price heading toward the MA or away from it over the last few bars?
        dist = np.abs(closes - ma) / ma
        k = min(3, len(df) - 1)
        heading = "Toward MA" if np.isfinite(dist[-1 - k]) and dist[-1] < dist[-1 - k] else "Away from MA"

        rs = info["run_start"]
        hits.append(Hit(
            ticker=ticker,
            ma_label=spec.label,
            ma_type=spec.ma_type,
            period=spec.period,
            status=status,
            days_ago=days_ago,
            bar_date=pd.Timestamp(dates[i]),
            ma_value=float(ma_last),
            last_close=last_close,
            change_pct=change_pct,
            distance_pct=(last_close - ma_last) / ma_last * 100.0,
            closest_pct=best_gap,
            side=side,
            hits_in_window=count,
            avg_volume=avg_volume,
            timeframe=cfg.timeframe,
            event=info["event"],
            touch_number=info["touch_number"],
            first=info["first"],
            approach=info["approach"],
            bars_on_side=info["bars_on_side"],
            heading=heading,
            run_start=pd.Timestamp(dates[rs]) if rs >= 0 else None,
            history_limited=info["history_limited"],
            touch_index=info["touch_index"],
            clean_bars=info["clean_bars"],
            dist_adr=(abs(last_close - ma_last) / adr_price if adr_price == adr_price and adr_price > 0
                      else float("nan")),
            ma_slope_pct=(float(ma_last / ma[-1 - SLOPE_BARS] - 1.0) * 100.0
                          if len(ma) > SLOPE_BARS and np.isfinite(ma[-1 - SLOPE_BARS]) and ma[-1 - SLOPE_BARS] > 0
                          else float("nan")),
            above_trend_ma=above_trend,
            stacked=stacked,
            **metrics,
        ))
    return hits


def scan_universe(
    data: dict[str, pd.DataFrame],
    cfg: ScanConfig,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    daily: dict[str, pd.DataFrame] | None = None,
) -> list[Hit]:
    results: list[Hit] = []
    scores: dict[str, float] = {}
    items = list(data.items())
    for k, (ticker, df) in enumerate(items, 1):
        if cancelled and cancelled():
            break
        try:
            if cfg.timeframe in INTRADAY:
                scores[ticker] = rs_score((daily or {}).get(ticker), "1d")
            else:
                scores[ticker] = rs_score(df, cfg.timeframe)
            results.extend(scan_symbol(ticker, df, cfg, (daily or {}).get(ticker)))
        except Exception:  # one bad symbol should never stop the scan
            pass
        if progress and (k % 25 == 0 or k == len(items)):
            progress(k, len(items))
    # Relative-strength rank compares each stock with everything that was scanned.
    ranks = rank_percentiles(scores)
    for h in results:
        h.rs_rank = ranks.get(h.ticker, 0)
    # First touches and approaches first, then most recent, then closest.
    results.sort(key=lambda h: (not h.first, h.days_ago, h.closest_pct, h.ticker))
    return results


def hit_window_rows(df: pd.DataFrame, cfg: ScanConfig) -> Iterable[int]:
    """Row positions covered by the lookback window (for charting)."""
    n = clamp_lookback(cfg.lookback_days)
    return range(max(0, len(df) - n), len(df))
