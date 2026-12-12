# MA Touch Scanner

A Windows desktop app (also runs on macOS and Linux) that scans the major US stock indexes and shows which stocks have recently **touched or come close to a key moving average**: the 10, 21, 50, 100 and 200 by default. It flags the **first touch** of an MA since price crossed it, says whether price is coming **from above or below**, and alerts you as a stock approaches that first touch and when it happens.

![MA Touch Scanner in dark mode](screenshot.png)

## Features

- **Indexes:** S&P 500, Nasdaq-100, Dow Jones 30, S&P MidCap 400, S&P SmallCap 600, Russell 1000, Russell 2000, plus your own watchlist. Pick any combination.
- **Five moving averages, each fully adjustable.** Turn each one on or off, change its length (2–500), and choose its type:
  - **SMA**: simple
  - **EMA**: exponential
  - **WMA**: linearly weighted
  - **HMA**: Hull
  - **VWMA**: volume-weighted
  - **DEMA**: double exponential
  - **TEMA**: triple exponential

  "Set all to" switches every MA type in one click.
- **Timeframe: 1 hour, 4 hour, Daily, Weekly or Monthly bars.** The moving averages, look-back and chart all follow it. 4-hour bars are built from hourly bars, split as 9:30–13:30 and 13:30–16:00 each trading day. Yahoo keeps hourly data for about 730 days, so intraday scans use roughly the last two years. The 52-week high, relative strength and ADR use daily bars on intraday scans. For example, Weekly + SMA 200 is the 200-week moving average, and a 3-bar look-back means the last 3 weeks.
- **Look-back of 1–10 bars** (days, weeks or months). 1 = the latest bar only (today, this week or this month).
- **"Close within" tolerance.** A bar within X % of the MA counts as *near*. A bar whose high–low range crosses the MA counts as *touched*.
- **Compare using** intraday highs/lows (wicks) or closing prices only. In close-only mode, a close that crosses the MA is shown as *Crossed*.
- **Price now** filter: any side, above the MA (support tests / pullbacks), or below it (resistance tests).
- **Wolfe Waves tab:** the Wolfe Wave Scanner (stocks in the 5th wave of a Wolfe wave) runs inside the program, in its own tab. Its code lives in `wolfe_app/`, and the tab builds the first time you open it.
- **Companion apps as tabs:** the Cyclicals vs Defensives and Swing Screener sites open in their own tabs. Each loads its live GitHub Pages site the first time you open the tab, so it needs internet and shows its latest nightly data.
- **Minimum price and minimum average daily volume** filters to skip illiquid names. Volume is converted to shares per day on every timeframe, so one setting works for all three.
- **First-touch tracking:** each result says which touch it is since price last crossed the MA ("1st touch", "2nd touch", "Approaching 1st touch", "Crossed above"), and whether price is coming **from above** (pulling back to support) or **from below** (rallying into resistance). First touches are highlighted, listed first, and numbered on the chart. See [How first touches are counted](#how-first-touches-are-counted).
- **Alerts tab and notifications:** an alert is logged (and a desktop notification shown) when a stock is **approaching its first touch** of an MA and again when the **first touch happens**, once per stock and MA each time price crosses. The log is kept between sessions; double-click an alert to open its chart.
- **Stock filters that apply instantly** (no re-scan), and also decide which stocks can raise alerts. See [Stock filters](#stock-filters).
- **Results table:** sort and filter by ticker, company, sector, MA, event (e.g. "1st touch only") or direction (from above / from below). Right-click the column headers to show or hide columns. Right-click a row to open it on TradingView, Yahoo Finance or Finviz, or to copy tickers. Double-click opens TradingView. You can export the table to CSV.
- **Chart panel:** candlesticks with every enabled MA, the matched MA drawn thicker, and the look-back window shaded.
- **Themes:** Dark, Midnight Blue, Night Shift (warm, low blue light), OLED Black, High Contrast, Light and Solarized Light. Text size is adjustable from 8 to 18 pt.
- **Auto-scan:** every 15 min – 4 h, optionally only while the US market is open. Choose whether notifications cover first touches + approaches (default), first touches only, or every new hit. Rows that are new since the last scan are starred ★.
- All settings are remembered between sessions.

## Install on Windows

1. Open the repo's **Releases** page (or the **Actions** tab → latest **Build desktop app** run → **Artifacts** → `MA-Touch-Scanner-Windows`).
2. Download **`MA-Touch-Scanner-Setup-<version>.exe`** and run it. The app isn't code-signed, so if SmartScreen warns you, click *More info → Run anyway*.
3. The installer:
   - installs for your user account, so no admin password is needed;
   - adds a Start-menu entry and, if you leave the option ticked, a desktop shortcut;
   - can optionally start the app when you sign in, so auto-scan alerts keep running.
4. To update, run a newer setup file over the top. To uninstall, use **Settings → Apps → Installed apps → MA Touch Scanner**. Your settings and alert log are kept.

Prefer no installer? `MA-Touch-Scanner-Portable.exe` is the whole app in a single file.

**macOS / Linux:** `MA-Touch-Scanner-macOS.zip` (right-click the app → **Open** the first time) and `MA-Touch-Scanner-Linux` (`chmod +x` it, then run).

### Building a release

In GitHub, go to **Releases → Draft a new release**, create a tag such as `v1.1.0`, and publish it. GitHub Actions then builds the installer, the portable exe and the macOS/Linux builds, tests them, and attaches them to the release. You can also run **Build desktop app** from the Actions tab at any time to get the files as downloadable artifacts. Bump the number in `version.py` for each new release.

## Run from source

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python main.py            # live data
python main.py --demo     # offline demo with made-up prices
python -m pytest -q       # unit tests
```

Requires Python 3.10 or newer.

## How a "touch" is decided

For each stock and each enabled MA, the app checks the last *N* bars of the chosen timeframe (the look-back):

| Result | Rule (High / Low mode) |
|---|---|
| **Touched** | the bar's low ≤ MA ≤ the bar's high |
| **Near** | the closest edge of the bar is within *Close within %* of the MA |

The table shows the most recent qualifying bar. A real touch takes priority over a later near-miss.

With *Closing price only*, a close within the *Close within %* counts as a touch, and within twice that counts as near.

## How first touches are counted

A **run** starts every time the close crosses to the other side of the MA (shown as *Crossed above* / *Crossed below*, and as small triangles on the chart). Within a run:

- Price has to stay **clear of the MA for at least N bars** (the *Clear of MA before touch* setting, 5 by default) before coming back counts as a numbered touch. Bars still hugging the MA right after a cross are a *Retest after cross*, not a touch.
- The first return to the MA is the **1st touch**, the next one (after clearing the MA again for N bars) is the **2nd touch**, and so on. Several bars in a row sitting on the MA count as one touch.
- When price is within *Close within %* of the MA, hasn't reached it yet and the next touch would be the first, the event is **Approaching 1st touch**.
- **From above** means price was above the MA and is pulling back down to it (a support test). **From below** means price was below and is rallying up into it (a resistance test).
- **Heading** shows whether the close is moving toward or away from the MA over the last 3 bars.

The app downloads about a year more history than the longest MA needs so it can count touches. If price has been on the same side for the whole download, the event is marked with `*` because earlier touches may not be counted.

### Alerts

After every scan (manual or automatic), the app logs an alert for:

- each stock + MA that is **approaching its 1st touch**;
- each stock + MA whose **1st touch** happened inside the look-back window.

Each alert fires once per run, so the same event won't alert again on the next auto-scan. It can alert again after price crosses the MA and comes back. Alerts appear in the **Alerts** tab under the chart (the tab shows how many are new) and as a Windows notification. Clicking the notification opens the Alerts tab.

The table columns mean:

- **When:** how many bars ago the touch or near-miss happened (for example "Today", "2w ago" or "This month").
- **Closest %:** the smallest gap during the window.
- **vs MA %:** where the price sits now relative to the MA.
- **Event / From:** which touch this is since the last cross, and which side price is coming from (see below).
- **Bars on side:** how long price had been on that side of the MA.
- **Bars hit:** how many bars in the window qualified.

## Stock filters

These live in the **Stock filters** box on the left. They update the results instantly and are saved between sessions. Only stocks that pass them can raise first-touch alerts. Set any of them to **Off** to disable it; the box title shows how many are on.

| Filter | What it does |
|---|---|
| **ADR %** (min / max) | Average daily range: the mean of (high ÷ low − 1) over the last 20 trading days. Use a minimum (e.g. 3–5 %) to find stocks that move enough to be worth trading, or a maximum to skip wild ones. On weekly/monthly scans the app also downloads recent daily bars to calculate it. |
| **Min $ volume** | Average daily dollar volume (price × shares, last 20 days), in millions. A better liquidity test than share volume alone. |
| **Max price** | Skip stocks above a price. |
| **Max below 52w high** | Only stocks within X % of their 52-week high, e.g. leaders pulling back to an MA. |
| **Min RS rank** | Relative strength 1–99 versus every stock in the scan, from the weighted 3/6/9/12-month price change (40/20/20/20). 80+ = top fifth. |
| **Max recent vol / avg** | Last 5 days' average volume ÷ 50-day average. Below 1.0 means volume is drying up, which is often seen in orderly pullbacks. |
| **Touched MA slope** | Rising, falling, or **with the trend**: a rising MA for touches from above, a falling MA for touches from below. |
| **Trend** | Above / below its 200 SMA, your enabled MAs **stacked up** or **stacked down**, or **with the touch** (default): stacked up for a touch from above, down for a touch from below. |
| **Min clean bars before touch** (default 10) | Clear bars on the trend side just before the touch. Removes stocks that keep crossing and touching the MA (hanging around). |
| **Max touch number** (default 1) | 1 = first touch only. Includes stocks approaching that touch. |
| **Max distance to MA** | Distance from the MA to the last close, in average daily ranges (ADR). Under 1.0 = within one typical day's move, a good early-warning filter. |
| **Sector** | Limit results to one sector (filled in from the scan results). |

Each of these also has a column in the table (ADR %, Dist (ADR), $ Vol, RS, Off high %, Vol 5d/50d, MA slope %, 200 SMA, MA stack, Clean bars), so you can sort by it. Settings saved by earlier versions keep their own values; click **Reset stock filters** to use the new first-touch defaults.

The **Minimum price**, **Min avg volume** and look-back settings under *Touch rules* are applied during the scan, so changing those needs a new scan.

## Data sources and limits

- **Prices:** hourly, 4-hour, daily, weekly or monthly bars from Yahoo Finance via the [`yfinance`](https://github.com/ranaroussi/yfinance) library. The data is free and unofficial, usually delayed about 15 minutes during the session. The latest bar (today, this week or this month) is still forming until that period closes.
- **History:** long MAs on big bars need a lot of history. A 200-week MA needs about 4 years and a 200-month MA about 17 years, so stocks that haven't traded that long are skipped for that MA. The app also downloads about a year of extra history so it can count touches since the last cross.
- **Index members:** downloaded from Wikipedia, Nasdaq, iShares ETF holdings and a public S&P 500 dataset, then cached for 7 days. Use **Refresh index lists** to force an update. The Dow 30 also has a built-in list in case those sources are down.
- **Scan time:** a large scan (for example the Russell 2000) downloads around 2,000 histories and can take a few minutes. Yahoo may throttle very frequent requests, so keep auto-scan at 15 minutes or longer.
- **Settings, caches and the alert log** are stored in your user app-data folder (on Windows, under `%APPDATA%`). They are kept when you uninstall.

This tool is for research only. It is not investment advice.
