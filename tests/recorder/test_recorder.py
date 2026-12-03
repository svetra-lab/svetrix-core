import json
from datetime import UTC, date, datetime, timedelta

import polars as pl

from svetrix_core.marketdata.providers import (
    HealthTracker,
    ProviderAuthError,
    ProviderUnavailable,
)
from svetrix_core.marketdata.records import (
    ChainRow,
    ChainSnapshot,
    DepthLevel,
    DepthSnapshot,
    Quote,
)
from svetrix_core.recorder.recorder import Recorder, RecorderConfig
from svetrix_core.recorder.writer import SnapshotWriter

START = datetime(2026, 11, 30, 4, 0, 0, tzinfo=UTC)  # 09:30 IST, Monday
EXPIRIES = [date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 15), date(2026, 12, 22)]


class Clock:
    def __init__(self):
        self.t = START

    def __call__(self):
        self.t += timedelta(seconds=1)
        return self.t


class FakeProvider:
    def __init__(self, clock):
        self.clock = clock
        self.expiry_calls = 0
        self.chain_calls = []
        self.depth_calls = []
        self.fail_chain = None  # exception to raise on the next chain calls
        self.fail_chain_times = 0
        self.vary = True
        self.spot = 25607.2
        self.chain_expiry_override = None

    def get_expiries(self, underlying, year, month=None):
        self.expiry_calls += 1
        return [d for d in EXPIRIES if (d.year, d.month) == (year, month)]

    def get_option_chain(self, underlying, expiry):
        self.chain_calls.append(expiry)
        if self.fail_chain is not None and self.fail_chain_times > 0:
            self.fail_chain_times -= 1
            raise self.fail_chain
        now = self.clock()
        bump = len(self.chain_calls) if self.vary else 0
        rows = []
        for strike in range(25400, 25801, 50):
            for side in ("CE", "PE"):
                rows.append(
                    ChainRow(
                        float(strike), side, last=100.0 + bump, open_interest=1000,
                        volume=10 + bump, trading_symbol=f"N{strike}{side}",
                    )
                )  # fmt: skip
        return ChainSnapshot(
            "groww",
            underlying,
            self.chain_expiry_override or expiry,
            self.spot,
            now,
            now,
            tuple(rows),
            True,
        )

    def get_quote_and_depth(self, key):
        self.depth_calls.append(key)
        now = self.clock()
        q = Quote(
            "groww",
            key,
            now,
            now,
            bid=99.0,
            ask=101.0,
            last=100.0,
            volume=5,
            exchange_ts_is_estimated=True,
        )
        d = DepthSnapshot(
            "groww", key, now, now, (DepthLevel(99.0, 50, 2),), (DepthLevel(101.0, 40, 1),), True
        )
        return q, d


def setup(tmp_path, **config):
    clock = Clock()
    provider = FakeProvider(clock)
    writer = SnapshotWriter(tmp_path / "store")
    recorder = Recorder(provider, writer, RecorderConfig(**config), HealthTracker(1, 3), clock)
    return recorder, provider, writer, tmp_path / "store"


def events(root):
    out = []
    for f in sorted((root / "events").glob("*.jsonl")):
        out += [json.loads(x) for x in f.read_text().splitlines()]
    return out


def chain_files(root):
    return sorted((root / "chain").rglob("*.parquet"))


def test_a_chain_cycle_records_the_nearest_expiries(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=3)
    report = rec.chain_cycle()
    assert report.recorded == 3 and report.failed == 0 and prov.chain_calls == EXPIRIES[:3]
    assert len(chain_files(root)) == 3 and rec.health.state == "ok"
    assert [e["kind"] for e in events(root)] == ["chain_cycle"]


def test_expiries_are_looked_up_once_a_day(tmp_path):
    rec, prov, *_ = setup(tmp_path)
    rec.chain_cycle()
    rec.chain_cycle()
    assert prov.expiry_calls == 2  # current and next month, on the first cycle only


def test_a_failure_opens_a_gap_and_writes_nothing_for_it(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=1)
    prov.fail_chain, prov.fail_chain_times = ProviderUnavailable("timeout"), 1
    report = rec.chain_cycle()
    assert report.failed == 1 and report.recorded == 0
    assert chain_files(root) == []  # no data was invented
    assert rec.health.state == "degraded" and rec.health.open_gap() is not None
    failure = [e for e in events(root) if e["kind"] == "provider_failure"][0]
    assert failure["error"] == "ProviderUnavailable" and failure["state"] == "degraded"


def test_recovery_closes_the_gap_and_logs_it(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=1)
    prov.fail_chain, prov.fail_chain_times = ProviderUnavailable("timeout"), 1
    rec.chain_cycle()
    report = rec.chain_cycle()
    assert report.recorded == 1 and rec.health.state == "ok" and rec.health.open_gap() is None
    closed = [e for e in events(root) if e["kind"] == "gap_closed"]
    assert len(closed) == 1 and "ProviderUnavailable" in closed[0]["reason"]


def test_an_auth_failure_stops_the_cycle_after_one_call(tmp_path):
    rec, prov, *_ = setup(tmp_path, n_expiries=3)
    prov.fail_chain, prov.fail_chain_times = ProviderAuthError("refused"), 10
    report = rec.chain_cycle()
    assert report.failed == 1 and len(prov.chain_calls) == 1


def test_a_frozen_feed_is_flagged_after_repeated_identical_chains(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=1, frozen_after=3, frozen_spot_after=99)
    prov.vary = False
    for _ in range(3):
        rec.chain_cycle()
    codes = [pl.read_parquet(f)["issue_codes"][0] for f in chain_files(root)]
    assert codes.count("") == 2 and codes[-1] == "frozen_chain"


def test_a_spot_that_repeats_is_blocked_from_the_third_cycle(tmp_path):
    # Seen every session 30 Nov to 3 Dec 2026: the spot repeats for 5 minutes, 15:15 to 15:19.
    rec, prov, _, root = setup(tmp_path, n_expiries=1)
    for spot in (25600.0, 25600.05, 25613.65, 25613.65, 25613.65, 25613.65, 25795.95):
        prov.spot = spot
        rec.chain_cycle()
    frames = [pl.read_parquet(f) for f in chain_files(root)]
    codes = [f["issue_codes"][0] for f in frames]
    valid = [bool(f["valid"][0]) for f in frames]
    assert codes == ["", "", "", "", "spot_frozen", "spot_frozen", ""]
    assert valid == [True, True, True, True, False, False, True]


def test_a_spot_that_moves_every_cycle_is_never_flagged(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=1)
    for i in range(6):
        prov.spot = 25600.0 + 0.05 * i
        rec.chain_cycle()
    assert all("spot_frozen" not in pl.read_parquet(f)["issue_codes"][0] for f in chain_files(root))


def test_each_expiry_counts_its_own_repeats(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=2, frozen_spot_after=2)
    prov.spot = 25600.0
    rec.chain_cycle()
    report = rec.chain_cycle()
    assert report.issue_codes.count("spot_frozen") == 2  # one per expiry, not one per cycle


def test_bad_data_is_stored_flagged_not_dropped(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=1)
    prov.chain_expiry_override = date(2026, 11, 1)  # an expired contract
    report = rec.chain_cycle()
    assert report.recorded == 1
    df = pl.read_parquet(chain_files(root)[0])
    assert df["valid"][0] is False and "expired_contract" in df["issue_codes"][0]


def test_depth_waits_for_a_chain_then_samples_the_money(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=1, depth_strikes_each_side=2)
    assert rec.depth_cycle().skipped == "no chain recorded yet"
    rec.chain_cycle()
    report = rec.depth_cycle()
    # ATM 25600 plus 2 strikes each side = 5 strikes, calls and puts = 10 contracts
    assert report.recorded == 10 and len(prov.depth_calls) == 10
    assert {k.rsplit(":", 1)[1][1:6] for k in prov.depth_calls} == {
        "25500",
        "25550",
        "25600",
        "25650",
        "25700",
    }
    assert all(k.startswith("NSE:FNO:") for k in prov.depth_calls)
    quotes = pl.read_parquet(next((root / "quotes").rglob("*.parquet")))
    depth = pl.read_parquet(next((root / "depth").rglob("*.parquet")))
    assert quotes.height == 10 and depth.height == 20 and set(depth["side"]) == {"bid", "ask"}


def test_a_depth_failure_is_recorded_and_the_sweep_continues(tmp_path):
    rec, prov, _, root = setup(tmp_path, n_expiries=1, depth_strikes_each_side=0)
    rec.chain_cycle()
    original = prov.get_quote_and_depth
    calls = {"n": 0}

    def flaky(key):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProviderUnavailable("blip")
        return original(key)

    prov.get_quote_and_depth = flaky
    report = rec.depth_cycle()
    assert report.failed == 1 and report.recorded == 1
    assert any(e["kind"] == "provider_failure" and e.get("instrument") for e in events(root))


def test_a_refused_next_month_lookup_does_not_stop_recording(tmp_path):
    from svetrix_core.marketdata.providers import ProviderBadRequest

    rec, prov, _, root = setup(tmp_path, n_expiries=2)
    prov.clock.t = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)  # December: next month is next year
    real = prov.get_expiries
    asked = []

    def refuse_next_month(underlying, year, month=None):
        asked.append((year, month))
        if len(asked) == 2:
            raise ProviderBadRequest("provider returned HTTP 400: Year cannot be in the future")
        return real(underlying, year, month)

    prov.get_expiries = refuse_next_month
    report = rec.chain_cycle()
    assert report.failed == 0 and report.recorded == 2 and len(asked) == 2


def test_a_refused_current_month_lookup_is_still_a_failure(tmp_path):
    from svetrix_core.marketdata.providers import ProviderBadRequest

    rec, prov, _, root = setup(tmp_path)

    def refuse(underlying, year, month=None):
        raise ProviderBadRequest("provider returned HTTP 400: nope")

    prov.get_expiries = refuse
    report = rec.chain_cycle()
    assert report.failed >= 1 and [
        e["step"] for e in events(root) if e["kind"] == "provider_failure"
    ] == ["expiries"]
