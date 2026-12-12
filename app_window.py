"""Main window: scan settings on the left, results table and chart on the right."""
from __future__ import annotations

import csv
import json
import time

import pandas as pd
import webbrowser
from datetime import datetime
from pathlib import Path

from PySide6.QtWebEngineWidgets import QWebEngineView
from wolfe_app.app_window import MainWindow as WolfeWindow
from PySide6.QtCore import (QAbstractTableModel, QByteArray, QModelIndex, QObject, QPointF,
                            QSortFilterProxyModel, QStandardPaths, Qt, QThread, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QGuiApplication, QIcon, QPainter,
                           QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QSpinBox, QSplitter, QStyleFactory, QSystemTrayIcon,
                               QTableView, QTableWidget, QTableWidgetItem, QTabWidget,
                               QToolBar, QVBoxLayout, QWidget)

import market_data
import universe
from alerts import Alert, AlertLog
from filters import SLOPE_CHOICES, TREND_CHOICES, StockFilters, passes
from chart_widget import ChartWidget
from scanner import (BAR_UNITS, MA_DESCRIPTIONS, MA_TYPES, PRICE_BASIS, SIDES, TIMEFRAMES, Hit, MASpec,
                     bar_label, bars_ago_text, scan_universe)
from settings_store import AppSettings, load_settings, save_settings
from themes import THEMES, Theme, build_palette, build_stylesheet, get_theme
from version import __version__

APP_NAME = "MA Touch Scanner"
# Companion apps shown as extra tabs. Each is a GitHub Pages site that updates itself nightly.
WEB_APPS = [
    ("Cyclicals vs Defensives", "https://chadant1.github.io/cyclicals-vs-defensives/"),
    ("Swing Screener", "https://chadant1.github.io/swing-screener/"),
]


def app_data_dir() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
    path = Path(base or Path.home() / ".ma_touch_scanner")
    path.mkdir(parents=True, exist_ok=True)
    return path


def us_market_open(now: datetime | None = None) -> bool:
    """Regular US session (9:30-16:15 New York time, Mon-Fri; holidays not checked)."""
    try:
        from zoneinfo import ZoneInfo
        now = now or datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        return True
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 9 * 60 + 30 <= minutes <= 16 * 60 + 15


def render_icon_pixmap(size: int = 64, accent: str = "#4f8cff") -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 64, size / 64)
    p.setBrush(QColor("#151820"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 14, 14)
    p.setPen(QPen(QColor("#3fb950"), 3))
    for x, lo, hi in ((16, 30, 48), (28, 22, 40), (40, 26, 44), (50, 14, 32)):
        p.drawLine(x, lo, x, hi)
    path = QPainterPath(QPointF(10, 44))
    path.cubicTo(QPointF(24, 40), QPointF(36, 34), QPointF(56, 22))
    p.setPen(QPen(QColor(accent), 4, Qt.SolidLine, Qt.RoundCap))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.end()
    return pm


def make_app_icon(accent: str = "#4f8cff") -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(render_icon_pixmap(size, accent))
    return icon


# ---------------------------------------------------------------------------
# Background scan
# ---------------------------------------------------------------------------

class ScanWorker(QObject):
    progress = Signal(int, str)
    finished = Signal(object)
    failed = Signal(str)
    ended = Signal()          # always emitted last, even after Stop

    def __init__(self, settings: AppSettings, cache_dir: Path, demo: bool, refresh_lists: bool = False):
        super().__init__()
        self.s = settings
        self.cache = universe.UniverseCache(cache_dir)
        self.demo = demo
        self.refresh_lists = refresh_lists
        self._stop = False

    def stop(self):
        self._stop = True

    def cancelled(self) -> bool:
        return self._stop

    def run(self):
        try:
            self._run()
        except Exception as exc:  # report instead of crashing the UI
            self.failed.emit(str(exc))
        finally:
            self.ended.emit()

    def _run(self):
        t0 = time.time()
        cfg = self.s.scan
        if not cfg.enabled_mas():
            self.failed.emit("Turn on at least one moving average.")
            return

        # 1. Build the list of stocks to scan.
        members: dict[str, tuple[universe.Member, list[str]]] = {}
        notes: list[str] = []

        def add(mlist, label):
            for m in mlist:
                if m.ticker in members:
                    members[m.ticker][1].append(label)
                else:
                    members[m.ticker] = (m, [label])

        if self.demo:
            add([universe.Member(t, f"{t} (demo data)", "Demo") for t in market_data.DEMO_TICKERS], "Demo")
        else:
            for k, idx in enumerate(self.s.indexes):
                if self._stop:
                    return
                self.progress.emit(2 + k, f"Loading {idx} members…")
                try:
                    mlist, note = universe.load_index(idx, self.cache, self.refresh_lists)
                    add(mlist, idx)
                    notes.append(f"{idx}: {len(mlist)} stocks ({note})")
                except Exception as exc:
                    notes.append(str(exc))
            if self.s.use_custom:
                add(universe.parse_custom_tickers(self.s.custom_tickers), "Custom")
        if not members:
            self.failed.emit("No stocks to scan. " + " ".join(notes))
            return

        tickers = sorted(members)

        # 2. Download daily prices.
        tf_name = TIMEFRAMES.get(cfg.timeframe, "Daily").lower()
        if self.demo:
            data, failed = market_data.demo_history(tickers, timeframe=cfg.timeframe), []
        else:
            start = market_data.history_start(cfg.max_period(), cfg.timeframe)
            span = 80 if cfg.timeframe == "1d" else 60
            self.progress.emit(10, f"Downloading {tf_name} prices for {len(tickers)} stocks…")
            data, failed = market_data.download_history(
                tickers, start, interval=cfg.timeframe,
                progress=lambda d, n: self.progress.emit(10 + int(span * d / max(n, 1)),
                                                         f"Downloading {tf_name} prices {d}/{n}…"),
                cancelled=self.cancelled,
            )
        if self._stop:
            return
        if not data:
            self.failed.emit("No price data came back. Check your internet connection and try again.")
            return

        # ADR % and $ volume are daily measures, so weekly/monthly scans also fetch
        # a few months of daily bars.
        daily = None
        if cfg.timeframe != "1d":
            if self.demo:
                daily = market_data.demo_history(list(data), bars=120, timeframe="1d")
            else:
                start_d = (pd.Timestamp.today().normalize() - pd.Timedelta(days=130)).strftime("%Y-%m-%d")
                daily, _ = market_data.download_history(
                    list(data), start_d, interval="1d",
                    progress=lambda d, n: self.progress.emit(70 + int(20 * d / max(n, 1)),
                                                             f"Downloading daily data for ADR {d}/{n}…"),
                    cancelled=self.cancelled,
                )
            if self._stop:
                return

        # 3. Scan.
        self.progress.emit(92, "Scanning…")
        hits = scan_universe(data, cfg, cancelled=self.cancelled, daily=daily)
        for h in hits:
            m, idx = members.get(h.ticker, (universe.Member(h.ticker), []))
            h.name, h.sector, h.indexes = m.name, m.sector, ", ".join(idx)
        self.finished.emit({
            "hits": hits, "data": data, "notes": notes, "failed": failed,
            "scanned": len(data), "elapsed": time.time() - t0, "timeframe": cfg.timeframe,
        })


# ---------------------------------------------------------------------------
# Results table
# ---------------------------------------------------------------------------

COLUMNS = [
    ("Ticker", "ticker"), ("Company", "name"), ("MA", "ma_label"), ("Event", "event"),
    ("From", "approach"), ("When", "days_ago"), ("Last", "last_close"), ("Chg %", "change_pct"),
    ("MA value", "ma_value"), ("vs MA %", "distance_pct"), ("Closest %", "closest_pct"),
    ("Heading", "heading"), ("MA slope %", "ma_slope_pct"), ("ADR %", "adr_pct"),
    ("Dist (ADR)", "dist_adr"),
    ("$ Vol", "dollar_volume"), ("RS", "rs_rank"), ("Off high %", "off_high_pct"),
    ("Vol 5d/50d", "vol_ratio"), ("200 SMA", "above_trend_ma"), ("MA stack", "stacked"),
    ("Bars on side", "bars_on_side"), ("Clean bars", "clean_bars"),
    ("Status", "status"), ("Side now", "side"),
    ("Bars hit", "hits_in_window"), ("Avg daily vol", "avg_volume"),
    ("Sector", "sector"), ("Index", "indexes"),
]
NAN_SORT = -1e18
COL = {attr: i for i, (_, attr) in enumerate(COLUMNS)}
TOOLTIPS = {
    "Event": ("Which touch this is since price last crossed the MA.\n"
              "1st touch = first time back at the MA after crossing and moving away.\n"
              "Approaching 1st touch = within your 'close within' % and the next touch would be the first.\n"
              "* = price has been on this side for the whole downloaded history, so the count may be low."),
    "From": "Which side price came from: from above = pulling back down to the MA (support test); "
            "from below = rallying up to the MA (resistance test)",
    "When": "Most recent bar in the look-back window that touched or came close (Today / This week / This month = latest bar)",
    "vs MA %": "Where the last price sits relative to the MA right now",
    "Chg %": "Change since the previous bar's close (previous day, week or month)",
    "Avg daily vol": "Average shares traded per day over roughly the last 50 trading days",
    "Closest %": "Smallest gap between the price bar and the MA during the look-back window (0 = touched)",
    "Heading": "Is the close moving toward the MA or away from it over the last 3 bars?",
    "Bars on side": "How many bars price had been on that side of the MA (since it last crossed)",
    "MA slope %": "How much the touched MA has moved over the last 5 bars (+ = rising, - = falling)",
    "ADR %": "Average daily range: the mean of (high / low - 1) over the last 20 trading days. "
             "Higher = a stock that moves more each day.",
    "$ Vol": "Average daily dollar volume (price x shares) over the last 20 trading days",
    "RS": "Relative strength rank 1-99 versus every stock in this scan, from the weighted "
          "3/6/9/12-month price change (40/20/20/20). 99 = strongest.",
    "Off high %": "How far the last price is below the 52-week high",
    "Dist (ADR)": "Distance from the MA to the last close, in average daily ranges (ADR). "
                  "Under 1.0 = within one typical day's move of the MA: early warning.",
    "Clean bars": "Clear bars on this side of the MA just before the touch (for an approaching touch, "
                  "the bars so far). Higher = a cleaner trend before the pullback.",
    "Vol 5d/50d": "Average volume of the last 5 days divided by the 50-day average. "
                  "Below 1.0 = volume drying up (often seen in orderly pullbacks).",
    "200 SMA": "Is the last price above or below the stock's 200-bar simple moving average?",
    "MA stack": "Up = your enabled MAs are stacked shortest above longest (uptrend); Down = the reverse",
    "Bars hit": "How many bars in the look-back window touched or came close",
    "Side now": "Where the last close is now: above the MA or below it",
}

STATUS_FILTERS = [
    "All",
    "1st touch + approaching",
    "1st touch only",
    "Approaching 1st touch",
    "Touched / crossed",
    "Near only",
]
FROM_FILTERS = ["Any", "From above", "From below"]


def _fmt_volume(v: float) -> str:
    if v != v:
        return "–"
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if v >= div:
            return f"{v / div:.1f}{unit}"
    return f"{v:.0f}"


def event_rank(h: Hit) -> float:
    """Sort order for the Event column: first touches, then approaches, then the rest."""
    if h.is_first_touch:
        base = 0
    elif h.is_approaching_first:
        base = 1
    elif h.status == "Crossed":
        base = 2
    elif h.touch_number:
        base = 2 + h.touch_number
    else:
        base = 50
    return base * 100 + h.days_ago


def tint(color: str, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


class ResultsModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.hits: list[Hit] = []
        self.new_keys: set = set()
        self.theme: Theme = get_theme("Dark")

    def set_hits(self, hits: list[Hit], new_keys: set | None = None):
        self.beginResetModel()
        self.hits = hits
        self.new_keys = new_keys or set()
        self.endResetModel()

    def set_theme(self, theme: Theme):
        self.theme = theme
        if self.hits:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.hits) - 1, len(COLUMNS) - 1))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.hits)

    def columnCount(self, parent=QModelIndex()):
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal:
            if role == Qt.DisplayRole:
                return COLUMNS[section][0]
            if role == Qt.ToolTipRole:
                return TOOLTIPS.get(COLUMNS[section][0])
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        h = self.hits[index.row()]
        title, attr = COLUMNS[index.column()]
        v = getattr(h, attr)
        t = self.theme
        if role == Qt.DisplayRole:
            if attr == "ticker":
                return f"★ {v}" if h.key in self.new_keys else v
            if attr == "event":
                star = "*" if h.history_limited and (h.touch_number or h.first) else ""
                return v + star
            if attr == "approach":
                return ("↓ " if v == "From above" else "↑ ") + v if v else ""
            if attr == "days_ago":
                return bars_ago_text(v, h.timeframe)
            if attr in ("last_close", "ma_value"):
                return f"{v:,.2f}"
            if attr in ("change_pct", "distance_pct"):
                return f"{v:+.2f}%"
            if attr == "closest_pct":
                return f"{v:.2f}%"
            if attr == "avg_volume":
                return _fmt_volume(v)
            if attr in ("adr_pct", "off_high_pct", "ma_slope_pct", "vol_ratio", "dollar_volume", "dist_adr"):
                if v != v:
                    return "–"
                if attr == "dist_adr":
                    return f"{v:.2f} ADR"
                if attr == "adr_pct":
                    return f"{v:.2f}%"
                if attr == "off_high_pct":
                    return f"{v:.1f}%"
                if attr == "ma_slope_pct":
                    return f"{v:+.2f}%"
                if attr == "vol_ratio":
                    return f"{v:.2f}×"
                return "$" + _fmt_volume(v)
            if attr == "rs_rank":
                return str(v) if v else "–"
            if attr == "above_trend_ma":
                return {1: "Above", -1: "Below"}.get(v, "–")
            if attr == "stacked":
                return {"up": "▲ Up", "down": "▼ Down"}.get(v, "Mixed")
            return str(v)
        if role == Qt.UserRole:  # sort key
            if attr == "event":
                return event_rank(h)
            if isinstance(v, float) and v != v:
                return NAN_SORT
            return v if isinstance(v, (int, float)) else str(v).lower()
        if role == Qt.BackgroundRole:
            if h.is_first_touch:
                return QBrush(tint(t.touched, 46))
            if h.is_approaching_first:
                return QBrush(tint(t.near, 34))
        if role == Qt.ForegroundRole:
            if attr == "event":
                if h.is_first_touch:
                    return QBrush(QColor(t.touched))
                if h.is_approaching_first:
                    return QBrush(QColor(t.near))
                return QBrush(QColor(t.muted))
            if attr == "status":
                return QBrush(QColor(t.touched if v in ("Touched", "Crossed") else t.near))
            if attr in ("change_pct", "distance_pct"):
                return QBrush(QColor(t.up if v >= 0 else t.down))
            if attr in ("side", "approach"):
                good = v in ("Above", "From above")
                return QBrush(QColor(t.up if good else t.down))
            if attr == "heading":
                return QBrush(QColor(t.text if v == "Toward MA" else t.muted))
            if attr == "ma_slope_pct" and v == v:
                return QBrush(QColor(t.up if v > 0 else t.down))
            if attr == "above_trend_ma" and v:
                return QBrush(QColor(t.up if v > 0 else t.down))
            if attr == "stacked" and v:
                return QBrush(QColor(t.up if v == "up" else t.down))
            if attr == "vol_ratio" and v == v:
                return QBrush(QColor(t.up if v < 1 else t.text))
            if attr == "rs_rank" and v:
                return QBrush(QColor(t.up if v >= 80 else (t.down if v < 30 else t.text)))
        if role == Qt.FontRole and (attr in ("ticker",) or (attr == "event" and h.first)):
            f = QFont()
            f.setBold(True)
            return f
        if role == Qt.TextAlignmentRole and isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ToolTipRole:
            if attr == "days_ago":
                if h.timeframe == "1d":
                    return f"{h.status} on {h.bar_date:%a %b %d, %Y}"
                if h.timeframe in ("1h", "4h"):
                    return f"{h.status} on the bar starting {h.bar_date:%a %b %d, %Y %H:%M}"
                unit = BAR_UNITS[h.timeframe][0]
                return f"{h.status} on the {unit} bar dated {h.bar_date:%b %d, %Y}"
            if attr in ("event", "approach", "bars_on_side"):
                since = f" since {h.run_start:%b %d, %Y}" if h.run_start is not None else ""
                tip = f"{h.event} of the {h.ma_label}, {h.approach.lower()}. Price has been on that side{since}."
                if h.history_limited:
                    tip += "\n* Price was already on this side when the downloaded history begins, so earlier touches may not be counted."
                return tip
            if attr == "ticker" and h.key in self.new_keys:
                return "New since the previous scan"
        return None


class ResultsFilter(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.text = ""
        self.ma = ""
        self.status = ""
        self.frm = ""
        self.stock = StockFilters()
        self.setSortRole(Qt.UserRole)

    def set_stock_filters(self, f: StockFilters):
        self.stock = f
        self.invalidateFilter()

    def set_filters(self, text: str, ma: str, status: str, frm: str = ""):
        self.text, self.ma, self.status, self.frm = text.strip().lower(), ma, status, frm
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        h = self.sourceModel().hits[row]
        if not passes(h, self.stock):
            return False
        if self.ma and h.ma_label != self.ma:
            return False
        st = self.status
        if st == "1st touch + approaching" and not (h.is_first_touch or h.is_approaching_first):
            return False
        if st == "1st touch only" and not h.is_first_touch:
            return False
        if st == "Approaching 1st touch" and not h.is_approaching_first:
            return False
        if st == "Touched / crossed" and h.status not in ("Touched", "Crossed"):
            return False
        if st == "Near only" and h.status != "Near":
            return False
        if self.frm in ("From above", "From below") and h.approach != self.frm:
            return False
        if self.text:
            hay = f"{h.ticker} {h.name} {h.sector} {h.indexes}".lower()
            return self.text in hay
        return True


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self, demo: bool = False):
        super().__init__()
        self.demo = demo
        self.data_dir = app_data_dir()
        self.settings_path = self.data_dir / "settings.json"
        self.settings = load_settings(self.settings_path)
        self.data: dict = {}
        self.prev_keys: set | None = None
        self.thread: QThread | None = None
        self.worker: ScanWorker | None = None
        self.last_scan_auto = False
        self._scan_cfg = self.settings.scan
        self.stock_filters = StockFilters()
        self.alert_log = AlertLog(self.data_dir / ("alerts_demo.json" if demo else "alerts.json"))
        self.unread_alerts = 0

        self.setWindowTitle(f"{APP_NAME} {__version__}" + ("  —  DEMO DATA" if demo else ""))
        self.setWindowIcon(make_app_icon())
        self.resize(1440, 900)

        self._build_toolbar()
        self._build_body()
        self.status = self.statusBar()
        self.status.showMessage("Ready. Choose your indexes and moving averages, then press Scan.")

        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(make_app_icon(), self)
            self.tray.setToolTip(APP_NAME)
            menu = QMenu()
            menu.addAction("Show window", self._bring_to_front)
            menu.addAction("Scan now", self.start_scan)
            menu.addSeparator()
            menu.addAction("Quit", QApplication.instance().quit)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(lambda reason: self._bring_to_front()
                                        if reason == QSystemTrayIcon.Trigger else None)
            self.tray.messageClicked.connect(self._show_alerts)
            self.tray.show()

        self.auto_timer = QTimer(self)
        self.auto_timer.timeout.connect(self._auto_scan_tick)

        self._load_into_widgets(self.settings)
        self.apply_theme()
        self._restore_geometry()
        self._update_auto_timer()

    # -- layout -------------------------------------------------------------
    def _build_toolbar(self):
        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.scan_btn = QPushButton("▶  Scan")
        self.scan_btn.setObjectName("primary")
        self.scan_btn.setShortcut("Ctrl+R")
        self.scan_btn.setToolTip("Scan now (Ctrl+R)")
        self.scan_btn.clicked.connect(self.start_scan)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_scan)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(260)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("Idle")
        self.export_btn = QPushButton("Export CSV")
        self.export_btn.clicked.connect(self.export_csv)
        self.export_btn.setEnabled(False)

        for w in (self.scan_btn, self.stop_btn, self.progress, self.export_btn):
            tb.addWidget(w)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)

        tb.addWidget(QLabel("Theme "))
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(list(THEMES))
        self.theme_combo.currentTextChanged.connect(lambda _: self.apply_theme())
        tb.addWidget(self.theme_combo)
        tb.addWidget(QLabel("  Text size "))
        self.font_spin = QSpinBox()
        self.font_spin.setRange(8, 18)
        self.font_spin.setSuffix(" pt")
        self.font_spin.valueChanged.connect(lambda _: self.apply_theme())
        tb.addWidget(self.font_spin)

    def _build_body(self):
        # ---- left: settings ----
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8, 4, 8, 8)

        g_idx = QGroupBox("Indexes to scan")
        vi = QVBoxLayout(g_idx)
        self.index_checks: dict[str, QCheckBox] = {}
        for name in universe.INDEX_NAMES:
            cb = QCheckBox(name.replace("&", "&&"))   # "&&" shows a literal "&"
            self.index_checks[name] = cb
            vi.addWidget(cb)
        self.custom_check = QCheckBox("My watchlist")
        vi.addWidget(self.custom_check)
        self.custom_edit = QPlainTextEdit()
        self.custom_edit.setPlaceholderText("Tickers separated by spaces or commas, e.g. AAPL MSFT SPY QQQ")
        self.custom_edit.setFixedHeight(64)
        vi.addWidget(self.custom_edit)
        self.refresh_btn = QPushButton("Refresh index lists")
        self.refresh_btn.setToolTip("Index member lists are cached for a week. Click to re-download them on the next scan.")
        self.refresh_btn.setCheckable(True)
        vi.addWidget(self.refresh_btn)
        if self.demo:
            g_idx.setEnabled(False)
            g_idx.setTitle("Indexes to scan (demo mode uses sample data)")
        lv.addWidget(g_idx)

        g_ma = QGroupBox("Moving averages")
        gm = QGridLayout(g_ma)
        gm.addWidget(self._muted("On"), 0, 0)
        gm.addWidget(self._muted("Length"), 0, 1)
        gm.addWidget(self._muted("Type"), 0, 2)
        self.ma_rows: list[tuple[QCheckBox, QSpinBox, QComboBox]] = []
        for r in range(5):
            cb = QCheckBox()
            sp = QSpinBox()
            sp.setRange(2, 500)
            combo = self._ma_type_combo()
            gm.addWidget(cb, r + 1, 0)
            gm.addWidget(sp, r + 1, 1)
            gm.addWidget(combo, r + 1, 2)
            self.ma_rows.append((cb, sp, combo))
        gm.addWidget(self._muted("Set all to"), 6, 0, 1, 2)
        self.all_types = QComboBox()
        self.all_types.addItem("—")
        self.all_types.addItems(MA_TYPES)
        self.all_types.currentTextChanged.connect(self._set_all_types)
        gm.addWidget(self.all_types, 6, 2)
        lv.addWidget(g_ma)

        g_rule = QGroupBox("Touch rules")
        fr = QFormLayout(g_rule)
        self.timeframe = QComboBox()
        for k, v in TIMEFRAMES.items():
            self.timeframe.addItem(v, k)
        self.timeframe.setToolTip("Bar size for the moving averages and the look-back.\n"
                                  "Weekly 200 = 200-week MA, Monthly 50 = 50-month MA, and so on.")
        self.timeframe.currentIndexChanged.connect(lambda _: self._update_lookback_suffix())
        fr.addRow("Timeframe", self.timeframe)
        self.lookback = QSpinBox()
        self.lookback.setRange(1, 10)
        self.lookback.valueChanged.connect(lambda _: self._update_lookback_suffix())
        fr.addRow("Look-back", self.lookback)
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setRange(0.0, 10.0)
        self.tolerance.setSingleStep(0.1)
        self.tolerance.setDecimals(2)
        self.tolerance.setSuffix(" %")
        self.tolerance.setToolTip("A bar within this % of the MA counts as 'near'. Bars that cross the MA always count as touched.")
        fr.addRow("Close within", self.tolerance)
        self.basis = QComboBox()
        for k, v in PRICE_BASIS.items():
            self.basis.addItem(v, k)
        fr.addRow("Compare using", self.basis)
        self.side = QComboBox()
        for k, v in SIDES.items():
            self.side.addItem(v, k)
        fr.addRow("Price now", self.side)
        self.min_price = QDoubleSpinBox()
        self.min_price.setRange(0, 10000)
        self.min_price.setPrefix("$ ")
        fr.addRow("Minimum price", self.min_price)
        self.min_vol = QSpinBox()
        self.min_vol.setRange(0, 100_000_000)
        self.min_vol.setSingleStep(100_000)
        self.min_vol.setGroupSeparatorShown(True)
        self.min_vol.setToolTip("50-day average daily volume")
        fr.addRow("Min avg volume", self.min_vol)
        self.min_away = QSpinBox()
        self.min_away.setRange(1, 50)
        self.min_away.setToolTip(
            "First-touch rules: price must stay clear of the MA for at least this many bars\n"
            "before coming back counts as a new touch. The count restarts every time the\n"
            "close crosses the MA, so the first touch after a cross is the '1st touch'.")
        self.min_away.valueChanged.connect(lambda _: self.min_away.setSuffix(
            " bar" if self.min_away.value() == 1 else " bars"))
        fr.addRow("Clear of MA before touch", self.min_away)
        lv.addWidget(g_rule)

        lv.addWidget(self._build_stock_filters())

        g_alert = QGroupBox("Alerts")
        fa = QFormLayout(g_alert)
        self.auto_combo = QComboBox()
        for label, mins in (("Off", 0), ("Every 15 minutes", 15), ("Every 30 minutes", 30),
                            ("Every hour", 60), ("Every 2 hours", 120), ("Every 4 hours", 240)):
            self.auto_combo.addItem(label, mins)
        self.auto_combo.currentIndexChanged.connect(lambda _: self._update_auto_timer())
        fa.addRow("Auto-scan", self.auto_combo)
        self.hours_check = QCheckBox("Only while the US market is open")
        fa.addRow(self.hours_check)
        self.notify_check = QCheckBox("Desktop notifications")
        fa.addRow(self.notify_check)
        self.notify_mode = QComboBox()
        self.notify_mode.addItem("1st touches + approaching 1st", "first")
        self.notify_mode.addItem("1st touches only", "first_touch")
        self.notify_mode.addItem("Every new hit", "all")
        self.notify_mode.setToolTip("Which events pop up a desktop notification. First-touch events are\n"
                                    "always added to the Alerts tab, once per stock and MA per run.")
        fa.addRow("Notify me about", self.notify_mode)
        self.next_scan_label = self._muted("")
        fa.addRow(self.next_scan_label)
        lv.addWidget(g_alert)
        lv.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(left)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(400)
        scroll.setMaximumWidth(520)
        for combo in left.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)

        # ---- right: results + chart ----
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(4, 8, 8, 4)
        fbar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by ticker, company, sector…")
        self.search.setClearButtonEnabled(True)
        self.ma_filter = QComboBox()
        self.status_filter = QComboBox()
        self.status_filter.addItems(STATUS_FILTERS)
        self.from_filter = QComboBox()
        self.from_filter.addItems(FROM_FILTERS)
        self.summary = self._muted("")
        fbar.addWidget(self.search, 2)
        fbar.addWidget(QLabel("MA"))
        fbar.addWidget(self.ma_filter)
        fbar.addWidget(QLabel("Show"))
        fbar.addWidget(self.status_filter)
        fbar.addWidget(QLabel("From"))
        fbar.addWidget(self.from_filter)
        fbar.addWidget(self.summary, 1, Qt.AlignRight)
        rv.addLayout(fbar)

        self.model = ResultsModel()
        self.proxy = ResultsFilter()
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(COL["event"], Qt.AscendingOrder)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(True)
        hh.setContextMenuPolicy(Qt.CustomContextMenu)
        hh.customContextMenuRequested.connect(self._header_menu)
        hh.setToolTip("Right-click to show or hide columns")
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        self.table.doubleClicked.connect(lambda _: self._open_link("tradingview"))
        self.table.selectionModel().currentRowChanged.connect(self._row_selected)
        for w in (self.search,):
            w.textChanged.connect(self._apply_filters)
        self.ma_filter.currentTextChanged.connect(self._apply_filters)
        self.status_filter.currentTextChanged.connect(self._apply_filters)
        self.from_filter.currentTextChanged.connect(self._apply_filters)

        self.chart = ChartWidget()
        self.bottom_tabs = QTabWidget()
        self.bottom_tabs.addTab(self.chart, "Chart")
        self.bottom_tabs.addTab(self._build_alerts_panel(), "Alerts")
        self.bottom_tabs.currentChanged.connect(self._on_tab_changed)
        self.right_split = QSplitter(Qt.Vertical)
        self.right_split.addWidget(self.table)
        self.right_split.addWidget(self.bottom_tabs)
        self.right_split.setSizes([480, 360])
        rv.addWidget(self.right_split, 1)

        self.main_split = QSplitter(Qt.Horizontal)
        self.main_split.addWidget(scroll)
        self.main_split.addWidget(right)
        self.main_split.setStretchFactor(1, 1)
        self.main_split.setSizes([420, 1020])

        # The scanner is the first tab; each companion app loads the first time you open its tab.
        self.app_tabs = QTabWidget()
        self.app_tabs.addTab(self.main_split, "MA Scanner")
        self._web_loaded: set[int] = set()
        for title, url in WEB_APPS:
            view = QWebEngineView()
            view.setProperty("app_url", url)
            self.app_tabs.addTab(view, title)
        # Wolfe Wave Scanner: its window is built the first time you open the tab.
        placeholder = QWidget()
        placeholder.setProperty("lazy_wolfe", True)
        self.app_tabs.addTab(placeholder, "Wolfe Waves")
        self.app_tabs.currentChanged.connect(self._load_web_tab)
        self.setCentralWidget(self.app_tabs)

    def _load_web_tab(self, index: int):
        if index in self._web_loaded or index == 0:
            return
        widget = self.app_tabs.widget(index)
        if widget.property("lazy_wolfe"):
            self._web_loaded.add(index)
            title = self.app_tabs.tabText(index)
            window = WolfeWindow(demo=self.demo)
            self.app_tabs.removeTab(index)
            widget.deleteLater()
            self.app_tabs.insertTab(index, window, title)
            self.app_tabs.setCurrentIndex(index)
            return
        view = widget
        if isinstance(view, QWebEngineView):
            self._web_loaded.add(index)
            view.setUrl(QUrl(view.property("app_url")))

    # -- stock filters -----------------------------------------------------
    def _build_stock_filters(self) -> QGroupBox:
        g = QGroupBox("Stock filters")
        self.stock_group = g
        g.setToolTip("These apply instantly to the results and to alerts - no need to re-scan.\n"
                     "Set a value to Off (0) to turn that filter off.")
        f = QFormLayout(g)

        def dspin(lo, hi, step, decimals, suffix="", prefix=""):
            w = QDoubleSpinBox()
            w.setRange(lo, hi)
            w.setSingleStep(step)
            w.setDecimals(decimals)
            w.setSuffix(suffix)
            w.setPrefix(prefix)
            w.setSpecialValueText("Off")
            w.valueChanged.connect(self._stock_filters_changed)
            return w

        adr_row = QHBoxLayout()
        self.f_min_adr = dspin(0, 50, 0.5, 1, " %")
        self.f_max_adr = dspin(0, 50, 0.5, 1, " %")
        self.f_min_adr.setToolTip("Minimum ADR % (average daily range over 20 days). Swing traders often use 3-5%+.")
        self.f_max_adr.setToolTip("Maximum ADR % - skip stocks that are too volatile")
        adr_row.addWidget(self.f_min_adr)
        adr_row.addWidget(QLabel("to"))
        adr_row.addWidget(self.f_max_adr)
        f.addRow("ADR %", adr_row)

        self.f_dollar_vol = dspin(0, 10000, 5, 0, " M", "$ ")
        self.f_dollar_vol.setToolTip("Minimum average daily dollar volume (price x shares), in millions")
        f.addRow("Min $ volume", self.f_dollar_vol)
        self.f_max_price = dspin(0, 100000, 10, 0, "", "$ ")
        f.addRow("Max price", self.f_max_price)
        self.f_off_high = dspin(0, 100, 5, 0, " %")
        self.f_off_high.setToolTip("Only stocks within this % of their 52-week high (leaders pulling back)")
        f.addRow("Max below 52w high", self.f_off_high)
        self.f_min_rs = QSpinBox()
        self.f_min_rs.setRange(0, 99)
        self.f_min_rs.setSingleStep(5)
        self.f_min_rs.setSpecialValueText("Off")
        self.f_min_rs.setToolTip("Minimum relative-strength rank (1-99) versus all stocks in the scan")
        self.f_min_rs.valueChanged.connect(self._stock_filters_changed)
        f.addRow("Min RS rank", self.f_min_rs)
        self.f_clean = QSpinBox()
        self.f_clean.setRange(0, 60)
        self.f_clean.setSpecialValueText("Off")
        self.f_clean.setSuffix(" bars")
        self.f_clean.setToolTip("Require this many clear bars on the trend side before the touch.\n"
                                "Removes stocks that keep crossing and touching the MA (hanging around).")
        self.f_clean.valueChanged.connect(self._stock_filters_changed)
        f.addRow("Min clean bars before touch", self.f_clean)
        self.f_touch_max = QSpinBox()
        self.f_touch_max.setRange(0, 10)
        self.f_touch_max.setSpecialValueText("Off")
        self.f_touch_max.setToolTip("Only touches numbered this or lower. 1 = first touch only.\n"
                                    "Includes stocks approaching that touch.")
        self.f_touch_max.valueChanged.connect(self._stock_filters_changed)
        f.addRow("Max touch number", self.f_touch_max)
        self.f_dist_adr = dspin(0, 10, 0.1, 2, " ADR")
        self.f_dist_adr.setToolTip("Only stocks within this distance of the MA, in average daily ranges.\n"
                                   "e.g. 1.0 = within one typical day's move (early warning).")
        f.addRow("Max distance to MA", self.f_dist_adr)
        self.f_vol_ratio = dspin(0, 5, 0.1, 2, " ×")
        self.f_vol_ratio.setToolTip("Max ratio of the last 5 days' volume to the 50-day average.\n"
                                    "e.g. 1.00 = only pullbacks on below-average volume.")
        f.addRow("Max recent vol / avg", self.f_vol_ratio)
        self.f_slope = QComboBox()
        for k, v in SLOPE_CHOICES.items():
            self.f_slope.addItem(v, k)
        self.f_slope.setToolTip("Direction of the touched MA over the last 5 bars.\n"
                                "'With the trend' = rising MA for touches from above (pullbacks to support),\n"
                                "falling MA for touches from below (rallies into resistance).")
        self.f_slope.currentIndexChanged.connect(self._stock_filters_changed)
        f.addRow("Touched MA slope", self.f_slope)
        self.f_trend = QComboBox()
        for k, v in TREND_CHOICES.items():
            self.f_trend.addItem(v, k)
        self.f_trend.currentIndexChanged.connect(self._stock_filters_changed)
        f.addRow("Trend", self.f_trend)
        self.f_sector = QComboBox()
        self.f_sector.addItem("All sectors", "")
        self.f_sector.currentIndexChanged.connect(self._stock_filters_changed)
        f.addRow("Sector", self.f_sector)
        reset = QPushButton("Reset stock filters")
        reset.clicked.connect(self._reset_stock_filters)
        f.addRow(reset)
        for combo in (self.f_slope, self.f_trend, self.f_sector):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
        return g

    def _read_stock_filters(self) -> StockFilters:
        return StockFilters(
            min_adr=self.f_min_adr.value(), max_adr=self.f_max_adr.value(),
            min_dollar_vol_m=self.f_dollar_vol.value(), max_price=self.f_max_price.value(),
            max_off_high=self.f_off_high.value(), min_rs=self.f_min_rs.value(),
            max_vol_ratio=self.f_vol_ratio.value(), ma_slope=self.f_slope.currentData(),
            trend=self.f_trend.currentData(), sector=self.f_sector.currentData() or "",
            min_clean_bars=self.f_clean.value(), max_touch_number=self.f_touch_max.value(),
            max_dist_adr=self.f_dist_adr.value(),
        )

    def _write_stock_filters(self, sf: StockFilters):
        self._loading_filters = True
        self.f_min_adr.setValue(sf.min_adr)
        self.f_max_adr.setValue(sf.max_adr)
        self.f_dollar_vol.setValue(sf.min_dollar_vol_m)
        self.f_max_price.setValue(sf.max_price)
        self.f_off_high.setValue(sf.max_off_high)
        self.f_min_rs.setValue(sf.min_rs)
        self.f_vol_ratio.setValue(sf.max_vol_ratio)
        self.f_clean.setValue(sf.min_clean_bars)
        self.f_touch_max.setValue(sf.max_touch_number)
        self.f_dist_adr.setValue(sf.max_dist_adr)
        self.f_slope.setCurrentIndex(max(0, self.f_slope.findData(sf.ma_slope)))
        self.f_trend.setCurrentIndex(max(0, self.f_trend.findData(sf.trend)))
        if sf.sector and self.f_sector.findData(sf.sector) < 0:
            self.f_sector.addItem(sf.sector, sf.sector)
        self.f_sector.setCurrentIndex(max(0, self.f_sector.findData(sf.sector)))
        self._loading_filters = False
        self._stock_filters_changed()

    def _stock_filters_changed(self, *_):
        if getattr(self, "_loading_filters", False) or not hasattr(self, "proxy"):
            return
        sf = self._read_stock_filters()
        self.stock_filters = sf
        n = sf.active_count()
        self.stock_group.setTitle(f"Stock filters ({n} on)" if n else "Stock filters")
        self.proxy.set_stock_filters(sf)
        self._apply_filters()

    def _reset_stock_filters(self):
        self._write_stock_filters(StockFilters())

    def _update_sector_choices(self, hits: list[Hit]):
        current = self.f_sector.currentData() or ""
        sectors = sorted({h.sector for h in hits if h.sector and h.sector.lower() not in ("nan", "demo")})
        self._loading_filters = True
        self.f_sector.clear()
        self.f_sector.addItem("All sectors", "")
        for sec in sectors:
            self.f_sector.addItem(sec, sec)
        if current and self.f_sector.findData(current) < 0:
            self.f_sector.addItem(current, current)
        self.f_sector.setCurrentIndex(max(0, self.f_sector.findData(current)))
        self._loading_filters = False

    # -- column visibility --------------------------------------------------
    def _header_menu(self, pos):
        m = QMenu(self)
        hidden = set(self.settings.hidden_columns)
        for i, (title, attr) in enumerate(COLUMNS):
            if attr == "ticker":
                continue
            act = m.addAction(title)
            act.setCheckable(True)
            act.setChecked(attr not in hidden)
            act.toggled.connect(lambda on, a=attr, c=i: self._set_column_visible(a, c, on))
        m.addSeparator()
        m.addAction("Show all columns", self._show_all_columns)
        m.exec(self.table.horizontalHeader().mapToGlobal(pos))

    def _set_column_visible(self, attr: str, col: int, visible: bool):
        hidden = [a for a in self.settings.hidden_columns if a != attr]
        if not visible:
            hidden.append(attr)
        self.settings.hidden_columns = hidden
        self.table.setColumnHidden(col, not visible)

    def _show_all_columns(self):
        self.settings.hidden_columns = []
        for i in range(len(COLUMNS)):
            self.table.setColumnHidden(i, False)

    def _apply_hidden_columns(self):
        hidden = set(self.settings.hidden_columns)
        for i, (_, attr) in enumerate(COLUMNS):
            self.table.setColumnHidden(i, attr in hidden)

    # -- alerts panel -------------------------------------------------------
    def _build_alerts_panel(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        self.alerts_info = self._muted("First-touch alerts appear here. Double-click one to open it.")
        clear = QPushButton("Clear log")
        clear.clicked.connect(self._clear_alerts)
        top.addWidget(self.alerts_info, 1)
        top.addWidget(clear)
        v.addLayout(top)
        self.alerts_table = QTableWidget(0, 6)
        self.alerts_table.setHorizontalHeaderLabels(["Time", "Alert", "Ticker", "MA", "From", "Details"])
        self.alerts_table.verticalHeader().setVisible(False)
        self.alerts_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.alerts_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.alerts_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.alerts_table.setShowGrid(False)
        self.alerts_table.setAlternatingRowColors(True)
        self.alerts_table.horizontalHeader().setStretchLastSection(True)
        self.alerts_table.cellDoubleClicked.connect(self._open_alert)
        v.addWidget(self.alerts_table, 1)
        return w

    def _refresh_alerts_table(self):
        t = get_theme(self.theme_combo.currentText()) if hasattr(self, "theme_combo") else get_theme("Dark")
        # Newest first; within the same scan, first touches above approaches.
        rows = sorted(self.alert_log.alerts, key=lambda a: (a.time, a.kind == "first_touch"), reverse=True)
        self.alerts_table.setRowCount(len(rows))
        for r, a in enumerate(rows):
            when = datetime.fromisoformat(a.time)
            first = a.kind == "first_touch"
            cells = [
                when.strftime("%b %d  %I:%M %p").replace(" 0", " "),
                "1st touch" if first else "Approaching 1st touch",
                a.ticker, a.ma_label,
                ("↓ " if a.approach == "From above" else "↑ ") + a.approach,
                (f"{a.closest_pct:.2f}% away · " if not first else "") + a.detail,
            ]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(Qt.UserRole, a.key)
                if c == 1:
                    item.setForeground(QBrush(QColor(t.touched if first else t.near)))
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                if c == 4:
                    item.setForeground(QBrush(QColor(t.up if a.approach == "From above" else t.down)))
                self.alerts_table.setItem(r, c, item)
        self.alerts_table.resizeColumnsToContents()
        self._update_alerts_tab_title()

    def _update_alerts_tab_title(self):
        n = self.unread_alerts
        self.bottom_tabs.setTabText(1, f"Alerts ({n} new)" if n else "Alerts")

    def _on_tab_changed(self, idx: int):
        if idx == 1:
            self.unread_alerts = 0
            self._update_alerts_tab_title()

    def _clear_alerts(self):
        self.alert_log.clear()
        self.unread_alerts = 0
        self._refresh_alerts_table()

    def _open_alert(self, row: int, _col: int):
        item = self.alerts_table.item(row, 2)
        ma = self.alerts_table.item(row, 3)
        if not item:
            return
        ticker, ma_label = item.text(), ma.text()
        for attempt in range(2):
            for r in range(self.proxy.rowCount()):
                h = self.model.hits[self.proxy.mapToSource(self.proxy.index(r, 0)).row()]
                if h.ticker == ticker and h.ma_label == ma_label:
                    self.table.selectRow(r)
                    self.table.scrollTo(self.proxy.index(r, 0))
                    self.bottom_tabs.setCurrentIndex(0)
                    return
            # Not visible: clear the filters and try once more.
            self.search.clear()
            self.ma_filter.setCurrentText("All")
            self.status_filter.setCurrentIndex(0)
            self.from_filter.setCurrentIndex(0)
        if ticker in self.data:
            self.chart.show_symbol(ticker, self.data[ticker], self._scan_cfg, ma_label)
            self.bottom_tabs.setCurrentIndex(0)
        else:
            self.status.showMessage(f"{ticker} is not in the latest scan results. Run a scan to load its chart.")

    def _muted(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("muted")
        return lbl

    def _ma_type_combo(self) -> QComboBox:
        c = QComboBox()
        for i, t in enumerate(MA_TYPES):
            c.addItem(t)
            c.setItemData(i, MA_DESCRIPTIONS[t], Qt.ToolTipRole)
        return c

    def _update_lookback_suffix(self):
        tf = self.timeframe.currentData() or "1d"
        one, many, _ = BAR_UNITS[tf]
        n = self.lookback.value()
        self.lookback.setSuffix(f" {one if n == 1 else many}")
        latest = {"1d": "today only", "1wk": "this week only", "1mo": "this month only",
                  "1h": "the latest hour only", "4h": "the latest 4-hour bar only"}.get(tf, "latest bar only")
        self.lookback.setToolTip(f"Look at the most recent N {many} (1 = {latest})")

    def _set_all_types(self, t: str):
        if t in MA_TYPES:
            for _, _, combo in self.ma_rows:
                combo.setCurrentText(t)
            self.all_types.blockSignals(True)
            self.all_types.setCurrentIndex(0)
            self.all_types.blockSignals(False)

    # -- settings <-> widgets ------------------------------------------------
    def _load_into_widgets(self, s: AppSettings):
        for name, cb in self.index_checks.items():
            cb.setChecked(name in s.indexes)
        self.custom_check.setChecked(s.use_custom)
        self.custom_edit.setPlainText(s.custom_tickers)
        for (cb, sp, combo), spec in zip(self.ma_rows, s.scan.mas):
            cb.setChecked(spec.enabled)
            sp.setValue(spec.period)
            combo.setCurrentText(spec.ma_type)
        self.timeframe.setCurrentIndex(max(0, self.timeframe.findData(s.scan.timeframe)))
        self.lookback.setValue(s.scan.lookback_days)
        self._update_lookback_suffix()
        self.tolerance.setValue(s.scan.tolerance_pct)
        self.basis.setCurrentIndex(max(0, self.basis.findData(s.scan.price_basis)))
        self.side.setCurrentIndex(max(0, self.side.findData(s.scan.side)))
        self.min_price.setValue(s.scan.min_price)
        self.min_vol.setValue(int(s.scan.min_avg_volume))
        self.auto_combo.setCurrentIndex(max(0, self.auto_combo.findData(s.auto_scan_minutes)))
        self.hours_check.setChecked(s.market_hours_only)
        self.notify_check.setChecked(s.notify)
        self.notify_mode.setCurrentIndex(max(0, self.notify_mode.findData(s.notify_mode)))
        self.min_away.setValue(s.scan.min_bars_away)
        self._write_stock_filters(StockFilters.from_dict(s.stock_filters))
        self._apply_hidden_columns()
        self.theme_combo.setCurrentText(s.theme if s.theme in THEMES else "Dark")
        self.font_spin.setValue(s.font_pt)

    def collect_settings(self) -> AppSettings:
        s = self.settings
        s.indexes = [n for n, cb in self.index_checks.items() if cb.isChecked()]
        s.use_custom = self.custom_check.isChecked()
        s.custom_tickers = self.custom_edit.toPlainText()
        s.scan.mas = [MASpec(sp.value(), combo.currentText(), cb.isChecked()) for cb, sp, combo in self.ma_rows]
        s.scan.timeframe = self.timeframe.currentData()
        s.scan.lookback_days = self.lookback.value()
        s.scan.tolerance_pct = self.tolerance.value()
        s.scan.price_basis = self.basis.currentData()
        s.scan.side = self.side.currentData()
        s.scan.min_price = self.min_price.value()
        s.scan.min_avg_volume = self.min_vol.value()
        s.auto_scan_minutes = self.auto_combo.currentData()
        s.market_hours_only = self.hours_check.isChecked()
        s.notify = self.notify_check.isChecked()
        s.notify_mode = self.notify_mode.currentData()
        s.scan.min_bars_away = self.min_away.value()
        s.stock_filters = self._read_stock_filters().to_dict()
        s.theme = self.theme_combo.currentText()
        s.font_pt = self.font_spin.value()
        return s

    def _restore_geometry(self):
        try:
            if self.settings.geometry:
                self.restoreGeometry(QByteArray.fromHex(self.settings.geometry.encode()))
            if self.settings.splitter:
                self.right_split.restoreState(QByteArray.fromHex(self.settings.splitter.encode()))
        except Exception:
            pass

    def save(self):
        s = self.collect_settings()
        s.geometry = bytes(self.saveGeometry().toHex()).decode()
        s.splitter = bytes(self.right_split.saveState().toHex()).decode()
        try:
            save_settings(self.settings_path, s)
        except Exception:
            pass

    # -- theme --------------------------------------------------------------
    def apply_theme(self):
        theme = get_theme(self.theme_combo.currentText())
        app = QApplication.instance()
        app.setStyle(QStyleFactory.create("Fusion"))
        app.setPalette(build_palette(theme))
        app.setStyleSheet(build_stylesheet(theme, self.font_spin.value()))
        f = app.font()
        f.setPointSize(self.font_spin.value())
        app.setFont(f)
        self.model.set_theme(theme)
        self.chart.apply_theme(theme)
        if hasattr(self, "alerts_table"):
            self._refresh_alerts_table()
        self.table.verticalHeader().setDefaultSectionSize(int(self.font_spin.value() * 2.4))

    # -- scanning -----------------------------------------------------------
    def start_scan(self, auto: bool = False):
        if self.thread is not None:
            return
        s = self.collect_settings()
        if not self.demo and not s.indexes and not (s.use_custom and s.custom_tickers.strip()):
            QMessageBox.information(self, APP_NAME, "Pick at least one index (or turn on your watchlist).")
            return
        self.save()
        self.last_scan_auto = bool(auto)
        self.scan_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress.setValue(1)
        self.progress.setFormat("Starting…")

        # Work on a snapshot so changing settings mid-scan doesn't matter.
        snapshot = AppSettings.from_dict(json.loads(s.to_json()))
        self.thread = QThread(self)
        self.worker = ScanWorker(snapshot, self.data_dir, self.demo, self.refresh_btn.isChecked())
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_progress)
        self.worker.finished.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.ended.connect(self._cleanup_thread)
        self.thread.start()
        self._scan_cfg = snapshot.scan

    def stop_scan(self):
        if self.worker:
            self.worker.stop()
            self.stop_btn.setEnabled(False)
            self.progress.setFormat("Stopping…")

    def _cleanup_thread(self, *_):
        if self.thread is None:
            return
        self.thread.quit()
        self.thread.wait(5000)
        self.thread = None
        self.worker = None
        self.scan_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        if self.progress.value() < 100:
            self.progress.setValue(0)
            self.progress.setFormat("Idle")

    def _on_progress(self, pct: int, msg: str):
        self.progress.setValue(pct)
        self.progress.setFormat(msg)

    def _on_failed(self, msg: str):
        self.progress.setValue(0)
        self.progress.setFormat("Idle")
        self.status.showMessage("Scan failed: " + msg)
        if not self.last_scan_auto:
            QMessageBox.warning(self, APP_NAME, msg)

    def _on_finished(self, result: dict):
        self.refresh_btn.setChecked(False)
        hits: list[Hit] = result["hits"]
        self.data = result["data"]
        keys = {h.key for h in hits}
        new_keys = keys - self.prev_keys if self.prev_keys is not None else set()
        self.prev_keys = keys
        self.model.set_hits(hits, new_keys)
        self.export_btn.setEnabled(bool(hits))

        current_ma = self.ma_filter.currentText()
        self.ma_filter.blockSignals(True)
        self.ma_filter.clear()
        self.ma_filter.addItem("All")
        self.ma_filter.addItems([m.label for m in self._scan_cfg.enabled_mas()])
        self.ma_filter.setCurrentText(current_ma if self.ma_filter.findText(current_ma) >= 0 else "All")
        self.ma_filter.blockSignals(False)
        self._apply_filters()
        self.table.resizeColumnsToContents()
        if self.table.columnWidth(1) > 220:
            self.table.setColumnWidth(1, 220)

        stocks = len({h.ticker for h in hits})
        self.progress.setValue(100)
        self.progress.setFormat(f"Done · {stocks} stocks")
        stamp = datetime.now().strftime("%I:%M %p").lstrip("0")
        tf_name = TIMEFRAMES.get(result.get("timeframe", "1d"), "Daily")
        msg = (f"{stamp} — {tf_name} scan of {result['scanned']} stocks in {result['elapsed']:.0f}s: "
               f"{stocks} stocks / {len(hits)} MA hits.")
        if result["failed"]:
            msg += f"  {len(result['failed'])} tickers had no data."
        if result["notes"]:
            msg += "   " + " · ".join(result["notes"])
        self.status.showMessage(msg)

        if hits and self.proxy.rowCount():
            self.table.selectRow(0)
        else:
            hint = "No stocks matched. Try a longer look-back or a wider 'close within' %."
            if self._scan_cfg.timeframe != "1d":
                hint += " On weekly/monthly bars, long MAs (e.g. 200) need years of history, so younger stocks are skipped."
            self.chart.clear(hint)
        self._update_sector_choices(hits)
        self._stock_filters_changed()
        # Only stocks that pass the stock filters can raise alerts.
        alert_hits = [h for h in hits if passes(h, self.stock_filters)]
        new_alerts = self.alert_log.process(alert_hits)
        if new_alerts:
            self.unread_alerts += len(new_alerts) if self.bottom_tabs.currentIndex() != 1 else 0
            firsts = sum(a.kind == "first_touch" for a in new_alerts)
            self.status.showMessage(
                f"{msg}   ·   New alerts: {firsts} first touches, {len(new_alerts) - firsts} approaching.")
        self._refresh_alerts_table()
        self._notify(alert_hits, new_keys, new_alerts)
        self._update_auto_timer()

    def _notify(self, hits: list[Hit], new_keys: set, new_alerts: list[Alert]):
        """Desktop notification. The Alerts tab is always updated regardless of this."""
        if not self.notify_check.isChecked():
            return
        mode = self.notify_mode.currentData()
        if mode in ("first", "first_touch"):
            alerts = [a for a in new_alerts if mode == "first" or a.kind == "first_touch"]
            if not alerts:
                return
            firsts = [a for a in alerts if a.kind == "first_touch"]
            near = [a for a in alerts if a.kind != "first_touch"]
            parts = []
            if firsts:
                parts.append(f"{len(firsts)} first touch" + ("es" if len(firsts) != 1 else ""))
            if near:
                parts.append(f"{len(near)} approaching first touch")
            title = f"{APP_NAME}: " + ", ".join(parts)
            body = "\n".join(a.title for a in alerts[:6])
            if len(alerts) > 6:
                body += f"\n…and {len(alerts) - 6} more in the Alerts tab"
        else:
            if not hits:
                return
            if self.last_scan_auto:
                if not new_keys:
                    return
                fresh = [h for h in hits if h.key in new_keys]
                title = f"{len({h.ticker for h in fresh})} new stocks near their {self._tf_word()} moving averages"
                body = ", ".join(f"{h.ticker} {h.event} {h.ma_label}" for h in fresh[:8])
            else:
                if self.isActiveWindow():
                    return
                title = f"Scan finished: {len({h.ticker for h in hits})} stocks near their {self._tf_word()} moving averages"
                body = ", ".join(f"{h.ticker} ({h.ma_label})" for h in hits[:8])
        if self.tray:
            self.tray.showMessage(title, body, make_app_icon(), 15000)
        QApplication.alert(self, 0)

    def _tf_word(self) -> str:
        return TIMEFRAMES.get(self._scan_cfg.timeframe, "Daily").lower()

    def _auto_scan_tick(self):
        if self.hours_check.isChecked() and not us_market_open():
            self.next_scan_label.setText("Auto-scan waiting for the market to open")
            return
        self.start_scan(auto=True)

    def _update_auto_timer(self):
        mins = self.auto_combo.currentData() or 0
        if mins:
            self.auto_timer.start(mins * 60 * 1000)
            nxt = datetime.now().timestamp() + mins * 60
            self.next_scan_label.setText("Next auto-scan around " +
                                         datetime.fromtimestamp(nxt).strftime("%I:%M %p").lstrip("0"))
        else:
            self.auto_timer.stop()
            self.next_scan_label.setText("")

    # -- table interactions -------------------------------------------------
    def _apply_filters(self):
        ma = self.ma_filter.currentText()
        self.proxy.set_filters(self.search.text(), "" if ma in ("", "All") else ma,
                               self.status_filter.currentText(), self.from_filter.currentText())
        shown = self.proxy.rowCount()
        total = self.model.rowCount()
        self.summary.setText(f"{shown} of {total} rows" if total else "")

    def _current_hit(self) -> Hit | None:
        idx = self.table.currentIndex()
        if not idx.isValid():
            return None
        return self.model.hits[self.proxy.mapToSource(idx).row()]

    def _row_selected(self, *_):
        h = self._current_hit()
        if h and h.ticker in self.data:
            self.chart.show_symbol(h.ticker, self.data[h.ticker], self._scan_cfg, h.ma_label, h.name)

    def _table_menu(self, pos):
        h = self._current_hit()
        if not h:
            return
        m = QMenu(self)
        m.addAction(f"Open {h.ticker} on TradingView", lambda: self._open_link("tradingview"))
        m.addAction(f"Open {h.ticker} on Yahoo Finance", lambda: self._open_link("yahoo"))
        m.addAction(f"Open {h.ticker} on Finviz", lambda: self._open_link("finviz"))
        m.addSeparator()
        m.addAction("Copy ticker", lambda: QGuiApplication.clipboard().setText(h.ticker))
        m.addAction("Copy all visible tickers", self._copy_visible)
        m.exec(self.table.viewport().mapToGlobal(pos))

    def _open_link(self, site: str):
        h = self._current_hit()
        if not h:
            return
        t = h.ticker
        url = {
            "tradingview": f"https://www.tradingview.com/chart/?symbol={t.replace('-', '.')}",
            "yahoo": f"https://finance.yahoo.com/quote/{t}/chart",
            "finviz": f"https://finviz.com/quote.ashx?t={t}",
        }[site]
        webbrowser.open(url)

    def _copy_visible(self):
        seen, out = set(), []
        for r in range(self.proxy.rowCount()):
            h = self.model.hits[self.proxy.mapToSource(self.proxy.index(r, 0)).row()]
            if h.ticker not in seen:
                seen.add(h.ticker)
                out.append(h.ticker)
        QGuiApplication.clipboard().setText(", ".join(out))
        self.status.showMessage(f"Copied {len(out)} tickers to the clipboard.")

    def export_csv(self):
        default = str(Path.home() / f"ma_touches_{datetime.now():%Y%m%d_%H%M}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Export results", default, "CSV files (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([c[0] for c in COLUMNS] + ["Bar date", "Timeframe"])
            for r in range(self.proxy.rowCount()):
                h = self.model.hits[self.proxy.mapToSource(self.proxy.index(r, 0)).row()]
                row = []
                for _, attr in COLUMNS:
                    v = getattr(h, attr)
                    row.append(round(v, 4) if isinstance(v, float) else v)
                w.writerow(row + [bar_label(h.bar_date, h.timeframe), TIMEFRAMES.get(h.timeframe, h.timeframe)])
        self.status.showMessage(f"Saved {self.proxy.rowCount()} rows to {path}")

    # -- window -------------------------------------------------------------
    def _show_alerts(self):
        self._bring_to_front()
        self.bottom_tabs.setCurrentIndex(1)

    def _bring_to_front(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        self.save()
        if self.worker:
            self.worker.stop()
        if self.thread:
            self.thread.quit()
            self.thread.wait(15000)
        if self.tray:
            self.tray.hide()
        super().closeEvent(event)
