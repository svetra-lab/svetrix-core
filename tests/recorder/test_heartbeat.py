import httpx
import pytest

from svetrix_core.recorder.heartbeat import Heartbeat, HeartbeatError, load_heartbeat_url


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(handler=None):
    seen = []

    def default(request):
        seen.append(str(request.url))
        return httpx.Response(200, text="OK")

    clock = Clock()
    http = httpx.Client(transport=httpx.MockTransport(handler or default))
    return (
        Heartbeat("https://hc.example/ping/abc/", http=http, every=60.0, clock=clock),
        seen,
        clock,
    )


def test_pings_once_per_interval():
    hb, seen, clock = make()
    hb("ok")
    hb("ok")  # too soon
    clock.t = 59
    hb("ok")
    clock.t = 61
    hb("ok")
    assert seen == ["https://hc.example/ping/abc", "https://hc.example/ping/abc"]


def test_a_down_provider_pings_the_fail_url():
    hb, seen, _ = make()
    hb("down")
    assert seen == ["https://hc.example/ping/abc/fail"]


def test_degraded_still_counts_as_alive():
    hb, seen, _ = make()
    hb("degraded")
    assert seen == ["https://hc.example/ping/abc"]


def test_network_errors_never_raise():
    def boom(request):
        raise httpx.ConnectError("no route")

    hb, _, clock = make(boom)
    hb("ok")
    clock.t = 100
    hb("ok")
    assert hb.errors == 2 and hb.pings == 0


def test_url_file_must_be_private_and_https(tmp_path):
    f = tmp_path / "hc"
    f.write_text("https://hc-ping.com/uuid\n")
    f.chmod(0o600)
    assert load_heartbeat_url(f) == "https://hc-ping.com/uuid"
    f.chmod(0o644)
    with pytest.raises(HeartbeatError, match="readable by other users"):
        load_heartbeat_url(f)
    f.chmod(0o600)
    f.write_text("http://insecure.example/x")
    with pytest.raises(HeartbeatError, match="https"):
        load_heartbeat_url(f)
    with pytest.raises(HeartbeatError, match="not found"):
        load_heartbeat_url(tmp_path / "missing")
