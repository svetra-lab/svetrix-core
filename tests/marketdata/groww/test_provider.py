from datetime import UTC, date, datetime, timedelta

import pytest

from svetrix_core.marketdata.groww.client import IST
from svetrix_core.marketdata.groww.provider import GrowwProvider, groww_symbol, parse_key
from svetrix_core.marketdata.providers import ProviderDataError
from svetrix_core.marketdata.validation import check_chain, check_quote

NOW = datetime(2026, 11, 30, 4, 0, tzinfo=UTC)


class FakeClient:
    """Returns canned payloads shaped like the real replies and records every request."""

    def __init__(self, replies):
        self.replies = replies
        self.requests = []

    def get(self, path, params=None):
        self.requests.append((path, params))
        reply = self.replies[path] if path in self.replies else self.replies[path.split("?")[0]]
        return reply(params) if callable(reply) else reply


def provider(replies):
    return GrowwProvider(FakeClient(replies), now=lambda: NOW), None


CHAIN = {
    "underlying_ltp": 25607.2,
    "strikes": {
        "25600": {
            "CE": {
                "ltp": 140.55,
                "open_interest": 82910,
                "volume": 22054,
                "trading_symbol": "NIFTY26D0125600CE",
                "greeks": {"delta": 0.4877, "gamma": 0.0011, "theta": -18.94, "vega": 10.64,
                           "rho": 1.3427, "iv": 14.159},
            },
            "PE": {
                "ltp": 151.55,
                "open_interest": 82598,
                "volume": 71713,
                "trading_symbol": "NIFTY26D0125600PE",
                "greeks": {"delta": -0.5123, "gamma": 0.0011, "theta": -18.94, "vega": 10.64,
                           "rho": -1.4444, "iv": 14.159},
            },
        },
        "17350": {  # deep in the money: Groww returns zero Greeks and no activity
            "CE": {"ltp": 5358.2, "open_interest": 0, "volume": 0, "trading_symbol": "X",
                   "greeks": {"delta": 0, "gamma": 0, "theta": 0, "vega": 0, "rho": 0, "iv": 0}},
            "PE": {"ltp": 0.05, "open_interest": 0, "volume": 0, "trading_symbol": "Y",
                   "greeks": {"delta": 0, "gamma": 0, "theta": 0, "vega": 0, "rho": 0, "iv": 0}},
        },
    },
}  # fmt: skip

QUOTE = {
    "bid_price": 0.0,
    "offer_price": 0,
    "bid_quantity": 0,
    "offer_quantity": 0,
    "last_price": 140.55,
    "last_trade_time": 1795774199,
    "volume": 1433557,
    "open_interest": 82910,
    "depth": {
        "buy": [{"price": 140.5, "quantity": 650, "orderCount": 4}, {"price": 0.0, "quantity": 0, "orderCount": None}],
        "sell": [{"price": 140.7, "quantity": 325, "orderCount": 2}],
    },
}  # fmt: skip


def test_symbol_helpers():
    assert groww_symbol("NIFTY", date(2026, 12, 1), 25600.0, "CE") == "NSE-NIFTY-01Dec26-25600-CE"
    assert groww_symbol("NIFTY", date(2025, 6, 26), 20700, "PE") == "NSE-NIFTY-26Jun25-20700-PE"
    assert parse_key("NSE:FNO:NIFTY26D0125600CE") == ("NSE", "FNO", "NIFTY26D0125600CE")
    with pytest.raises(ValueError):
        groww_symbol("NIFTY", date(2026, 12, 1), 25600, "XX")
    for bad in ("NSE:FNO", "NSE::X", "justonepart"):
        with pytest.raises(ValueError):
            parse_key(bad)


def test_chain_mapping_follows_the_real_reply_shape():
    p, _ = provider({"/option-chain/exchange/NSE/underlying/NIFTY": CHAIN})
    snap = p.get_option_chain("NIFTY", date(2026, 12, 1))
    assert snap.spot == 25607.2 and snap.exchange_ts_is_estimated and snap.source == "groww"
    assert [(r.strike, r.option_type) for r in snap.rows] == [
        (17350.0, "CE"), (17350.0, "PE"), (25600.0, "CE"), (25600.0, "PE"),
    ]  # fmt: skip
    atm = {r.option_type: r for r in snap.rows if r.strike == 25600.0}
    assert atm["CE"].implied_vol == pytest.approx(0.14159)  # percent converted to a fraction
    assert atm["CE"].open_interest == 82910 and atm["CE"].delta == 0.4877
    assert atm["CE"].bid is None and atm["CE"].ask is None  # the chain has neither
    assert atm["CE"].trading_symbol == "NIFTY26D0125600CE"
    deep = next(r for r in snap.rows if r.strike == 17350.0 and r.option_type == "CE")
    assert deep.implied_vol is None and deep.delta is None  # zero Greeks mean "no value"


def test_chain_request_uses_the_expiry_parameter():
    client = FakeClient({"/option-chain/exchange/NSE/underlying/NIFTY": CHAIN})
    GrowwProvider(client, now=lambda: NOW).get_option_chain("NIFTY", date(2026, 12, 1))
    assert client.requests == [
        ("/option-chain/exchange/NSE/underlying/NIFTY", {"expiry_date": "2026-12-01"})
    ]


def test_mapped_chain_passes_the_validation_checks_it_should():
    p, _ = provider({"/option-chain/exchange/NSE/underlying/NIFTY": CHAIN})
    snap = p.get_option_chain("NIFTY", date(2026, 12, 1))
    result = check_chain(snap, NOW)
    assert "stale_chain" not in result.codes() and "expired_contract" not in result.codes()


@pytest.mark.parametrize(
    "payload", [{}, {"underlying_ltp": 1.0}, {"underlying_ltp": "x", "strikes": {}}]
)
def test_malformed_chain_is_a_data_error(payload):
    p, _ = provider({"/option-chain/exchange/NSE/underlying/NIFTY": payload})
    with pytest.raises(ProviderDataError):
        p.get_option_chain("NIFTY", date(2026, 12, 1))


def test_quote_takes_bid_and_ask_from_the_best_depth_level_when_its_own_fields_are_empty():
    p, _ = provider({"/live-data/quote": QUOTE})
    (q,) = p.get_quotes(["NSE:FNO:NIFTY26D0125600CE"])
    assert (q.bid, q.ask, q.bid_qty, q.ask_qty) == (140.5, 140.7, 650, 325)
    assert q.last == 140.55 and q.volume == 1433557
    assert q.last_trade_ts == datetime.fromtimestamp(1795774199, tz=UTC)
    assert q.exchange_ts_is_estimated and check_quote(q, NOW + timedelta(days=1)) == []


def test_quote_without_depth_has_no_bid_or_ask():
    p, _ = provider({"/live-data/quote": {**QUOTE, "depth": {"buy": [], "sell": []}}})
    (q,) = p.get_quotes(["NSE:FNO:NIFTY26D0125600CE"])
    assert q.bid is None and q.ask is None and q.bid_qty is None and q.ask_qty is None


def test_quote_request_parameters():
    client = FakeClient({"/live-data/quote": QUOTE})
    GrowwProvider(client, now=lambda: NOW).get_quotes(["NSE:FNO:NIFTY26D0125600CE"])
    assert client.requests == [
        (
            "/live-data/quote",
            {"exchange": "NSE", "segment": "FNO", "trading_symbol": "NIFTY26D0125600CE"},
        )
    ]


def test_depth_drops_empty_levels_and_keeps_order_counts():
    p, _ = provider({"/live-data/quote": QUOTE})
    d = p.get_depth("NSE:FNO:NIFTY26D0125600CE")
    assert [(lv.price, lv.quantity, lv.orders) for lv in d.bids] == [(140.5, 650, 4)]
    assert [(lv.price, lv.quantity) for lv in d.asks] == [(140.7, 325)]


def test_expiries_and_contracts():
    p, _ = provider(
        {
            "/historical/expiries": {"expiries": ["2026-12-09", "2026-12-01"]},
            "/historical/contracts": {"contracts": ["NSE-NIFTY-01Dec26-23600-CE"]},
        }
    )
    assert p.get_expiries("NIFTY", 2026, 12) == [date(2026, 12, 1), date(2026, 12, 9)]
    assert p.get_contracts("NIFTY", date(2026, 12, 1)) == ["NSE-NIFTY-01Dec26-23600-CE"]
    with pytest.raises(ProviderDataError):
        provider({"/historical/expiries": {"expiries": ["not-a-date"]}})[0].get_expiries(
            "NIFTY", 2026
        )


def candle_reply(params):
    start = datetime.strptime(params["start_time"], "%Y-%m-%d %H:%M:%S")
    return {
        "candles": [
            [start.strftime("%Y-%m-%dT%H:%M:%S"), 100.0, 101.0, 99.0, 100.5, 250, 999],
            [(start + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S"), 100.5, 102.0, 100.0, 101.0, None, None],
        ]
    }  # fmt: skip


def test_candles_are_parsed_in_ist_and_open_interest_is_dropped():
    p, _ = provider({"/historical/candles": candle_reply})
    start = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
    out = p.get_candles(
        "NSE:FNO:NSE-NIFTY-01Dec26-25600-CE", "1m", start, start + timedelta(hours=1)
    )
    assert [c.start_ts for c in out] == [start, start + timedelta(minutes=1)]
    assert out[0].volume == 250 and out[1].volume == 0 and out[0].open_interest is None
    assert out[0].interval == "1m"


def test_long_ranges_are_split_into_requests_and_duplicates_removed():
    client = FakeClient({"/historical/candles": candle_reply})
    p = GrowwProvider(client, now=lambda: NOW)
    start = datetime(2026, 11, 1, 9, 15, tzinfo=IST)
    out = p.get_candles("NSE:FNO:S", "1m", start, start + timedelta(days=20))
    assert len(client.requests) == 3  # 7 + 7 + 6 days
    assert client.requests[0][1]["candle_interval"] == "1minute"
    assert client.requests[0][1]["start_time"] == "2026-11-01 09:15:00"
    assert [c.start_ts for c in out] == sorted({c.start_ts for c in out})


def test_candle_arguments_are_validated():
    p, _ = provider({"/historical/candles": candle_reply})
    t = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
    with pytest.raises(ValueError):
        p.get_candles("NSE:FNO:S", "7m", t, t + timedelta(hours=1))
    with pytest.raises(ValueError):
        p.get_candles("NSE:FNO:S", "1m", datetime(2026, 11, 27, 9, 15), t)
    assert p.get_candles("NSE:FNO:S", "1m", t, t) == []


def test_bad_candle_rows_are_data_errors():
    p, _ = provider({"/historical/candles": {"candles": [["bad-time", 1, 2, 3, 4, 5, 6]]}})
    t = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
    with pytest.raises(ProviderDataError):
        p.get_candles("NSE:FNO:S", "1m", t, t + timedelta(hours=1))


def test_capabilities_state_the_known_limits():
    p, _ = provider({})
    caps = p.capabilities
    assert caps.name == "groww" and caps.expired_contracts and caps.live_depth_levels == 5
    assert any("no bid" in n for n in caps.notes)


def test_one_request_gives_quote_and_depth():
    client = FakeClient({"/live-data/quote": QUOTE})
    p = GrowwProvider(client, now=lambda: NOW)
    quote, depth = p.get_quote_and_depth("NSE:FNO:NIFTY26D0125600CE")
    assert len(client.requests) == 1
    assert quote.last == 140.55 and depth.bids[0].price == 140.5


def test_daily_candles_are_requested_in_chunks_of_at_most_150_days():
    client = FakeClient({"/historical/candles": lambda params: {"candles": []}})
    p = GrowwProvider(client, now=lambda: NOW)
    start = datetime(2024, 1, 1, tzinfo=IST)
    p.get_candles("NSE:CASH:NSE-NIFTY", "1d", start, start + timedelta(days=400))
    assert len(client.requests) == 3  # 150 + 150 + 100
