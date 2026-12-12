"""Price history from Yahoo Finance (via yfinance), plus an offline demo feed."""
from __future__ import annotations

import time
from typing import Callable

import numpy as np
import pandas as pd

FIELDS = ["Open", "High", "Low", "Close", "Volume"]

# label -> (yfinance interval, how much history to request)
TIMEFRAMES = {
    "Daily": ("1d", "2y"),
    "Weekly": ("1wk", "10y"),
    "1 Hour": ("1h", "6mo"),
}


def split_download(raw: pd.DataFrame, tickers: list[str]) -> dict[str, pd.DataFrame]:
    """Turn yfinance's (possibly multi-level) download into one frame per ticker."""
    out: dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return out
    if isinstance(raw.columns, pd.MultiIndex):
        level0 = set(map(str, raw.columns.get_level_values(0)))
        ticker_level = 0 if any(t in level0 for t in tickers) else 1
        available = set(map(str, raw.columns.get_level_values(ticker_level)))
        frames = {t: raw.xs(t, axis=1, level=ticker_level) for t in tickers if t in available}
    else:
        frames = {tickers[0]: raw} if tickers else {}

    for ticker, frame in frames.items():
        frame = frame[[c for c in FIELDS if c in frame.columns]]
        if not {"High", "Low", "Close"} <= set(frame.columns):
            continue
        frame = frame.dropna(subset=["High", "Low", "Close"]).copy()
        if frame.empty:
            continue
        index = pd.to_datetime(frame.index)
        if getattr(index, "tz", None) is not None:
            index = index.tz_localize(None)
        frame.index = index
        out[ticker] = frame
    return out


def download_history(
    tickers: list[str],
    timeframe: str = "Daily",
    chunk_size: int = 100,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Download bars in chunks. Returns (frames, tickers_with_no_data)."""
    import yfinance as yf  # imported here because it is slow to import

    interval, period = TIMEFRAMES[timeframe]
    frames: dict[str, pd.DataFrame] = {}
    total = len(tickers)
    for offset in range(0, total, chunk_size):
        if cancelled and cancelled():
            break
        chunk = tickers[offset:offset + chunk_size]
        for attempt in range(3):
            try:
                raw = yf.download(chunk, period=period, interval=interval, group_by="ticker",
                                  auto_adjust=True, threads=True, progress=False)
                frames.update(split_download(raw, chunk))
                break
            except Exception:
                time.sleep(2 * (attempt + 1))
        if progress:
            progress(min(offset + chunk_size, total), total)
    return frames, [t for t in tickers if t not in frames]


# ---------------------------------------------------------------------------
# Demo data: made-up prices with a few planted Wolfe waves. No internet needed.
# ---------------------------------------------------------------------------

def planted_wave(bearish: bool = False, stage: str = "turning", seed: int = 1,
                 noise: float = 0.15) -> pd.DataFrame:
    """A synthetic chart ending in wave 5. stage: approaching | zone | turning."""
    rng = np.random.default_rng(seed)
    legs = [(0, 104.0), (30, 104.0), (12, 119.0), (18, 100.0), (14, 112.0), (16, 95.0), (14, 105.0)]
    legs += {
        "approaching": [(10, 95.8)],
        "zone": [(16, 89.0)],
        "turning": [(16, 89.0), (2, 91.8)],
    }[stage]
    path = [legs[0][1]]
    for bars, level in legs[1:]:
        path.extend(np.linspace(path[-1], level, bars + 1)[1:])
    close = np.array(path)
    close[:30] += rng.normal(0, 1.2, 30)  # choppy lead-in
    close += rng.normal(0, noise, len(close))
    if bearish:
        close = 200.0 - close
    opn = np.concatenate(([close[0]], close[:-1]))
    high = np.maximum(opn, close) + 0.35
    low = np.minimum(opn, close) - 0.35
    index = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=len(close))
    volume = rng.uniform(1e6, 5e6, len(close))
    return pd.DataFrame({"Open": opn, "High": high, "Low": low, "Close": close,
                         "Volume": volume}, index=index)


def demo_history() -> dict[str, pd.DataFrame]:
    return {
        "DEMO-BULL1": planted_wave(False, "turning", 1),
        "DEMO-BULL2": planted_wave(False, "zone", 2),
        "DEMO-BULL3": planted_wave(False, "approaching", 3),
        "DEMO-BEAR1": planted_wave(True, "turning", 4),
        "DEMO-BEAR2": planted_wave(True, "zone", 5),
        "DEMO-BEAR3": planted_wave(True, "approaching", 6),
    }
