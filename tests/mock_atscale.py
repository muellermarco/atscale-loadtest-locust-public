"""Local stand-ins for the AtScale XMLA and SQL endpoints, for the end-to-end tests.

Purpose
    Answer the requests a Locust run sends, without an AtScale instance:
      XMLA  HTTP POST -> a SOAP response with an as:queryId header, after a
            short delay. A statement that contains MOCK_FAULT gets a SOAP fault.
      SQL   PostgreSQL wire protocol, cleartext password authentication, the
            simple query protocol: `set ...` answers SET, any other
            statement 3 rows after a short delay.
    Both record what they saw: request bodies, SQL statements, and the
    highest number of requests in flight at the same time.

Inputs
    None: each server listens on 127.0.0.1 on a free port.

Run
    Imported by tests/test_locust_run.py.
"""
from __future__ import annotations

import socketserver
import struct
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DELAY_SEC = 0.03

SOAP_OK = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
<soap:Header><as:queryId xmlns:as="urn:atscale">{qid}</as:queryId></soap:Header>
<soap:Body><ExecuteResponse xmlns="urn:schemas-microsoft-com:xml-analysis"><return><root/></return></ExecuteResponse></soap:Body>
</soap:Envelope>"""
SOAP_FAULT = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><soap:Fault>
<faultcode>XMLAnalysisError</faultcode><faultstring>Mock fault for the test</faultstring>
</soap:Fault></soap:Body></soap:Envelope>"""


class Recorder:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.bodies: list[str] = []
        self.sql: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0

    def enter(self) -> None:
        with self.lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)

    def leave(self) -> None:
        with self.lock:
            self.in_flight -= 1


class XmlaServer:
    def __init__(self) -> None:
        self.recorder = Recorder()
        recorder = self.recorder

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 (http.server API)
                recorder.enter()
                try:
                    body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
                    with recorder.lock:
                        recorder.bodies.append(body)
                    time.sleep(DELAY_SEC)
                    answer = SOAP_FAULT if "MOCK_FAULT" in body else SOAP_OK.format(qid=uuid.uuid4())
                    data = answer.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/xml; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    recorder.leave()

            def log_message(self, *_args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/engine/xmla/mocktoken123"

    def __enter__(self) -> "XmlaServer":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self.server.shutdown()
        self.server.server_close()


def _msg(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("!I", len(payload) + 4) + payload


class SqlServer:
    def __init__(self) -> None:
        self.recorder = Recorder()
        recorder = self.recorder

        class Handler(socketserver.BaseRequestHandler):
            def recv_exact(self, n: int) -> bytes:
                buf = b""
                while len(buf) < n:
                    chunk = self.request.recv(n - len(buf))
                    if not chunk:
                        raise ConnectionError
                    buf += chunk
                return buf

            def startup(self) -> None:
                while True:
                    length = struct.unpack("!I", self.recv_exact(4))[0]
                    payload = self.recv_exact(length - 4)
                    if struct.unpack("!I", payload[:4])[0] == 80877103:  # SSLRequest
                        self.request.sendall(b"N")
                        continue
                    break
                self.request.sendall(_msg(b"R", struct.pack("!I", 3)))  # cleartext password
                kind = self.recv_exact(1)
                length = struct.unpack("!I", self.recv_exact(4))[0]
                self.recv_exact(length - 4)
                assert kind == b"p"
                self.request.sendall(_msg(b"R", struct.pack("!I", 0)) + _msg(b"Z", b"I"))

            def handle(self) -> None:
                try:
                    self.startup()
                    while True:
                        kind = self.recv_exact(1)
                        length = struct.unpack("!I", self.recv_exact(4))[0]
                        payload = self.recv_exact(length - 4)
                        if kind == b"X":
                            return
                        sql = payload.rstrip(b"\x00").decode("utf-8")
                        with recorder.lock:
                            recorder.sql.append(sql)
                        if sql.lower().startswith("set "):
                            self.request.sendall(_msg(b"C", b"SET\x00") + _msg(b"Z", b"I"))
                            continue
                        recorder.enter()
                        try:
                            time.sleep(DELAY_SEC)
                            row = _msg(b"D", struct.pack("!H", 1) + struct.pack("!I", 1) + b"1")
                            self.request.sendall(row * 3 + _msg(b"C", b"SELECT 3\x00") + _msg(b"Z", b"I"))
                        finally:
                            recorder.leave()
                except (ConnectionError, OSError):
                    return

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = f"jdbc:postgresql://127.0.0.1:{self.server.server_address[1]}/atscale_catalogs?sslmode=disable"

    def __enter__(self) -> "SqlServer":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self.server.shutdown()
        self.server.server_close()
