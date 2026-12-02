import json
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from svetrix_core.backfill.plan import (
    Group,
    build_plan,
    estimate,
    grid_symbols,
    index_days,
    months_between,
    parse_contract_symbol,
)
from svetrix_core.backfill.runner import Backfill
from svetrix_core.backfill.store import CandleStore
from svetrix_core.data.store import StoreError
from svetrix_core.marketdata.groww.client import IST
from svetrix_core.marketdata.providers import (
    ProviderAuthError,
    ProviderLimit,
    ProviderUnavailable,
)
from svetrix_core.marketdata.records import Candle


def daily(day, open_):
    return Candle(
        "groww",
        "NSE:CASH:NSE-NIFTY",
        datetime(day.year, day.month, day.day, tzinfo=IST),
        "1d",
        open_,
        open_,
        open_,
        open_,
    )


def minute(symbol, day, i):
    ts = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST) + timedelta(minutes=i)
    return Candle("groww", f"NSE:FNO:{symbol}", ts, "1m", 100.0, 101.0, 99.0, 100.5, 10)


class FakeProvider:
    def __init__(self):
        # Mon 2 to Fri 6 Dec 2026, with Wed 4 Dec a holiday (no candle), expiry Fri 6 Dec.
        self.days = {
            date(2026, 11, 30): 25000.0,
            date(2026, 12, 1): 25100.0,
            date(2026, 12, 3): 25200.0,
            date(2026, 12, 4): 25300.0,
            date(2026, 12, 7): 25400.0,
        }
        self.calls = []

    def get_candles(self, key, interval, start, end):
        self.calls.append((key, interval))
        if interval == "1d":
            return [
                daily(d, o) for d, o in sorted(self.days.items()) if start.date() <= d < end.date()
            ]
        return self.series(key, start.date())

    series = staticmethod(lambda key, day: [minute(key.split(":", 2)[2], day, i) for i in range(3)])

    def get_expiries(self, underlying, year, month=None):
        return [date(2026, 12, 4)] if (year, month) == (2026, 12) else []

    def get_contracts(self, underlying, expiry):
        out = [
            f"NSE-NIFTY-04Dec26-{k}-{s}"
            for k in (23000, 24000, 25000, 25200, 25400, 26000, 27000)
            for s in ("CE", "PE")
        ]
        return [*out, "NSE-NIFTY-04Dec26-FUT"]


def test_parse_contract_symbol():
    assert parse_contract_symbol("NSE-NIFTY-01Dec26-25600-CE") == (25600.0, "CE")
    for bad in ("NSE-NIFTY-01Dec26-FUT", "garbage", "NSE-NIFTY-01Dec26-x-CE"):
        with pytest.raises(ValueError):
            parse_contract_symbol(bad)


def test_months_between():
    assert months_between(date(2025, 11, 5), date(2026, 2, 1)) == [
        (2025, 11),
        (2025, 12),
        (2026, 1),
        (2026, 2),
    ]


def test_trading_days_and_opens_come_from_the_index_candles():
    got = index_days(FakeProvider(), "NSE:CASH:NSE-NIFTY", date(2026, 11, 25), date(2026, 12, 7))
    assert got[date(2026, 12, 3)] == 25200.0 and date(2026, 12, 2) not in got


def test_plan_picks_the_last_sessions_before_expiry_and_a_strike_band():
    groups = build_plan(
        FakeProvider(), "NIFTY", date(2026, 11, 1), date(2026, 12, 31), sessions=3, band=0.05
    )
    assert [g.trade_date for g in groups] == [
        date(2026, 12, 1),
        date(2026, 12, 3),
        date(2026, 12, 4),
    ]
    last = groups[-1]
    assert last.expiry == date(2026, 12, 4) and last.spot_open == 25300.0
    strikes = sorted({parse_contract_symbol(s)[0] for s in last.symbols})
    assert strikes == [25000.0, 25200.0, 25400.0, 26000.0]  # 25300 +- 5% = 24035..26565
    assert all("FUT" not in s for s in last.symbols) and len(last.symbols) == 8


def test_plan_respects_the_date_range_and_validates_arguments():
    assert build_plan(FakeProvider(), "NIFTY", date(2026, 12, 5), date(2026, 12, 31)) == []
    with pytest.raises(ValueError):
        build_plan(FakeProvider(), "NIFTY", date(2026, 11, 1), date(2026, 12, 31), sessions=0)
    with pytest.raises(ValueError):
        build_plan(FakeProvider(), "NIFTY", date(2026, 11, 1), date(2026, 12, 31), band=1.5)


def test_estimate_counts_requests_and_hours():
    g = Group("NIFTY", date(2026, 12, 4), date(2026, 12, 3), 25000.0, ("a", "b", "c", "d"))
    assert estimate([g, g], 2.0) == (8, pytest.approx(8 / 2 / 3600))


def group(n=3, day=date(2026, 12, 3)):
    return Group(
        "NIFTY",
        date(2026, 12, 4),
        day,
        25000.0,
        tuple(f"NSE-NIFTY-04Dec26-{25000 + 50 * i}-CE" for i in range(n)),
    )


def test_store_roundtrip_and_resume_marker(tmp_path):
    store = CandleStore(tmp_path / "s")
    g = group()
    assert not store.is_done(g)
    data = {s: [minute(s, g.trade_date, i) for i in range(2)] for s in g.symbols[:2]}
    store.write(g, data, {g.symbols[2]: "ProviderUnavailable"})
    assert store.is_done(g)
    df = pl.read_parquet(store.data_path(g))
    assert df.height == 4 and set(df["option_type"]) == {"CE"} and "open_interest" not in df.columns
    manifest = json.loads(store.manifest_path(g).read_text())
    assert manifest["contracts_with_data"] == 2 and manifest["failed"] == {
        g.symbols[2]: "ProviderUnavailable"
    }


def test_store_refuses_a_git_repository(tmp_path):
    (tmp_path / "r" / ".git").mkdir(parents=True)
    with pytest.raises(StoreError):
        CandleStore(tmp_path / "r" / "d")


class Scripted(FakeProvider):
    def __init__(self, behaviours):
        super().__init__()
        self.behaviours = behaviours  # symbol -> list of exceptions then a result
        self.count = {}

    def get_candles(self, key, interval, start, end):
        symbol = key.split(":", 2)[2]
        self.count[symbol] = self.count.get(symbol, 0) + 1
        steps = self.behaviours.get(symbol, [])
        if steps and self.count[symbol] <= len(steps):
            step = steps[self.count[symbol] - 1]
            if isinstance(step, Exception):
                raise step
        return self.series(key, start.date())


def run(tmp_path, provider, groups, **kw):
    sleeps = []
    store = CandleStore(tmp_path / "s")
    b = Backfill(provider, store, sleep=sleeps.append, log_path=tmp_path / "log.jsonl", **kw)
    return b.run(groups), sleeps, store


def test_a_full_run_writes_each_group_once_and_resumes(tmp_path):
    groups = [group(day=date(2026, 12, 1)), group(day=date(2026, 12, 3))]
    report, _, store = run(tmp_path, Scripted({}), groups)
    assert report.groups_done == 2 and report.requests == 6 and report.candles == 18
    again = Backfill(Scripted({}), store, sleep=lambda s: None).run(groups)
    assert again.groups_done == 0 and again.groups_skipped == 2 and again.requests == 0


def test_rate_limits_wait_and_retry(tmp_path):
    g = group()
    provider = Scripted({g.symbols[0]: [ProviderLimit("429"), ProviderLimit("429")]})
    report, sleeps, _ = run(tmp_path, provider, [g])
    assert sleeps == [30.0, 60.0] and report.failed_contracts == 0 and report.groups_done == 1


def test_network_errors_back_off_then_the_contract_is_recorded_as_failed(tmp_path):
    g = group()
    provider = Scripted({g.symbols[1]: [ProviderUnavailable("x")] * 10})
    report, sleeps, store = run(tmp_path, provider, [g])
    assert report.failed_contracts == 1 and report.groups_done == 1
    assert sleeps[:3] == [5.0, 10.0, 20.0]
    assert json.loads(store.manifest_path(g).read_text())["failed"] == {
        g.symbols[1]: "ProviderUnavailable"
    }


def test_an_auth_failure_stops_the_run_and_writes_nothing_for_that_group(tmp_path):
    groups = [group(day=date(2026, 12, 1)), group(day=date(2026, 12, 3))]
    provider = Scripted({groups[0].symbols[1]: [ProviderAuthError("refused")]})
    report, _, store = run(tmp_path, provider, groups)
    assert report.stopped == "authentication failed" and report.groups_done == 0
    assert not store.is_done(groups[0]) and report.errors


def test_the_stop_time_ends_the_run_cleanly_between_groups(tmp_path):
    groups = [group(day=date(2026, 12, 1)), group(day=date(2026, 12, 3))]
    times = iter(
        [datetime(2026, 12, 5, 2, 0, tzinfo=UTC)] + [datetime(2026, 12, 5, 4, 0, tzinfo=UTC)] * 50
    )
    stop = datetime(2026, 12, 5, 3, 0, tzinfo=UTC)
    store = CandleStore(tmp_path / "s")
    report = Backfill(
        Scripted({}), store, stop_at=stop, now=lambda: next(times), sleep=lambda s: None
    ).run(groups)
    assert report.stopped == "stop time reached" and report.groups_done == 1


def test_contracts_that_never_traded_are_normal(tmp_path):
    g = group()

    class Quiet(Scripted):
        def get_candles(self, key, interval, start, end):
            return []

    report, _, store = run(tmp_path, Quiet({}), [g])
    assert report.groups_done == 1 and report.failed_contracts == 0 and report.candles == 0
    assert pl.read_parquet(store.data_path(g)).is_empty()


def test_a_provider_that_keeps_failing_stops_the_run_without_writing_the_group(tmp_path):
    g = group(n=8)
    behaviours = {s: [ProviderUnavailable("x")] * 10 for s in g.symbols}
    report, _, store = run(tmp_path, Scripted(behaviours), [g, group(day=date(2026, 12, 4))])
    assert report.stopped == "provider keeps failing" and report.groups_done == 0
    assert not store.is_done(g)  # nothing written, so a re-run redoes the group


def test_one_failure_among_successes_does_not_stop_the_run(tmp_path):
    g = group(n=8)
    report, _, store = run(tmp_path, Scripted({g.symbols[2]: [ProviderUnavailable("x")] * 10}), [g])
    assert report.groups_done == 1 and report.failed_contracts == 1 and store.is_done(g)


def test_every_file_has_a_utc_timestamp_column_even_when_empty(tmp_path):
    store = CandleStore(tmp_path / "s")
    empty = group()
    store.write(empty, {}, {})
    assert pl.read_parquet_schema(store.data_path(empty))["ts"] == pl.Datetime("us", "UTC")
    other = group()
    other_store = CandleStore(tmp_path / "t")
    data = {s: [minute(s, other.trade_date, i) for i in range(2)] for s in other.symbols[:1]}
    other_store.write(other, data, {})
    assert pl.read_parquet_schema(other_store.data_path(other))["ts"] == pl.Datetime("us", "UTC")


def test_grid_symbols_cover_the_band_on_the_strike_grid():
    syms = grid_symbols("NIFTY", date(2026, 7, 7), 24010.0, 24160.0, 50.0)
    assert syms == [
        f"NSE-NIFTY-07Jul26-{k}-{s}" for k in (24050, 24100, 24150) for s in ("CE", "PE")
    ]


def test_a_thin_listing_is_filled_from_the_grid_and_a_full_one_is_not():
    provider = FakeProvider()  # 7 listed contracts per side: 14 symbols, 8 inside the 5% band
    plain = build_plan(provider, "NIFTY", date(2026, 12, 1), date(2026, 12, 7), sessions=1)
    thin = build_plan(
        provider, "NIFTY", date(2026, 12, 1), date(2026, 12, 7), sessions=1, fill_thin=100
    )
    full = build_plan(
        provider, "NIFTY", date(2026, 12, 1), date(2026, 12, 7), sessions=1, fill_thin=2
    )
    assert full[0].symbols == plain[0].symbols
    assert len(thin[0].symbols) > len(plain[0].symbols)
    assert set(plain[0].symbols) <= set(thin[0].symbols)
    assert all(s.startswith("NSE-NIFTY-04Dec26-") for s in thin[0].symbols)


def test_build_plan_rejects_bad_fill_settings():
    with pytest.raises(ValueError, match="fill_thin"):
        build_plan(FakeProvider(), "NIFTY", date(2026, 12, 1), date(2026, 12, 7), fill_thin=-1)


def test_a_group_planned_with_more_contracts_than_before_is_not_done(tmp_path):
    provider = FakeProvider()
    store = CandleStore(tmp_path)
    plain = build_plan(provider, "NIFTY", date(2026, 12, 1), date(2026, 12, 7), sessions=1)[0]
    store.write(
        plain, {s: provider.series(f"NSE:FNO:{s}", plain.trade_date) for s in plain.symbols}, {}
    )
    assert store.is_done(plain)
    wider = build_plan(
        provider, "NIFTY", date(2026, 12, 1), date(2026, 12, 7), sessions=1, fill_thin=100
    )[0]
    assert not store.is_done(wider)
