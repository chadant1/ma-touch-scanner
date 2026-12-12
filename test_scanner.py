"""Unit tests (no internet needed):  python -m pytest -q"""
import numpy as np
import pandas as pd
import pytest

import market_data
import universe
from scanner import (MA_TYPES, MASpec, ScanConfig, compute_ma, ema, hma, scan_symbol,
                     scan_universe, sma, wma)


def frame(closes, highs=None, lows=None, volume=1_000_000):
    closes = np.asarray(closes, float)
    idx = pd.bdate_range("2025-01-01", periods=len(closes))
    return pd.DataFrame({
        "Open": closes,
        "High": closes if highs is None else np.asarray(highs, float),
        "Low": closes if lows is None else np.asarray(lows, float),
        "Close": closes,
        "Volume": np.full(len(closes), float(volume)),
    }, index=idx)


def cfg(period=5, ma_type="SMA", **kw):
    base = dict(mas=[MASpec(period, ma_type)], lookback_days=3, tolerance_pct=1.0,
                min_price=0, min_avg_volume=0)
    base.update(kw)
    return ScanConfig(**base)


# --- moving averages --------------------------------------------------------

def test_sma_matches_manual():
    s = pd.Series(np.arange(1, 11, dtype=float))
    assert sma(s, 3).iloc[-1] == pytest.approx((8 + 9 + 10) / 3)
    assert np.isnan(sma(s, 3).iloc[1])


def test_wma_matches_manual():
    s = pd.Series([1.0, 2.0, 3.0, 4.0])
    # newest gets weight 3: (2*1 + 3*2 + 4*3) / 6
    assert wma(s, 3).iloc[-1] == pytest.approx((2 * 1 + 3 * 2 + 4 * 3) / 6)
    assert np.isnan(wma(s, 3).iloc[1])


def test_ema_matches_recursive_definition():
    s = pd.Series(np.random.default_rng(1).normal(100, 2, 50))
    n = 10
    a = 2 / (n + 1)
    e = s.iloc[0]
    for v in s.iloc[1:]:
        e = a * v + (1 - a) * e
    assert ema(s, n).iloc[-1] == pytest.approx(e)


def test_constant_series_all_types_equal_price():
    df = frame([50.0] * 300)
    for t in MA_TYPES:
        assert compute_ma(df, t, 20).iloc[-1] == pytest.approx(50.0), t


def test_hma_tracks_trend_with_less_lag():
    df = frame(np.linspace(10, 110, 200))
    assert hma(df["Close"], 21).iloc[-1] > sma(df["Close"], 21).iloc[-1]


# --- touch detection --------------------------------------------------------

def test_intraday_wick_touch_today():
    closes = [100.0] * 30 + [110.0] * 5
    lows = list(closes)
    lows[-1] = 99.0          # today's low dips to/through the 30-bar SMA area
    df = frame(closes, lows=lows, highs=closes)
    hits = scan_symbol("TEST", df, cfg(period=30, tolerance_pct=0.0))
    assert len(hits) == 1
    h = hits[0]
    assert h.status == "Touched" and h.days_ago == 0 and h.side == "Above"


def test_near_within_tolerance():
    closes = [100.0] * 40 + [101.5]
    df = frame(closes)
    ma_last = sma(df["Close"], 20).iloc[-1]
    hits = scan_symbol("NEAR", df, cfg(period=20, tolerance_pct=2.0, lookback_days=1))
    assert hits and hits[0].status == "Near"
    assert hits[0].closest_pct == pytest.approx((101.5 - ma_last) / ma_last * 100)
    assert scan_symbol("NEAR", df, cfg(period=20, tolerance_pct=0.5, lookback_days=1)) == []


def test_touch_outranks_later_near_miss():
    closes = [100.0] * 40 + [101.5]   # touched yesterday (flat at the MA), near today
    hits = scan_symbol("T", frame(closes), cfg(period=20, tolerance_pct=2.0, lookback_days=3))
    assert hits[0].status == "Touched" and hits[0].days_ago == 1 and hits[0].hits_in_window == 3


def test_lookback_window_limits():
    # Touch happened 4 bars ago, then price ran away.
    closes = [100.0] * 40 + [100.0, 120, 125, 130, 135]
    df = frame(closes)
    assert scan_symbol("X", df, cfg(period=40, lookback_days=3, tolerance_pct=0.5)) == []
    hits = scan_symbol("X", df, cfg(period=40, lookback_days=5, tolerance_pct=0.5))
    assert hits and hits[0].days_ago == 4


def test_lookback_is_clamped_to_1_10():
    closes = [100.0] * 40 + [100.0] + [150.0] * 12
    df = frame(closes)
    assert scan_symbol("X", df, cfg(period=40, lookback_days=50, tolerance_pct=0.5)) == []


def test_side_filter():
    closes = [100.0] * 40 + [99.5]
    df = frame(closes)
    assert scan_symbol("B", df, cfg(period=20, side="above")) == []
    hits = scan_symbol("B", df, cfg(period=20, side="below"))
    assert hits and hits[0].side == "Below"


def test_close_basis_detects_cross():
    closes = [100.0] * 30 + [90.0] * 10 + [112.0]
    df = frame(closes, highs=np.array(closes) + 1, lows=np.array(closes) - 1)
    hits = scan_symbol("C", df, cfg(period=10, price_basis="close", tolerance_pct=0.1, lookback_days=1))
    assert hits and hits[0].status == "Crossed"


def test_min_price_and_volume_filters():
    df = frame([3.0] * 60)
    assert scan_symbol("P", df, cfg(period=10, min_price=5)) == []
    df = frame([50.0] * 60, volume=1000)
    assert scan_symbol("V", df, cfg(period=10, min_avg_volume=10_000)) == []


def test_not_enough_history_is_skipped():
    df = frame([100.0] * 50)
    assert scan_symbol("S", df, cfg(period=200)) == []


def test_multiple_mas_and_universe_sorting():
    closes = [100.0] * 250
    df = frame(closes)
    c = ScanConfig(mas=[MASpec(10, "EMA"), MASpec(21, "SMA"), MASpec(200, "SMA"), MASpec(50, "WMA", False)],
                   lookback_days=2, tolerance_pct=0.5, min_price=0, min_avg_volume=0)
    hits = scan_universe({"A": df, "B": frame([10.0] * 5)}, c)
    assert sorted(h.ma_label for h in hits) == ["EMA 10", "SMA 200", "SMA 21"]


def test_nan_rows_are_ignored():
    closes = [100.0] * 60
    df = frame(closes)
    df.iloc[10:15] = np.nan
    assert scan_symbol("N", df, cfg(period=20))


# --- data plumbing ----------------------------------------------------------

def test_split_download_multiindex_ticker_first():
    idx = pd.bdate_range("2025-01-01", periods=3)
    cols = pd.MultiIndex.from_product([["AAA", "BBB"], market_data.FIELDS])
    raw = pd.DataFrame(np.arange(30, dtype=float).reshape(3, 10), index=idx, columns=cols)
    raw.loc[:, ("BBB", slice(None))] = np.nan
    out = market_data.split_download(raw, ["AAA", "BBB"])
    assert list(out) == ["AAA"] and list(out["AAA"].columns) == market_data.FIELDS


def test_split_download_multiindex_field_first():
    idx = pd.bdate_range("2025-01-01", periods=3)
    cols = pd.MultiIndex.from_product([market_data.FIELDS, ["AAA", "BBB"]])
    raw = pd.DataFrame(np.ones((3, 10)), index=idx, columns=cols)
    out = market_data.split_download(raw, ["AAA", "BBB"])
    assert set(out) == {"AAA", "BBB"}


def test_history_start():
    today = pd.Timestamp("2026-12-01")
    d = lambda *a: (today - pd.Timestamp(market_data.history_start(*a, today=today))).days
    # 200-day MA: warm-up (~315 bars) + a year of context -> a bit over 2 years
    assert 800 < d(200, "1d") < 900
    assert 365 < d(21, "1d") < 500
    assert d(200, "1wk") > 300 * 7
    assert market_data.history_start(200, "1mo", today=today) < "2000-01-01"   # ~27 years
    assert market_data.history_start(5000, "1mo", today=today) == "1970-01-02"


def test_bars_ago_text():
    from scanner import bars_ago_text
    assert bars_ago_text(0, "1d") == "Today"
    assert bars_ago_text(0, "1wk") == "This week"
    assert bars_ago_text(3, "1wk") == "3w ago"
    assert bars_ago_text(2, "1mo") == "2mo ago"


def test_weekly_volume_is_reported_per_day():
    df = frame([50.0] * 60, volume=5_000_000)          # 5M shares per weekly bar
    hits = scan_symbol("W", df, cfg(period=10, timeframe="1wk", min_avg_volume=900_000))
    assert hits and hits[0].avg_volume == pytest.approx(1_000_000)
    assert hits[0].timeframe == "1wk"
    assert scan_symbol("W", df, cfg(period=10, timeframe="1wk", min_avg_volume=1_100_000)) == []


def test_merge_split_last_bar():
    idx = pd.to_datetime(["2026-10-01", "2026-11-01", "2026-11-20"])
    df = pd.DataFrame({"Open": [1, 2, 9], "High": [3, 4, 8], "Low": [0.5, 1.5, 1.0],
                       "Close": [2, 3, 7], "Volume": [10, 20, 5]}, index=idx, dtype=float)
    out = market_data.merge_split_last_bar(df, "1mo")
    assert len(out) == 2
    last = out.iloc[-1]
    assert (last["Open"], last["High"], last["Low"], last["Close"], last["Volume"]) == (2, 8, 1.0, 7, 25)
    assert len(market_data.merge_split_last_bar(df.iloc[:2], "1mo")) == 2
    assert len(market_data.merge_split_last_bar(df, "1d")) == 3


@pytest.mark.parametrize("tf", ["1d", "1wk", "1mo"])
def test_demo_data_every_timeframe(tf):
    data = market_data.demo_history(market_data.DEMO_TICKERS, timeframe=tf)
    hits = scan_universe(data, ScanConfig(timeframe=tf, lookback_days=5, tolerance_pct=2.0,
                                          min_price=0, min_avg_volume=0))
    assert hits and all(h.timeframe == tf for h in hits)


def test_symbols_and_custom_list():
    assert universe.yahoo_symbol("brk.b") == "BRK-B"
    got = [m.ticker for m in universe.parse_custom_tickers("aapl, $msft;  BRK.B\nAAPL bad!!")]
    assert got == ["AAPL", "MSFT", "BRK-B"]


def test_parse_wikipedia_style_table():
    rows = "".join(f"<tr><td>T{i:03d}</td><td>Co {i}</td><td>Tech</td></tr>" for i in range(500))
    html = ("<table><tr><th>Year</th><th>Close</th></tr><tr><td>1</td><td>2</td></tr></table>"
            f"<table><tr><th>Symbol</th><th>Security</th><th>GICS Sector</th></tr>{rows}</table>")
    members = universe.parse_html_tables(html, 450, 600)
    assert len(members) == 500 and members[0].name == "Co 0" and members[0].sector == "Tech"


def test_parse_ishares_csv():
    text = ('Fund Holdings as of,"Nov 20, 2026"\n\xa0\n'
            "Ticker,Name,Sector,Asset Class,Market Value,Weight (%)\n"
            + "".join(f"T{i},NAME {i},Tech,Equity,1,0.1\n" for i in range(30))
            + "USD,USD CASH,Cash,Cash,1,0.1\n")
    members = universe.parse_ishares_csv(text, 20)
    assert len(members) == 30 and all(m.ticker != "USD" for m in members)


def test_parse_nasdaq_json():
    payload = {"data": {"data": {"rows": [{"symbol": f"S{i}", "companyName": "X"} for i in range(100)]}}}
    assert len(universe.parse_nasdaq_json(payload, 90)) == 100


def test_cache_roundtrip(tmp_path):
    cache = universe.UniverseCache(tmp_path)
    cache.put("Dow Jones 30", [universe.Member("AAPL", "Apple", "Tech")])
    members, _ = universe.load_index("Dow Jones 30", cache)
    assert members[0].ticker == "AAPL"


def test_demo_data_scans():
    data = market_data.demo_history(market_data.DEMO_TICKERS)
    hits = scan_universe(data, ScanConfig(lookback_days=5, tolerance_pct=1.5, min_price=0, min_avg_volume=0))
    assert hits  # random walks always brush some MA within 5 days


def test_settings_roundtrip(tmp_path):
    from settings_store import AppSettings, load_settings, save_settings
    s = AppSettings()
    s.scan.lookback_days = 7
    s.scan.mas[1] = MASpec(21, "HMA", False)
    s.theme = "Midnight Blue"
    s.scan.timeframe = "1wk"
    save_settings(tmp_path / "s.json", s)
    t = load_settings(tmp_path / "s.json")
    assert t.scan.lookback_days == 7 and t.scan.mas[1].ma_type == "HMA" and not t.scan.mas[1].enabled
    assert t.theme == "Midnight Blue" and t.scan.timeframe == "1wk"
    assert load_settings(tmp_path / "missing.json").scan.lookback_days == 3


# --- first touch ------------------------------------------------------------

def touch_frame(path, ma_level=100.0, wick=0.5):
    """Bars whose close follows `path`; lows/highs are close -/+ wick. MA is flat at ma_level
    (use a 1-bar SMA of a constant column by passing ma explicitly to touch_history)."""
    closes = np.asarray(path, float)
    return closes - wick, closes + wick, closes


def hist_for(path, min_away=3, basis="range", tol=1.0, ma_level=100.0, wick=0.5):
    from scanner import touch_history
    lo, hi, c = touch_frame(path, ma_level, wick)
    ma = np.full(len(c), ma_level)
    return touch_history(lo, hi, c, ma, basis, tol, min_away)


def test_touch_numbering_after_cross():
    # below the MA, cross above, run away 4 bars, touch (1st), away 4, touch (2nd)
    path = [95, 95, 95, 101, 104, 105, 106, 107, 100.3, 103, 104, 105, 106, 100.2, 104]
    h = hist_for(path, min_away=3)
    assert h.cross[3]
    assert h.new_touch[8] and h.count[8] == 1
    assert h.new_touch[13] and h.count[13] == 2
    assert h.side[8] == 1


def test_sitting_on_the_ma_is_one_touch():
    path = [95, 95, 101, 104, 105, 106, 100.2, 100.3, 100.1, 104]
    h = hist_for(path, min_away=3)
    assert h.new_touch.sum() == 1 and h.count[-1] == 1


def test_touch_right_after_cross_is_not_numbered():
    path = [95, 95, 101, 100.4, 104, 105]       # hugs the MA one bar after crossing
    h = hist_for(path, min_away=3)
    assert h.touch[3] and not h.new_touch[3] and h.count[3] == 0


def test_cross_resets_count():
    path = [95, 101, 104, 105, 106, 100.3, 104, 105, 106, 96, 94, 93, 92, 99.8]
    h = hist_for(path, min_away=3)
    assert h.count[5] == 1
    assert h.cross[9] and h.count[9] == 0 and h.side[9] == -1
    assert h.new_touch[13] and h.count[13] == 1 and h.side[13] == -1   # 1st touch from below


def daily(path, wick=0.5):
    closes = np.asarray(path, float)
    return frame(closes, highs=closes + wick, lows=closes - wick)


def flat_ma_cfg(**kw):
    # A 1-bar SMA of a frame whose closes we control would track price; instead use a
    # long SMA over a long flat base so the MA stays ~100 during the test bars.
    base = dict(mas=[MASpec(200, "SMA")], lookback_days=1, tolerance_pct=1.0,
                min_price=0, min_avg_volume=0, min_bars_away=3)
    base.update(kw)
    return ScanConfig(**base)


BASE = [100.0] * 400   # long flat history keeps the 200 SMA at ~100


def test_scan_reports_first_touch_from_above():
    path = BASE + [95, 95, 95, 103, 105, 106, 107, 100.2]
    hits = scan_symbol("FT", daily(path), flat_ma_cfg())
    h = hits[0]
    assert h.status == "Touched" and h.touch_number == 1 and h.first
    assert h.event == "1st touch" and h.approach == "From above"
    assert h.is_first_touch and not h.history_limited


def test_scan_reports_approaching_first_touch_from_below():
    path = BASE + [105, 105, 98, 96, 95, 94, 98.0]     # crossed below, now creeping back up
    hits = scan_symbol("AP", daily(path, wick=0.3), flat_ma_cfg(tolerance_pct=2.5))
    h = hits[0]
    assert h.status == "Near" and h.event == "Approaching 1st touch"
    assert h.approach == "From below" and h.is_approaching_first
    assert h.heading == "Toward MA"


def test_scan_reports_second_touch():
    # (the 200 SMA has drifted up to ~100.17 by the end, so the last bar closes just above it)
    path = BASE + [95, 95, 103, 105, 106, 107, 100.4, 104, 105, 106, 107, 100.4]
    h = scan_symbol("ST", daily(path), flat_ma_cfg())[0]
    assert h.event == "2nd touch" and h.touch_number == 2 and not h.first


def test_scan_reports_cross_direction():
    path = BASE + [95, 94, 93, 92, 93, 103]
    h = scan_symbol("CR", daily(path, wick=0.2), flat_ma_cfg())[0]
    assert h.status == "Crossed" and h.event == "Crossed above" and h.approach == "From below"


def test_ordinal():
    from scanner import ordinal
    assert [ordinal(i) for i in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101)] == \
        ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "101st"]


# --- alerts -----------------------------------------------------------------

def test_alert_log_raises_each_first_touch_once(tmp_path):
    from alerts import AlertLog
    path = BASE + [95, 95, 95, 103, 105, 106, 107, 100.2]
    hits = scan_symbol("FT", daily(path), flat_ma_cfg())
    log = AlertLog(tmp_path / "alerts.json")
    new = log.process(hits)
    assert len(new) == 1 and new[0].kind == "first_touch" and new[0].approach == "From above"
    assert "1st touch of SMA 200 from above" in new[0].title
    assert log.process(hits) == []                      # same event, same run: no repeat
    assert AlertLog(tmp_path / "alerts.json").process(hits) == []   # survives a restart
    log.clear()
    assert log.alerts == [] and log.process(hits) == []  # clearing the view keeps memory


def test_approach_then_touch_gives_two_alerts(tmp_path):
    from alerts import AlertLog
    log = AlertLog(tmp_path / "a.json")
    approach = BASE + [95, 95, 95, 103, 105, 106, 107, 101.2]
    hits = scan_symbol("AT", daily(approach, wick=0.3), flat_ma_cfg(tolerance_pct=1.5))
    assert [a.kind for a in log.process(hits)] == ["approaching"]
    touch = approach + [100.2]
    hits = scan_symbol("AT", daily(touch, wick=0.3), flat_ma_cfg(tolerance_pct=1.5))
    assert [a.kind for a in log.process(hits)] == ["first_touch"]


def test_new_settings_roundtrip(tmp_path):
    from settings_store import AppSettings, load_settings, save_settings
    s = AppSettings()
    s.scan.min_bars_away = 8
    s.notify_mode = "first_touch"
    save_settings(tmp_path / "s.json", s)
    t = load_settings(tmp_path / "s.json")
    assert t.scan.min_bars_away == 8 and t.notify_mode == "first_touch"


# --- stock metrics + filters --------------------------------------------------

def test_adr_and_dollar_volume():
    from scanner import daily_metrics
    closes = np.full(60, 100.0)
    df = frame(closes, highs=closes * 1.05, lows=closes, volume=2_000_000)
    m = daily_metrics(df)
    assert m["adr_pct"] == pytest.approx(5.0)
    assert m["dollar_volume"] == pytest.approx(200_000_000)
    assert m["vol_ratio"] == pytest.approx(1.0)


def test_volume_dry_up_ratio():
    from scanner import daily_metrics
    df = frame(np.full(60, 50.0), volume=1_000_000)
    df.iloc[-5:, df.columns.get_loc("Volume")] = 500_000
    assert daily_metrics(df)["vol_ratio"] == pytest.approx(0.5)


def test_rs_rank_orders_stocks_by_strength():
    from scanner import rank_percentiles, rs_score
    up = frame(np.linspace(50, 100, 300))
    flat = frame(np.full(300, 75.0))
    down = frame(np.linspace(100, 50, 300))
    scores = {t: rs_score(d, "1d") for t, d in (("UP", up), ("FLAT", flat), ("DOWN", down))}
    assert scores["UP"] > scores["FLAT"] > scores["DOWN"]
    ranks = rank_percentiles(scores)
    assert ranks == {"UP": 99, "FLAT": 50, "DOWN": 1}


def test_hit_carries_metrics_and_trend():
    path = BASE + [95, 95, 95, 103, 105, 106, 107, 100.2]
    h = scan_symbol("M", daily(path), flat_ma_cfg())[0]
    assert h.adr_pct > 0 and h.dollar_volume > 0
    assert h.above_trend_ma == 1          # last close 100.2 vs 200 SMA ~100.08
    assert h.off_high_pct == pytest.approx((107.5 - 100.2) / 107.5 * 100)
    assert h.ma_slope_pct > 0             # 200 SMA rose slightly over the last 5 bars


def test_stock_filters():
    from filters import StockFilters, passes

    def sf(**kw):   # the older filters only, so the new first-touch defaults stay out of the way
        return StockFilters(**{"min_clean_bars": 0, "max_touch_number": 0, "trend": "any", **kw})
    path = BASE + [95, 95, 95, 103, 105, 106, 107, 100.2]
    h = scan_symbol("F", daily(path), flat_ma_cfg())[0]
    h.rs_rank, h.sector = 85, "Technology"
    assert passes(h, sf())
    assert passes(h, sf(min_adr=0.5, max_adr=5, min_rs=80, max_off_high=10,
                                  ma_slope="with_side", trend="above200", sector="Technology"))
    assert not passes(h, sf(min_adr=5))
    assert not passes(h, sf(min_rs=90))
    assert not passes(h, sf(max_price=50))
    assert not passes(h, sf(ma_slope="falling"))
    assert not passes(h, sf(trend="below200"))
    assert not passes(h, sf(sector="Energy"))
    assert not passes(h, sf(min_dollar_vol_m=1000))
    h.adr_pct = float("nan")
    assert not passes(h, sf(min_adr=1))    # unknown data never passes an active filter
    assert StockFilters(min_adr=3, trend="stacked_up").active_count() == 2
    assert StockFilters.from_dict({"min_adr": "4.5", "trend": "bogus"}).min_adr == 4.5
    assert StockFilters.from_dict({"trend": "bogus"}).trend == "any"


def test_weekly_scan_uses_daily_data_for_adr():
    from scanner import scan_universe
    weekly = market_data.demo_history(["AAA"], timeframe="1wk")
    d = market_data.demo_history(["AAA"], bars=120, timeframe="1d")
    cfg = ScanConfig(timeframe="1wk", lookback_days=10, tolerance_pct=5, min_price=0, min_avg_volume=0)
    with_daily = scan_universe(weekly, cfg, daily=d)
    without = scan_universe(weekly, cfg)
    assert with_daily and all(np.isfinite(h.adr_pct) for h in with_daily)
    assert all(np.isnan(h.adr_pct) for h in without)


# --- first-touch quality: clean bars, touch limit, distance in ADRs ----------

def test_touch_records_clean_bars_before_it():
    # cross above at idx3, four clear bars, then the touch at idx8
    path = [95, 95, 95, 101, 104, 105, 106, 107, 100.3]
    h = hist_for(path, min_away=3)
    assert h.new_touch[8] and h.clean[8] == 4


def test_hit_reports_touch_index_clean_bars_and_adr_distance():
    h = scan_symbol("F", daily(BASE + [95, 95, 95, 103, 105, 106, 107, 100.2]), flat_ma_cfg())[0]
    assert h.status == "Touched" and h.touch_index == 1 and h.first
    assert h.clean_bars == 3                      # 105, 106, 107 clear before the touch
    assert np.isfinite(h.dist_adr) and h.dist_adr >= 0


def test_second_touch_has_touch_index_two():
    from scanner import scan_symbol as scan
    path = BASE + [95, 95, 95, 103, 105, 106, 107, 100.2, 104, 105, 106, 107, 100.3]
    h = scan("F", daily(path), flat_ma_cfg(lookback_days=1))[0]
    assert h.touch_index == 2 and h.touch_number == 2 and h.clean_bars == 4   # 104..107 clear


def test_first_touch_filters_exclude_whipsaws_and_later_touches():
    from filters import StockFilters, passes
    path = BASE + [95, 95, 95, 103, 105, 106, 107, 100.2]     # 1st touch after 3 clean bars
    h = scan_symbol("F", daily(path), flat_ma_cfg())[0]
    off = dict(trend="any", min_clean_bars=0, max_touch_number=0)
    assert passes(h, StockFilters(**off))
    assert passes(h, StockFilters(**{**off, "min_clean_bars": 3, "max_touch_number": 1}))
    assert not passes(h, StockFilters(**{**off, "min_clean_bars": 4}))     # too few clean bars
    h.touch_index = 2
    assert not passes(h, StockFilters(**{**off, "max_touch_number": 1}))   # a later touch
    h.touch_index = 0                                                      # crosses/retests
    assert not passes(h, StockFilters(**{**off, "max_touch_number": 1}))
    assert passes(h, StockFilters(**off))                                  # touch limit off


def test_with_side_trend_needs_stack_in_direction_of_touch():
    from filters import StockFilters, passes
    h = scan_symbol("F", daily(BASE + [95, 95, 95, 103, 105, 106, 107, 100.2]), flat_ma_cfg())[0]
    h.stacked = "up"
    assert h.approach == "From above"
    assert passes(h, StockFilters(trend="with_side", min_clean_bars=0, max_touch_number=0))
    h.stacked = "down"
    assert not passes(h, StockFilters(trend="with_side", min_clean_bars=0, max_touch_number=0))
    h.approach, h.stacked = "From below", "down"
    assert passes(h, StockFilters(trend="with_side", min_clean_bars=0, max_touch_number=0))


def test_max_distance_in_adrs_filter():
    from filters import StockFilters, passes
    h = scan_symbol("F", daily(BASE + [95, 95, 95, 103, 105, 106, 107, 100.2]), flat_ma_cfg())[0]
    off = dict(trend="any", min_clean_bars=0, max_touch_number=0)
    h.dist_adr = 0.5
    assert passes(h, StockFilters(**{**off, "max_dist_adr": 1.0}))
    h.dist_adr = 2.0
    assert not passes(h, StockFilters(**{**off, "max_dist_adr": 1.0}))
    h.dist_adr = float("nan")
    assert not passes(h, StockFilters(**{**off, "max_dist_adr": 1.0}))


def test_first_touch_defaults_and_old_settings_load():
    from filters import StockFilters
    d = StockFilters()
    assert d.trend == "with_side" and d.min_clean_bars == 10 and d.max_touch_number == 1
    # settings saved before this version keep their own values; missing keys get the new defaults
    old = StockFilters.from_dict({"min_adr": 3.0, "trend": "any"})
    assert old.trend == "any" and old.min_adr == 3.0 and old.max_touch_number == 1


# --- 1-hour and 4-hour timeframes --------------------------------------------

def hourly_index(days):
    """Regular US session hourly bars (9:30 to 15:30) for `days` consecutive weekdays."""
    stamps = []
    for d in pd.bdate_range("2026-03-02", periods=days):
        stamps += [d + pd.Timedelta(hours=9, minutes=30) + pd.Timedelta(hours=h) for h in range(7)]
    return pd.DatetimeIndex(stamps)


def test_resample_4h_splits_each_session_into_two_bars():
    from market_data import resample_4h
    idx = hourly_index(2)
    closes = np.arange(1, len(idx) + 1, dtype=float)
    df = pd.DataFrame({"Open": closes, "High": closes + 0.5, "Low": closes - 0.5,
                       "Close": closes, "Volume": np.full(len(idx), 10.0)}, index=idx)
    out = resample_4h(df)
    assert len(out) == 4                                    # two bars per session
    first = out.iloc[0]
    assert out.index[0] == idx[0] and out.index[1] == idx[4]   # 9:30 and 13:30 starts
    assert first["Open"] == 1 and first["Close"] == 4          # first four hourly bars
    assert first["High"] == 4.5 and first["Low"] == 0.5 and first["Volume"] == 40
    assert out.iloc[1]["Close"] == 7 and out.iloc[1]["Volume"] == 30   # 13:30-16:00 has 3 bars
    assert out.iloc[2]["Open"] == 8                              # next session starts fresh


def test_intraday_history_start_stays_inside_yahoo_limit():
    from market_data import history_start
    today = pd.Timestamp("2026-12-11")
    for tf in ("1h", "4h"):
        start = pd.Timestamp(history_start(200, tf, today=today))
        assert (today - start).days <= 720
    assert history_start(200, "1d", today=today) < history_start(200, "1h", today=today)


def test_intraday_labels():
    from scanner import bar_label, bars_ago_text, TIMEFRAMES
    assert bars_ago_text(0, "1h") == "Latest bar" and bars_ago_text(3, "4h") == "3 bars ago"
    assert bars_ago_text(0, "1d") == "Today"                  # daily labels unchanged
    assert TIMEFRAMES["1h"] == "1 hour" and TIMEFRAMES["4h"] == "4 hour"
    ts = pd.Timestamp("2026-12-11 13:30")
    assert bar_label(ts, "4h") == "2026-12-11 13:30" and bar_label(ts, "1d") == "2026-12-11"


def test_scan_runs_on_hourly_and_four_hour_bars():
    from scanner import scan_universe
    from filters import StockFilters, passes
    for tf in ("1h", "4h"):
        data = market_data.demo_history(["AAA", "BBB", "CCC"], timeframe=tf)
        daily = market_data.demo_history(["AAA", "BBB", "CCC"], bars=130, timeframe="1d")
        cfg = ScanConfig(timeframe=tf, lookback_days=10, tolerance_pct=2, min_price=0, min_avg_volume=0)
        hits = scan_universe(data, cfg, daily=daily)
        assert all(h.timeframe == tf for h in hits)
        assert all(np.isfinite(h.adr_pct) for h in hits)      # ADR comes from the daily bars
        assert all(np.isfinite(h.rs_score) for h in hits)     # RS uses daily history
        assert all(h.avg_volume > 0 for h in hits)
        assert isinstance(passes(hits[0], StockFilters()), bool) if hits else True


def test_intraday_scan_without_daily_bars_does_not_crash():
    from scanner import scan_universe
    data = market_data.demo_history(["AAA"], timeframe="1h")
    hits = scan_universe(data, ScanConfig(timeframe="1h", lookback_days=10, tolerance_pct=2,
                                          min_price=0, min_avg_volume=0))
    assert all(np.isnan(h.adr_pct) for h in hits)
