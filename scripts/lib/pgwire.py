"""Minimal PostgreSQL wire protocol client for the AtScale SQL endpoint.

Purpose
    Run SQL statements against the AtScale PostgreSQL wire protocol endpoint
    with a hard timeout and report the row count or the server error. Two uses:
    the `loadtest check` probe (query(), one connection per call) and the
    Locust SQL users (Connection, one connection per virtual user). The
    Locust run imports it after gevent has patched the socket module, so the
    calls of many virtual users run concurrently without blocking each other.

Supports
    TLS (sslmode disable, prefer (default, like the JDBC driver), require,
    verify-ca, verify-full), authentication cleartext, MD5 and SCRAM-SHA-256,
    the simple query protocol. It is not a general driver: no parameters, no
    COPY, no type conversion. It reads every row of a result, like a BI
    client does, but keeps only the row count and the byte count.

Inputs
    A jdbc:postgresql://host:port/database[?sslmode=..] URL (the
    postgresql:// form works too), user, password, SQL text, timeout in seconds.

Output
    query() and Connection.query() return the number of rows; PgError on a
    server error, OSError or TimeoutError on network problems.

Run
    Imported by scripts/lib/lt_check.py and scripts/4-run/locustfile.py.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import socket
import ssl
import struct
import time
from urllib.parse import parse_qs, urlsplit


class PgError(Exception):
    """An ErrorResponse from the server, or a protocol step this client does not support."""


def parse_jdbc_url(url: str) -> tuple[str, int, str, str]:
    """jdbc:postgresql://h:15432/db?sslmode=require -> (h, 15432, db, sslmode)."""
    if url.startswith("jdbc:"):
        url = url[len("jdbc:"):]
    if not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("SQL_ENDPOINT must start with jdbc:postgresql://")
    parts = urlsplit(url)
    params = {k.lower(): v[-1] for k, v in parse_qs(parts.query).items()}
    sslmode = params.get("sslmode", "").lower()
    if not sslmode:
        # pgjdbc: ssl=true without sslmode means verify-full.
        sslmode = "verify-full" if params.get("ssl", "").lower() == "true" else "prefer"
    return parts.hostname or "", parts.port or 5432, parts.path.lstrip("/") or "postgres", sslmode


class _Conn:
    """A socket with a deadline and a read buffer (one recv per 64 KiB, not per message)."""

    READ_SIZE = 65536

    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self.sock = sock
        self.deadline = deadline
        self.buf = bytearray()
        self.received = 0

    def _remaining(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("timed out")
        return left

    def send(self, data: bytes) -> None:
        self.sock.settimeout(self._remaining())
        self.sock.sendall(data)

    def recv_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            self.sock.settimeout(self._remaining())
            chunk = self.sock.recv(max(self.READ_SIZE, n - len(self.buf)))
            if not chunk:
                raise ConnectionError("server closed the connection")
            self.received += len(chunk)
            self.buf += chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def message(self) -> tuple[bytes, bytes]:
        head = self.recv_exact(5)
        length = struct.unpack("!I", head[1:])[0]
        return head[:1], self.recv_exact(length - 4)


def _msg(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("!I", len(payload) + 4) + payload


def _error_text(payload: bytes) -> str:
    fields = {}
    for part in payload.split(b"\x00"):
        if part:
            fields[part[:1]] = part[1:].decode("utf-8", "replace")
    return f"{fields.get(b'S', 'ERROR')}: {fields.get(b'M', 'unknown error')}"


def _tls_context(sslmode: str, insecure: bool) -> ssl.SSLContext:
    """Certificate checks as the PostgreSQL JDBC driver does them:
    prefer and require encrypt without verifying the certificate; verify-ca and
    verify-full verify it. --insecure turns verification off for every mode."""
    ctx = ssl.create_default_context()
    if insecure or sslmode in ("prefer", "require"):
        # Same as pgjdbc for these modes: encrypted, but the certificate is not verified.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    elif sslmode == "verify-ca":
        ctx.check_hostname = False
    return ctx


def _open(host: str, port: int, sslmode: str, deadline: float, insecure: bool = False) -> _Conn:
    sock = socket.create_connection((host, port), timeout=max(0.1, deadline - time.monotonic()))
    if sslmode == "disable":
        return _Conn(sock, deadline)
    conn = _Conn(sock, deadline)
    conn.send(struct.pack("!II", 8, 80877103))  # SSLRequest
    answer = conn.recv_exact(1)
    if answer == b"S":
        return _Conn(_tls_context(sslmode, insecure).wrap_socket(sock, server_hostname=host), deadline)
    if sslmode != "prefer":
        sock.close()
        raise PgError(f"the server does not offer TLS, but sslmode={sslmode}")
    return _Conn(sock, deadline)


def _scram(conn: _Conn, user: str, password: str, mechanisms: bytes) -> None:
    if b"SCRAM-SHA-256" not in mechanisms.split(b"\x00"):
        raise PgError(f"unsupported SASL mechanisms: {mechanisms!r}")
    nonce = base64.b64encode(os.urandom(18)).decode()
    first_bare = f"n=,r={nonce}"
    first = ("n,," + first_bare).encode()
    conn.send(_msg(b"p", b"SCRAM-SHA-256\x00" + struct.pack("!I", len(first)) + first))
    kind, payload = conn.message()
    if kind != b"R" or struct.unpack("!I", payload[:4])[0] != 11:
        raise PgError("unexpected answer to the SCRAM first message")
    server_first = payload[4:].decode()
    attrs = dict(item.split("=", 1) for item in server_first.split(","))
    if not attrs["r"].startswith(nonce):
        raise PgError("SCRAM nonce mismatch")
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(attrs["s"]), int(attrs["i"]))
    client_key = hmac.new(salted, b"Client Key", "sha256").digest()
    without_proof = f"c=biws,r={attrs['r']}"
    auth_message = f"{first_bare},{server_first},{without_proof}".encode()
    signature = hmac.new(hashlib.sha256(client_key).digest(), auth_message, "sha256").digest()
    proof = base64.b64encode(bytes(a ^ b for a, b in zip(client_key, signature))).decode()
    conn.send(_msg(b"p", f"{without_proof},p={proof}".encode()))


def _authenticate(conn: _Conn, user: str, password: str) -> None:
    while True:
        kind, payload = conn.message()
        if kind == b"E":
            raise PgError(_error_text(payload))
        if kind != b"R":
            return  # parameter status etc. before ReadyForQuery: handled by the caller
        code = struct.unpack("!I", payload[:4])[0]
        if code == 0:
            return
        if code == 3:
            conn.send(_msg(b"p", password.encode() + b"\x00"))
        elif code == 5:
            inner = hashlib.md5(password.encode() + user.encode()).hexdigest()
            outer = hashlib.md5(inner.encode() + payload[4:8]).hexdigest()
            conn.send(_msg(b"p", f"md5{outer}".encode() + b"\x00"))
        elif code == 10:
            _scram(conn, user, password, payload[4:])
        elif code in (11, 12):
            continue  # SASL continue handled in _scram; final message needs no answer
        else:
            raise PgError(f"unsupported authentication method {code}")


def _wait_ready(conn: _Conn) -> int:
    """Read until ReadyForQuery; return the row count of DataRow messages seen."""
    rows = 0
    error = None
    while True:
        kind, payload = conn.message()
        if kind == b"D":
            rows += 1
        elif kind == b"E":
            error = _error_text(payload)
        elif kind == b"Z":
            if error:
                raise PgError(error)
            return rows


class Connection:
    """One open session on the SQL endpoint, for many statements in a row.

    A statement that fails with a timeout or a network error leaves the
    session in an unknown state: the connection closes itself, and the next
    query() raises ConnectionError until the caller opens a new one."""

    def __init__(self, url: str, user: str, password: str, timeout: float, insecure: bool = False,
                 application_name: str = "atscale-loadtest") -> None:
        host, port, database, sslmode = parse_jdbc_url(url)
        self._conn = _open(host, port, sslmode, time.monotonic() + timeout, insecure)
        self.closed = False
        try:
            params = f"user\x00{user}\x00database\x00{database}\x00application_name\x00{application_name}\x00\x00"
            startup = struct.pack("!I", 196608) + params.encode()
            self._conn.send(struct.pack("!I", len(startup) + 4) + startup)
            _authenticate(self._conn, user, password)
            _wait_ready(self._conn)
        except BaseException:
            self.close()
            raise

    def query(self, sql: str, timeout: float) -> tuple[int, int]:
        """Run one statement; return (rows, bytes received). Raises PgError on a server error."""
        if self.closed:
            raise ConnectionError("connection is closed")
        self._conn.deadline = time.monotonic() + timeout
        before = self._conn.received
        try:
            self._conn.send(_msg(b"Q", sql.encode() + b"\x00"))
            rows = _wait_ready(self._conn)
        except PgError:
            raise  # the server answered with an error and is ready for the next statement
        except BaseException:
            self.close()
            raise
        return rows, self._conn.received - before

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self._conn.deadline = time.monotonic() + 2
            self._conn.send(_msg(b"X", b""))
        except (OSError, TimeoutError):
            pass  # closing anyway
        finally:
            self._conn.sock.close()


def query(url: str, user: str, password: str, sql: str, timeout: float, insecure: bool = False) -> int:
    """Connect, run sql, return the number of rows. Everything within timeout seconds."""
    deadline = time.monotonic() + timeout
    conn = Connection(url, user, password, timeout, insecure, "atscale-loadtest-check")
    try:
        return conn.query(sql, max(0.1, deadline - time.monotonic()))[0]
    finally:
        conn.close()
