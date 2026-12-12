"""Candlestick chart with the Wolfe wave drawn on top."""
from __future__ import annotations

import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QPainter, QPicture

from .wolfe import BULLISH, Setup

BG = "#10151c"
UP = "#26a69a"
DOWN = "#ef5350"
WAVE = "#ffd54f"
LINES = "#64b5f6"
TARGET = "#69f0ae"
STOP = "#ff8a80"


class Candles(pg.GraphicsObject):
    def __init__(self, df: pd.DataFrame):
        super().__init__()
        self.picture = QPicture()
        painter = QPainter(self.picture)
        for x, row in enumerate(df.itertuples()):
            color = UP if row.Close >= row.Open else DOWN
            painter.setPen(pg.mkPen(color))
            painter.setBrush(pg.mkBrush(color))
            painter.drawLine(QPointF(x, row.Low), QPointF(x, row.High))
            body = row.Close - row.Open
            painter.drawRect(QRectF(x - 0.32, row.Open, 0.64, body if body else 1e-9))
        painter.end()

    def paint(self, painter, *args):
        painter.drawPicture(0, 0, self.picture)

    def boundingRect(self):
        return QRectF(self.picture.boundingRect())


class DateAxis(pg.AxisItem):
    def __init__(self):
        super().__init__(orientation="bottom")
        self.setHeight(32)
        self.index: pd.DatetimeIndex | None = None
        self.intraday = False

    def tickStrings(self, values, scale, spacing):
        out = []
        for v in values:
            i = int(round(v))
            if self.index is None or not 0 <= i < len(self.index):
                out.append("")
            else:
                out.append(self.index[i].strftime("%m-%d %H:%M" if self.intraday else "%b %d '%y"))
        return out


class ChartWidget(pg.PlotWidget):
    def __init__(self):
        self.axis = DateAxis()
        super().__init__(axisItems={"bottom": self.axis}, background=BG)
        self.showGrid(x=True, y=True, alpha=0.15)
        self.setMouseEnabled(x=True, y=True)
        self.show_message("Run a scan, then click a result to see its wave.")

    def show_message(self, text: str) -> None:
        self.clear()
        self.axis.index = None
        self.setTitle(text, color="#9aa7b5", size="11pt")

    def _segment(self, xs, ys, color, width=1.5, dashed=False):
        style = Qt.DashLine if dashed else Qt.SolidLine
        self.plot(xs, ys, pen=pg.mkPen(color, width=width, style=style))

    def _label(self, text, x, y, color, anchor, bold=False):
        item = pg.TextItem(text, color=color, anchor=anchor)
        if bold:
            font = QFont()
            font.setPointSize(13)
            font.setBold(True)
            item.setFont(font)
        item.setPos(x, y)
        self.addItem(item, ignoreBounds=True)

    def show_setup(self, df: pd.DataFrame, setup: Setup) -> None:
        self.clear()
        df = df.dropna(subset=["High", "Low", "Close"]).copy()
        if "Open" not in df:
            df["Open"] = df["Close"]
        df["Open"] = df["Open"].fillna(df["Close"])
        self.axis.index = df.index
        self.axis.intraday = len(df) > 1 and (df.index[-1] - df.index[-2]) < pd.Timedelta(hours=20)
        self.addItem(Candles(df))

        pts = setup.points
        (i1, p1), (i2, p2), (i3, p3), (i4, p4) = pts[:4]
        last = len(df) - 1
        future = last + max(5, min(setup.eta_bars, 40))

        def extend(ia, pa, ib, pb, color, dashed=True, width=1.5):
            slope = (pb - pa) / (ib - ia)
            self._segment([ia, future], [pa, pa + slope * (future - ia)], color, width, dashed)
            return pa + slope * (future - ia)

        end13 = extend(i1, p1, i3, p3, LINES, width=2)
        extend(i2, p2, i4, p4, LINES)
        end14 = extend(i1, p1, i4, p4, TARGET, width=2)
        self._label("1-3", future, end13, LINES, (0, 0.5))
        self._label("Target (1-4)", future, end14, TARGET, (0, 0.5))

        i0, p0 = setup.start  # the move into point 1
        self._segment([i0] + [p[0] for p in pts], [p0] + [p[1] for p in pts], WAVE, 2.5)
        if len(pts) == 4:  # wave 5 still on its way
            self._segment([i4, last], [p4, setup.close], WAVE, 2.5)
            self._segment([last, last + 3], [setup.close, setup.line13], WAVE, 2, True)

        bullish = setup.direction == BULLISH
        lows = {0, 2, 4} if bullish else {1, 3}
        for n, (x, y) in enumerate(pts):
            self._label(str(n + 1), x, y, WAVE, (0.5, -0.1) if n in lows else (0.5, 1.1), bold=True)
        if len(pts) == 4:
            self._label("5?", last + 3, setup.line13, WAVE,
                        (0.5, -0.1) if bullish else (0.5, 1.1), bold=True)

        self._segment([i4, future], [setup.stop, setup.stop], STOP, 1.2, True)
        self._label("Stop", future, setup.stop, STOP, (0, 0.5))

        self.setTitle(f"{setup.ticker}  ·  {setup.direction} wave 5  ·  {setup.status}",
                      color="#e6edf3", size="12pt")
        first = max(0, i0 - 15)
        window = df.iloc[first:]
        levels = [window["Low"].min(), window["High"].max(), setup.target, setup.stop, end13, end14]
        near = [v for v in levels
                if window["Low"].min() * 0.8 <= v <= window["High"].max() * 1.2]
        self.setXRange(first, future + 14, padding=0)
        self.setYRange(min(near), max(near), padding=0.08)
