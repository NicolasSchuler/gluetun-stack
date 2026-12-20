"""Unit and loopback integration tests for gluetun/proxy-guard.py."""

from __future__ import annotations

import base64
import importlib.util
import socket
import socketserver
import threading
import unittest

from support import REPO


def _load_proxy_guard():
    spec = importlib.util.spec_from_file_location(
        "proxy_guard", REPO / "gluetun/proxy-guard.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GUARD = _load_proxy_guard()


def _basic_auth(user: str, password: str) -> str:
    token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def _send_raw_http(port: int, payload: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.settimeout(5)
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks)


class TargetValidationTests(unittest.TestCase):
    def test_accepts_public_domains_and_public_ips(self) -> None:
        cases = [
            ("api.ipify.org", 443, ("api.ipify.org", 443)),
            ("Example.ORG.", "80", ("example.org", 80)),
            ("1.1.1.1", 443, ("1.1.1.1", 443)),
            ("8.8.8.8", "53", ("8.8.8.8", 53)),
            ("[2606:4700:4700::1111]", 443, ("[2606:4700:4700::1111]", 443)),
            ("xn--bcher-kva.example", 443, ("xn--bcher-kva.example", 443)),
        ]
        for host, port, expected in cases:
            with self.subTest(host=host, port=port):
                self.assertEqual(GUARD.validate_proxy_target(host, port), expected)

    def test_rejects_loopback_private_link_local_and_local_hostnames(self) -> None:
        forbidden = [
            ("127.0.0.1", 8080),
            ("127.0.0.2", 8080),
            ("0.0.0.0", 8080),
            ("[::1]", 8080),
            ("[::]", 8080),
            ("[::ffff:127.0.0.1]", 8080),
            ("[::ffff:7f00:1]", 8080),
            ("[fc00::1]", 80),
            ("[fe80::1]", 80),
            ("0177.0.0.1", 8080),
            ("0x7f000001", 8080),
            ("2130706433", 8080),
            ("127.1", 8080),
            ("10.0.0.1", 80),
            ("10.89.0.1", 8080),
            ("172.16.0.1", 80),
            ("192.168.1.1", 80),
            ("169.254.169.254", 80),
            ("100.64.0.1", 80),
            ("localhost", 8080),
            ("foo.localhost", 8080),
            ("localhost.", 8080),
            ("gluetun", 8889),
            ("qbittorrent", 8080),
            ("vpn-proxy", 8888),
            ("host.docker.internal", 8080),
            ("printer.local", 80),
            ("router.lan", 80),
            ("gateway.home.arpa", 80),
        ]
        for host, port in forbidden:
            with self.subTest(host=host, port=port):
                with self.assertRaises(GUARD.ProxyTargetError) as ctx:
                    GUARD.validate_proxy_target(host, port)
                self.assertEqual(ctx.exception.status, 403)

    def test_rejects_malformed_hosts_and_ports(self) -> None:
        malformed = [
            ("", 80),
            ("example.org", 0),
            ("example.org", 65536),
            ("example.org", "080"),
            ("example.org", "abc"),
            ("user@example.org", 80),
            ("[fe80::1%eth0]", 80),
            ("example..org", 80),
            ("-bad.example.org", 80),
        ]
        for host, port in malformed:
            with self.subTest(host=host, port=port):
                with self.assertRaises(GUARD.ProxyTargetError) as ctx:
                    GUARD.validate_proxy_target(host, port)
                self.assertEqual(ctx.exception.status, 400)


class _RecordingUpstreamServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self) -> None:
        self.received_requests: list[bytes] = []
        self.received_bodies: list[bytes] = []
        super().__init__(("127.0.0.1", 0), _RecordingUpstreamHandler)


class _RecordingUpstreamHandler(socketserver.BaseRequestHandler):
    server: _RecordingUpstreamServer

    def handle(self) -> None:
        self.request.settimeout(5)
        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = self.request.recv(4096)
            if not chunk:
                return
            buf.extend(chunk)
        head_end = buf.index(b"\r\n\r\n") + 4
        head = bytes(buf[:head_end])
        leftover = bytes(buf[head_end:])
        self.server.received_requests.append(head)
        if head.startswith(b"CONNECT "):
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            data = leftover or self.request.recv(4096)
            if data:
                self.request.sendall(b"TUNNELED:" + data)
            return
        if b"Transfer-Encoding: chunked" in head:
            body_buf = bytearray(leftover)
            while b"0\r\n\r\n" not in body_buf:
                more = self.request.recv(4096)
                if not more:
                    break
                body_buf.extend(more)
            self.server.received_bodies.append(bytes(body_buf))
        body = b"UPSTREAM-OK\n"
        self.request.sendall(
            b"HTTP/1.1 200 OK\r\n"
            b"Proxy-Authenticate: Basic realm=\"secret-upstream\"\r\n"
            b"Content-Type: text/plain\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + body
        )


class ProxyGuardServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = _RecordingUpstreamServer()
        self.upstream_thread = threading.Thread(
            target=self.upstream.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.upstream_thread.start()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)

        self.client_auth = _basic_auth("client-user", "client-pass-secret")
        self.upstream_auth = _basic_auth("up-user", "up-pass-secret")
        self.guard = GUARD.ProxyGuardServer(
            ("127.0.0.1", 0),
            client_auth_header=self.client_auth,
            upstream_auth_header=self.upstream_auth,
            upstream_host="127.0.0.1",
            upstream_port=self.upstream.server_address[1],
        )
        self.guard_thread = threading.Thread(
            target=self.guard.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.guard_thread.start()
        self.addCleanup(self.guard.server_close)
        self.addCleanup(self.guard.shutdown)
        self.port = self.guard.server_address[1]

    def test_unauthenticated_and_wrong_credentials_return_407(self) -> None:
        for req in (
            b"GET http://example.org/ HTTP/1.1\r\nHost: example.org\r\n\r\n",
            b"CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n\r\n",
            (
                b"GET http://example.org/ HTTP/1.1\r\nHost: example.org\r\n"
                + f"Proxy-Authorization: {_basic_auth('client-user', 'wrong')}\r\n\r\n"
                .encode("ascii")
            ),
        ):
            resp = _send_raw_http(self.port, req)
            self.assertTrue(resp.startswith(b"HTTP/1.1 407 "), resp)
            self.assertIn(b"Proxy-Authenticate: Basic", resp)
        self.assertEqual(self.upstream.received_requests, [])

    def test_ssrf_targets_are_rejected_with_403_before_upstream(self) -> None:
        auth = f"Proxy-Authorization: {self.client_auth}\r\n".encode("ascii")
        requests = [
            b"GET http://127.0.0.1:8080/api/v2/app/version HTTP/1.1\r\n"
            b"Host: 127.0.0.1:8080\r\n" + auth + b"\r\n",
            b"CONNECT 127.0.0.1:8080 HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n"
            + auth
            + b"\r\n",
            b"GET http://127.0.0.1:8000/v1/vpn/status HTTP/1.1\r\n"
            b"Host: 127.0.0.1:8000\r\n" + auth + b"\r\n",
            b"GET http://gluetun:8889/ HTTP/1.1\r\nHost: gluetun:8889\r\n"
            + auth
            + b"\r\n",
            b"CONNECT [::1]:8080 HTTP/1.1\r\nHost: [::1]:8080\r\n" + auth + b"\r\n",
            b"GET http://0x7f000001:8080/ HTTP/1.1\r\nHost: 0x7f000001:8080\r\n"
            + auth
            + b"\r\n",
        ]
        for req in requests:
            resp = _send_raw_http(self.port, req)
            self.assertTrue(resp.startswith(b"HTTP/1.1 403 "), resp)
        self.assertEqual(self.upstream.received_requests, [])

    def test_host_mismatch_userinfo_and_pipelined_smuggling_return_400(self) -> None:
        auth = f"Proxy-Authorization: {self.client_auth}\r\n".encode("ascii")
        bad_requests = [
            b"GET http://example.org/ HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n"
            + auth
            + b"\r\n",
            b"GET http://example.org@127.0.0.1:8080/ HTTP/1.1\r\n"
            b"Host: 127.0.0.1:8080\r\n" + auth + b"\r\n",
            b"GET http://example.org/ HTTP/1.1\r\nHost: example.org\r\n"
            + auth
            + b"\r\nGET http://127.0.0.1:8080/ HTTP/1.1\r\n\r\n",
            b"POST http://example.org/ HTTP/1.1\r\nHost: example.org\r\n"
            b"Content-Length: 2\r\n"
            + auth
            + b"\r\nokGET http://127.0.0.1:8080/ HTTP/1.1\r\n\r\n",
        ]
        for req in bad_requests:
            resp = _send_raw_http(self.port, req)
            self.assertTrue(resp.startswith(b"HTTP/1.1 400 "), resp)
        self.assertEqual(self.upstream.received_requests, [])

    def test_allowed_http_strips_client_auth_and_forwarding_headers(self) -> None:
        req = (
            b"GET http://example.org/hello?a=1 HTTP/1.1\r\n"
            b"Host: example.org\r\n"
            b"X-Forwarded-For: 192.0.2.5\r\n"
            b"Connection: keep-alive\r\n"
            + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
        )
        resp = _send_raw_http(self.port, req)
        self.assertTrue(resp.startswith(b"HTTP/1.1 200 OK"), resp)
        self.assertIn(b"UPSTREAM-OK\n", resp)
        self.assertNotIn(b"Proxy-Authenticate:", resp)
        self.assertEqual(len(self.upstream.received_requests), 1)
        forwarded = self.upstream.received_requests[0]
        self.assertIn(
            f"Proxy-Authorization: {self.upstream_auth}".encode("ascii"), forwarded
        )
        self.assertNotIn(self.client_auth.encode("ascii"), forwarded)
        self.assertNotIn(b"X-Forwarded-For", forwarded)
        self.assertIn(b"Connection: close", forwarded)

    def test_allowed_connect_relays_tunnel_bytes_with_upstream_auth(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(
                b"CONNECT example.org:443 HTTP/1.1\r\n"
                b"Host: example.org:443\r\n"
                + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
            )
            header = sock.recv(4096)
            self.assertTrue(header.startswith(b"HTTP/1.1 200 "), header)
            sock.sendall(b"ping-through-vpn")
            reply = sock.recv(4096)
            self.assertEqual(reply, b"TUNNELED:ping-through-vpn")
        self.assertEqual(len(self.upstream.received_requests), 1)
        forwarded = self.upstream.received_requests[0]
        self.assertIn(b"CONNECT example.org:443 HTTP/1.1", forwarded)
        self.assertIn(
            f"Proxy-Authorization: {self.upstream_auth}".encode("ascii"), forwarded
        )

    def test_unreachable_upstream_fails_closed_with_502(self) -> None:
        self.upstream.shutdown()
        self.upstream.server_close()
        req = (
            b"CONNECT example.org:443 HTTP/1.1\r\n"
            b"Host: example.org:443\r\n"
            + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
        )
        resp = _send_raw_http(self.port, req)
        self.assertTrue(resp.startswith(b"HTTP/1.1 502 "), resp)

    def test_smuggling_connection_tokens_and_bad_chunked_encoding_return_400(
        self,
    ) -> None:
        bad_requests = [
            (
                b"POST http://example.org/upload HTTP/1.1\r\n"
                b"Host: example.org\r\n"
                b"Transfer-Encoding: chunked\r\n"
                b"Connection: transfer-encoding\r\n"
                + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
                + b"0\r\n\r\n"
            ),
            (
                b"POST http://example.org/upload HTTP/1.1\r\n"
                b"Host: example.org\r\n"
                b"Transfer-Encoding: gzip\r\n"
                + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
            ),
            (
                b"POST http://example.org/upload HTTP/1.1\r\n"
                b"Host: example.org\r\n"
                b"Transfer-Encoding: chunked\r\n"
                + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
                + b"0x5\r\nhello\r\n0\r\n\r\n"
            ),
        ]
        for req in bad_requests:
            resp = _send_raw_http(self.port, req)
            self.assertTrue(resp.startswith(b"HTTP/1.1 400 "), resp)

    def test_valid_chunked_http_post_streams_to_upstream(self) -> None:
        req = (
            b"POST http://example.org/chunked HTTP/1.1\r\n"
            b"Host: example.org\r\n"
            b"Transfer-Encoding: chunked\r\n"
            + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
            + b"5\r\nhello\r\n0\r\n\r\n"
        )
        resp = _send_raw_http(self.port, req)
        self.assertTrue(resp.startswith(b"HTTP/1.1 200 OK"), resp)
        self.assertEqual(len(self.upstream.received_requests), 1)
        self.assertIn(
            b"Transfer-Encoding: chunked", self.upstream.received_requests[0]
        )
        self.assertEqual(self.upstream.received_bodies, [b"5\r\nhello\r\n0\r\n\r\n"])


if __name__ == "__main__":
    unittest.main()
