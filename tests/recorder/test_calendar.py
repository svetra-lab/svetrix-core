from datetime import UTC, date, datetime

import pytest

from svetrix_core.recorder.calendar import (
    IST,
    CalendarError,
    TradingCalendar,
    load_holidays,
    session_close,
)


def ist(*args):
    return datetime(*args, tzinfo=IST)


def test_weekends_and_holidays_are_not_trading_days():
    cal = TradingCalendar([date(2026, 12, 2)])
    assert cal.is_trading_day(date(2026, 12, 1))  # Tuesday
    assert not cal.is_trading_day(date(2026, 12, 2))  # listed holiday
    assert not cal.is_trading_day(date(2026, 11, 28))  # Saturday
    assert not cal.is_trading_day(date(2026, 11, 29))  # Sunday


def test_session_hours_change_on_7_december_2026():
    assert str(session_close(date(2026, 12, 4))) == "15:30:00"
    assert str(session_close(date(2026, 12, 7))) == "15:45:00"


def test_is_open_respects_the_boundaries():
    cal = TradingCalendar()
    assert not cal.is_open(ist(2026, 12, 1, 9, 14, 59))
    assert cal.is_open(ist(2026, 12, 1, 9, 15, 0))
    assert cal.is_open(ist(2026, 12, 1, 15, 29, 59))
    assert not cal.is_open(ist(2026, 12, 1, 15, 30, 0))
    assert cal.is_open(ist(2026, 12, 8, 15, 44, 0))  # later close
    assert not cal.is_open(ist(2026, 11, 29, 11, 0, 0))  # Sunday


def test_is_open_accepts_utc_times():
    cal = TradingCalendar()
    assert cal.is_open(datetime(2026, 12, 1, 4, 0, tzinfo=UTC))  # 09:30 IST


def test_next_open_skips_weekends_and_holidays():
    cal = TradingCalendar([date(2026, 12, 1)])
    assert cal.next_open(ist(2026, 11, 27, 16, 0)) == ist(2026, 11, 30, 9, 15)  # Fri to Mon
    assert cal.next_open(ist(2026, 11, 30, 16, 0)) == ist(2026, 12, 2, 9, 15)  # Tue is a holiday
    assert cal.next_open(ist(2026, 12, 2, 8, 0)) == ist(2026, 12, 2, 9, 15)


def test_next_open_gives_up_when_the_calendar_is_all_holidays():
    every = [date(2026, 12, 1 + i) for i in range(30)]
    with pytest.raises(CalendarError):
        TradingCalendar(every).next_open(ist(2026, 12, 1, 8, 0))


def test_load_holidays_ignores_comments_and_rejects_bad_lines(tmp_path):
    good = tmp_path / "h.txt"
    good.write_text("# NSE holidays\n2026-12-25  # Christmas\n\n2026-01-26\n")
    assert load_holidays(good) == frozenset({date(2026, 12, 25), date(2026, 1, 26)})
    bad = tmp_path / "bad.txt"
    bad.write_text("2026-12-25\nnot a date\n")
    with pytest.raises(CalendarError, match="bad.txt:2"):
        load_holidays(bad)
