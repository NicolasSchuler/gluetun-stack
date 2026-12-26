"""Unit and loopback integration tests for gluetun/proxy-guard.py."""

from __future__ import annotations

import base64
import importlib.util
import socket
import socketserver
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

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


class UpstreamConnectorTests(unittest.TestCase):
    """The upstream address is private, on-link, and never changes once chosen."""

    # eth0 172.18.0.0/16 with the default route, eth1 172.19.0.0/16 on-link only.
    ROUTES = (
        "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\n"
        "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\n"
        "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\n"
        "eth1\t000013AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\n"
    )

    def connector(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        route_table = Path(directory.name) / "route"
        route_table.write_text(self.ROUTES)
        return GUARD._UpstreamConnector(
            "gluetun-proxy-upstream", 8889, route_table=route_table
        )

    @staticmethod
    def answers(*addresses: str):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 8889))
            for address in addresses
        ]

    def test_reads_directly_attached_networks(self) -> None:
        # eth0 carries the default gateway route (0.0.0.0/0), so only non-default
        # internal on-link bridges (eth1) may be pinned for upstream forwarding.
        self.assertEqual(
            [str(net) for net in GUARD._on_link_networks(self.ROUTES)],
            ["172.19.0.0/16"],
        )

    def test_refuses_default_bridge_addresses_and_vm_gateway(self) -> None:
        for address in ("172.18.0.1", "172.18.0.2"):
            with (
                self.subTest(address=address),
                patch.object(
                    GUARD.socket, "getaddrinfo", return_value=self.answers(address)
                ),
                patch.object(GUARD.socket, "socket") as opened,
            ):
                with self.assertRaises(OSError):
                    self.connector().connect()
                opened.assert_not_called()

    def test_refuses_public_and_routed_answers(self) -> None:
        for address in ("203.0.113.9", "93.184.216.34", "192.168.1.10"):
            with (
                self.subTest(address),
                patch.object(
                    GUARD.socket, "getaddrinfo", return_value=self.answers(address)
                ),
                patch.object(GUARD.socket, "socket") as opened,
            ):
                with self.assertRaises(OSError):
                    self.connector().connect()
                opened.assert_not_called()

    def test_later_dns_answers_cannot_move_the_upstream(self) -> None:
        connector = self.connector()
        with patch.object(GUARD.socket, "getaddrinfo") as lookup:
            lookup.side_effect = [
                socket.gaierror("not started yet"),
                self.answers("93.184.216.34", "172.19.0.2"),
                self.answers("172.19.0.66"),
            ]
            with self.assertRaises(OSError):
                connector.pin()
            self.assertEqual(connector.pin(), "172.19.0.2")
            self.assertEqual(connector.pin(), "172.19.0.2")
            self.assertEqual(lookup.call_count, 2)

    def test_rejects_ambiguous_upstream_and_excludes_clients_network(self) -> None:
        # eth0=default (172.18/16), eth1=proxy-upstream (172.19/16),
        # eth2=vpn-clients (172.20/16).
        routes = (
            self.ROUTES
            + "eth2\t000014AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\n"
        )
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        route_table = Path(directory.name) / "route"
        route_table.write_text(routes)

        # Ambiguous resolution (two distinct allowed on-link IPs) must fail closed.
        ambig_conn = GUARD._UpstreamConnector(
            "gluetun-proxy-upstream", 8889, route_table=route_table
        )
        with (
            patch.object(
                GUARD.socket,
                "getaddrinfo",
                return_value=self.answers("172.19.0.2", "172.19.0.3"),
            ),
            self.assertRaisesRegex(OSError, "ambiguously"),
        ):
            ambig_conn.pin()

        # With exclude_self_host pointing at vpn-proxy's locally owned address on
        # eth2 (172.20.0.2), a rogue client on 172.20.0.5 is rejected while
        # Gluetun's unique address on 172.19.0.2 is pinned.
        def fake_bind_check(addr) -> bool:
            return str(addr) == "172.20.0.2"

        def fake_getaddrinfo_rogue_only(host, port, *_args):
            del port
            if host == "vpn-proxy-clients-net":
                return self.answers("172.20.0.2")
            return self.answers("172.20.0.5")

        conn_rogue = GUARD._UpstreamConnector(
            "gluetun-proxy-upstream",
            8889,
            route_table=route_table,
            exclude_self_host="vpn-proxy-clients-net",
            local_bind_check=fake_bind_check,
        )
        with (
            patch.object(
                GUARD.socket, "getaddrinfo", side_effect=fake_getaddrinfo_rogue_only
            ),
            self.assertRaises(OSError),
        ):
            conn_rogue.pin()

        def fake_getaddrinfo_both(host, port, *_args):
            del port
            if host == "vpn-proxy-clients-net":
                return self.answers("172.20.0.2", "172.19.0.99")
            return self.answers("172.20.0.5", "172.19.0.2")

        conn_both = GUARD._UpstreamConnector(
            "gluetun-proxy-upstream",
            8889,
            route_table=route_table,
            exclude_self_host="vpn-proxy-clients-net",
            local_bind_check=fake_bind_check,
        )
        with patch.object(
            GUARD.socket, "getaddrinfo", side_effect=fake_getaddrinfo_both
        ):
            self.assertEqual(conn_both.pin(), "172.19.0.2")

        # If exclude_self_host cannot be matched to a locally bindable IP, fail closed.
        conn_unverifiable = GUARD._UpstreamConnector(
            "gluetun-proxy-upstream",
            8889,
            route_table=route_table,
            exclude_self_host="vpn-proxy-clients-net",
            local_bind_check=lambda _addr: False,
        )
        with (
            patch.object(
                GUARD.socket, "getaddrinfo", side_effect=fake_getaddrinfo_both
            ),
            self.assertRaisesRegex(OSError, "excluded client network"),
        ):
            conn_unverifiable.pin()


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


def _trickle_until_reply(sock: socket.socket, piece: bytes) -> bytes:
    """Send `piece` every 0.2 s until the peer answers or closes (10 s at most)."""
    sock.settimeout(0.2)
    for _ in range(50):
        try:
            return sock.recv(4096)
        except TimeoutError:
            pass
        except ConnectionError:
            return b""
        try:
            sock.sendall(piece)
        except OSError:
            return b""
    raise AssertionError("the guard never gave up on a trickling client")


class ProxyGuardServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = _RecordingUpstreamServer()
        self.upstream_thread = threading.Thread(
            target=self.upstream.serve_forever,
            kwargs={"poll_interval": 0.01},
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
            kwargs={"poll_interval": 0.01},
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
            b"Via: 1.1 my-mac.example\r\n"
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
        self.assertNotIn(b"Via:", forwarded)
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

    def test_trickled_headers_hit_one_deadline_for_the_whole_block(self) -> None:
        # A per-recv timeout would restart on every byte and hold the slot forever.
        with (
            patch.object(GUARD, "HEADER_TIMEOUT_SECONDS", 0.6),
            socket.create_connection(("127.0.0.1", self.port), timeout=5) as s,
        ):
            started = time.monotonic()
            s.sendall(b"GET http://example.org/ HTTP/1.1\r\n")
            reply = _trickle_until_reply(s, b"X-Slow: 1\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.1 408 "), reply)
        self.assertLess(time.monotonic() - started, 3.0)

    def test_idle_connections_cannot_keep_a_signed_in_client_out(self) -> None:
        limit = GUARD.MAX_PENDING_CONNECTIONS
        idle = [
            socket.create_connection(("127.0.0.1", self.port), timeout=5)
            for _ in range(GUARD.MAX_ACTIVE_CONNECTIONS + limit)
        ]
        try:
            request = (
                b"GET http://example.org/ HTTP/1.1\r\nHost: example.org\r\n"
                + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
            )
            reply = _send_raw_http(self.port, request)
            self.assertTrue(reply.startswith(b"HTTP/1.1 200 "), reply[:80])
            # The oldest idle connections were closed to make room.
            idle[0].settimeout(5)
            self.assertEqual(idle[0].recv(1), b"")
        finally:
            for sock in idle:
                sock.close()

    def test_signed_in_tunnels_are_not_replaced_by_idle_connections(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as tunnel:
            tunnel.sendall(
                b"CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n"
                + f"Proxy-Authorization: {self.client_auth}\r\n\r\n".encode("ascii")
            )
            self.assertTrue(tunnel.recv(4096).startswith(b"HTTP/1.1 200 "))
            idle = [
                socket.create_connection(("127.0.0.1", self.port), timeout=5)
                for _ in range(GUARD.MAX_PENDING_CONNECTIONS * 2)
            ]
            try:
                tunnel.sendall(b"still-open")
                self.assertIn(b"still-open", tunnel.recv(4096))
            finally:
                for sock in idle:
                    sock.close()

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


class Socks5GuardAndTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream_auth = _basic_auth("upuser", "upsecret")
        self.upstream = _RecordingUpstreamServer()
        self.upstream_thread = threading.Thread(
            target=self.upstream.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.upstream_thread.start()

        import tempfile

        self.tmp_dir = tempfile.TemporaryDirectory()
        self.stats_path = Path(self.tmp_dir.name) / "proxy-stats.json"
        self.telemetry = GUARD.ProxyTelemetry(
            stats_path=self.stats_path, socks5_enabled=True
        )
        self.telemetry.start_flusher()

        self.client_user = "cliuser"
        self.client_token = "clisecret"  # noqa: S105
        self.socks5 = GUARD.Socks5GuardServer(
            ("127.0.0.1", 0),
            client_user=self.client_user,
            client_password=self.client_token,
            upstream_auth_header=self.upstream_auth,
            upstream_host="127.0.0.1",
            upstream_port=self.upstream.server_address[1],
            telemetry=self.telemetry,
        )
        self.port = self.socks5.server_address[1]
        self.socks5_thread = threading.Thread(
            target=self.socks5.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.socks5_thread.start()

    def tearDown(self) -> None:
        self.socks5.shutdown()
        self.socks5.server_close()
        self.telemetry.stop_flusher()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.tmp_dir.cleanup()

    def _connect_and_auth(
        self, user: str | None = None, auth_val: str | None = None
    ) -> socket.socket:
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.settimeout(5)
        sock.sendall(b"\x05\x01\x02")
        self.assertEqual(sock.recv(2), b"\x05\x02")
        ub = (self.client_user if user is None else user).encode("utf-8")
        pb = (self.client_token if auth_val is None else auth_val).encode("utf-8")
        sock.sendall(bytes([0x01, len(ub)]) + ub + bytes([len(pb)]) + pb)
        return sock

    def test_rejects_no_auth_greeting(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.settimeout(5)
            s.sendall(b"\x05\x01\x00")
            self.assertEqual(s.recv(2), b"\x05\xff")
        self.assertEqual(self.upstream.received_requests, [])

    def test_trickled_handshake_hits_one_deadline(self) -> None:
        with (
            patch.object(GUARD, "HEADER_TIMEOUT_SECONDS", 0.6),
            socket.create_connection(("127.0.0.1", self.port), timeout=5) as s,
        ):
            started = time.monotonic()
            s.sendall(b"\x05\xff")  # announces 255 methods, then dribbles them
            self.assertEqual(_trickle_until_reply(s, b"\x01"), b"")
        self.assertLess(time.monotonic() - started, 3.0)

    def test_rejects_bad_rfc1929_credentials(self) -> None:
        for wrong in ({"auth_val": "wrong-cred"}, {"user": "someone-else"}):
            with self.subTest(wrong), self._connect_and_auth(**wrong) as s:
                self.assertEqual(s.recv(2), b"\x01\x01")
        snap = self.telemetry.snapshot()
        self.assertGreaterEqual(snap["auth_failures"], 1)

    def test_blocks_ssrf_targets_and_records_zero_url_telemetry(self) -> None:
        import ipaddress
        import struct

        forbidden_packets = [
            b"\x05\x01\x00\x01"
            + ipaddress.IPv4Address("127.0.0.1").packed
            + struct.pack("!H", 8080),
            b"\x05\x01\x00\x01"
            + ipaddress.IPv4Address("10.0.0.1").packed
            + struct.pack("!H", 80),
            b"\x05\x01\x00\x04"
            + ipaddress.IPv6Address("::1").packed
            + struct.pack("!H", 8080),
            b"\x05\x01\x00\x03\x07gluetun" + struct.pack("!H", 8889),
            b"\x05\x01\x00\x03\x09localhost" + struct.pack("!H", 80),
            b"\x05\x01\x00\x03\x0csecret.local" + struct.pack("!H", 443),
        ]
        for pkt in forbidden_packets:
            with self._connect_and_auth() as s:
                self.assertEqual(s.recv(2), b"\x01\x00")
                s.sendall(pkt)
                resp = s.recv(10)
                self.assertEqual(resp[:2], b"\x05\x02")

        self.assertEqual(self.upstream.received_requests, [])
        self.telemetry.flush(force=True)
        raw_stats = self.stats_path.read_text(encoding="utf-8")
        # Zero-URL guarantee: never leak hostnames, IPs, or credentials
        for forbidden_str in (
            "gluetun",
            "localhost",
            "secret.local",
            "127.0.0.1",
            "cliuser",
            "clisecret",
        ):
            self.assertNotIn(forbidden_str, raw_stats)
        snap = self.telemetry.snapshot()
        self.assertEqual(snap["ssrf_blocked"], len(forbidden_packets))

    def test_rejects_bind_and_udp_associate(self) -> None:
        for cmd in (0x02, 0x03):
            with self._connect_and_auth() as s:
                self.assertEqual(s.recv(2), b"\x01\x00")
                s.sendall(bytes([0x05, cmd, 0x00, 0x01, 0, 0, 0, 0, 0, 0]))
                resp = s.recv(10)
                self.assertEqual(resp[:2], b"\x05\x07")

    def test_allows_public_domain_connect_and_counts_bytes(self) -> None:
        import struct

        domain = b"irc.libera.chat"
        pkt = (
            b"\x05\x01\x00\x03"
            + bytes([len(domain)])
            + domain
            + struct.pack("!H", 6697)
        )
        with self._connect_and_auth() as s:
            self.assertEqual(s.recv(2), b"\x01\x00")
            s.sendall(pkt)
            resp = s.recv(10)
            self.assertEqual(resp[:2], b"\x05\x00")
            s.sendall(b"PING :hello\r\n")
            echoed = s.recv(64)
            self.assertEqual(echoed, b"TUNNELED:PING :hello\r\n")

        self.assertEqual(len(self.upstream.received_requests), 1)
        self.assertIn(
            b"CONNECT irc.libera.chat:6697 HTTP/1.1",
            self.upstream.received_requests[0],
        )
        import time

        deadline = time.monotonic() + 2.0
        snap = self.telemetry.snapshot()
        while snap["bytes_sent"] == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
            self.telemetry.flush(force=True)
            snap = self.telemetry.snapshot()
        self.telemetry.flush(force=True)
        raw_stats = self.stats_path.read_text(encoding="utf-8")
        self.assertNotIn("irc.libera.chat", raw_stats)
        self.assertGreater(snap["bytes_sent"], 0)
        self.assertGreater(snap["bytes_received"], 0)
        self.assertGreaterEqual(snap["total_socks5_connections"], 1)

    def test_probe_socks5_guard_helper_passes_live_listener(self) -> None:
        from gluetun_stack import vpn_proxy

        state_dir = Path(self.tmp_dir.name) / "state"
        secrets_dir = state_dir / "secrets"
        secrets_dir.mkdir(mode=0o700, parents=True)
        (secrets_dir / "proxy_client_user").write_text("cliuser\n")
        (secrets_dir / "proxy_client_user").chmod(0o600)
        (secrets_dir / "proxy_client_password").write_text("clisecret\n")
        (secrets_dir / "proxy_client_password").chmod(0o600)

        rc, messages = vpn_proxy.probe_socks5_guard(state_dir, self.port)
        self.assertEqual(rc, 0, "\n".join(messages))

    def test_zero_byte_healthcheck_probes_do_not_inflate_telemetry(self) -> None:
        # Flush initial state, then perform empty TCP connect-and-close probes.
        self.telemetry.flush(force=True)
        before = self.telemetry.snapshot()
        for _ in range(5):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5):
                pass
        # Give server threads a moment to close cleanly
        import time

        time.sleep(0.05)
        after = self.telemetry.snapshot()
        self.assertEqual(
            after["total_socks5_connections"], before["total_socks5_connections"]
        )
        self.assertEqual(after["active_socks5_connections"], 0)
        self.assertEqual(self.socks5.request_queue_size, GUARD.LISTEN_BACKLOG)

    def test_http_healthcheck_probe_and_bidirectional_nonblocking_relay(self) -> None:
        import time

        http_tel = GUARD.ProxyTelemetry(stats_path=self.stats_path)
        http_srv = GUARD.ProxyGuardServer(
            ("127.0.0.1", 0),
            client_auth_header=_basic_auth("cliuser", "clisecret"),
            upstream_auth_header=_basic_auth("upuser", "uppass"),
            upstream_host="127.0.0.1",
            upstream_port=self.upstream.server_address[1],
            telemetry=http_tel,
        )
        t = threading.Thread(
            target=http_srv.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        t.start()
        try:
            http_port = http_srv.server_address[1]
            self.assertEqual(http_srv.request_queue_size, GUARD.LISTEN_BACKLOG)
            http_tel.flush(force=True)
            for _ in range(5):
                with socket.create_connection(("127.0.0.1", http_port), timeout=5):
                    pass
            time.sleep(0.05)
            snap = http_tel.snapshot()
            self.assertEqual(snap["total_http_connections"], 0)
            self.assertEqual(snap["active_http_connections"], 0)

            # Verify HTTP POST body bytes are recorded in bytes_sent.
            body = b"hello-world-body" * 64
            req = (
                f"POST http://example.org/upload HTTP/1.1\r\n"
                f"Host: example.org\r\n"
                f"Proxy-Authorization: {_basic_auth('cliuser', 'clisecret')}\r\n"
                f"Content-Length: {len(body)}\r\n"
                "\r\n"
            ).encode("ascii") + body
            resp = _send_raw_http(http_port, req)
            self.assertIn(b"200 OK", resp)
            snap2 = http_tel.snapshot()
            self.assertEqual(snap2["total_http_connections"], 1)
            self.assertGreaterEqual(snap2["bytes_sent"], len(body))
        finally:
            http_srv.shutdown()
            http_srv.server_close()
            t.join(timeout=2)

        # Verify full-duplex non-blocking _relay_bidirectional with concurrent
        # large writes in both directions over socketpair without deadlock.
        c1, p1 = socket.socketpair()
        c2, p2 = socket.socketpair()
        recorded = [0, 0]

        def on_bytes(s: int, r: int) -> None:
            recorded[0] += s
            recorded[1] += r

        relay_thread = threading.Thread(
            target=GUARD._relay_bidirectional,
            args=(p1, p2, b"init-up", b"init-down"),
            kwargs={"idle_timeout": 5.0, "on_bytes": on_bytes},
            daemon=True,
        )
        relay_thread.start()
        payload_up = b"U" * 400_000
        payload_down = b"D" * 400_000
        got_up = bytearray()
        got_down = bytearray()

        def pump(
            sock: socket.socket, to_send: bytes, sink: bytearray
        ) -> None:
            def writer() -> None:
                sock.sendall(to_send)
                sock.shutdown(socket.SHUT_WR)

            wt = threading.Thread(target=writer, daemon=True)
            wt.start()
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                sink.extend(chunk)
            wt.join(timeout=5)

        t1 = threading.Thread(target=pump, args=(c1, payload_up, got_down))
        t2 = threading.Thread(target=pump, args=(c2, payload_down, got_up))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        relay_thread.join(timeout=10)
        for s in (c1, p1, c2, p2):
            s.close()
        self.assertEqual(bytes(got_up), b"init-up" + payload_up)
        self.assertEqual(bytes(got_down), b"init-down" + payload_down)
        self.assertEqual(recorded[0], len(b"init-up") + len(payload_up))
        self.assertEqual(recorded[1], len(b"init-down") + len(payload_down))

    def test_podman_suffix_blocked_and_down_routes_ignored(self) -> None:
        with self.assertRaises(GUARD.ProxyTargetError) as ctx:
            GUARD.validate_proxy_target("gluetun.dns.podman", 443)
        self.assertEqual(ctx.exception.status, 403)

        # Flags=0000 (down) must be skipped; Flags=0001 (RTF_UP) with on-link
        # 172.20.0.0/16 must be parsed.
        route_table = (
            "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
            "eth0\t000010AC\t00000000\t0000\t0\t0\t0\t0000FFFF\n"
            "eth1\t000014AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n"
        )
        nets = GUARD._on_link_networks(route_table)
        self.assertEqual([str(n) for n in nets], ["172.20.0.0/16"])


if __name__ == "__main__":
    unittest.main()
