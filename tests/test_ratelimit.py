from starlette.requests import Request

from vnstock_mcp.api.ratelimit import SlidingWindowLimiter, client_ip, parse_networks


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_blocks_sixth_request_in_window_and_recovers():
    clock = Clock()
    lim = SlidingWindowLimiter(5, 1.0, clock)
    assert [lim.check("a") for _ in range(5)] == [0] * 5
    wait = lim.check("a")
    assert wait >= 1
    assert lim.check("b") == 0  # IP khác không bị ảnh hưởng
    clock.t += 1.0
    assert lim.check("a") == 0


def test_sliding_not_fixed_window():
    clock = Clock()
    lim = SlidingWindowLimiter(2, 1.0, clock)
    assert lim.check("a") == 0
    clock.t += 0.6
    assert lim.check("a") == 0
    clock.t += 0.5  # request đầu đã ra khỏi cửa sổ, request thứ hai chưa
    assert lim.check("a") == 0
    assert lim.check("a") > 0


def test_purge_idle_keys():
    clock = Clock()
    lim = SlidingWindowLimiter(1, 1.0, clock, max_keys=3)
    for k in "abc":
        lim.check(k)
    clock.t += 5
    lim.check("d")
    assert len(lim._hits) == 1


def _req(peer, xff=None):
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return Request({"type": "http", "client": (peer, 1234), "headers": headers})


def test_client_ip_ignores_forwarded_for_from_untrusted_peer():
    assert client_ip(_req("8.8.8.8", "1.2.3.4"), parse_networks(["10.0.0.0/8"])) == "8.8.8.8"
    assert client_ip(_req("8.8.8.8", "1.2.3.4"), []) == "8.8.8.8"


def test_client_ip_uses_rightmost_untrusted_hop():
    trusted = parse_networks(["10.0.0.0/8"])
    assert client_ip(_req("10.0.0.2", "6.6.6.6, 1.2.3.4, 10.0.0.5"), trusted) == "1.2.3.4"
    assert client_ip(_req("10.0.0.2"), trusted) == "10.0.0.2"
