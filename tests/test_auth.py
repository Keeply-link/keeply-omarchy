#!/usr/bin/env python3
"""Tests for the Keeply OAuth helper PKCE generation."""

import hashlib
import base64
import json
import os
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

# The security-critical bits (state/path validation) are imported from the
# real script rather than duplicated here, so a regression in the actual
# implementation can't hide behind a stale copy in the test.
_AUTH_SCRIPT = os.path.join(os.path.dirname(__file__), "..", "bin", "keeply-auth")
_loader = SourceFileLoader("keeply_auth", _AUTH_SCRIPT)
_spec = spec_from_loader("keeply_auth", _loader)
keeply_auth = module_from_spec(_spec)
_loader.exec_module(keeply_auth)


def test_pkce_generation():
    """Test that PKCE generation produces valid verifier and challenge."""
    code_verifier, code_challenge = keeply_auth.generate_pkce_pair()

    # Verifier should be a valid string
    assert isinstance(code_verifier, str)
    assert len(code_verifier) > 0
    assert len(code_verifier) <= 128

    # Challenge should be base64url encoded
    assert isinstance(code_challenge, str)
    assert len(code_challenge) > 0

    # Verify the challenge matches the verifier
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    assert code_challenge == expected, f"Challenge mismatch: {code_challenge} != {expected}"


def test_pkce_deterministic():
    """Test that PKCE challenge is deterministic from verifier."""
    for _ in range(10):
        verifier, challenge = keeply_auth.generate_pkce_pair()
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        assert challenge == expected


def test_validate_state_accepts_matching():
    assert keeply_auth.validate_state("abc123", "abc123") is True


def test_validate_state_rejects_mismatch():
    assert keeply_auth.validate_state("attacker-state", "real-state") is False


def test_validate_state_rejects_missing():
    assert keeply_auth.validate_state(None, "real-state") is False
    assert keeply_auth.validate_state("", "real-state") is False


def test_is_callback_path():
    assert keeply_auth.is_callback_path("/callback") is True
    assert keeply_auth.is_callback_path("/") is False
    assert keeply_auth.is_callback_path("/favicon.ico") is False
    assert keeply_auth.is_callback_path("/callback/") is False


def test_oauth_handler_rejects_wrong_path():
    """A request to anything but /callback must 404 and must not be able
    to smuggle a code/state pair into the flow."""
    httpd = socketserver.TCPServer(("127.0.0.1", 0), keeply_auth.OAuthHandler)
    port = httpd.server_address[1]
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    try:
        keeply_auth.OAuthHandler.claimed = False
        keeply_auth.OAuthHandler.code = None
        keeply_auth.OAuthHandler.state = None

        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/not-callback?code=abc&state=xyz", timeout=2)
            status = 200
        except urllib.error.HTTPError as e:
            status = e.code

        assert status == 404
        assert keeply_auth.OAuthHandler.code is None
        assert keeply_auth.OAuthHandler.state is None
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_oauth_handler_captures_code_and_state_on_callback():
    httpd = socketserver.TCPServer(("127.0.0.1", 0), keeply_auth.OAuthHandler)
    port = httpd.server_address[1]
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    try:
        keeply_auth.OAuthHandler.claimed = False
        keeply_auth.OAuthHandler.code = None
        keeply_auth.OAuthHandler.state = None

        resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?code=real-code&state=real-state", timeout=2)

        assert resp.status == 200
        assert keeply_auth.OAuthHandler.code == "real-code"
        assert keeply_auth.OAuthHandler.state == "real-state"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_oauth_handler_escapes_error_description_in_html():
    # error_description is attacker-controlled: an authorize link can be
    # crafted with any value and sent to a victim, so it must never be
    # interpolated into the callback's HTML response unescaped.
    httpd = socketserver.TCPServer(("127.0.0.1", 0), keeply_auth.OAuthHandler)
    port = httpd.server_address[1]
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    try:
        keeply_auth.OAuthHandler.claimed = False
        keeply_auth.OAuthHandler.error = None
        payload = "<script>alert(1)</script>"
        url = f"http://127.0.0.1:{port}/callback?" + urllib.parse.urlencode(
            {"error": "access_denied", "error_description": payload}
        )

        try:
            urllib.request.urlopen(url, timeout=2)
            assert False, "expected an HTTPError for the 400 response"
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8")

        assert "<script>alert(1)</script>" not in body
        assert "&lt;script&gt;" in body
        # The raw (unescaped) value is still what's reported internally —
        # only the HTML response is escaped, not the underlying error used
        # for the plugin's own plain-text error display.
        assert keeply_auth.OAuthHandler.error == payload
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_oauth_handler_error_description_falls_back_to_error_code():
    httpd = socketserver.TCPServer(("127.0.0.1", 0), keeply_auth.OAuthHandler)
    port = httpd.server_address[1]
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    try:
        keeply_auth.OAuthHandler.claimed = False
        keeply_auth.OAuthHandler.error = None
        url = f"http://127.0.0.1:{port}/callback?" + urllib.parse.urlencode({"error": "access_denied"})

        try:
            urllib.request.urlopen(url, timeout=2)
            assert False, "expected an HTTPError for the 400 response"
        except urllib.error.HTTPError:
            pass

        # Must be the plain string "access_denied", not a stringified list
        # like "['access_denied']" (a plain str() of parse_qs's list value).
        assert keeply_auth.OAuthHandler.error == "access_denied"
    finally:
        httpd.shutdown()
        httpd.server_close()


class _FakeResponse:
    """Mimics http.client.HTTPResponse's chunked .read(n) interface."""

    def __init__(self, data):
        self._remaining = data

    def read(self, amt):
        chunk = self._remaining[:amt]
        self._remaining = self._remaining[amt:]
        return chunk


def test_read_capped_returns_full_body_under_limit():
    body = b'{"accessToken": "abc123"}'
    result = keeply_auth.read_capped(_FakeResponse(body), 1024)
    assert result == body


def test_read_capped_allows_exactly_the_limit():
    body = b"x" * 1024
    result = keeply_auth.read_capped(_FakeResponse(body), 1024)
    assert result == body


def test_read_capped_rejects_one_byte_over_the_limit():
    body = b"x" * 1025
    try:
        keeply_auth.read_capped(_FakeResponse(body), 1024)
        assert False, "expected ValueError for oversized response"
    except ValueError:
        pass


def test_read_capped_rejects_body_larger_than_a_single_chunk():
    # A response much larger than one 65536-byte read must still be
    # rejected, not accepted just because the overflow spans chunks.
    body = b"x" * (200 * 1024)
    try:
        keeply_auth.read_capped(_FakeResponse(body), 1024)
        assert False, "expected ValueError for oversized response"
    except ValueError:
        pass


def test_oauth_handler_rejects_callback_missing_state():
    httpd = socketserver.TCPServer(("127.0.0.1", 0), keeply_auth.OAuthHandler)
    port = httpd.server_address[1]
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    try:
        keeply_auth.OAuthHandler.claimed = False
        keeply_auth.OAuthHandler.code = None
        keeply_auth.OAuthHandler.state = None

        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?code=abc", timeout=2)
            status = 200
        except urllib.error.HTTPError as e:
            status = e.code

        assert status == 400
        assert keeply_auth.OAuthHandler.code is None
    finally:
        httpd.shutdown()
        httpd.server_close()


# Runs the real main() in its own process, because a watchdog ends the process.
# Only the browser, the token URL and the time limits are replaced.
_RUN_MAIN = """
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
script, url_file, token_url, wait, exchange = sys.argv[1:]
loader = SourceFileLoader("keeply_auth", script)
m = module_from_spec(spec_from_loader("keeply_auth", loader))
loader.exec_module(m)
m.OAUTH_TOKEN_URL = token_url
m.TIMEOUT_SECONDS = float(wait)
m.EXCHANGE_TIMEOUT_SECONDS = float(exchange)
def browser(args):
    with open(url_file, "w") as f:
        f.write(args[1] + "\\n")
m.subprocess.Popen = browser
m.main()
"""


class _Flow:
    def __init__(self, token_url="http://127.0.0.1:1/", wait=10, exchange=10):
        self._dir = tempfile.TemporaryDirectory()
        url_file = os.path.join(self._dir.name, "url")
        self.started = time.monotonic()
        self.proc = subprocess.Popen(
            [sys.executable, "-c", _RUN_MAIN, _AUTH_SCRIPT, url_file, token_url, str(wait), str(exchange)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        url = ""
        while not url.endswith("\n"):
            assert time.monotonic() - self.started < 5, "the helper never opened the browser"
            time.sleep(0.02)
            if os.path.exists(url_file):
                with open(url_file) as f:
                    url = f.read()
        params = urllib.parse.parse_qs(urllib.parse.urlparse(url.strip()).query)
        self.redirect_uri = params["redirect_uri"][0]
        self.state = params["state"][0]
        self.port = urllib.parse.urlparse(self.redirect_uri).port

    def callback(self, code="real-code"):
        query = urllib.parse.urlencode({"code": code, "state": self.state})
        return urllib.request.urlopen(f"{self.redirect_uri}?{query}", timeout=3).status

    def finish(self):
        try:
            out, err = self.proc.communicate(timeout=8)
        finally:
            self.proc.kill()
            self._dir.cleanup()
        return self.proc.returncode, out, err, time.monotonic() - self.started


def _token_server(respond):
    """A raw one-connection server, so a test controls every byte sent."""
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = listener.accept()
        with conn:
            # Headers and body can arrive apart. Closing with part of the
            # request unread would reset the connection.
            request = b""
            while not request.endswith(b"}"):
                request += conn.recv(65536)
            try:
                respond(conn)
            except OSError:
                pass  # expected: the helper gives up mid-drip

    threading.Thread(target=serve, daemon=True).start()
    return listener, f"http://127.0.0.1:{listener.getsockname()[1]}/oauth/token"


def test_stalled_connections_do_not_block_the_callback():
    def respond(conn):
        body = json.dumps({"accessToken": "abc"}).encode()
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))

    listener, token_url = _token_server(respond)
    with listener:
        flow = _Flow(token_url)
        silent = socket.create_connection(("127.0.0.1", flow.port))
        partial = socket.create_connection(("127.0.0.1", flow.port))
        partial.sendall(b"GET /callback?code=")
        with silent, partial:
            assert flow.callback() == 200
            code, out, err, elapsed = flow.finish()
    assert code == 0, err
    assert json.loads(out) == {"accessToken": "abc"}
    assert elapsed < 5, elapsed


def test_incomplete_callback_does_not_extend_the_wait():
    flow = _Flow(wait=1)
    with socket.create_connection(("127.0.0.1", flow.port)) as partial:
        partial.sendall(b"GET /callback?code=")
        code, out, err, elapsed = flow.finish()
    assert code == 1
    assert out == ""
    assert err.strip() == "Timeout waiting for authorization"
    assert elapsed < 4, elapsed


def test_drip_fed_token_exchange_hits_the_deadline():
    def respond(conn):
        conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
        for _ in range(40):
            conn.sendall(b"x")
            time.sleep(0.2)

    listener, token_url = _token_server(respond)
    with listener:
        flow = _Flow(token_url, exchange=1)
        assert flow.callback() == 200
        code, out, err, elapsed = flow.finish()
    assert code == 1
    assert out == ""
    assert err.strip() == "Keeply did not answer in time"
    assert elapsed < 5, elapsed


def _is_closed(conn):
    conn.settimeout(3)
    try:
        return conn.recv(1) == b""
    except ConnectionResetError:
        return True


def _handler_threads():
    # By name, because helper threads of other tests may still be winding down.
    return sum("process_request_thread" in t.name for t in threading.enumerate())


def _callback_server():
    keeply_auth.OAuthHandler.claimed = False
    httpd = keeply_auth.CallbackServer(("127.0.0.1", 0), keeply_auth.OAuthHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def test_excess_connections_are_closed_without_a_thread():
    limit = keeply_auth.MAX_CALLBACK_CONNECTIONS
    httpd, port = _callback_server()
    conns = []
    try:
        # Accepted in order, so the first ones take every slot.
        conns = [socket.create_connection(("127.0.0.1", port)) for _ in range(limit + 20)]
        assert all(_is_closed(c) for c in conns[limit:])
        assert _handler_threads() == limit

        # A slot that comes free is usable again.
        conns[0].close()
        until = time.monotonic() + 3
        while _handler_threads() == limit:
            assert time.monotonic() < until, "the slot never came free"
            time.sleep(0.02)
        url = f"http://127.0.0.1:{port}/callback?code=c&state=s"
        assert urllib.request.urlopen(url, timeout=3).status == 200
    finally:
        for c in conns:
            c.close()
        httpd.shutdown()
        httpd.server_close()


def test_drip_fed_connections_cannot_keep_every_slot():
    normal = keeply_auth.CALLBACK_CONNECTION_SECONDS
    keeply_auth.CALLBACK_CONNECTION_SECONDS = 1
    httpd, port = _callback_server()
    conns = []
    try:
        conns = [
            socket.create_connection(("127.0.0.1", port))
            for _ in range(keeply_auth.MAX_CALLBACK_CONNECTIONS)
        ]
        started = time.monotonic()
        open_conns = list(conns)
        while open_conns:
            assert time.monotonic() - started < 4, "slow connections were kept open"
            for c in list(open_conns):
                try:
                    c.sendall(b"G")
                except OSError:
                    open_conns.remove(c)
            time.sleep(0.1)
        url = f"http://127.0.0.1:{port}/callback?code=c&state=s"
        assert urllib.request.urlopen(url, timeout=3).status == 200
    finally:
        keeply_auth.CALLBACK_CONNECTION_SECONDS = normal
        for c in conns:
            c.close()
        httpd.shutdown()
        httpd.server_close()


def test_only_the_first_callback_counts():
    keeply_auth.OAuthHandler.claimed = False
    assert keeply_auth.OAuthHandler.claim() is True
    assert keeply_auth.OAuthHandler.claim() is False


if __name__ == "__main__":
    test_pkce_generation()
    test_pkce_deterministic()
    test_validate_state_accepts_matching()
    test_validate_state_rejects_mismatch()
    test_validate_state_rejects_missing()
    test_is_callback_path()
    test_oauth_handler_rejects_wrong_path()
    test_oauth_handler_captures_code_and_state_on_callback()
    test_oauth_handler_escapes_error_description_in_html()
    test_oauth_handler_error_description_falls_back_to_error_code()
    test_read_capped_returns_full_body_under_limit()
    test_read_capped_allows_exactly_the_limit()
    test_read_capped_rejects_one_byte_over_the_limit()
    test_read_capped_rejects_body_larger_than_a_single_chunk()
    test_oauth_handler_rejects_callback_missing_state()
    test_stalled_connections_do_not_block_the_callback()
    test_incomplete_callback_does_not_extend_the_wait()
    test_drip_fed_token_exchange_hits_the_deadline()
    test_excess_connections_are_closed_without_a_thread()
    test_drip_fed_connections_cannot_keep_every_slot()
    test_only_the_first_callback_counts()
    print("All tests passed!")
