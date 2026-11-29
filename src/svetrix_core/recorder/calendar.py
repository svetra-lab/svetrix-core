"""Trading calendar and session hours (IST) for the recorder.

Session hours (Finding, SEBI circular read directly, 15 Oct 2026): index and stock derivatives
trade 09:15 to 15:30 until 4 Dec 2026, and to 15:45 from 7 Dec 2026. Holidays come from a file the
owner maintains, because no reliable holiday endpoint has been found. A missing holiday only costs
some duplicate snapshots, and the frozen-data check flags them.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from svetrix_core.common.errors import SvetrixError

IST = timezone(timedelta(hours=5, minutes=30))
SESSION_OPEN = time(9, 15)
LATER_CLOSE_FROM = date(2026, 12, 7)


class CalendarError(SvetrixError):
    """The holiday file is malformed."""


def session_close(day: date) -> time:
    return time(15, 45) if day >= LATER_CLOSE_FROM else time(15, 30)


def load_holidays(path: str | Path) -> frozenset[date]:
    """One ``YYYY-MM-DD`` per line. Blank lines and ``#`` comments are ignored."""
    days: set[date] = set()
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        text = line.split("#", 1)[0].strip()
        if not text:
            continue
        try:
            days.add(date.fromisoformat(text))
        except ValueError as exc:
            raise CalendarError(f"{path}:{number}: not a date: {text!r}") from exc
    return frozenset(days)


class TradingCalendar:
    def __init__(self, holidays: Iterable[date] = ()) -> None:
        self._holidays = frozenset(holidays)

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self._holidays

    def session(self, day: date) -> tuple[datetime, datetime] | None:
        if not self.is_trading_day(day):
            return None
        return (
            datetime.combine(day, SESSION_OPEN, tzinfo=IST),
            datetime.combine(day, session_close(day), tzinfo=IST),
        )

    def is_open(self, now: datetime) -> bool:
        local = now.astimezone(IST)
        window = self.session(local.date())
        return window is not None and window[0] <= local < window[1]

    def next_open(self, now: datetime) -> datetime:
        local = now.astimezone(IST)
        day = local.date()
        for _ in range(15):
            window = self.session(day)
            if window is not None and window[0] > local:
                return window[0]
            day += timedelta(days=1)
        raise CalendarError("no trading day found in the next 15 days; check the holiday file")
