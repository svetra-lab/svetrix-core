"""The backtest loop (ADR-011, ADR-012, ADR-013).

At each minute that has market data the events run in a fixed order: market data, expiry and
settlement, fills, then the strategy. The strategy sees a point-in-time view and its own positions
and returns structure intents. Each leg becomes an order that is eligible one bar later and fills
against that bar. A structure is all or nothing: if any leg has no bar in its eligible minute, or
the structure fails the risk check at its actual fill prices, the whole structure is cancelled and
the reason is logged. Positions are held to cash settlement at expiry in this version.

The fill price and the fees come from a fill model and a fee model that the caller supplies, so the
engine holds no rate and no spread assumption of its own. A missing settlement price for an expiry
with open positions stops the run rather than guessing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Protocol

from svetrix_core.backtest.bars import Bar, BarStore, PointInTimeView
from svetrix_core.backtest.events import Event, EventKind, EventQueue
from svetrix_core.backtest.money import Paise
from svetrix_core.backtest.orders import FillReference, OrderBook, OrderIntent
from svetrix_core.backtest.portfolio import Fill, OptionContract, Portfolio, Side
from svetrix_core.backtest.risk import Leg, RiskBook, RiskLimits
from svetrix_core.common.errors import SvetrixError

# Cash settlement is taken at the close, 15:30 IST = 10:00 UTC.
SETTLEMENT_TIME = time(10, 0, tzinfo=UTC)


class EngineError(SvetrixError):
    """The run cannot continue without guessing."""


class FillModel(Protocol):
    def price(self, side: Side, bar: Bar) -> Paise:
        """The price a market order of this side gets against the bar."""


class FeeModel(Protocol):
    def fees(self, on: date, side: Side, premium_turnover: Paise) -> Paise:
        """All fees of one executed order, in paise."""


@dataclass(frozen=True)
class LegIntent:
    contract: OptionContract
    side: Side
    lots: int


@dataclass(frozen=True)
class StructureIntent:
    key: str  # idempotency key and structure id
    legs: tuple[LegIntent, ...]


class Strategy(Protocol):
    def on_bar(
        self, view: PointInTimeView, positions: Mapping[OptionContract, int]
    ) -> list[StructureIntent]:
        """Called at every minute with market data. May return structures to open."""


@dataclass(frozen=True)
class Rejection:
    ts: datetime
    key: str
    reason: str


@dataclass(frozen=True)
class EquityPoint:
    ts: datetime
    equity: Paise


@dataclass
class RunResult:
    fills: list[Fill] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    equity: list[EquityPoint] = field(default_factory=list)
    settlements: list[tuple[date, Paise, Paise]] = field(default_factory=list)  # date, price, gross
    stale_marks: int = 0
    final_cash: Paise = 0
    net_realised: Paise = 0


@dataclass
class _Structure:
    key: str
    legs: tuple[LegIntent, ...]
    order_keys: list[str]
    expiry: date


class Engine:
    def __init__(
        self,
        bars: BarStore,
        strategy: Strategy,
        capital: Paise,
        limits: RiskLimits,
        fill_model: FillModel,
        fee_model: FeeModel,
        lot_size: Callable[[OptionContract, date], int],
        settlements: Mapping[date, Paise],
        delay_bars: int = 1,
        max_stale_minutes: int = 30,
    ) -> None:
        self._bars = bars
        self._strategy = strategy
        self._fill_model = fill_model
        self._fee_model = fee_model
        self._lot_size = lot_size
        self._settlements = settlements
        self._max_stale = max_stale_minutes
        self._portfolio = Portfolio(capital)
        self._book = OrderBook(delay_bars)
        self._risk = RiskBook(limits)
        self._structures: dict[str, _Structure] = {}
        self._open: dict[str, _Structure] = {}
        self._queue = EventQueue()
        self.result = RunResult()

    def run(self) -> RunResult:
        times = sorted({b.ts for c in self._bars.contracts() for b in self._bars.series(c)})
        for ts in times:
            self._queue.push(Event(ts, EventKind.MARKET_DATA))
        for expiry in sorted({c.expiry for c in self._bars.contracts()}):
            self._queue.push(
                Event(datetime.combine(expiry, SETTLEMENT_TIME), EventKind.EXPIRY, expiry)
            )
        while len(self._queue):
            event = self._queue.pop()
            if event.kind is EventKind.MARKET_DATA:
                self._queue.push(Event(event.ts, EventKind.FILL))
                self._queue.push(Event(event.ts, EventKind.STRATEGY))
            elif event.kind is EventKind.EXPIRY:
                self._expire(event.ts, event.payload)
            elif event.kind is EventKind.FILL:
                self._fill(event.ts)
            elif event.kind is EventKind.STRATEGY:
                self._act(event.ts)
        self.result.final_cash = self._portfolio.cash
        self.result.net_realised = self._portfolio.net_realised
        return self.result

    # -- the four event kinds ---------------------------------------------------------------------
    def _expire(self, ts: datetime, expiry: date) -> None:
        open_here = [c for c in self._portfolio.open_contracts() if c.expiry == expiry]
        if not open_here:
            return
        if expiry not in self._settlements:
            raise EngineError(f"no settlement price for {expiry}, which has open positions")
        price = self._settlements[expiry]
        gross = self._portfolio.settle_expiry(expiry, price)
        self.result.settlements.append((expiry, price, gross))
        for key in [k for k, s in self._open.items() if s.expiry == expiry]:
            self._risk.close(key)
            del self._open[key]
        self._mark(ts)

    def _fill(self, ts: datetime) -> None:
        view = self._bars.view(ts)
        by_structure: dict[str, list[FillReference]] = {}
        for ref in self._book.due(view):
            sid = ref.order.intent.key.rsplit(":", 1)[0]
            by_structure.setdefault(sid, []).append(ref)
        for sid, refs in by_structure.items():
            self._fill_structure(ts, self._structures[sid], refs)

    def _fill_structure(self, ts: datetime, st: _Structure, refs: list[FillReference]) -> None:
        if any(not r.traded for r in refs):
            self._reject(ts, st.key, "a leg did not trade in its eligible minute")
            return
        prepared: list[tuple[OrderIntent, Paise, int, Paise]] = []
        for ref in refs:
            intent = ref.order.intent
            price = self._fill_model.price(intent.side, ref.bar)
            size = self._lot_size(intent.contract, ts.date())
            fee = self._fee_model.fees(ts.date(), intent.side, price * size * intent.lots)
            prepared.append((intent, price, size, fee))
        legs = [Leg(i.contract, i.side, i.lots, size, price) for i, price, size, _ in prepared]
        decision = self._risk.try_open(st.key, legs, fees=sum(fee for *_, fee in prepared))
        if not decision.allowed:
            self._reject(ts, st.key, decision.reason)
            return
        for intent, price, size, fee in prepared:
            fill = Fill(ts, intent.contract, intent.side, intent.lots, size, price, fee)
            self._portfolio.apply_fill(fill)
            self.result.fills.append(fill)
        self._open[st.key] = st
        self._mark(ts)

    def _act(self, ts: datetime) -> None:
        view = self._bars.view(ts)
        positions = {c: self._portfolio.position(c) for c in self._portfolio.open_contracts()}
        for intent in self._strategy.on_bar(view, positions):
            if intent.key in self._structures:
                continue  # a repeated key is ignored, as for orders
            expiries = {leg.contract.expiry for leg in intent.legs}
            if len(expiries) != 1:
                self._reject(ts, intent.key, "legs have different expiries")
                self._structures[intent.key] = _Structure(intent.key, intent.legs, [], ts.date())
                continue
            keys = [f"{intent.key}:{i}" for i in range(len(intent.legs))]
            self._structures[intent.key] = _Structure(intent.key, intent.legs, keys, expiries.pop())
            for k, leg in zip(keys, intent.legs, strict=True):
                self._book.submit(OrderIntent(k, leg.contract, leg.side, leg.lots), ts)
        self._mark(ts)

    # -- helpers --------------------------------------------------------------------------------
    def _reject(self, ts: datetime, key: str, reason: str) -> None:
        self.result.rejections.append(Rejection(ts, key, reason))

    def _mark(self, ts: datetime) -> None:
        view = self._bars.view(ts)
        marks: dict[OptionContract, Paise] = {}
        stale = False
        for contract in self._portfolio.open_contracts():
            last = view.last(contract)
            if last is None:
                raise EngineError(f"no price yet for the open position in {contract}")
            marks[contract] = last.bar.close
            stale = stale or last.age_minutes > self._max_stale
        self.result.stale_marks += int(stale)
        self.result.equity.append(EquityPoint(ts, self._portfolio.equity(marks)))
