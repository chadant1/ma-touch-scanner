"""First-touch alerts: which events are new, and a log of them that survives restarts.

Two kinds of alert are raised for each stock + moving average:
  * "approaching" - price is within the 'close within' % and the next touch would be the
                    first one since price crossed to this side of the MA;
  * "first_touch" - price has touched the MA for the first time since crossing.
Each is raised once per run (a run starts when price crosses the MA), so repeated
scans do not repeat the same alert.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from scanner import TIMEFRAMES, Hit, bar_label

MAX_LOG = 1000
MAX_SEEN = 20000


@dataclass
class Alert:
    time: str            # when the alert was raised (local ISO time)
    kind: str            # "approaching" or "first_touch"
    ticker: str
    name: str
    ma_label: str
    approach: str        # "From above" / "From below"
    price: float
    ma_value: float
    distance_pct: float
    closest_pct: float
    bar_date: str
    timeframe: str
    key: str

    @property
    def title(self) -> str:
        frm = self.approach.lower()
        if self.kind == "first_touch":
            return f"{self.ticker}: 1st touch of {self.ma_label} {frm}"
        return f"{self.ticker}: approaching 1st touch of {self.ma_label} {frm} ({self.closest_pct:.2f}% away)"

    @property
    def detail(self) -> str:
        tf = TIMEFRAMES.get(self.timeframe, self.timeframe)
        return (f"{tf} bar {self.bar_date} · price {self.price:,.2f} · "
                f"{self.ma_label} {self.ma_value:,.2f} ({self.distance_pct:+.2f}%)")


def alert_kind(h: Hit) -> str | None:
    if h.is_first_touch:
        return "first_touch"
    if h.is_approaching_first:
        return "approaching"
    return None


def alert_key(h: Hit, kind: str) -> str:
    run = h.run_start.strftime("%Y-%m-%d") if h.run_start is not None else "?"
    return f"{h.timeframe}|{h.ticker}|{h.ma_label}|{kind}|{run}"


class AlertLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.alerts: list[Alert] = []
        self.seen: list[str] = []
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.alerts = [Alert(**a) for a in data.get("alerts", [])]
            self.seen = list(data.get("seen", []))
        except Exception:
            self.alerts, self.seen = [], []

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({
                "alerts": [asdict(a) for a in self.alerts[-MAX_LOG:]],
                "seen": self.seen[-MAX_SEEN:],
            }), encoding="utf-8")
        except Exception:
            pass

    def process(self, hits: list[Hit], now: datetime | None = None) -> list[Alert]:
        """Record and return alerts that have not been raised before."""
        now = now or datetime.now()
        seen = set(self.seen)
        new: list[Alert] = []
        for h in hits:
            kind = alert_kind(h)
            if not kind:
                continue
            key = alert_key(h, kind)
            if key in seen:
                continue
            seen.add(key)
            self.seen.append(key)
            new.append(Alert(
                time=now.isoformat(timespec="seconds"), kind=kind, ticker=h.ticker, name=h.name,
                ma_label=h.ma_label, approach=h.approach, price=h.last_close, ma_value=h.ma_value,
                distance_pct=h.distance_pct, closest_pct=h.closest_pct,
                bar_date=bar_label(h.bar_date, h.timeframe), timeframe=h.timeframe, key=key,
            ))
        # First touches before approaches, then by ticker.
        new.sort(key=lambda a: (a.kind != "first_touch", a.ticker))
        if new:
            self.alerts.extend(new)
            self.alerts = self.alerts[-MAX_LOG:]
            self.save()
        return new

    def clear(self):
        """Empty the visible log but keep remembering what was already alerted."""
        self.alerts = []
        self.save()
