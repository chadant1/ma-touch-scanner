import numpy as np
import pandas as pd
import pytest

from wolfe_app.market_data import planted_wave, split_download
from wolfe_app.wolfe import (APPROACHING, BEARISH, BULLISH, IN_ZONE, TURNING, Params, find_setups,
                   passes_liquidity, swing_points)

STAGES = {"approaching": APPROACHING, "zone": IN_ZONE, "turning": TURNING}


@pytest.mark.parametrize("bearish", [False, True])
@pytest.mark.parametrize("stage", list(STAGES))
@pytest.mark.parametrize("seed", range(5))
def test_finds_planted_wave(bearish, stage, seed):
    wanted = BEARISH if bearish else BULLISH
    found = [s for s in find_setups("X", planted_wave(bearish, stage, seed)) if s.direction == wanted]
    assert len(found) == 1
    setup = found[0]
    assert setup.status == STAGES[stage]
    prices = [p for _, p in setup.points]
    sign = -1 if bearish else 1
    p1, p2, p3, p4 = (sign * p for p in prices[:4])
    assert p3 < p1 < p4 < p2
    assert sign * setup.target > sign * setup.entry > sign * setup.stop
    assert setup.reward_risk > 0
    if stage == "approaching":
        assert len(prices) == 4 and setup.bars_since_5 is None
    else:
        assert len(prices) == 5 and sign * prices[4] < p3


def test_approaching_can_be_switched_off():
    assert not find_setups("X", planted_wave(stage="approaching"), Params(include_approaching=False))


def test_old_setup_that_already_ran_is_not_reported():
    df = planted_wave(stage="turning")
    rally = np.linspace(df["Close"].iloc[-1], 112, 15)[1:]
    extra = pd.DataFrame({"Open": rally, "High": rally + 0.35, "Low": rally - 0.35,
                          "Close": rally, "Volume": 1e6},
                         index=pd.bdate_range(df.index[-1], periods=len(rally) + 1)[1:])
    assert not [s for s in find_setups("X", pd.concat([df, extra])) if s.direction == BULLISH]


def test_breakdown_through_the_line_is_rejected():
    df = planted_wave(stage="turning")
    df.iloc[-3:, df.columns.get_indexer(["Open", "High", "Low", "Close"])] = 70.0
    assert not [s for s in find_setups("X", df) if s.direction == BULLISH]


def test_straight_trend_and_short_history_find_nothing():
    c = np.linspace(10, 100, 200)
    df = pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c, "Volume": 1e6},
                      index=pd.bdate_range("2025-01-01", periods=200))
    assert not find_setups("X", df)
    assert not find_setups("X", df.head(10))


def test_swing_points_alternate():
    df = planted_wave()
    kinds = [k for _, k in swing_points(df["High"].to_numpy(), df["Low"].to_numpy(), 5)]
    assert all(a != b for a, b in zip(kinds, kinds[1:]))


def test_liquidity_filter():
    df = planted_wave()
    assert passes_liquidity(df, 5, 100_000)
    assert not passes_liquidity(df, 500, 0)
    assert not passes_liquidity(df, 0, 1e9)


def test_split_download_multiindex():
    idx = pd.date_range("2026-01-01", periods=3, tz="America/New_York")
    cols = pd.MultiIndex.from_product([["AAA", "BBB"], ["Open", "High", "Low", "Close", "Volume"]])
    raw = pd.DataFrame(1.0, index=idx, columns=cols)
    raw["BBB"] = np.nan
    out = split_download(raw, ["AAA", "BBB"])
    assert list(out) == ["AAA"] and out["AAA"].index.tz is None


def path_chart(waypoints, start="2026-04-01", end="2026-12-09"):
    index = pd.bdate_range(start, end)
    xs = [index.searchsorted(pd.Timestamp("2026-" + d)) for d, _ in waypoints]
    close = np.interp(np.arange(len(index)), xs, [p for _, p in waypoints])
    opn = np.concatenate(([close[0]], close[:-1]))
    return pd.DataFrame({"Open": opn, "High": np.maximum(opn, close) + 1.5,
                         "Low": np.minimum(opn, close) - 1.5, "Close": close, "Volume": 3e6},
                        index=index)


# Capital One (COF) daily, traced by eye from a TradingView chart.
COF = [("04-01", 190), ("04-07", 176), ("04-24", 208), ("05-08", 190), ("05-14", 195),
       ("05-26", 182), ("06-02", 190), ("06-12", 177), ("06-19", 184), ("06-23", 176),
       ("07-02", 213), ("07-08", 199), ("07-15", 208), ("07-20", 193), ("07-30", 207),
       ("08-04", 204), ("08-17", 228), ("08-31", 211), ("09-08", 221), ("10-01", 190),
       ("10-12", 201), ("10-16", 194), ("10-23", 210), ("10-28", 201), ("11-04", 215),
       ("11-24", 178), ("12-01", 187), ("12-09", 173)]


def test_cof_in_wave_3_is_not_called_wave_5():
    """The August high starts the down move, so July's low cannot be point 1."""
    assert not [s for s in find_setups("COF", path_chart(COF)) if s.direction == BULLISH]


def test_cof_counts_from_the_first_low_once_wave_5_arrives():
    index = pd.bdate_range("2026-04-01", "2027-01-29")
    xs = [index.searchsorted(pd.Timestamp("2026-" + d)) for d, _ in COF]
    xs += [index.searchsorted(pd.Timestamp("2027-01-08")), len(index) - 1]
    close = np.interp(np.arange(len(index)), xs, [p for _, p in COF] + [194, 162])
    opn = np.concatenate(([close[0]], close[:-1]))
    df = pd.DataFrame({"Open": opn, "High": np.maximum(opn, close) + 1.5,
                       "Low": np.minimum(opn, close) - 1.5, "Close": close, "Volume": 3e6},
                      index=index)
    [setup] = [s for s in find_setups("COF", df) if s.direction == BULLISH]
    months = [pd.Timestamp(d).strftime("%b") for d in setup.dates]
    assert months == ["Oct", "Nov", "Dec", "Jan", "Jan"]
    assert pd.Timestamp(df.index[setup.start[0]]).strftime("%b") == "Aug"


@pytest.mark.parametrize("bearish", [False, True])
def test_point_1_must_follow_the_start_of_the_move(bearish):
    for stage in STAGES:
        df = planted_wave(bearish, stage)
        wanted = BEARISH if bearish else BULLISH
        [setup] = [s for s in find_setups("X", df) if s.direction == wanted]
        sign = -1 if bearish else 1
        assert setup.start[0] < setup.points[0][0]
        assert sign * setup.start[1] > sign * setup.points[1][1]
