from datetime import UTC, datetime

import httpx
import pytest

from svetrix_core.marketdata.groww.client import GrowwClient, last_reset
from svetrix_core.marketdata.groww.credentials import GrowwCredentials
from svetrix_core.marketdata.providers import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderDataError,
    ProviderLimit,
    ProviderUnavailable,
)
from svetrix_core.marketdata.ratelimit import RateLimiter

SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
CREDS = GrowwCredentials(api_key="the-api-key", totp_secret=SECRET)


class Clock:
    def __init__(self, when: datetime):
        self.t = when.timestamp()

    def __call__(self):
        return self.t


def utc(*args):
    return datetime(*args, tzinfo=UTC)


class Server:
    """A fake Groww: counts logins, issues tokens, can be told to misbehave."""

    def __init__(self):
        self.logins = 0
        self.calls = []
        self.token_n = 0
        self.fail_next_with = None
        self.valid_tokens = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/api/access"):
            self.logins += 1
            self.token_n += 1
            token = f"token-{self.token_n}"
            self.valid_tokens.add(token)
            assert request.headers["authorization"] == "Bearer the-api-key"
            body = request.read().decode()
            assert '"key_type":"totp"' in body.replace(" ", "")
            return httpx.Response(200, json={"token": token})
        self.calls.append(request)
        if self.fail_next_with is not None:
            status, payload = self.fail_next_with
            self.fail_next_with = None
            return httpx.Response(status, json=payload)
        bearer = request.headers["authorization"].removeprefix("Bearer ")
        if bearer not in self.valid_tokens:
            return httpx.Response(401, json={"status": "FAILURE", "error": {"code": "GA001"}})
        return httpx.Response(200, json={"status": "SUCCESS", "payload": {"ok": True}})


def make(server=None, now=None):
    server = server or Server()
    clock = Clock(now or utc(2026, 11, 30, 4, 0))  # 09:30 IST on a Monday
    http = httpx.Client(transport=httpx.MockTransport(server))
    limiter = RateLimiter(rate=1000.0, burst=1000)
    return (
        GrowwClient(CREDS, http=http, clock=clock, limiter=limiter, sleep=lambda s: None),
        server,
        clock,
    )


def test_logs_in_once_and_reuses_the_token():
    client, server, _ = make()
    assert client.get("/live-data/ltp") == {"ok": True}
    assert client.get("/live-data/ltp") == {"ok": True}
    assert server.logins == 1


def test_requests_carry_the_bearer_token_and_a_request_id():
    client, server, _ = make()
    client.get("/x", {"a": "1"})
    req = server.calls[0]
    assert req.headers["authorization"] == "Bearer token-1"
    assert req.headers["x-request-id"] and req.url.params["a"] == "1"


def test_logs_in_again_after_the_6am_ist_reset():
    # Token obtained at 09:30 IST on 30 Nov. The next reset is 06:00 IST on 1 Dec = 00:30 UTC.
    client, server, clock = make(now=utc(2026, 11, 30, 4, 0))
    client.get("/x")
    clock.t = utc(2026, 11, 30, 18, 0).timestamp()  # 23:30 IST, same Groww day
    client.get("/x")
    assert server.logins == 1
    clock.t = utc(2026, 12, 1, 0, 31).timestamp()  # 06:01 IST next day
    client.get("/x")
    assert server.logins == 2


def test_last_reset_boundaries():
    assert last_reset(utc(2026, 11, 30, 0, 29)) == utc(2026, 11, 29, 0, 30)  # 05:59 IST
    assert last_reset(utc(2026, 11, 30, 0, 30)) == utc(2026, 11, 30, 0, 30)  # 06:00 IST
    assert last_reset(utc(2026, 11, 30, 12, 0)) == utc(2026, 11, 30, 0, 30)


def test_a_stale_token_triggers_one_relogin_and_retry():
    client, server, _ = make()
    client.get("/x")
    server.valid_tokens.clear()  # the server forgets the token mid-day
    assert client.get("/x") == {"ok": True}
    assert server.logins == 2


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (403, ProviderAuthError),
        (404, ProviderDataError),
    ],
)
def test_http_errors_map_to_provider_errors(status, error):
    client, server, _ = make()
    client.get("/x")
    server.fail_next_with = (status, {"status": "FAILURE"})
    with pytest.raises(error):
        client.get("/x")


def test_failure_body_with_ok_status_is_an_error():
    client, server, _ = make()
    client.get("/x")
    server.fail_next_with = (200, {"status": "FAILURE", "error": {"code": "GA999"}})
    with pytest.raises(ProviderDataError, match="GA999"):
        client.get("/x")


def test_non_json_reply_is_a_data_error():
    client, server, _ = make()
    client.get("/x")
    server.fail_next_with = (200, "<html>")
    client._http = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>"))
    )
    client._token_at = client._clock()
    with pytest.raises(ProviderDataError, match="non-JSON"):
        client.get("/x")


@pytest.mark.parametrize("exc", [httpx.ConnectTimeout("t"), httpx.ReadTimeout("t")])
def test_timeouts_are_unavailable(exc):
    def boom(request):
        if request.url.path.endswith("/token/api/access"):
            return httpx.Response(200, json={"token": "t"})
        raise exc

    client = GrowwClient(
        CREDS,
        http=httpx.Client(transport=httpx.MockTransport(boom)),
        clock=Clock(utc(2026, 11, 30, 4, 0)),
        limiter=RateLimiter(rate=1000.0, burst=1000),
        sleep=lambda s: None,
    )
    with pytest.raises(ProviderUnavailable):
        client.get("/x")


def test_login_rejection_is_an_auth_error():
    client = GrowwClient(
        CREDS,
        http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400, json={}))),
        clock=Clock(utc(2026, 11, 30, 4, 0)),
        limiter=RateLimiter(rate=1000.0, burst=1000),
    )
    with pytest.raises(ProviderAuthError):
        client.get("/x")


def test_login_count_is_capped_per_day():
    server = Server()
    client, _, clock = make(server)
    client._max_logins = 3
    for _ in range(3):
        client._token = None
        client.get("/x")
    client._token = None
    with pytest.raises(ProviderLimit, match="too many logins"):
        client.get("/x")
    clock.t += 25 * 3600  # a day later the allowance has recovered
    client._token = None
    client.get("/x")


def test_error_messages_never_contain_the_credential_or_token():
    client, server, _ = make()
    client.get("/x")
    for status in (401, 403, 429, 500, 404):
        server.fail_next_with = (status, {"status": "FAILURE"})
        try:
            client.get("/x")
        except Exception as exc:
            assert "the-api-key" not in str(exc) and "token-1" not in str(exc)


def test_history_requests_use_the_slower_limiter():
    server = Server()
    clock = Clock(utc(2026, 11, 30, 4, 0))
    slept = []

    class Counting(RateLimiter):
        def acquire(self):
            slept.append(self.name)
            return 0.0

    live, hist = Counting(rate=1000.0, burst=1000), Counting(rate=1000.0, burst=1000)
    live.name, hist.name = "live", "history"
    client = GrowwClient(
        CREDS,
        http=httpx.Client(transport=httpx.MockTransport(server)),
        clock=clock,
        limiter=live,
        history_limiter=hist,
    )
    client.get("/live-data/quote")
    client.get("/historical/candles")
    client.get("/option-chain/exchange/NSE/underlying/NIFTY")
    assert slept == ["live", "history", "live"]


def _client_answering(answers, sleeps):
    """A client whose data endpoint returns the given (status, json) answers in turn."""
    pending = list(answers)

    def handler(request):
        if request.url.path.endswith("/token/api/access"):
            return httpx.Response(200, json={"token": "t"})
        status, body = pending.pop(0)
        return httpx.Response(status, json=body)

    return GrowwClient(
        CREDS,
        http=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=Clock(utc(2026, 11, 30, 4, 0)),
        limiter=RateLimiter(rate=1000.0, burst=1000),
        sleep=sleeps.append,
    )


def test_a_single_429_is_retried_after_a_pause():
    sleeps = []
    client = _client_answering([(429, {}), (200, {"payload": {"ok": 1}})], sleeps)
    assert client.get("/x") == {"ok": 1}
    assert sleeps == [1.0]


def test_a_429_that_persists_is_raised_after_two_retries():
    sleeps = []
    client = _client_answering([(429, {}), (429, {}), (429, {})], sleeps)
    with pytest.raises(ProviderLimit):
        client.get("/x")
    assert sleeps == [1.0, 2.0]


def test_a_transient_400_on_a_live_path_is_retried():
    sleeps = []
    answers = [(400, {"status": "FAILURE"}), (200, {"payload": {"ok": 1}})]
    client = _client_answering(answers, sleeps)
    assert client.get("/live-data/quote") == {"ok": 1}
    assert sleeps == [1.0]


def test_a_persistent_400_on_a_live_path_is_raised_after_two_retries():
    sleeps = []
    client = _client_answering([(400, {})] * 3, sleeps)
    with pytest.raises(ProviderBadRequest):
        client.get("/live-data/quote")
    assert sleeps == [1.0, 2.0]


def test_a_400_on_a_history_path_is_raised_at_once():
    sleeps = []
    client = _client_answering([(400, {})], sleeps)
    with pytest.raises(ProviderBadRequest):
        client.get("/historical/candles")
    assert sleeps == []


def test_a_server_error_is_retried_then_raised():
    sleeps = []
    client = _client_answering([(500, {}), (200, {"payload": 1})], sleeps)
    assert client.get("/x") == 1
    assert sleeps == [1.0]


def test_a_refused_credential_is_never_retried():
    sleeps = []
    client = _client_answering([(403, {})], sleeps)
    with pytest.raises(ProviderAuthError):
        client.get("/x")
    assert sleeps == []


def test_a_400_keeps_the_providers_message():
    body = {"status": "FAILURE", "error": {"code": "GA001", "message": "Invalid trading symbol"}}
    client = _client_answering([(400, body)] * 3, [])
    with pytest.raises(ProviderDataError, match="Invalid trading symbol"):
        client.get("/x")


def test_a_persistent_server_error_is_raised_after_two_retries():
    sleeps = []
    client = _client_answering([(503, {})] * 3, sleeps)
    with pytest.raises(ProviderUnavailable):
        client.get("/x")
    assert sleeps == [1.0, 2.0]
