"""The recorder: option-chain cycles and at-the-money depth sweeps, resilient to provider failure.

Rules, from the data architecture:
- Only this module talks to a provider. Engines read the store.
- A provider failure produces a labelled gap and a degraded state, never guessed data.
- Every failed validation is stored with its issue codes. Nothing is repaired.
- It records and flags. It never trades, and no order call exists anywhere in Svetrix.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Protocol

from svetrix_core.marketdata.providers import (
    HealthTracker,
    ProviderAuthError,
    ProviderBadRequest,
    ProviderDataError,
    ProviderError,
)
from svetrix_core.marketdata.records import ChainSnapshot, DepthSnapshot, Quote
from svetrix_core.marketdata.validation import BLOCK, WARN, Issue, check_chain, check_quote
from svetrix_core.recorder.writer import SnapshotWriter


class RecorderProvider(Protocol):
    def get_expiries(self, underlying: str, year: int, month: int | None = None) -> list[date]: ...

    def get_option_chain(self, underlying: str, expiry: date) -> ChainSnapshot: ...

    def get_quote_and_depth(self, instrument_key: str) -> tuple[Quote, DepthSnapshot]: ...


@dataclass(frozen=True)
class RecorderConfig:
    underlying: str = "NIFTY"
    n_expiries: int = 3  # nearest expiries to record
    depth_strikes_each_side: int = 5  # sample the at-the-money strike plus this many each side
    frozen_after: int = 5  # identical chains in a row that count as a frozen feed
    frozen_spot_after: int = 3  # identical spots in a row that count as a stale spot


@dataclass
class CycleReport:
    kind: str
    recorded: int = 0
    failed: int = 0
    skipped: str = ""
    issue_codes: list[str] = field(default_factory=list)


def _chain_fingerprint(snap: ChainSnapshot) -> str:
    h = hashlib.sha256()
    h.update(repr(snap.spot).encode())
    for r in snap.rows:
        h.update(repr((r.strike, r.option_type, r.last, r.open_interest, r.volume)).encode())
    return h.hexdigest()


class Recorder:
    def __init__(
        self,
        provider: RecorderProvider,
        writer: SnapshotWriter,
        config: RecorderConfig = RecorderConfig(),
        health: HealthTracker | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._provider = provider
        self._writer = writer
        self._config = config
        self.health = health or HealthTracker(degraded_after=1, down_after=5)
        self._now = now
        self._expiries: list[date] = []
        self._expiries_day: date | None = None
        self._latest_chain: dict[date, ChainSnapshot] = {}
        self._fingerprints: dict[date, tuple[str, int]] = {}
        self._spot_runs: dict[date, tuple[float, int]] = {}

    # -- helpers --------------------------------------------------------------------------------
    def _fail(self, report: CycleReport, when: datetime, exc: ProviderError, **where: str) -> None:
        report.failed += 1
        self.health.record_failure(when, f"{type(exc).__name__}: {exc}")
        self._writer.log_event(
            when,
            "provider_failure",
            error=type(exc).__name__,
            detail=str(exc),
            state=self.health.state,
            **where,
        )

    def _succeed(self, when: datetime) -> None:
        before = len(self.health.gaps)
        self.health.record_success(when)
        if len(self.health.gaps) > before:
            gap = self.health.gaps[-1]
            self._writer.log_event(
                when, "gap_closed", start=gap.start, end=gap.end, reason=gap.reason
            )

    def _refresh_expiries(self, when: datetime) -> None:
        today = when.astimezone(UTC).date()
        if self._expiries_day == today and self._expiries:
            return
        months = [
            (today.year, today.month),
            (today.year + (today.month == 12), today.month % 12 + 1),
        ]
        found: list[date] = list(self._provider.get_expiries(self._config.underlying, *months[0]))
        try:
            found.extend(self._provider.get_expiries(self._config.underlying, *months[1]))
        except ProviderBadRequest:
            # Next month is best effort: in December the provider refuses next year
            # ("Year cannot be in the future"). The current month alone has the weeklies.
            pass
        upcoming = sorted({d for d in found if d >= today})
        if not upcoming:
            raise ProviderDataError("no upcoming expiries found")
        self._expiries = upcoming[: self._config.n_expiries]
        self._expiries_day = today

    # -- cycles ---------------------------------------------------------------------------------
    def chain_cycle(self) -> CycleReport:
        report = CycleReport("chain")
        when = self._now()
        try:
            self._refresh_expiries(when)
        except ProviderError as exc:
            self._fail(report, when, exc, step="expiries")
            return report
        for expiry in self._expiries:
            try:
                snap = self._provider.get_option_chain(self._config.underlying, expiry)
            except ProviderError as exc:
                self._fail(report, self._now(), exc, expiry=expiry.isoformat())
                if isinstance(exc, ProviderAuthError):
                    break  # do not hammer a provider that refuses the credential
                continue
            result = check_chain(snap, self._now())
            issues = list(result.issues)
            digest = _chain_fingerprint(snap)
            previous, count = self._fingerprints.get(expiry, ("", 0))
            count = count + 1 if digest == previous else 1
            self._fingerprints[expiry] = (digest, count)
            if count >= self._config.frozen_after:
                issues.append(
                    Issue("frozen_chain", WARN, f"identical for {count} cycles", f"{expiry}")
                )
            last_spot, spot_count = self._spot_runs.get(expiry, (None, 0))
            spot_count = spot_count + 1 if snap.spot == last_spot else 1
            self._spot_runs[expiry] = (snap.spot, spot_count)
            frozen_spot = spot_count >= self._config.frozen_spot_after
            if frozen_spot:
                issues.append(
                    Issue(
                        "spot_frozen",
                        BLOCK,
                        f"spot {snap.spot:g} unchanged for {spot_count} cycles",
                        f"{expiry}",
                    )
                )
            self._writer.write_chain(snap, issues, valid=result.ok and not frozen_spot)
            self._latest_chain[expiry] = snap
            report.recorded += 1
            report.issue_codes.extend(sorted({i.code for i in issues}))
            self._succeed(self._now())
        self._writer.log_event(
            when,
            "chain_cycle",
            recorded=report.recorded,
            failed=report.failed,
            issues=sorted(set(report.issue_codes)),
            state=self.health.state,
        )
        return report

    def _sample_keys(self, snap: ChainSnapshot) -> list[str]:
        strikes = sorted({r.strike for r in snap.rows})
        if not strikes:
            return []
        atm = min(range(len(strikes)), key=lambda i: abs(strikes[i] - snap.spot))
        k = self._config.depth_strikes_each_side
        chosen = set(strikes[max(0, atm - k) : atm + k + 1])
        return [
            f"NSE:FNO:{r.trading_symbol}"
            for r in snap.rows
            if r.strike in chosen and r.trading_symbol
        ]

    def depth_cycle(self) -> CycleReport:
        report = CycleReport("depth")
        when = self._now()
        if not self._expiries or self._expiries[0] not in self._latest_chain:
            report.skipped = "no chain recorded yet"
            return report
        keys = self._sample_keys(self._latest_chain[self._expiries[0]])
        quotes: list[Quote] = []
        depths: list[DepthSnapshot] = []
        quote_issues: dict[str, list[Issue]] = {}
        for key in keys:
            try:
                quote, depth = self._provider.get_quote_and_depth(key)
            except ProviderError as exc:
                self._fail(report, self._now(), exc, instrument=key)
                if isinstance(exc, ProviderAuthError):
                    break
                continue
            found = check_quote(quote, self._now())
            quote_issues[key] = found
            quotes.append(quote)
            depths.append(depth)
            report.recorded += 1
            report.issue_codes.extend(i.code for i in found)
            self._succeed(self._now())
        self._writer.write_quotes(quotes, when, quote_issues)
        self._writer.write_depth(depths, when)
        self._writer.log_event(
            when,
            "depth_cycle",
            recorded=report.recorded,
            failed=report.failed,
            issues=sorted(set(report.issue_codes)),
            state=self.health.state,
        )
        return report
