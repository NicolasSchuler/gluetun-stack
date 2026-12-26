"""The monitor's one-call reading and the check that a start hands over."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401  (puts lib/ on the import path)
from gluetun_stack import observe

SERVICES = ("gluetun", "qbittorrent", "trackers-sync")
NAMESPACE = """
@@tunnel
7
@@exit
203.0.113.20
@@port
6881
@@dns
nameserver 127.0.0.1
@@ipv6-routes

@@firewall
-P OUTPUT DROP
"""


def container(service: str, **changes: object) -> dict[str, object]:
    """Describe one container the way both engines report it."""
    state: dict[str, object] = {
        "Running": changes.get("running", True),
        "Status": "running",
        "StartedAt": changes.get("started", "2026-01-01T00:00:00Z"),
    }
    if service in ("gluetun", "vpn-proxy"):
        state["Health"] = {"Status": changes.get("health", "healthy")}
    return {
        "Id": changes.get("id", f"{service}-id"),
        "RestartCount": changes.get("restarts", 0),
        "State": state,
        "NetworkSettings": {"Ports": {}},
        "Config": {
            "Labels": {
                observe.SERVICE_LABEL: service,
                observe.ONEOFF_LABEL: changes.get("oneoff", "False"),
            }
        },
    }


class FakeEngine:
    """Answers the three calls of one reading and records them."""

    def __init__(self, *containers: dict[str, object]) -> None:
        self.containers = containers or tuple(container(name) for name in SERVICES)
        self.namespace: tuple[int, str] = (0, NAMESPACE)
        self.fail = ""
        self.calls: list[str] = []

    def __call__(
        self, arguments: list[str], _seconds: float, _byte_limit: int
    ) -> tuple[int, bytes]:
        self.calls.append(arguments[0])
        if arguments[0] == self.fail:
            return 1, b""
        if arguments[0] == "ps":
            listed = "\n".join(str(item["Id"]) for item in self.containers)
            return 0, listed.encode()
        if arguments[0] == "inspect":
            return 0, json.dumps(self.containers).encode()
        return self.namespace[0], self.namespace[1].encode()


class ObserveStackTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state_dir = Path(folder.name)
        routes = mock.patch.object(observe, "read_host_routes", return_value="en0")
        self.routes = routes.start()
        self.addCleanup(routes.stop)

    def read(
        self, engine: FakeEngine, services: tuple[str, ...] = SERVICES
    ) -> observe.Observation:
        return observe.observe_stack(engine, self.state_dir, services, route_path="r")

    def test_one_reading_needs_three_engine_calls(self) -> None:
        engine = FakeEngine()
        seen = self.read(engine)
        self.assertEqual(engine.calls, ["ps", "inspect", "exec"])
        self.assertTrue(seen.all_running)
        self.assertEqual(seen.gluetun_health, "healthy")
        self.assertEqual(seen.ids["qbittorrent"], "qbittorrent-id")

    def test_an_unchanged_stack_keeps_its_signature(self) -> None:
        first = self.read(FakeEngine()).signature
        self.assertEqual(first, self.read(FakeEngine()).signature)
        self.assertEqual(observe.changed_parts(first, first), [])

    def test_every_watched_change_is_named(self) -> None:
        before = self.read(FakeEngine()).signature
        others = [container(name) for name in SERVICES[1:]]
        namespace_changes = {
            "tunnel": ("\n7\n", "\n8\n"),
            "exit": ("203.0.113.20", "203.0.113.21"),
            "port": ("6881", "6882"),
            "dns": ("nameserver 127.0.0.1", "nameserver 192.0.2.1"),
            "ipv6-routes": ("@@ipv6-routes\n", "@@ipv6-routes\ndefault dev eth0"),
            "firewall": ("OUTPUT DROP", "OUTPUT ACCEPT"),
        }
        self.assertEqual(set(namespace_changes), set(observe.NAMESPACE_SECTIONS))
        for name, (old, new) in namespace_changes.items():
            with self.subTest(changed=name):
                engine = FakeEngine()
                self.assertIn(old, NAMESPACE)
                engine.namespace = (0, NAMESPACE.replace(old, new))
                after = self.read(engine).signature
                self.assertEqual(observe.changed_parts(before, after), [name])
        for change in ({"restarts": 1}, {"started": "later"}, {"health": "starting"}):
            with self.subTest(changed=change):
                engine = FakeEngine(container("gluetun", **change), *others)
                after = self.read(engine).signature
                self.assertEqual(observe.changed_parts(before, after), ["gluetun"])
        with self.subTest(changed="settings"):
            config = self.state_dir / "qbittorrent/config/qBittorrent/config"
            config.mkdir(parents=True)
            (config / "qBittorrent.conf").write_text("[Preferences]\n")
            after = self.read(FakeEngine()).signature
            self.assertEqual(
                observe.changed_parts(before, after), ["qbittorrent-settings"]
            )
            (config / "qBittorrent.conf").unlink()
        with self.subTest(changed="route"):
            self.routes.return_value = "utun4"
            after = self.read(FakeEngine()).signature
            self.assertEqual(observe.changed_parts(before, after), ["mac-network"])

    def test_a_signature_holds_no_address(self) -> None:
        signature = self.read(FakeEngine()).signature
        self.assertNotIn("203.0.113", signature)
        self.assertNotIn("6881", signature)

    def test_a_failed_reading_is_not_an_empty_project(self) -> None:
        for command in ("ps", "inspect"):
            with self.subTest(command=command):
                engine = FakeEngine()
                engine.fail = command
                with self.assertRaises(observe.ObservationError):
                    self.read(engine)
        gone = self.read(FakeEngineWithoutContainers())
        self.assertEqual((gone.ids, gone.all_running), ({}, False))

    def test_a_namespace_that_cannot_be_read_differs_from_any_that_can(self) -> None:
        before = self.read(FakeEngine()).signature
        engine = FakeEngine()
        engine.namespace = (1, "")
        after = self.read(engine).signature
        self.assertEqual(
            observe.changed_parts(before, after), list(observe.NAMESPACE_SECTIONS)
        )
        # Nor does a second failure mean that nothing has changed.
        self.assertNotEqual(self.read(engine).signature, after)

    def test_a_missing_or_stopped_service_is_not_running(self) -> None:
        for name, engine in {
            "missing": FakeEngine(*(container(s) for s in SERVICES[:2])),
            "stopped": FakeEngine(
                *(container(s, running=s != "trackers-sync") for s in SERVICES)
            ),
        }.items():
            with self.subTest(name):
                self.assertFalse(self.read(engine).all_running)

    def test_containers_outside_the_configuration_do_not_blind_the_monitor(
        self,
    ) -> None:
        expected = self.read(FakeEngine()).signature
        # An exited one-off container must not perturb the signature.
        oneoff_only = FakeEngine(
            *(container(name) for name in SERVICES),
            container("gluetun", id="old-run", running=False, oneoff="True"),
        )
        self.assertEqual(self.read(oneoff_only).signature, expected)
        # A stray non-oneoff project container must not raise ObservationError,
        # stays out of ids, and changes extra-containers so a check triggers.
        engine = FakeEngine(
            *(container(name) for name in SERVICES),
            container("vpn-proxy"),
            container("gluetun", id="old-run", running=False, oneoff="True"),
        )
        seen = self.read(engine)
        self.assertEqual(
            observe.changed_parts(expected, seen.signature), ["extra-containers"]
        )
        self.assertNotIn("vpn-proxy", seen.ids)

    def test_podman_labels_and_network_attachment_drift_are_observed(self) -> None:
        podman_containers = []
        for svc in SERVICES:
            row = container(svc)
            row["Config"] = {
                "Labels": {
                    observe.PODMAN_SERVICE_LABEL: svc,
                    observe.PODMAN_ONEOFF_LABEL: "False",
                }
            }
            podman_containers.append(row)

        def podman_engine(
            arguments: list[str], _seconds: float, _byte_limit: int
        ) -> tuple[int, bytes]:
            if arguments[0] == "ps":
                if f"label={observe.PODMAN_PROJECT_LABEL}=" in " ".join(arguments):
                    listed = "\n".join(str(c["Id"]) for c in podman_containers)
                    return 0, listed.encode()
                return 0, b""
            if arguments[0] == "inspect":
                return 0, json.dumps(podman_containers).encode()
            return 0, NAMESPACE.encode()

        seen = self.read(podman_engine)  # type: ignore[arg-type]
        self.assertTrue(seen.all_running)
        self.assertEqual(seen.ids["gluetun"], "gluetun-id")

        # Mutating NetworkSettings.Networks changes that service's signature.
        base_sig = self.read(FakeEngine()).signature
        attached = container("gluetun")
        attached["NetworkSettings"] = {
            "Ports": {},
            "Networks": {"gluetun-vpn-clients": {"NetworkID": "net-123"}},
        }
        changed_sig = self.read(
            FakeEngine(attached, *(container(s) for s in SERVICES[1:]))
        ).signature
        self.assertEqual(observe.changed_parts(base_sig, changed_sig), ["gluetun"])

    def test_ambiguous_containers_are_not_guessed_at(self) -> None:
        for name, extra in {
            "two of a service": container("gluetun", id="second"),
            "running one-off": container("gluetun", id="run", oneoff="True"),
        }.items():
            with self.subTest(name), self.assertRaises(observe.ObservationError):
                self.read(FakeEngine(*(container(s) for s in SERVICES), extra))

    def test_a_missing_proxy_is_unhealthy_only_when_it_is_enabled(self) -> None:
        self.assertEqual(self.read(FakeEngine()).proxy_health, "healthy")
        with_proxy = self.read(FakeEngine(), (*SERVICES, "vpn-proxy"))
        self.assertEqual(with_proxy.proxy_health, "missing")

    def test_gluetun_running_and_extra_running_flags(self) -> None:
        unhealthy = self.read(
            FakeEngine(
                container("gluetun", health="unhealthy"),
                container("qbittorrent"),
                container("trackers-sync"),
            )
        )
        self.assertTrue(unhealthy.gluetun_running)
        self.assertFalse(unhealthy.extra_running)

        stopped_gluetun = self.read(
            FakeEngine(
                container("gluetun", running=False),
                container("qbittorrent"),
                container("trackers-sync"),
            )
        )
        self.assertFalse(stopped_gluetun.gluetun_running)
        self.assertFalse(stopped_gluetun.extra_running)

        # Only an extra running project container (vpn-proxy outside SERVICES)
        # must set extra_running=True and stay observable rather than empty.
        extra_only = self.read(FakeEngine(container("vpn-proxy", running=True)))
        self.assertEqual(extra_only.ids, {})
        self.assertFalse(extra_only.all_running)
        self.assertFalse(extra_only.gluetun_running)
        self.assertTrue(extra_only.extra_running)
        self.assertNotEqual(extra_only.signature, "")

        # Exited extra containers alone count as gone.
        exited_extra = self.read(FakeEngine(container("vpn-proxy", running=False)))
        self.assertFalse(exited_extra.extra_running)
        self.assertEqual(exited_extra.signature, "")

        # verb_monitor_observe prints both flags for monitor-stack.sh.
        out = io.StringIO()
        with (
            mock.patch.object(
                observe, "_pinned_engine", return_value=FakeEngine(
                    container("vpn-proxy", running=True)
                )
            ),
            contextlib.redirect_stdout(out),
        ):
            rc = observe.verb_monitor_observe(
                [
                    "podman",
                    "podman-machine-default",
                    "unix:///fake",
                    str(self.state_dir),
                    *SERVICES,
                ]
            )
        self.assertEqual(rc, 0)
        lines = dict(
            line.split("=", 1) for line in out.getvalue().splitlines() if "=" in line
        )
        self.assertEqual(lines["gluetun_running"], "false")
        self.assertEqual(lines["extra_running"], "true")


class FakeEngineWithoutContainers(FakeEngine):
    """An engine that answers, for a project that no longer exists."""

    def __init__(self) -> None:
        super().__init__()
        self.containers = ()


class StartupCheckTests(unittest.TestCase):
    """The monitor may accept a start's own check only while it still holds."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state_dir = Path(folder.name)
        self.report = self.state_dir / "report.json"
        self.report.write_text('{"exit_code": 0}')
        observe.save_startup_check(self.state_dir, "a:1", str(self.report))

    def test_an_unchanged_stack_accepts_the_check_exactly_once(self) -> None:
        saved = observe.take_startup_check(self.state_dir, "a:1")
        assert saved is not None
        self.assertEqual(saved["report"], {"exit_code": 0})
        self.assertIsNone(observe.take_startup_check(self.state_dir, "a:1"))

    def test_a_changed_or_unknown_stack_does_not(self) -> None:
        for signature in ("a:2", ""):
            with self.subTest(signature=signature):
                observe.save_startup_check(self.state_dir, "a:1", str(self.report))
                self.assertIsNone(
                    observe.take_startup_check(self.state_dir, signature)
                )

    def test_an_old_or_future_check_does_not(self) -> None:
        for offset in (observe.STARTUP_CHECK_MAX_AGE_SECONDS + 5, -60):
            with self.subTest(offset=offset):
                observe.save_startup_check(self.state_dir, "a:1", str(self.report))
                self.assertIsNone(
                    observe.take_startup_check(
                        self.state_dir, "a:1", now=time.time() + offset
                    )
                )

    def test_a_planted_link_is_refused(self) -> None:
        saved = self.state_dir / ".monitor" / observe.STARTUP_CHECK_FILE
        elsewhere = self.state_dir / "elsewhere.json"
        saved.rename(elsewhere)
        saved.symlink_to(elsewhere)
        with self.assertRaises((OSError, ValueError)):
            observe.take_startup_check(self.state_dir, "a:1")

    def test_policy_change_or_bad_payload_invalidates_startup_check(self) -> None:
        # Editing .env policy invalidates a saved startup check.
        (self.state_dir / ".env").write_text("VPN_MODE=port-forwarding\n")
        observe.save_startup_check(self.state_dir, "a:1", str(self.report))
        (self.state_dir / ".env").write_text("VPN_MODE=secure-core\n")
        self.assertIsNone(observe.take_startup_check(self.state_dir, "a:1"))

        # Failing or malformed report_path is not saved.
        bad_report = self.state_dir / "bad.json"
        bad_report.write_text('{"exit_code": 1}')
        observe.save_startup_check(self.state_dir, "a:1", str(bad_report))
        self.assertFalse(
            (self.state_dir / ".monitor" / observe.STARTUP_CHECK_FILE).exists()
        )

        # Malformed JSON or boolean checked_at returns None cleanly.
        saved_path = self.state_dir / ".monitor" / observe.STARTUP_CHECK_FILE
        for raw in (
            "{not json",
            json.dumps(
                {"checked_at": True, "signature": "a:1", "report": {"exit_code": 0}}
            ),
        ):
            saved_path.write_text(raw)
            saved_path.chmod(0o600)
            self.assertIsNone(observe.take_startup_check(self.state_dir, "a:1"))


if __name__ == "__main__":
    unittest.main()
