"""Static properties of compose.yaml and the Compose wrapper."""

from __future__ import annotations

import os
import subprocess
import tomllib
import unittest

from support import (
    HELPERS,
    REPO,
    ScriptTestCase,
    compose_environment,
    compose_service,
    compose_service_block,
    copy_project_files,
    install_fake_podman,
    load_script,
    read_json_lines,
)


class ComposeTests(ScriptTestCase):
    def test_gluetun_dns_and_search_domains_do_not_inherit_host_resolvers(self):
        gluetun = compose_service(REPO / "compose.yaml", "gluetun")
        self.assertEqual(gluetun["dns"], ["1.1.1.1"])
        self.assertEqual(gluetun["dns_search"], ["."])
        for engine in ("docker", "podman"):
            gluetun_overlay = compose_service(
                REPO / f"compose.{engine}.yaml", "gluetun"
            )
            self.assertNotIn("dns", gluetun_overlay)
            self.assertNotIn("dns_search", gluetun_overlay)
            for service in ("qbittorrent", "trackers-sync"):
                base_file = (
                    "compose.trackers.yaml"
                    if service == "trackers-sync"
                    else "compose.yaml"
                )
                overlay_file = (
                    f"compose.trackers.{engine}.yaml"
                    if service == "trackers-sync"
                    else f"compose.{engine}.yaml"
                )
                common = compose_service(REPO / base_file, service)
                overlay = compose_service(REPO / overlay_file, service)
                self.assertNotIn("dns", common)
                self.assertNotIn("dns_search", common)
                self.assertNotIn("dns", overlay)
                self.assertNotIn("dns_search", overlay)

    def test_neither_runtime_restores_the_stack_on_its_own(self):
        # Neither Docker (`colima start`, Docker Desktop at login) nor Podman
        # (`podman-restart.service`) may restore containers automatically
        # without start-stack.sh's verification and the host monitor.
        for name in ("gluetun", "qbittorrent", "trackers-sync"):
            with self.subTest(service=name):
                compose_files = (
                    (
                        "compose.trackers.yaml",
                        "compose.trackers.podman.yaml",
                        "compose.trackers.docker.yaml",
                    )
                    if name == "trackers-sync"
                    else (
                        "compose.yaml",
                        "compose.podman.yaml",
                        "compose.docker.yaml",
                    )
                )
                for compose_file in compose_files:
                    svc = compose_service(REPO / compose_file, name)
                    self.assertEqual(svc["restart"], '"no"', compose_file)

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
        copy_project_files(project, "stack-compose.sh")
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
        engine = os.environ.get("TEST_CONTAINER_ENGINE", "podman")
        name = "colima" if engine == "docker" else "podman-machine-default"
        calls = read_json_lines(log)
        call = next(c for c in calls if "config" in c["argv"])
        self.assertEqual(
            call["argv"],
            [
                "compose",
                "--project-name",
                "gluetun-stack",
                "--project-directory",
                str(project),
                "--file",
                str(project / "compose.yaml"),
                "--file",
                str(project / f"compose.{engine}.yaml"),
                "--file",
                str(project / "compose.trackers.yaml"),
                "--file",
                str(project / f"compose.trackers.{engine}.yaml"),
                "--env-file",
                str(project / ".env"),
                "config",
                "--quiet",
            ],
        )
        expected_compose_env = {
            "COMPOSE_FILE": None,
            "COMPOSE_PROJECT_NAME": "gluetun-stack",
            "COMPOSE_PROFILES": None,
            "COMPOSE_ENV_FILES": None,
            "COMPOSE_DISABLE_ENV_FILE": None,
            "COMPOSE_PATH_SEPARATOR": None,
            "COMPOSE_IGNORE_ORPHANS": "false",
            "COMPOSE_REMOVE_ORPHANS": "false",
            "COMPOSE_STATUS_STDOUT": None,
        }
        self.assertEqual(call["compose_env"], expected_compose_env)
        self.assertEqual(call["engine"], engine)
        self.assertEqual(call["target"], name)
        selector = "--context" if engine == "docker" else "--connection"
        self.assertEqual(call["raw_argv"][:2], [selector, name])
        if engine == "podman":
            self.assertEqual(call["routing_env"]["CONTAINER_CONNECTION"], name)

    def test_engine_overlays_keep_logging_and_selinux_options_scoped(self):
        for name in ("gluetun", "qbittorrent", "trackers-sync"):
            with self.subTest(service=name):
                base_file = (
                    "compose.trackers.yaml"
                    if name == "trackers-sync"
                    else "compose.yaml"
                )
                podman_file = (
                    "compose.trackers.podman.yaml"
                    if name == "trackers-sync"
                    else "compose.podman.yaml"
                )
                docker_file = (
                    "compose.trackers.docker.yaml"
                    if name == "trackers-sync"
                    else "compose.docker.yaml"
                )
                common = compose_service(REPO / base_file, name)
                self.assertIn("no-new-privileges:true", common["security_opt"])
                self.assertNotIn("label=disable", common["security_opt"])
                self.assertNotIn("logging", common)
                podman = "\n".join(
                    compose_service_block(REPO / podman_file, name)
                )
                docker = "\n".join(
                    compose_service_block(REPO / docker_file, name)
                )
                self.assertIn("driver: k8s-file", podman)
                self.assertIn("max-size:", podman)
                self.assertIn("label=disable", podman)
                self.assertIn("driver: local", docker)
                self.assertIn("max-size:", docker)
                self.assertIn("max-file:", docker)
                self.assertNotIn("label=disable", docker)
                self.assertNotIn("security_opt:", docker)

    def test_the_control_server_is_closed_by_a_read_only_auth_file(self):
        # With no role configured, Gluetun v3.41.3 falls back to a public role
        # that leaves PUT /v1/vpn/status open; one role covering no route
        # replaces that default.
        environment = compose_environment(REPO / "compose.yaml", "gluetun")
        self.assertEqual(environment["HTTP_CONTROL_SERVER_ADDRESS"], "127.0.0.1:8000")
        auth_path = environment["HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH"]
        volumes = compose_service(REPO / "compose.yaml", "gluetun")["volumes"]
        self.assertIn("${STACK_ASSETS_DIR:-.}/gluetun:/gluetun-control:ro", volumes)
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
        country_ranking = load_script("country_ranking", "country_ranking.py")
        self.assertEqual(list(country_ranking.DEFAULT_COUNTRIES), countries)
        self.assertEqual(len(country_ranking.RANKED_COUNTRIES), 94)
        self.assertEqual(len(country_ranking.RANKING_BY_COUNTRY), 94)
        self.assertTrue(
            all(
                HELPERS.is_safe_country_name(entry.name)
                for entry in country_ranking.RANKED_COUNTRIES
            )
        )

    def test_compose_security_and_hardening_invariants(self) -> None:
        gluetun = compose_service(REPO / "compose.yaml", "gluetun")
        qbt = compose_service(REPO / "compose.yaml", "qbittorrent")
        sync = compose_service(REPO / "compose.trackers.yaml", "trackers-sync")
        self.assertEqual(
            sync["image"], "docker.io/qmcgaw/gluetun:latest"
        )

        self.assertEqual(gluetun["ports"], ["127.0.0.1:8080:8080/tcp"])
        self.assertIn("wireguard_private_key", gluetun["secrets"])
        self.assertEqual(qbt["network_mode"], "service:gluetun")
        self.assertEqual(sync["network_mode"], "service:gluetun")
        self.assertEqual(qbt["read_only"], "true")
        self.assertEqual(sync["read_only"], "true")
        self.assertEqual(sync["cap_drop"], ["ALL"])
        self.assertEqual(sync["user"], '"65534:65534"')
        self.assertIn("noexec,nosuid,nodev", qbt["tmpfs"][0])
        self.assertIn("size=64m", qbt["tmpfs"][0])
        self.assertIn("noexec,nosuid,nodev", sync["tmpfs"][0])
        self.assertIn("size=1m", sync["tmpfs"][0])

        qbt_env = compose_environment(REPO / "compose.yaml", "qbittorrent")
        self.assertEqual(qbt_env["UMASK"], '"077"')

        gluetun_env = compose_environment(REPO / "compose.yaml", "gluetun")
        self.assertEqual(gluetun_env["HTTPPROXY"], '"off"')
        self.assertEqual(gluetun_env["SHADOWSOCKS"], '"off"')
        self.assertEqual(gluetun_env["SOCKS5_ENABLED"], '"off"')
        self.assertEqual(gluetun_env["VERSION_INFORMATION"], '"off"')
        for key in (
            "VPN_PORT_FORWARDING_UP_COMMAND",
            "VPN_PORT_FORWARDING_DOWN_COMMAND",
        ):
            self.assertIn("--no-config", gluetun_env[key])
            self.assertIn("--no-proxy", gluetun_env[key])
            self.assertIn("--max-redirect=0", gluetun_env[key])
            self.assertIn(
                '\\"current_interface_address\\":\\"\\"', gluetun_env[key]
            )
        self.assertIn("--timeout=5", gluetun_env["VPN_PORT_FORWARDING_UP_COMMAND"])
        self.assertIn(
            "${STACK_ASSETS_DIR:-.}/gluetun/post-rules.txt:/iptables/post-rules.txt:ro",
            gluetun["volumes"],
        )
        post_rules = (REPO / "gluetun/post-rules.txt").read_text().splitlines()
        v4_rules = [
            "-P INPUT DROP",
            "-P FORWARD DROP",
            "-P OUTPUT DROP",
            "-A OUTPUT -o lo -j ACCEPT",
        ]
        v6_rules = [
            "-P INPUT DROP",
            "-P FORWARD DROP",
            "-P OUTPUT DROP",
            "-A OUTPUT -o lo -j ACCEPT",
        ]
        for line in post_rules:
            stripped = line.strip()
            if stripped.startswith("iptables -I OUTPUT 2 "):
                rule_tail = stripped.removeprefix("iptables -I OUTPUT 2 ")
                self.assertNotIn("! -d", rule_tail)
                v4_rules.insert(4, "-A OUTPUT " + rule_tail)
            elif stripped.startswith("ip6tables -I OUTPUT 2 "):
                rule_tail = stripped.removeprefix("ip6tables -I OUTPUT 2 ")
                self.assertNotIn("! -d", rule_tail)
                v6_rules.insert(4, "-A OUTPUT " + rule_tail)
        tcp_53 = (
            "  sl  local_address rem_address   st\n"
            "   0: 0100007F:0035 00000000:0000 0A 0"
        )
        udp_53 = (
            "  sl  local_address rem_address   st\n"
            "   0: 0100007F:0035 00000000:0000 07 0"
        )
        self.assertEqual(
            HELPERS.namespace_containment(
                "nameserver 127.0.0.1\n",
                tcp_53,
                udp_53,
                "\n".join(v4_rules),
                "\n".join(v6_rules),
            ),
            "ok",
        )

        compose_text = (REPO / "compose.yaml").read_text()
        self.assertEqual(
            gluetun["image"], "&gluetun-image docker.io/qmcgaw/gluetun:latest"
        )
        self.assertEqual(
            qbt["image"],
            "docker.io/qbittorrentofficial/qbittorrent-nox:latest",
        )
        self.assertIn("wireguard_private_key", compose_text)

    def test_vpn_only_gluetun_maintains_exact_security_parity_with_compose_yaml(
        self,
    ) -> None:
        full_gluetun = compose_service(REPO / "compose.yaml", "gluetun")
        vpn_only_gluetun = compose_service(REPO / "compose.vpn-only.yaml", "gluetun")
        self.assertEqual(
            full_gluetun["image"].removeprefix("&gluetun-image "),
            vpn_only_gluetun["image"],
        )
        for field in (
            "restart",
            "cap_drop",
            "cap_add",
            "security_opt",
            "devices",
            "dns",
            "dns_search",
            "volumes",
            "secrets",
            "healthcheck",
        ):
            with self.subTest(field=field):
                self.assertEqual(vpn_only_gluetun[field], full_gluetun[field])

        self.assertNotIn("ports", vpn_only_gluetun)
        vpn_only_text = (REPO / "compose.vpn-only.yaml").read_text()
        self.assertNotIn("qbittorrent:", vpn_only_text)
        self.assertNotIn("trackers-sync:", vpn_only_text)

        full_env = compose_environment(REPO / "compose.yaml", "gluetun")
        vpn_only_env = compose_environment(REPO / "compose.vpn-only.yaml", "gluetun")
        self.assertEqual(vpn_only_env["VPN_PORT_FORWARDING"], '"off"')
        self.assertEqual(vpn_only_env["PORT_FORWARD_ONLY"], '"off"')
        self.assertNotIn("VPN_PORT_FORWARDING_UP_COMMAND", vpn_only_env)
        self.assertNotIn("VPN_PORT_FORWARDING_DOWN_COMMAND", vpn_only_env)
        pf_only_keys = {
            "VPN_PORT_FORWARDING",
            "PORT_FORWARD_ONLY",
            "VPN_PORT_FORWARDING_UP_COMMAND",
            "VPN_PORT_FORWARDING_DOWN_COMMAND",
        }
        self.assertEqual(set(vpn_only_env) - pf_only_keys, set(full_env) - pf_only_keys)
        for key in sorted(set(full_env) - pf_only_keys):
            with self.subTest(env_key=key):
                self.assertEqual(vpn_only_env[key], full_env[key])

    def test_proxy_overlays_enforce_isolation_and_engine_scoping(self) -> None:
        proxy_file = REPO / "compose.proxy.yaml"
        proxy_gluetun = compose_service(proxy_file, "gluetun")
        proxy_guard = compose_service(proxy_file, "vpn-proxy")

        self.assertEqual(
            proxy_guard["image"], "docker.io/library/python:3-alpine"
        )
        self.assertEqual(proxy_guard["restart"], '"no"')
        self.assertEqual(proxy_guard["read_only"], "true")
        self.assertEqual(proxy_guard["cap_drop"], ["ALL"])
        self.assertEqual(
            sorted(proxy_guard["cap_add"]), ["DAC_OVERRIDE", "SETGID", "SETUID"]
        )
        self.assertIn("no-new-privileges:true", proxy_guard["security_opt"])
        self.assertNotIn("label=disable", proxy_guard["security_opt"])
        self.assertNotIn("network_mode", proxy_guard)
        self.assertEqual(
            proxy_guard["ports"],
            ['"127.0.0.1:${VPN_PROXY_PORT:-8888}:8888/tcp"'],
        )
        self.assertEqual(
            proxy_guard["networks"], ["default", "proxy-upstream", "vpn-clients"]
        )
        self.assertEqual(proxy_gluetun["networks"], ["default", "proxy-upstream"])
        self.assertNotIn("vpn-clients", proxy_gluetun["networks"])
        self.assertEqual(
            proxy_guard["volumes"],
            ["${STACK_ASSETS_DIR:-.}/gluetun/proxy-guard.py:/usr/local/bin/proxy-guard.py:ro"],
        )
        self.assertEqual(
            set(proxy_guard["secrets"]),
            {
                "proxy_client_user",
                "proxy_client_password",
                "proxy_upstream_user",
                "proxy_upstream_password",
            },
        )
        self.assertEqual(
            set(proxy_gluetun["secrets"]),
            {"proxy_upstream_user", "proxy_upstream_password"},
        )

        gluetun_env = compose_environment(proxy_file, "gluetun")
        self.assertEqual(gluetun_env["HTTPPROXY"], '"on"')
        self.assertEqual(gluetun_env["HTTPPROXY_LISTENING_ADDRESS"], '":8889"')
        self.assertEqual(gluetun_env["HTTPPROXY_STEALTH"], '"on"')
        self.assertEqual(gluetun_env["HTTPPROXY_LOG"], '"off"')
        self.assertEqual(gluetun_env["HTTPPROXY_USER"], '""')
        self.assertEqual(gluetun_env["HTTPPROXY_PASSWORD"], '""')
        self.assertEqual(
            gluetun_env["HTTPPROXY_USER_SECRETFILE"],
            "/run/secrets/proxy_upstream_user",
        )
        self.assertEqual(
            gluetun_env["HTTPPROXY_PASSWORD_SECRETFILE"],
            "/run/secrets/proxy_upstream_password",
        )

        proxy_text = proxy_file.read_text()
        self.assertIn("proxy-upstream:\n    internal: true", proxy_text)
        self.assertIn(
            "vpn-clients:\n    name: gluetun-vpn-clients\n    internal: true",
            proxy_text,
        )

        for name in ("gluetun", "vpn-proxy"):
            with self.subTest(service=name):
                podman_svc = compose_service(REPO / "compose.proxy.podman.yaml", name)
                docker_svc = compose_service(REPO / "compose.proxy.docker.yaml", name)
                self.assertEqual(podman_svc["restart"], '"no"')
                self.assertEqual(docker_svc["restart"], '"no"')
                podman = "\n".join(
                    compose_service_block(REPO / "compose.proxy.podman.yaml", name)
                )
                docker = "\n".join(
                    compose_service_block(REPO / "compose.proxy.docker.yaml", name)
                )
                self.assertIn("driver: k8s-file", podman)
                self.assertIn("label=disable", podman)
                self.assertIn("driver: local", docker)
                self.assertNotIn("label=disable", docker)
                self.assertNotIn("security_opt:", docker)

    def test_compose_wrapper_selects_expected_overlay_chains_for_profiles(
        self,
    ) -> None:
        engine = os.environ.get("TEST_CONTAINER_ENGINE", "podman")
        cases = [
            (
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                [
                    "compose.yaml",
                    f"compose.{engine}.yaml",
                    "compose.trackers.yaml",
                    f"compose.trackers.{engine}.yaml",
                    "compose.proxy.yaml",
                    f"compose.proxy.{engine}.yaml",
                ],
            ),
            (
                "TZ=Europe/Berlin\nTRACKER_MODE=private\n",
                [
                    "compose.yaml",
                    f"compose.{engine}.yaml",
                ],
            ),
            (
                "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\n",
                [
                    "compose.vpn-only.yaml",
                    "compose.proxy.yaml",
                    f"compose.proxy.{engine}.yaml",
                ],
            ),
        ]
        for env_text, expected_files in cases:
            with self.subTest(env_text=env_text):
                root = self.temporary_directory()
                fake_bin = root / "bin"
                fake_bin.mkdir()
                install_fake_podman(fake_bin)
                project = root / "project"
                project.mkdir()
                copy_project_files(project, "stack-compose.sh")
                (project / ".env").write_text(env_text)
                log = root / "podman.jsonl"
                env = {
                    **os.environ,
                    "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                    "PODMAN_LOG": str(log),
                }
                result = subprocess.run(
                    [str(project / "stack-compose.sh"), "config", "--quiet"],
                    cwd=project,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = read_json_lines(log)
                call = next(c for c in calls if "config" in c["argv"])
                files = [
                    call["argv"][idx + 1]
                    for idx, item in enumerate(call["argv"])
                    if item == "--file"
                ]
                self.assertEqual(
                    files, [str(project / name) for name in expected_files]
                )

        # vpn-only with VPN_PROXY_ENABLED=0 is rejected fail-closed.
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        project = root / "project"
        project.mkdir()
        copy_project_files(project, "stack-compose.sh")
        (project / ".env").write_text(
            "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\nVPN_PROXY_ENABLED=0\n"
        )
        bad = subprocess.run(
            [str(project / "stack-compose.sh"), "config", "--quiet"],
            cwd=project,
            env={
                **os.environ,
                "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
            },
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("VPN_PROXY_ENABLED=1", bad.stderr)

    def test_compose_watch_overlay_layers_only_in_full_profile(self) -> None:
        watch = compose_service(REPO / "compose.watch.yaml", "qbittorrent")
        self.assertEqual(
            watch["volumes"],
            ['"${TORRENT_WATCH_PATH:?Set TORRENT_WATCH_PATH in .env}:/watch"'],
        )
        engine = os.environ.get("TEST_CONTAINER_ENGINE", "podman")
        for profile, use_watch, expect_watch in (
            ("full", False, False),
            ("full", True, True),
            ("vpn-only", True, False),
        ):
            with self.subTest(profile=profile, use_watch=use_watch):
                root = self.temporary_directory()
                fake_bin = root / "bin"
                fake_bin.mkdir()
                install_fake_podman(fake_bin)
                project = root / "project"
                project.mkdir()
                copy_project_files(project, "stack-compose.sh")
                env_lines = [f"STACK_PROFILE={profile}", "TZ=Europe/Berlin"]
                if profile == "vpn-only":
                    env_lines.append("VPN_PROXY_ENABLED=1")
                if use_watch:
                    watch_dir = root / "watch-dir"
                    watch_dir.mkdir()
                    env_lines.append(f"TORRENT_WATCH_PATH={watch_dir}")
                (project / ".env").write_text("\n".join(env_lines) + "\n")
                log = root / "podman.jsonl"
                res = subprocess.run(
                    [str(project / "stack-compose.sh"), "config", "--quiet"],
                    cwd=project,
                    env={
                        **os.environ,
                        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                        "PODMAN_LOG": str(log),
                    },
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                call = next(c for c in read_json_lines(log) if "config" in c["argv"])
                files = [
                    call["argv"][i + 1]
                    for i, tok in enumerate(call["argv"])
                    if tok == "--file"
                ]
                watch_path = str(project / "compose.watch.yaml")
                if expect_watch:
                    self.assertIn(watch_path, files)
                else:
                    self.assertNotIn(watch_path, files)
                self.assertIn(
                    str(
                        project
                        / (
                            f"compose.proxy.{engine}.yaml"
                            if profile == "vpn-only"
                            else f"compose.{engine}.yaml"
                        )
                    ),
                    files,
                )

    def test_validate_compose_mounts_rejects_stray_trackers_sync_in_private_mode(
        self,
    ) -> None:
        root = self.temporary_directory()
        config = {
            "services": {
                "gluetun": {
                    "volumes": [
                        {
                            "type": "bind",
                            "target": "/gluetun",
                            "source": str(root / "state"),
                        },
                        {
                            "type": "bind",
                            "target": "/gluetun-control",
                            "source": str(root / "gluetun"),
                            "read_only": True,
                        },
                        {
                            "type": "bind",
                            "target": "/iptables/post-rules.txt",
                            "source": str(root / "gluetun/post-rules.txt"),
                            "read_only": True,
                        },
                    ]
                },
                "qbittorrent": {
                    "volumes": [
                        {
                            "type": "bind",
                            "target": "/config",
                            "source": str(root / "qbittorrent/config"),
                        }
                    ]
                },
                "trackers-sync": {"volumes": []},
            },
            "secrets": {
                "wireguard_private_key": {
                    "file": str(root / "secrets/wireguard_private_key")
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "trackers-sync must be omitted"):
            HELPERS.validate_compose_mounts(
                config,
                state_dir=root,
                assets_dir=root,
                profile="full",
                trackers_sync_enabled=False,
            )
        config["services"].pop("trackers-sync")
        HELPERS.validate_compose_mounts(
            config,
            state_dir=root,
            assets_dir=root,
            profile="full",
            trackers_sync_enabled=False,
        )


if __name__ == "__main__":
    unittest.main()
