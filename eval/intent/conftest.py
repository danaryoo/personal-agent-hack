"""pytest setup for eval/intent/: make the repo root importable (app/, errand/) and keep every test offline."""
import socket
import sys
from pathlib import Path

import pytest

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "errand" / "policy.py").is_file())  # the repo root
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LOOPBACK = {"127.0.0.1", "::1", "localhost", "0.0.0.0", "::", ""}
PROXY_VARS = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """ERRAND_STUB=1 for every test, and any attempt to leave the machine fails the test.

    The planner swallows a failed model call and answers from its fallback, so raising is not enough: every
    attempt is also recorded and the test fails at teardown. Proxy variables are removed first, because a proxy
    on localhost would make an outbound call look like a loopback connection.
    """
    monkeypatch.setenv("ERRAND_STUB", "1")
    for var in PROXY_VARS:
        monkeypatch.delenv(var, raising=False)
    attempts: list[str] = []
    real_connect, real_getaddrinfo = socket.socket.connect, socket.getaddrinfo

    def text(host) -> str:
        return host.decode("ascii", "replace") if isinstance(host, bytes) else str(host or "")

    def guarded_connect(self, address, *args, **kwargs):
        host = text(address[0] if isinstance(address, tuple) else address)
        if self.family in (socket.AF_INET, socket.AF_INET6) and host not in LOOPBACK:
            attempts.append(host)
            raise RuntimeError(f"offline test tried to open a network connection to {host!r}")
        return real_connect(self, address, *args, **kwargs)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if text(host) not in LOOPBACK:
            attempts.append(text(host))
            raise RuntimeError(f"offline test tried to look up {text(host)!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    yield
    assert not attempts, f"offline test tried to reach {sorted(set(attempts))}"
