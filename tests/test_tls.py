"""Tests for the shared TLS trust rule (scripts/lib/tls.py) and the TLS line of `loadtest check`.

Purpose
    Check that every client trusts the same sources (system store, certifi,
    CA_BUNDLE), that a bad CA_BUNDLE fails clearly, and, end to end against a
    local HTTPS server with a certificate from a private CA, that the XMLA
    probe of `loadtest check` fails without CA_BUNDLE and passes with it.
    The end-to-end test needs the openssl command and is skipped without it.

Run
    python3 -m unittest tests.test_tls
"""
from __future__ import annotations

import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "lib"))

import lt_check  # noqa: E402
import tls  # noqa: E402

CA_EXT = ("basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n"
          "subjectKeyIdentifier=hash\n")
SERVER_EXT = ("basicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
              "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n"
              "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")


def _openssl(*args: str, cwd: Path) -> None:
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True, timeout=60)


def make_private_ca(folder: Path) -> tuple[Path, Path, Path]:
    """A test CA and a localhost server certificate signed by it: (ca.pem, server.pem, server.key)."""
    (folder / "ca.ext").write_text(CA_EXT)
    (folder / "server.ext").write_text(SERVER_EXT)
    _openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.csr",
             "-subj", "/CN=Load Test Private CA", cwd=folder)
    _openssl("x509", "-req", "-in", "ca.csr", "-signkey", "ca.key", "-out", "ca.pem", "-days", "2",
             "-extfile", "ca.ext", cwd=folder)
    _openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", "server.key", "-out", "server.csr",
             "-subj", "/CN=localhost", cwd=folder)
    _openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
             "-out", "server.pem", "-days", "2", "-extfile", "server.ext", cwd=folder)
    return folder / "ca.pem", folder / "server.pem", folder / "server.key"


class _Xmla(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 (http.server API)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><root/></soap:Body></soap:Envelope>'
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class TrustSourcesTest(unittest.TestCase):
    def test_ca_bundle_is_added_after_certifi(self):
        with mock.patch.dict(os.environ, {"CA_BUNDLE": "/tmp/x.pem"}):
            files = tls.extra_cafiles()
            self.assertEqual(files[-1], "/tmp/x.pem")
            self.assertIn("CA_BUNDLE /tmp/x.pem", tls.describe())
        with mock.patch.dict(os.environ, {"CA_BUNDLE": ""}):
            self.assertNotIn("/tmp/x.pem", tls.extra_cafiles())
            self.assertTrue(tls.describe().startswith("system store"))

    def test_missing_ca_bundle_is_a_clear_error(self):
        with mock.patch.dict(os.environ, {"CA_BUNDLE": "/nonexistent/ca.pem"}):
            with self.assertRaises(tls.CaBundleError) as ctx:
                tls.context()
            self.assertIn("/nonexistent/ca.pem", str(ctx.exception))
            result = lt_check.check_tls(insecure=False)
            self.assertEqual(result.status, "FAIL")
            self.assertIn("CA_BUNDLE", result.fix)

    def test_insecure_turns_checks_off_and_warns_in_check(self):
        ctx = tls.context(insecure=True)
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
        self.assertFalse(ctx.check_hostname)
        self.assertEqual(lt_check.check_tls(insecure=True).status, "WARN")

    def test_default_context_verifies(self):
        with mock.patch.dict(os.environ, {"CA_BUNDLE": ""}):
            ctx = tls.context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(lt_check.check_tls(insecure=False).status, "PASS")


@unittest.skipUnless(shutil.which("openssl"), "needs the openssl command")
class PrivateCaEndToEndTest(unittest.TestCase):
    """The case of a company CA: the probe must fail without CA_BUNDLE and pass with it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ca, cert, key = make_private_ca(Path(cls.tmp.name))
        cls.server = HTTPServer(("127.0.0.1", 0), _Xmla)
        server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_ctx.load_cert_chain(cert, key)
        cls.server.socket = server_ctx.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"https://localhost:{cls.server.server_address[1]}/engine/xmla/token"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def test_probe_fails_without_ca_bundle_and_names_the_fix(self):
        with mock.patch.dict(os.environ, {"XMLA_ENDPOINT": self.url, "CA_BUNDLE": ""}):
            ok, detail = lt_check._xmla_post("<Envelope/>", insecure=False)
            self.assertFalse(ok)
            self.assertIn("CERTIFICATE_VERIFY_FAILED", detail)
            with mock.patch.object(lt_check, "_xmla_post", return_value=(False, detail)):
                result = lt_check.check_xmla([lt_check.Target("cat", "model")], {}, insecure=False)[0]
            self.assertEqual(result.status, "FAIL")
            self.assertIn("CA_BUNDLE", result.fix)

    def test_probe_passes_with_ca_bundle(self):
        with mock.patch.dict(os.environ, {"XMLA_ENDPOINT": self.url, "CA_BUNDLE": str(self.ca)}):
            ok, detail = lt_check._xmla_post("<Envelope/>", insecure=False)
        self.assertTrue(ok, detail)

    def test_locust_context_trusts_the_same_ca(self):
        """The Locust users build their context with gevent.ssl; skipped where gevent is not installed."""
        try:
            import gevent.ssl
        except ImportError:
            self.skipTest("gevent is installed in .venv only")
        import socket
        with mock.patch.dict(os.environ, {"CA_BUNDLE": str(self.ca)}):
            ctx = tls.context(factory=gevent.ssl.create_default_context)
        with socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=10) as sock:
            with ctx.wrap_socket(sock, server_hostname="localhost") as tls_sock:
                self.assertIsNotNone(tls_sock.version())


if __name__ == "__main__":
    unittest.main()
