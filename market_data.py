"""Daily price history: Yahoo Finance via yfinance, plus a synthetic demo feed."""
from __future__ import annotations

import time
from typing import Callable

import numpy as np
import pandas as pd

FIELDS = ["Open", "High", "Low", "Close", "Volume"]


BARS_PER_YEAR = {"1d": 252, "1wk": 52, "1mo": 12, "1h": 252 * 7, "4h": 252 * 2}
CALENDAR_DAYS_PER_BAR = {"1d": 365 / 252, "1wk": 7, "1mo": 30.44,
                         "1h": 365 / 252 / 7, "4h": 365 / 252 / 2}
EXTRA_CONTEXT_YEARS = 1   # extra history so touches since the last cross can be counted
# Hourly bars are only available from Yahoo for about the last 730 days.
INTRADAY_TIMEFRAMES = ("1h", "4h")
INTRADAY_MAX_DAYS = 720


def history_bars(max_ma_period: int, timeframe: str = "1d") -> int:
    """Bars to download: MA warm-up plus about a year of context for touch counting."""
    return int(max_ma_period * 1.5) + 15 + BARS_PER_YEAR.get(timeframe, 252) * EXTRA_CONTEXT_YEARS


def history_start(max_ma_period: int, timeframe: str = "1d", today: pd.Timestamp | None = None) -> str:
    """Start date (YYYY-MM-DD) for the download."""
    today = today or pd.Timestamp.today().normalize()
    days = history_bars(max_ma_period, timeframe) * CALENDAR_DAYS_PER_BAR.get(timeframe, 1.45) + 10
    floor = pd.Timestamp("1970-01-02")
    if timeframe in INTRADAY_TIMEFRAMES:
        floor = max(floor, today - pd.Timedelta(days=INTRADAY_MAX_DAYS))
    days = min(int(days), (today - floor).days)
    start = max(today - pd.Timedelta(days=days), floor)
    return start.strftime("%Y-%m-%d")


def split_download(raw: pd.DataFrame, tickers: list[str]) -> dict[str, pd.DataFrame]:
    """Turn yfinance's (possibly multi-level) download frame into one frame per ticker."""
    out: dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return out
    if isinstance(raw.columns, pd.MultiIndex):
        lvl0 = set(map(str, raw.columns.get_level_values(0)))
        ticker_level = 0 if any(t in lvl0 for t in tickers) else 1
        available = set(map(str, raw.columns.get_level_values(ticker_level)))
        for t in tickers:
            if t not in available:
                continue
            sub = raw.xs(t, axis=1, level=ticker_level)
            sub = sub[[c for c in FIELDS if c in sub.columns]].dropna(how="all")
            if not sub.empty and "Close" in sub:
                out[t] = sub
    else:  # single ticker, flat columns
        sub = raw[[c for c in FIELDS if c in raw.columns]].dropna(how="all")
        if not sub.empty and tickers:
            out[tickers[0]] = sub
    for t, df in out.items():
        idx = pd.to_datetime(df.index)
        if getattr(idx, "tz", None) is not None:
            idx = idx.tz_localize(None)
        df.index = idx
    return out


def resample_4h(df: pd.DataFrame) -> pd.DataFrame:
    """Build 4-hour bars from hourly bars, one set per trading day.

    A US session has seven hourly bars (9:30 to 15:30). The first four make the
    9:30-13:30 bar and the last three the 13:30-16:00 bar, the same split most
    charting platforms use.
    """
    if df.empty:
        return df
    idx = pd.DatetimeIndex(df.index)
    days = idx.strftime("%Y-%m-%d")
    pos = pd.Series(np.arange(len(df))).groupby(np.asarray(days)).cumcount().to_numpy()
    keys = [f"{d}|{p // 4}" for d, p in zip(days, pos)]
    spec = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    spec = {k: v for k, v in spec.items() if k in df.columns}
    grouped = df.groupby(keys, sort=False)
    out = grouped.agg(spec)
    starts = pd.Series(idx, index=keys).groupby(level=0, sort=False).first()
    out.index = pd.DatetimeIndex(starts.to_numpy())
    return out


def finish_bars(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Turn a download into the bars the scanner uses for this interval."""
    if interval == "4h":
        return resample_4h(df)
    if interval in INTRADAY_TIMEFRAMES:
        return df
    return merge_split_last_bar(df, interval)


def merge_split_last_bar(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Yahoo sometimes returns the in-progress week/month as two rows; merge them."""
    if interval == "1d" or interval in INTRADAY_TIMEFRAMES or len(df) < 2:
        return df
    freq = "W-FRI" if interval == "1wk" else "M"
    a, b = df.index[-2], df.index[-1]
    if pd.Timestamp(a).to_period(freq) != pd.Timestamp(b).to_period(freq):
        return df
    prev, last = df.iloc[-2], df.iloc[-1]
    merged = prev.copy()
    if "High" in df:
        merged["High"] = max(prev["High"], last["High"])
    if "Low" in df:
        merged["Low"] = min(prev["Low"], last["Low"])
    if "Close" in df:
        merged["Close"] = last["Close"]
    if "Volume" in df:
        merged["Volume"] = prev["Volume"] + last["Volume"]
    out = df.iloc[:-1].copy()
    out.iloc[-1] = merged
    return out


def download_history(
    tickers: list[str],
    start: str,
    interval: str = "1d",
    chunk_size: int = 100,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Download bars in chunks. Returns (frames, failed_tickers).

    Yahoo has no 4-hour bars, so 4h downloads hourly bars and builds 4-hour bars from them.
    """
    import yfinance as yf  # imported lazily: it is slow to import

    download_interval = "1h" if interval == "4h" else interval
    frames: dict[str, pd.DataFrame] = {}
    total = len(tickers)
    for offset in range(0, total, chunk_size):
        if cancelled and cancelled():
            break
        chunk = tickers[offset:offset + chunk_size]
        for attempt in range(3):
            try:
                raw = yf.download(
                    chunk, start=start, interval=download_interval, group_by="ticker",
                    auto_adjust=True, threads=True, progress=False,
                )
                for t, f in split_download(raw, chunk).items():
                    frames[t] = finish_bars(f, interval)
                break
            except Exception:
                time.sleep(2 * (attempt + 1))
        if progress:
            progress(min(offset + chunk_size, total), total)
    failed = [t for t in tickers if t not in frames]
    return frames, failed


# ---------------------------------------------------------------------------
# Demo data (no internet needed) - launch with:  python main.py --demo
# ---------------------------------------------------------------------------

DEMO_TICKERS = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "JPM", "V",
    "UNH", "XOM", "LLY", "MA", "HD", "PG", "COST", "JNJ", "ABBV", "WMT",
    "BAC", "KO", "PEP", "CRM", "ORCL", "AMD", "NFLX", "ADBE", "TMO", "CSCO",
]


DEMO_FREQ = {"1d": "B", "1wk": "W-FRI", "1mo": "MS", "1h": "h", "4h": "4h"}
DEMO_SCALE = {"1d": 1.0, "1wk": 2.2, "1mo": 4.5, "1h": 0.3, "4h": 0.6}   # bigger moves on bigger bars
DEMO_VOLUME_MULT = {"1d": 1, "1wk": 5, "1mo": 21, "1h": 0.15, "4h": 0.3}


def demo_history(tickers: list[str], bars: int = 600, seed: int = 7,
                 timeframe: str = "1d") -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    if timeframe in INTRADAY_TIMEFRAMES:
        bars = max(bars, 2400)   # enough hourly history for the long MAs to warm up
    end = pd.Timestamp.today().normalize()
    dates = pd.date_range(end=end, periods=bars, freq=DEMO_FREQ.get(timeframe, "B"))
    k = DEMO_SCALE.get(timeframe, 1.0)
    out = {}
    for t in tickers:
        drift = rng.normal(0.0004, 0.0006) * k * k
        vol = rng.uniform(0.012, 0.028) * k
        rets = rng.normal(drift, vol, bars)
        close = rng.uniform(40, 400) * np.exp(np.cumsum(rets))
        opn = close * (1 + rng.normal(0, vol / 3, bars))
        high = np.maximum(opn, close) * (1 + np.abs(rng.normal(0, vol / 2, bars)))
        low = np.minimum(opn, close) * (1 - np.abs(rng.normal(0, vol / 2, bars)))
        volume = rng.uniform(1e6, 3e7) * rng.lognormal(0, 0.3, bars) * DEMO_VOLUME_MULT.get(timeframe, 1)
        out[t] = pd.DataFrame(
            {"Open": opn, "High": high, "Low": low, "Close": close, "Volume": volume},
            index=dates,
        )
    return out
