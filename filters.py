"""Stock filters that apply instantly to scan results (no re-scan needed).

The same rules decide which results are shown and which stocks can raise alerts,
so you are only alerted about stocks that pass your filters.
A value of 0 (or "any") means the filter is off.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields

from scanner import Hit

SLOPE_CHOICES = {
    "any": "Any",
    "rising": "Rising",
    "falling": "Falling",
    "with_side": "With the trend (rising if from above, falling if from below)",
}
TREND_CHOICES = {
    "any": "Any",
    "above200": "Above its 200 SMA",
    "below200": "Below its 200 SMA",
    "stacked_up": "MAs stacked up (short > long)",
    "stacked_down": "MAs stacked down (short < long)",
    "with_side": "MAs stacked with the touch (up if from above, down if from below)",
}


@dataclass
class StockFilters:
    min_adr: float = 0.0           # %, 0 = off
    max_adr: float = 0.0           # %, 0 = off
    min_dollar_vol_m: float = 0.0  # average daily $ volume, millions
    max_price: float = 0.0         # $, 0 = off
    max_off_high: float = 0.0      # max % below the 52-week high, 0 = off
    min_rs: int = 0                # RS rank 1-99, 0 = off
    max_vol_ratio: float = 0.0     # recent 5-day volume / 50-day average, 0 = off
    ma_slope: str = "any"          # see SLOPE_CHOICES
    trend: str = "with_side"       # see TREND_CHOICES
    sector: str = ""               # "" = all sectors
    # First-touch filters (new defaults: first touch from above or below in a trend)
    min_clean_bars: int = 10       # clear bars on this side before the touch, 0 = off
    max_touch_number: int = 1      # 1 = first touch only, 0 = off
    max_dist_adr: float = 0.0      # distance from the MA in average daily ranges, 0 = off

    @classmethod
    def from_dict(cls, d: dict | None) -> "StockFilters":
        f = cls()
        for fld in fields(cls):
            if d and fld.name in d:
                try:
                    setattr(f, fld.name, type(getattr(f, fld.name))(d[fld.name]))
                except Exception:
                    pass
        if f.ma_slope not in SLOPE_CHOICES:
            f.ma_slope = "any"
        if f.trend not in TREND_CHOICES:
            f.trend = "any"
        return f

    def to_dict(self) -> dict:
        return asdict(self)

    def active_count(self) -> int:
        default = StockFilters()
        return sum(getattr(self, f.name) != getattr(default, f.name) for f in fields(self))


def _missing(v: float) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def passes(h: Hit, f: StockFilters) -> bool:
    """True if this result passes every active stock filter.

    A stock without the data for an active filter (for example not enough history
    for a 52-week high) is filtered out, so the results only show stocks that are
    known to qualify.
    """
    if f.min_adr > 0 and (_missing(h.adr_pct) or h.adr_pct < f.min_adr):
        return False
    if f.max_adr > 0 and (_missing(h.adr_pct) or h.adr_pct > f.max_adr):
        return False
    if f.min_dollar_vol_m > 0 and (_missing(h.dollar_volume) or h.dollar_volume < f.min_dollar_vol_m * 1e6):
        return False
    if f.max_price > 0 and h.last_close > f.max_price:
        return False
    if f.max_off_high > 0 and (_missing(h.off_high_pct) or h.off_high_pct > f.max_off_high):
        return False
    if f.min_rs > 0 and h.rs_rank < f.min_rs:
        return False
    if f.max_vol_ratio > 0 and (_missing(h.vol_ratio) or h.vol_ratio > f.max_vol_ratio):
        return False
    if f.ma_slope != "any":
        if _missing(h.ma_slope_pct):
            return False
        rising = h.ma_slope_pct > 0
        if f.ma_slope == "rising" and not rising:
            return False
        if f.ma_slope == "falling" and rising:
            return False
        # Support test from above wants a rising MA; resistance test from below a falling one.
        if f.ma_slope == "with_side" and rising != (h.approach == "From above"):
            return False
    if f.trend == "above200" and h.above_trend_ma != 1:
        return False
    if f.trend == "below200" and h.above_trend_ma != -1:
        return False
    if f.trend == "stacked_up" and h.stacked != "up":
        return False
    if f.trend == "stacked_down" and h.stacked != "down":
        return False
    if f.trend == "with_side":
        # Pullbacks to support need MAs stacked up; rallies into resistance need them stacked down.
        if h.stacked != ("up" if h.approach == "From above" else "down"):
            return False
    if f.min_clean_bars > 0 and h.clean_bars < f.min_clean_bars:
        return False
    if f.max_touch_number > 0 and (h.touch_index == 0 or h.touch_index > f.max_touch_number):
        return False
    if f.max_dist_adr > 0 and (_missing(h.dist_adr) or h.dist_adr > f.max_dist_adr):
        return False
    if f.sector and h.sector != f.sector:
        return False
    return True
