import base64
import http.server
import io
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import remote_access
import routeros_api


def sentence(*words):
    return routeros_api.encode_sentence(words)


class FakeBrowser:
    """Minimal BaseHTTPRequestHandler stand-in for proxy_request."""

    def __init__(self, path, headers=None, body=b"", command="GET"):
        self.path = path
        self.headers = dict(headers or {})
        self.command = command
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.status = None
        self.error = None
        self.sent_headers = []

    def send_response(self, status, reason=None):
        self.status = status

    def send_header(self, key, value):
        self.sent_headers.append((key, value))

    def end_headers(self):
        return None

    def send_error(self, code, message=None):
        self.status = code
        self.error = message


class RecordingCpe(http.server.BaseHTTPRequestHandler):
    """CPE that 401s requests missing Authorization, else records them."""

    seen = []
    require_auth = True

    def do_GET(self):
        type(self).seen.append(
            {
                "authorization": self.headers.get("Authorization"),
                "referer": self.headers.get("Referer"),
                "cookie": self.headers.get("Cookie"),
                "accept_encoding": self.headers.get("Accept-Encoding"),
            }
        )
        if type(self).require_auth and not self.headers.get("Authorization"):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="cpe"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", "3")
        self.end_headers()
        self.wfile.write(b"<p></p>")

    def log_message(self, *_args):
        return None


class TendaCpe(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            self.send_response(302)
            self.send_header("Location", "/login.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = (
            b'<html><head><title>Tenda</title></head><body>'
            b'<input type="password" id="login-password"></body></html>'
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return None


def plant_session(port):
    now = time.time()
    remote_access._SESSIONS["tok"] = {
        "token": "tok",
        "client_id": "client-1",
        "subscriber_id": "sub-1",
        "tunnel_ip": "10.88.0.5",
        "api_password": "api-secret",
        "cpe_ip": "10.10.0.9",
        "cpe_port": 80,
        "cpe_user": "admin",
        "cpe_password": "router-pass",
        "listen_port": None,
        "proxy_host": "127.0.0.1",
        "proxy_port": port,
        "mode": "direct",
        "comment": "isp-centric-remote-access:ab12cd",
        "created_at": now,
        "expires_at": now + 600,
        "last_used": now,
    }


class ScriptedSocket:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        self.incoming = b""

    def sendall(self, payload):
        self.sent.append(payload)
        if self.replies:
            self.incoming += self.replies.pop(0)

    def recv(self, size):
        if not self.incoming:
            return b""
        chunk, self.incoming = self.incoming[:size], self.incoming[size:]
        return chunk

    def settimeout(self, _timeout):
        return None

    def close(self):
        return None


class RemoteAccessTests(unittest.TestCase):
    def setUp(self):
        with remote_access._LOCK:
            remote_access._SESSIONS.clear()
            remote_access._BY_SUBSCRIBER.clear()

    def test_comment_is_namespaced(self):
        comment = routeros_api.remote_access_comment("ab12cd")
        self.assertTrue(comment.startswith("isp-centric-remote-access:"))
        self.assertNotIn("pppoe", comment)
        self.assertNotIn("portal", comment)

    def test_install_only_adds_comment_scoped_rules(self):
        done = sentence("!done")
        replies = [
            done,  # login
            sentence("!re", "=.id=*9", "=comment=isp-centric-remote-access:old") + done,  # nat print (other session)
            done,  # filter print during clear (none for this comment)
            done,  # dstnat add
            done,  # connection-nat-state accept
            done,  # srcnat add
            done,  # forward accept out
            done,  # forward accept back
        ]
        sock = ScriptedSocket(replies)
        result = routeros_api.install_remote_access(
            "10.88.0.5",
            "secret-password",
            "10.10.0.247",
            41234,
            "isp-centric-remote-access:ab12cd",
            server_ip="10.88.0.1",
            opener=lambda _address, _timeout: sock,
        )
        self.assertTrue(result["installed"])
        sent = b"".join(sock.sent)
        self.assertIn(b"/ip/firewall/nat/add", sent)
        self.assertIn(b"=action=dst-nat", sent)
        self.assertIn(b"=dst-address=10.88.0.5", sent)
        self.assertIn(b"=to-addresses=10.10.0.247", sent)
        self.assertIn(b"=dst-port=41234", sent)
        self.assertIn(b"=connection-nat-state=dstnat", sent)
        self.assertIn(b"=action=masquerade", sent)
        self.assertIn(b"=src-address=10.88.0.1", sent)
        self.assertIn(b"=out-interface=all-ppp", sent)
        self.assertIn(b"isp-centric-remote-access:ab12cd", sent)
        # Must not touch live PPPoE / portal / WireGuard surfaces.
        self.assertNotIn(b"/ppp/", sent)
        self.assertNotIn(b"/interface/wireguard", sent)
        self.assertNotIn(b"pppoe-subscribed", sent)
        self.assertNotIn(b"pppoe-suspended", sent)
        self.assertNotIn(b"isp-centric-portal", sent)
        self.assertNotIn(b"AllowedIPs", sent)
        self.assertNotIn(b"10.10.0.0/24", sent)

    def test_direct_mode_skips_dstnat(self):
        done = sentence("!done")
        replies = [done, done, done, done, done, done]
        sock = ScriptedSocket(replies)
        result = routeros_api.install_remote_access(
            "10.88.0.5",
            "secret-password",
            "10.10.0.247",
            None,
            "isp-centric-remote-access:ab12cd",
            server_ip="10.88.0.1",
            opener=lambda _address, _timeout: sock,
        )
        self.assertTrue(result["installed"])
        self.assertIsNone(result["listenPort"])
        sent = b"".join(sock.sent)
        self.assertNotIn(b"=action=dst-nat", sent)
        self.assertIn(b"=action=masquerade", sent)

    def test_install_rejects_public_cpe_and_wrong_comment(self):
        with self.assertRaises(routeros_api.RouterError):
            routeros_api.install_remote_access(
                "10.88.0.5",
                "secret",
                "8.8.8.8",
                41234,
                "isp-centric-remote-access:x",
                opener=lambda *_: ScriptedSocket([]),
            )
        with self.assertRaises(routeros_api.RouterError):
            routeros_api.install_remote_access(
                "10.88.0.5",
                "secret",
                "10.10.0.2",
                41234,
                "something-else",
                opener=lambda *_: ScriptedSocket([]),
            )

    def test_clear_all_prefix_rules(self):
        done = sentence("!done")
        replies = [
            done,
            sentence("!re", "=.id=*1", "=comment=isp-centric-remote-access:one")
            + sentence("!re", "=.id=*2", "=comment=isp-centric-portal-nat")
            + done,
            done,  # remove *1
            sentence("!re", "=.id=*3", "=comment=isp-centric-remote-access:one")
            + sentence("!re", "=.id=*4", "=comment=isp-centric-pppoe-allow")
            + done,
            done,  # remove *3
        ]
        sock = ScriptedSocket(replies)
        routeros_api.clear_remote_access("10.88.0.5", "secret", opener=lambda *_: sock)
        sent = b"".join(sock.sent)
        self.assertIn(b"=.id=*1", sent)
        self.assertIn(b"=.id=*3", sent)
        self.assertNotIn(b"=.id=*2", sent)
        self.assertNotIn(b"=.id=*4", sent)

    def test_open_session_uses_tunnel_proxy_url(self):
        with mock.patch("remote_access.routeros_api.install_remote_access") as install, mock.patch(
            "remote_access.routeros_api.diagnose_cpe_web",
            return_value={"pppActive": True, "pingOk": True, "webOk": True},
        ), mock.patch("remote_access.wg_host.add_temporary_host", return_value=False), mock.patch(
            "remote_access._probe_with_retries", return_value=True
        ):
            install.return_value = {"installed": True, "listenPort": 41234}
            session = remote_access.open_session(
                client_id="client-1",
                subscriber_id="sub-1",
                tunnel_ip="10.88.0.5",
                api_password="api-secret",
                cpe_ip="10.10.0.247",
                cpe_password="router-pass",
            )
        self.assertTrue(session["url"].startswith("/api/pppoe/remote/"))
        self.assertEqual(session["target"], "http://10.10.0.247:80")
        self.assertEqual(session["mode"], "forward")
        install.assert_called_once()
        kwargs = install.call_args
        self.assertEqual(kwargs.args[0], "10.88.0.5")
        self.assertEqual(kwargs.args[2], "10.10.0.247")

    def test_rewrite_helpers_keep_proxy_prefix(self):
        prefix = "/api/pppoe/remote/tok/"
        self.assertEqual(remote_access._rewrite_location("http://10.10.0.247/login", prefix), "/api/pppoe/remote/tok/login")
        self.assertEqual(remote_access._rewrite_location("/status", prefix), "/api/pppoe/remote/tok/status")
        cookie = remote_access._rewrite_cookie("a=1; Path=/; Domain=10.10.0.247; Secure", prefix)
        # Path=/ so the CPE session cookie also rides on absolute-path requests.
        self.assertIn("Path=/", cookie)
        self.assertNotIn("Domain=", cookie)
        html = remote_access._inject_base(b"<html><head></head><body>x</body></html>", "text/html", prefix)
        self.assertIn(b'<base href="/api/pppoe/remote/tok/">', html)

    def test_self_refs_rewrite_to_proxy_prefix(self):
        prefix = "/api/pppoe/remote/tok/"
        text = remote_access._rewrite_self_refs(
            '<a href="http://10.10.0.247/login">x</a><img src="http://10.10.0.247:80/i.png">'
            '<a href="http://10.10.0.247:8080/other">y</a><a href="http://10.10.0.2470/z">z</a>',
            prefix,
            "10.10.0.247",
            80,
        )
        self.assertIn('href="/api/pppoe/remote/tok/login"', text)
        self.assertIn('src="/api/pppoe/remote/tok/i.png"', text)
        # A different port is not the proxied web UI — left untouched.
        self.assertIn('href="http://10.10.0.247:8080/other"', text)
        self.assertIn('href="http://10.10.0.2470/z"', text)
        text = remote_access._rewrite_self_refs(
            '<a href="http://10.10.0.247:8080/login">x</a>', prefix, "10.10.0.247", 8080
        )
        self.assertIn('href="/api/pppoe/remote/tok/login"', text)

    def test_request_token_uses_referer_for_absolute_paths(self):
        class FakeHandler:
            path = "/login"
            headers = {"Referer": "http://dashboard.example/api/pppoe/remote/tok99/"}

        token, upstream = remote_access._request_token(FakeHandler(), "/login")
        self.assertEqual(token, "tok99")
        self.assertEqual(upstream, "/login")

        class NoReferer:
            path = "/api/billings/transactions"
            headers = {}

        self.assertEqual(remote_access._request_token(NoReferer(), "/api/billings/transactions"), (None, None))
        self.assertEqual(
            remote_access._request_token(NoReferer(), "/api/pppoe/remote/tok7/status"),
            ("tok7", "/status"),
        )

    def test_basic_auth_header_encoding(self):
        expected = base64.b64encode(b"admin:secret").decode()
        self.assertEqual(expected, "YWRtaW46c2VjcmV0")

    def test_upstream_cookie_drops_dashboard_sessions(self):
        header = "isp_client_session=abc; password=router-cookie; isp_employee_session=def; theme=dark"
        self.assertEqual(
            remote_access._upstream_cookie(header),
            "password=router-cookie; theme=dark",
        )

    def _run_cpe(self, cpe_class):
        cpe_class.seen = []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), cpe_class)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, server.server_address[1]

    def test_proxy_retries_saved_login_only_after_401(self):
        server, port = self._run_cpe(RecordingCpe)
        try:
            plant_session(port)
            handler = FakeBrowser(
                "/api/pppoe/remote/tok/",
                headers={
                    "Referer": "https://dash.example/api/pppoe/remote/tok/",
                    "Cookie": "isp_client_session=abc; routercookie=1",
                },
            )
            self.assertTrue(remote_access.proxy_request(handler))
            self.assertEqual(handler.status, 200)
            # First upstream request carried no auth; the 401 challenge
            # triggered the retry with the saved CPE login.
            self.assertEqual(len(RecordingCpe.seen), 2)
            self.assertIsNone(RecordingCpe.seen[0]["authorization"])
            expected = "Basic " + base64.b64encode(b"admin:router-pass").decode()
            self.assertEqual(RecordingCpe.seen[1]["authorization"], expected)
            # Referer was re-anchored on the CPE and dashboard cookies dropped.
            self.assertEqual(RecordingCpe.seen[0]["referer"], "http://10.10.0.9:80/")
            self.assertNotIn("isp_client_session", RecordingCpe.seen[0]["cookie"])
            self.assertIn("routercookie=1", RecordingCpe.seen[0]["cookie"])
            self.assertEqual(RecordingCpe.seen[0]["accept_encoding"], "identity")
            # Session remembers the CPE wants Basic — no more probe requests.
            handler = FakeBrowser("/api/pppoe/remote/tok/", headers={})
            self.assertTrue(remote_access.proxy_request(handler))
            self.assertEqual(handler.status, 200)
            self.assertEqual(len(RecordingCpe.seen), 3)
            self.assertEqual(RecordingCpe.seen[2]["authorization"], expected)
        finally:
            server.shutdown()
            server.server_close()

    def test_proxy_never_sends_saved_login_to_form_cpe(self):
        class FormCpe(RecordingCpe):
            require_auth = False

        server, port = self._run_cpe(FormCpe)
        try:
            plant_session(port)
            handler = FakeBrowser("/api/pppoe/remote/tok/login.html", headers={})
            self.assertTrue(remote_access.proxy_request(handler))
            self.assertEqual(handler.status, 200)
            # One request, no Authorization at all — a wrong Basic header can
            # not shadow the form password the user types into the page.
            self.assertEqual(len(FormCpe.seen), 1)
            self.assertIsNone(FormCpe.seen[0]["authorization"])
            # The browser's own Authorization is forwarded verbatim instead.
            handler = FakeBrowser(
                "/api/pppoe/remote/tok/login.html",
                headers={"Authorization": "Basic dHlwZWQ6cGFzcw=="},
            )
            self.assertTrue(remote_access.proxy_request(handler))
            self.assertEqual(FormCpe.seen[1]["authorization"], "Basic dHlwZWQ6cGFzcw==")
        finally:
            server.shutdown()
            server.server_close()


    def test_identify_cpe_fingerprints_brand_and_form_login(self):
        server, port = self._run_cpe(TendaCpe)
        try:
            ident = remote_access.identify_cpe("10.10.0.9", 80, "127.0.0.1", port)
            self.assertEqual(ident["brand"], "tenda")
            self.assertEqual(ident["brandLabel"], "Tenda")
            self.assertEqual(ident["loginKind"], "form")
            self.assertEqual(ident["title"], "Tenda")
            self.assertIn("Tenda", remote_access.login_hint(ident))
        finally:
            server.shutdown()
            server.server_close()

    def test_identify_cpe_returns_empty_on_dead_host(self):
        # Nothing listens on this port — detection is best-effort, no raise.
        ident = remote_access.identify_cpe("10.10.0.9", 80, "127.0.0.1", 9, timeout=1)
        self.assertEqual(ident["brand"], "")


if __name__ == "__main__":
    unittest.main()
