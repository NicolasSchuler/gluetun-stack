"""Static properties of compose.yaml and the Compose wrapper."""

from __future__ import annotations

import os
import shutil
import subprocess
import tomllib
import unittest

from support import (
    HELPERS,
    REPO,
    ScriptTestCase,
    compose_environment,
    compose_service,
    install_fake_podman,
    read_json_lines,
)


class ComposeTests(ScriptTestCase):
    def test_gluetun_has_an_explicit_capability_allowlist(self) -> None:
        gluetun = compose_service(REPO / "compose.yaml", "gluetun")
        self.assertEqual(gluetun["cap_drop"], ["ALL"])
        self.assertEqual(
            set(gluetun["cap_add"]),
            {"NET_ADMIN", "NET_BIND_SERVICE", "CHOWN", "DAC_OVERRIDE"},
        )

    def test_qbittorrent_keeps_the_capabilities_its_entrypoint_drops_with(
        self,
    ) -> None:
        # The qbittorrent-nox image drops its own privileges: the entrypoint
        # starts as root, chowns /config to qbtUser, re-execs through doas, and
        # leaves tini forwarding signals across that uid boundary. A bare
        # `cap_drop: ALL` crash-looped the container on `doas: setresgid:
        # Operation not permitted`, which surfaced only as a live connection
        # check that never passed. Tightening this set is a deliberate act, so
        # it is pinned exactly rather than as a lower bound.
        qbittorrent = compose_service(REPO / "compose.yaml", "qbittorrent")
        self.assertEqual(qbittorrent["cap_drop"], ["ALL"])
        self.assertEqual(
            sorted(qbittorrent["cap_add"]), ["CHOWN", "KILL", "SETGID", "SETUID"]
        )
        # Nothing above hands qBittorrent itself a capability: it runs as
        # qbtUser, binds a port above 1024, and owns the files it writes.
        self.assertEqual(qbittorrent.get("user"), None)

    def test_the_port_forwarding_hooks_retry_only_where_one_can_succeed(
        self,
    ) -> None:
        environment = compose_environment(REPO / "compose.yaml", "gluetun")
        # The down command runs during teardown, and stop-stack.sh stops
        # qBittorrent before Gluetun, so its target is already gone every time.
        # `--retry-connrefused` spent over half a minute on a connection that
        # could not come back, outlasting Gluetun's fixed 5s shutdown budget:
        # every stop ended in `Shutdown timed out` and exit status 1, which
        # stop-stack.sh reports as a service that did not exit on its own terms.
        # `--tries=2` is safe because wget never retries a refused connection
        # on its own: the second try only covers a mid-session hang, and with
        # `--timeout=2` two attempts stay inside the 5s budget.
        down = environment["VPN_PORT_FORWARDING_DOWN_COMMAND"]
        self.assertIn("--tries=2", down)
        self.assertIn("--timeout=2", down)
        self.assertNotIn("--retry-connrefused", down)
        # The up command runs while the stack is live, where Gluetun really can
        # hold a port before qBittorrent's Web API is listening. Retrying there
        # is what keeps the two agreeing on the port.
        self.assertIn(
            "--retry-connrefused", environment["VPN_PORT_FORWARDING_UP_COMMAND"]
        )

    def test_compose_wrapper_pins_project_inputs_and_drops_controls(self) -> None:
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        project = root / "project"
        project.mkdir()
        shutil.copy2(REPO / "stack-compose.sh", project / "stack-compose.sh")
        (project / ".env").write_text("TZ=Europe/Berlin\n")
        log = root / "podman.jsonl"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(log),
                "COMPOSE_FILE": str(root / "redirected.yaml"),
                "COMPOSE_PROJECT_NAME": "redirected",
                "COMPOSE_PROFILES": "surprise",
                "COMPOSE_ENV_FILES": str(root / "redirected.env"),
                "COMPOSE_DISABLE_ENV_FILE": "1",
                "COMPOSE_PATH_SEPARATOR": ";",
            }
        )

        result = subprocess.run(
            [str(project / "stack-compose.sh"), "config", "--quiet"],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        call = read_json_lines(log)[0]
        self.assertEqual(
            call["argv"],
            [
                "compose",
                "--project-name",
                "gluetun-stack",
                "--file",
                str(project / "compose.yaml"),
                "--env-file",
                str(project / ".env"),
                "config",
                "--quiet",
            ],
        )
        self.assertTrue(all(value is None for value in call["compose_env"].values()))

    def test_the_control_server_is_closed_by_a_read_only_auth_file(self):
        # With no role configured, Gluetun v3.41.3 falls back to a public role
        # that leaves PUT /v1/vpn/status open; one role covering no route
        # replaces that default.
        environment = compose_environment(REPO / "compose.yaml", "gluetun")
        self.assertEqual(environment["HTTP_CONTROL_SERVER_ADDRESS"], "127.0.0.1:8000")
        auth_path = environment["HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH"]
        volumes = compose_service(REPO / "compose.yaml", "gluetun")["volumes"]
        self.assertIn("./gluetun:/gluetun-control:ro", volumes)
        self.assertTrue(auth_path.startswith("/gluetun-control/"))
        local = REPO / "gluetun" / auth_path.removeprefix("/gluetun-control/")
        roles = tomllib.loads(local.read_text())["roles"]
        self.assertEqual(roles, [{"name": "deny-all", "auth": "none", "routes": []}])

    def test_the_default_countries_are_the_ranked_selection(self):
        environment = compose_environment(REPO / "compose.yaml", "gluetun")
        default = environment["SERVER_COUNTRIES"].split(":-", 1)[1].rstrip('}"')
        countries = default.split(",")
        self.assertEqual(len(countries), 13)
        self.assertTrue(all(HELPERS.is_safe_country_name(c) for c in countries))
        ranking = (REPO / "docs/proton-country-privacy-ranking.md").read_text()
        self.assertIn(default, ranking)

if __name__ == "__main__":
    unittest.main()
