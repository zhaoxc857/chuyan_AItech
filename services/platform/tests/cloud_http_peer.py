"""Exercise the actual request/response handling with an in-memory HTTP peer."""

from http.client import HTTPResponse
from io import BytesIO

from career_sim.providers import openai_compatible as transport


def install_http_peer(monkeypatch, reply):
    """Only replace DNS and the TLS connection. Keep HTTP framing and body limits."""
    requests = []

    class Peer:
        sock = None

        def __init__(self, host, address, *, deadline, allow_tun=False):
            self.host = host
            assert address == "192.0.2.1"

        def request(self, method, path, body, headers):
            assert method == "POST" and self.host == headers["Host"]
            requests.append((self.host, path))
            self.wire = BytesIO(reply(self.host, path, headers, body))

        def makefile(self, mode):
            assert mode == "rb"
            return self.wire

        def getresponse(self):
            response = HTTPResponse(self, method="POST")
            response.begin()
            return response

        def close(self):
            self.wire.close()

    monkeypatch.setattr(transport, "_resolve_public_address", lambda host, timeout, allow_tun=False: "192.0.2.1")
    monkeypatch.setattr(transport, "_PinnedHTTPSConnection", Peer)
    return requests


def http_response(status, body, *, headers=None):
    if headers is None:
        headers = f"Content-Length: {len(body)}"
    return f"HTTP/1.1 {status} Response\r\n{headers}\r\nConnection: close\r\n\r\n".encode() + body
