"""Main window: scan settings on the left, results and chart on the right."""
from __future__ import annotations

import csv
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, QStandardPaths, Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar,
                               QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from . import market_data
from . import universe
from .chart_widget import ChartWidget
from .version import __version__
from .wolfe import BEARISH, BULLISH, Params, Setup, find_setups, passes_liquidity

APP_NAME = "Wolfe Wave Scanner"

DIRECTIONS = {"Bullish and bearish": (BULLISH, BEARISH), "Bullish only": (BULLISH,),
              "Bearish only": (BEARISH,)}
SWINGS = {"All sizes": (3, 5, 8, 13), "Small (short-term)": (3, 5),
          "Medium": (5, 8), "Large (long-term)": (8, 13, 21)}

COLUMNS = ["Ticker", "Company", "Direction", "Status", "Score", "Price", "1-3 line",
           "Dist %", "Entry", "Stop", "Target", "R:R", "5 age"]
TIPS = {
    "Status": "Approaching: heading for the 1-3 line\nIn zone: at or beyond the line\n"
              "Turning: went through the line and closed back inside",
    "Score": "0-100 ranking of how tidy the pattern is. It is not a win probability.",
    "Dist %": "Gap between price and the 1-3 line.\n"
              "Positive: on the inner side of the line (not there yet, or back inside).\n"
              "Negative: beyond the line.",
    "R:R": "Reward to risk: distance to target divided by distance to stop.",
    "5 age": "Bars since point 5 formed.",
    "Target": "Where the 1-4 (EPA) line sits today. It moves as time passes.",
}

STYLE = """
QMainWindow, QWidget { background: #161b22; color: #e6edf3; font-size: 10pt; }
QGroupBox { border: 1px solid #30363d; border-radius: 6px; margin-top: 12px; padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; color: #9aa7b5; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: #0d1117; border: 1px solid #30363d;
    border-radius: 4px; padding: 4px; }
QPushButton { background: #21262d; border: 1px solid #30363d; border-radius: 5px; padding: 7px 12px; }
QPushButton:hover { background: #30363d; }
QPushButton:disabled { color: #6e7681; }
QPushButton#primary { background: #238636; border-color: #2ea043; font-weight: bold; }
QPushButton#primary:disabled { background: #1c3a26; color: #8b949e; }
QTableWidget { background: #0d1117; alternate-background-color: #121821; gridline-color: #21262d;
    selection-background-color: #1f6feb; }
QHeaderView::section { background: #21262d; border: none; border-right: 1px solid #30363d; padding: 5px; }
QProgressBar { border: 1px solid #30363d; border-radius: 4px; text-align: center; }
QProgressBar::chunk { background: #1f6feb; }
QScrollArea { border: none; }
"""


def app_data_dir() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
    path = Path(base or Path.home() / ".wolfe_wave_scanner")
    path.mkdir(parents=True, exist_ok=True)
    return path


class ScanWorker(QObject):
    progress = Signal(int, str)
    finished = Signal(list, dict, dict, str)  # setups, frames, company names, summary
    failed = Signal(str)

    def __init__(self, job: dict):
        super().__init__()
        self.job = job
        self.stop_requested = False

    def run(self) -> None:
        try:
            self._scan()
        except Exception as exc:
            traceback.print_exc()
            self.failed.emit(str(exc))

    def _scan(self) -> None:
        job = self.job
        names: dict[str, str] = {}
        if job["demo"]:
            frames = market_data.demo_history()
            tickers, failed = list(frames), []
        else:
            self.progress.emit(0, "Loading stock lists...")
            members = {m.ticker: m for m in universe.parse_custom_tickers(job["custom"])}
            cache = universe.UniverseCache(app_data_dir())
            problems = []
            for index in job["indexes"]:
                try:
                    for m in universe.load_index(index, cache)[0]:
                        members.setdefault(m.ticker, m)
                except RuntimeError as exc:
                    problems.append(str(exc))
            if not members:
                raise RuntimeError("\n".join(problems) or "Pick a stock list or type some tickers.")
            tickers = list(members)
            names = {t: m.name for t, m in members.items()}
            self.progress.emit(2, f"Downloading {len(tickers)} stocks...")
            frames, failed = market_data.download_history(
                tickers, job["timeframe"],
                progress=lambda done, total: self.progress.emit(
                    2 + int(80 * done / total), f"Downloaded {done} of {total}"),
                cancelled=lambda: self.stop_requested)
            if not frames and not self.stop_requested:
                raise RuntimeError("No price data came back. Check your internet connection, "
                                   "or Yahoo Finance may be limiting requests; try again later.")

        setups: list[Setup] = []
        for n, (ticker, df) in enumerate(frames.items()):
            if self.stop_requested:
                break
            if passes_liquidity(df, job["min_price"], job["min_volume"]):
                setups.extend(find_setups(ticker, df, job["params"]))
            if n % 25 == 0:
                self.progress.emit(82 + int(18 * n / max(1, len(frames))), f"Checking {ticker}")

        summary = f"{len(setups)} setups in {len(frames)} charts"
        if failed and not self.stop_requested:
            summary += f" ({len(failed)} symbols had no data)"
        if self.stop_requested:
            summary = "Stopped early: " + summary
        self.finished.emit(setups, frames, names, summary)


class NumberItem(QTableWidgetItem):
    def __init__(self, value, text: str):
        super().__init__(text)
        self.value = float("inf") if value is None else float(value)
        self.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

    def __lt__(self, other):
        return self.value < other.value


class MainWindow(QMainWindow):
    def __init__(self, demo: bool = False):
        super().__init__()
        self.demo = demo
        self.thread: QThread | None = None
        self.worker: ScanWorker | None = None
        self.setups: list[Setup] = []
        self.frames: dict = {}
        self.names: dict = {}
        self.settings = QSettings()
        self.setWindowTitle(f"{APP_NAME} {__version__}" + ("  [DEMO DATA]" if demo else ""))
        self.resize(1360, 860)
        self.setStyleSheet(STYLE)

        root = QSplitter(Qt.Horizontal)
        root.addWidget(self._build_controls())
        root.addWidget(self._build_results())
        root.setStretchFactor(1, 1)
        root.setSizes([300, 1060])
        self.setCentralWidget(root)
        self._restore()
        self.statusBar().showMessage("Ready. Not financial advice: check every chart yourself.")

    # -- layout -------------------------------------------------------------
    def _build_controls(self) -> QWidget:
        panel = QWidget()
        box = QVBoxLayout(panel)

        lists = QGroupBox("Stocks to scan")
        v = QVBoxLayout(lists)
        self.index_boxes = {}
        for name in universe.INDEX_NAMES:
            check = QCheckBox(name.replace("&", "&&"))
            check.setChecked(name == "S&P 500")
            self.index_boxes[name] = check
            v.addWidget(check)
        self.custom = QLineEdit()
        self.custom.setPlaceholderText("Extra tickers: AMD, PLTR, SOFI")
        v.addWidget(self.custom)
        box.addWidget(lists)

        pattern = QGroupBox("Pattern")
        form = QFormLayout(pattern)
        self.timeframe = QComboBox()
        self.timeframe.addItems(list(market_data.TIMEFRAMES))
        self.direction = QComboBox()
        self.direction.addItems(list(DIRECTIONS))
        self.swing = QComboBox()
        self.swing.addItems(list(SWINGS))
        self.approaching = QCheckBox("Include 'Approaching'")
        self.approaching.setChecked(True)
        form.addRow("Timeframe", self.timeframe)
        form.addRow("Direction", self.direction)
        form.addRow("Swing size", self.swing)
        form.addRow(self.approaching)
        box.addWidget(pattern)

        fine = QGroupBox("Filters")
        form = QFormLayout(fine)
        self.min_price = self._double(0, 100000, 5, 1, "$")
        self.min_volume = QSpinBox()
        self.min_volume.setRange(0, 100_000_000)
        self.min_volume.setSingleStep(50_000)
        self.min_volume.setValue(200_000)
        self.min_volume.setGroupSeparatorShown(True)
        self.tolerance = self._double(0, 2, 0.35, 0.05)
        self.tolerance.setToolTip("How close to the 1-3 line counts as 'In zone', in average daily ranges.")
        self.overshoot = self._double(0.05, 1.5, 0.5, 0.05)
        self.overshoot.setToolTip("Reject if price breaks past the 1-3 line by more than this share of the pattern height.")
        self.recent = QSpinBox()
        self.recent.setRange(0, 30)
        self.recent.setValue(5)
        self.recent.setToolTip("Point 5 must have formed within this many bars.")
        form.addRow("Min price", self.min_price)
        form.addRow("Min avg volume", self.min_volume)
        form.addRow("Zone tolerance", self.tolerance)
        form.addRow("Max overshoot", self.overshoot)
        form.addRow("Point 5 age (bars)", self.recent)
        box.addWidget(fine)

        self.scan_button = QPushButton("Scan")
        self.scan_button.setObjectName("primary")
        self.scan_button.clicked.connect(self.start_scan)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_scan)
        row = QHBoxLayout()
        row.addWidget(self.scan_button, 2)
        row.addWidget(self.stop_button, 1)
        box.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        box.addWidget(self.progress)
        box.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(290)
        return scroll

    @staticmethod
    def _double(low, high, value, step, prefix="") -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(low, high)
        spin.setSingleStep(step)
        spin.setValue(value)
        spin.setPrefix(prefix)
        return spin

    def _build_results(self) -> QWidget:
        panel = QWidget()
        box = QVBoxLayout(panel)
        top = QHBoxLayout()
        self.summary = QLabel("No results yet")
        self.tv_button = QPushButton("Open in TradingView")
        self.tv_button.clicked.connect(self.open_tradingview)
        self.export_button = QPushButton("Export CSV")
        self.export_button.clicked.connect(self.export_csv)
        top.addWidget(self.summary, 1)
        top.addWidget(self.tv_button)
        top.addWidget(self.export_button)
        box.addLayout(top)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        for col, name in enumerate(COLUMNS):
            if name in TIPS:
                self.table.horizontalHeaderItem(col).setToolTip(TIPS[name])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        company = COLUMNS.index("Company")
        self.table.horizontalHeader().setSectionResizeMode(company, QHeaderView.Interactive)
        self.table.setColumnWidth(company, 150)
        self.table.itemSelectionChanged.connect(self.draw_selected)
        self.table.cellDoubleClicked.connect(lambda *_: self.open_tradingview())

        self.chart = ChartWidget()
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.table)
        split.addWidget(self.chart)
        split.setSizes([300, 520])
        box.addWidget(split, 1)
        return panel

    # -- scanning -----------------------------------------------------------
    def _job(self) -> dict:
        params = Params(
            pivot_sizes=SWINGS[self.swing.currentText()],
            directions=DIRECTIONS[self.direction.currentText()],
            include_approaching=self.approaching.isChecked(),
            zone_tolerance_atr=self.tolerance.value(),
            max_overshoot=self.overshoot.value(),
            max_bars_since_5=self.recent.value(),
        )
        return {
            "demo": self.demo, "params": params,
            "indexes": [n for n, c in self.index_boxes.items() if c.isChecked()],
            "custom": self.custom.text(), "timeframe": self.timeframe.currentText(),
            "min_price": 0 if self.demo else self.min_price.value(),
            "min_volume": 0 if self.demo else self.min_volume.value(),
        }

    def start_scan(self) -> None:
        if self.thread is not None:
            return
        self._save()
        self.scan_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.thread = QThread(self)
        self.worker = ScanWorker(self._job())
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_progress)
        self.worker.finished.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.thread.start()

    def stop_scan(self) -> None:
        if self.worker:
            self.worker.stop_requested = True
            self.statusBar().showMessage("Stopping after the current download batch...")

    def _on_progress(self, percent: int, text: str) -> None:
        self.progress.setValue(percent)
        self.statusBar().showMessage(text)

    def _end_thread(self) -> None:
        if self.thread:
            self.thread.quit()
            self.thread.wait()
        self.thread = None
        self.worker = None
        self.scan_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.progress.setVisible(False)

    def _on_finished(self, setups: list, frames: dict, names: dict, summary: str) -> None:
        self._end_thread()
        self.setups, self.frames, self.names = setups, frames, names
        self._fill_table()
        self.summary.setText(f"{summary}  ·  {datetime.now():%b %d %I:%M %p}")
        self.statusBar().showMessage("Done. Not financial advice: check every chart yourself.")

    def _on_failed(self, message: str) -> None:
        self._end_thread()
        self.statusBar().showMessage("Scan failed")
        QMessageBox.warning(self, "Scan failed", message)

    # -- results ------------------------------------------------------------
    def _row(self, s: Setup) -> list:
        return [s.ticker, self.names.get(s.ticker, ""), s.direction, s.status, s.score, s.close,
                s.line13, s.distance_pct, s.entry, s.stop, s.target, s.reward_risk, s.bars_since_5]

    def _fill_table(self) -> None:
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.setups))
        for r, setup in enumerate(self.setups):
            for c, value in enumerate(self._row(setup)):
                if isinstance(value, str):
                    item = QTableWidgetItem(value)
                else:
                    text = "-" if value is None else (
                        f"{value:.0f}" if COLUMNS[c] in ("Score", "5 age") else f"{value:,.2f}")
                    item = NumberItem(value, text)
                if COLUMNS[c] == "Direction":
                    item.setForeground(QColor("#3fb950" if value == BULLISH else "#f85149"))
                item.setData(Qt.UserRole, r)
                self.table.setItem(r, c, item)
        self.table.setSortingEnabled(True)
        self.table.sortItems(COLUMNS.index("Score"), Qt.DescendingOrder)
        if self.setups:
            self.table.selectRow(0)
            self.draw_selected()
        else:
            self.chart.show_message("No wave-5 setups found with these settings.")

    def selected_setup(self) -> Setup | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        return self.setups[self.table.item(rows[0].row(), 0).data(Qt.UserRole)]

    def draw_selected(self) -> None:
        setup = self.selected_setup()
        if setup:
            self.chart.show_setup(self.frames[setup.ticker], setup)

    def open_tradingview(self) -> None:
        setup = self.selected_setup()
        if setup:
            webbrowser.open("https://www.tradingview.com/chart/?symbol=" + setup.ticker.replace("-", "."))

    def export_csv(self) -> None:
        if not self.setups:
            QMessageBox.information(self, "Export", "There are no results to export yet.")
            return
        default = str(Path.home() / f"wolfe_waves_{datetime.now():%Y-%m-%d}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Export results", default, "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(COLUMNS)
                writer.writerows(self._row(s) for s in sorted(self.setups, key=lambda s: -s.score))
        except OSError as exc:
            QMessageBox.warning(self, "Export failed", str(exc))

    # -- settings -----------------------------------------------------------
    def _fields(self) -> dict:
        return {"min_price": self.min_price, "min_volume": self.min_volume,
                "tolerance": self.tolerance, "overshoot": self.overshoot, "recent": self.recent}

    def _save(self) -> None:
        s = self.settings
        s.setValue("indexes", "|".join(n for n, c in self.index_boxes.items() if c.isChecked()))
        s.setValue("custom", self.custom.text())
        for key, combo in (("timeframe", self.timeframe), ("direction", self.direction), ("swing", self.swing)):
            s.setValue(key, combo.currentText())
        s.setValue("approaching", int(self.approaching.isChecked()))
        for key, spin in self._fields().items():
            s.setValue(key, spin.value())

    def _restore(self) -> None:
        s = self.settings
        if s.contains("indexes"):
            chosen = str(s.value("indexes", "")).split("|")
            for name, check in self.index_boxes.items():
                check.setChecked(name in chosen)
        self.custom.setText(str(s.value("custom", "")))
        for key, combo in (("timeframe", self.timeframe), ("direction", self.direction), ("swing", self.swing)):
            if s.contains(key):
                combo.setCurrentText(str(s.value(key)))
        self.approaching.setChecked(bool(int(s.value("approaching", 1))))
        for key, spin in self._fields().items():
            if s.contains(key):
                spin.setValue(type(spin.value())(float(s.value(key))))

    def closeEvent(self, event) -> None:
        self._save()
        if self.thread:
            self.stop_scan()
            self.thread.quit()
            if not self.thread.wait(10000):
                event.ignore()
                return
        super().closeEvent(event)
