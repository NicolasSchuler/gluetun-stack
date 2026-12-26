import AppKit
import Foundation
import Testing
@testable import GluetunStackCore

@Suite("GluetunStackCore")
struct CoreTests {
    @Test("Decodes stack status JSON contract")
    func decodesStackStatusJSONContract() throws {
        let sample = """
        {
          "schema_version": 1,
          "code_dir": "/Applications/Gluetun Stack.app/Contents/Resources/stack",
          "state_dir": "/Users/test/.local/share/gluetun-stack",
          "code_version": "1.2.0",
          "monitor_code_version": "1.1.0",
          "state": "running",
          "configured": {
            "env": true,
            "wireguard_key": true,
            "runtime_saved": true,
            "qbt_password_set": true
          },
          "lifecycle_lock": { "active": false },
          "monitor": {
            "running": true,
            "pid": 4242,
            "ready": true,
            "last_check_at": "2026-12-18T05:00:00Z",
            "last_exit_code": 0
          },
          "runtime": {
            "engine": "docker",
            "name": "desktop-linux",
            "available": true,
            "running_container_count": 3
          },
          "config": {
            "downloads_path": "/Users/test/Torrents",
            "tz": "Europe/Berlin",
            "vpn_mode": "port-forwarding",
            "server_countries": "Switzerland,Japan",
            "qbt_unforwarded_port": null
          },
          "vpn": {
            "mode": "port-forwarding",
            "exit_ip": "203.0.113.20",
            "country": "Switzerland",
            "city": "Zurich",
            "forwarded_port": 51820
          },
          "webui": {
            "url": "http://127.0.0.1:8080",
            "username": "admin",
            "reachable": true,
            "password_configured": true
          },
          "last_alert": null
        }
        """
        let status = try JSONDecoder().decode(StackStatus.self, from: Data(sample.utf8))
        #expect(status.schemaVersion == 1)
        #expect(status.state == .running)
        #expect(status.configured.isReadyForDashboard)
        #expect(status.hasVersionSkew)
        #expect(status.runtime.displayName == "Docker Desktop")
        #expect(status.vpn.locationLabel == "Zurich, Switzerland")
        #expect(status.vpn.forwardedPort == 51820)
        #expect(status.webui.username == "admin")
        #expect(status.profile == .full)
        #expect(!status.proxy.enabled)
        #expect(!status.proxy.socks5Enabled)
        #expect(status.proxy.telemetry == nil)
    }

    @Test("Decodes ProxyInfo with SOCKS5h and zero-URL telemetry plus DNS presets")
    func decodesProxySocks5TelemetryAndDnsPresets() throws {
        let json = """
        {
          "enabled": true,
          "port": 8888,
          "url_redacted": "http://127.0.0.1:8888",
          "socks5_enabled": true,
          "socks5_port": 1081,
          "socks5_url_redacted": "socks5h://127.0.0.1:1081",
          "clients_network": "gluetun-vpn-clients",
          "reachable": true,
          "socks5_reachable": true,
          "credentials_configured": true,
          "telemetry": {
            "schema_version": 1,
            "started_at": "2026-12-20T18:00:00Z",
            "uptime_seconds": 120,
            "active_connections": 3,
            "active_http_connections": 1,
            "active_socks5_connections": 2,
            "total_connections": 15,
            "total_http_connections": 10,
            "total_socks5_connections": 5,
            "bytes_sent": 4096,
            "bytes_received": 16384,
            "ssrf_blocked": 2,
            "auth_failures": 1,
            "upstream_errors": 0,
            "socks5_enabled": true
          }
        }
        """
        let decoded = try JSONDecoder().decode(ProxyInfo.self, from: Data(json.utf8))
        #expect(decoded.enabled)
        #expect(decoded.socks5Enabled)
        #expect(decoded.socks5Port == 1081)
        #expect(decoded.socks5UrlRedacted == "socks5h://127.0.0.1:1081")
        #expect(decoded.telemetry?.activeConnections == 3)
        #expect(decoded.telemetry?.bytesReceived == 16384)
        #expect(decoded.telemetry?.ssrfBlocked == 2)

        #expect(DnsResolverPreset.from(resolvers: "cloudflare, quad9") == .balanced)
        #expect(DnsResolverPreset.from(resolvers: "quad9,libredns") == .privacy)
        #expect(DnsResolverPreset.from(resolvers: "cira private") == .custom)
    }

    @Test("Decodes VPN-only profile and shared proxy status contract")
    func decodesProxyAndVpnOnlyStatusContract() throws {
        let sample = """
        {
          "schema_version": 1,
          "code_dir": "/Applications/Gluetun Stack.app/Contents/Resources/stack",
          "state_dir": "/Users/test/.local/share/gluetun-stack",
          "code_version": "1.3.1",
          "monitor_code_version": "1.3.1",
          "profile": "vpn-only",
          "state": "running",
          "configured": {
            "env": true,
            "wireguard_key": true,
            "runtime_saved": true,
            "qbt_password_set": false
          },
          "lifecycle_lock": { "active": false },
          "monitor": {
            "running": true,
            "pid": 4242,
            "ready": true,
            "last_check_at": "2026-12-20T09:00:00Z",
            "last_exit_code": 0
          },
          "runtime": {
            "engine": "docker",
            "name": "colima",
            "available": true,
            "running_container_count": 2
          },
          "config": {
            "downloads_path": null,
            "tz": "Europe/Berlin",
            "vpn_mode": "port-forwarding-off",
            "server_countries": "Switzerland",
            "qbt_unforwarded_port": null,
            "stack_profile": "vpn-only",
            "vpn_proxy_enabled": "1",
            "vpn_proxy_port": "8890"
          },
          "vpn": {
            "mode": "port-forwarding-off",
            "exit_ip": "203.0.113.21",
            "country": "Switzerland",
            "city": "Zurich",
            "forwarded_port": null
          },
          "webui": {
            "url": "http://127.0.0.1:8080",
            "username": "admin",
            "reachable": false,
            "password_configured": false
          },
          "proxy": {
            "enabled": true,
            "port": 8890,
            "url_redacted": "http://127.0.0.1:8890",
            "clients_network": "gluetun-vpn-clients",
            "reachable": true,
            "credentials_configured": true
          },
          "last_alert": null
        }
        """
        let status = try JSONDecoder().decode(StackStatus.self, from: Data(sample.utf8))
        #expect(status.profile == .vpnOnly)
        #expect(status.proxy.enabled)
        #expect(status.proxy.port == 8890)
        #expect(status.proxy.urlRedacted == "http://127.0.0.1:8890")
        #expect(status.proxy.clientsNetwork == "gluetun-vpn-clients")
        #expect(status.proxy.reachable)
        #expect(status.proxy.credentialsConfigured)
        #expect(status.webui.reachable == false)
    }

    @Test("Detects DMG and AppTranslocation paths")
    func untrustedBundlePathDetection() {
        #expect(StackEnvironment.isUntrustedBundlePath("/Volumes/Gluetun Stack/Gluetun Stack.app"))
        #expect(
            StackEnvironment.isUntrustedBundlePath(
                "/private/var/folders/ab/cd/T/AppTranslocation/1234/d/Gluetun Stack.app"
            )
        )
        #expect(!StackEnvironment.isUntrustedBundlePath("/Applications/Gluetun Stack.app"))
    }

    @Test("Default runtime PATH includes Docker Desktop and Homebrew")
    func defaultRuntimePathIncludesDockerDesktopAndHomebrew() {
        let path = StackEnvironment.defaultRuntimePath(home: URL(fileURLWithPath: "/Users/alice"))
        #expect(path.contains("/Applications/Docker.app/Contents/Resources/bin"))
        #expect(path.contains("/Users/alice/.docker/bin"))
        #expect(path.contains("/opt/homebrew/bin"))
        #expect(path.contains("/opt/podman/bin"))
    }

    @Test("Compares semantic versions cleanly")
    func semverComparison() {
        #expect(UpdateChecker.isNewer("v1.2.0", than: "1.1.9"))
        #expect(UpdateChecker.isNewer("2.0.0", than: "1.9.9"))
        #expect(UpdateChecker.isNewer("1.0.0", than: "1.0.0-dev"))
        #expect(!UpdateChecker.isNewer("1.0.0-dev", than: "1.0.0"))
        #expect(!UpdateChecker.isNewer("v1.2.0", than: "1.2.0"))
        #expect(!UpdateChecker.isNewer("1.1.0", than: "1.2.0"))
        #expect(!UpdateChecker.isNewer("dev", than: "1.0.0"))
    }

    @Test("StackEnvironment does not shadow .env PODMAN_COMPOSE_PROVIDER")
    func stackEnvironmentDoesNotShadowComposeProvider() {
        let env = StackEnvironment.resolve(processEnvironment: [:])
        #expect(env.podmanComposeProvider == nil)
        #expect(env.childEnvironment()["PODMAN_COMPOSE_PROVIDER"] == nil)

        let explicit = StackEnvironment.resolve(
            processEnvironment: ["PODMAN_COMPOSE_PROVIDER": "/opt/homebrew/bin/docker-compose"]
        )
        #expect(explicit.podmanComposeProvider == "/opt/homebrew/bin/docker-compose")
    }

    @Test("Decodes config, countries, and runtime JSON contracts")
    func decodesSettingsContracts() throws {
        let configJSON = """
        {
          "schema_version": 1,
          "state_dir": "/Users/test/.local/share/gluetun-stack",
          "local_tz": "Europe/Berlin",
          "geoip": { "exists": true, "age_days": 5, "fresh": true },
          "settings": {
            "DOWNLOADS_PATH": {
              "value": "/Users/test/Torrents",
              "default": "",
              "source": "env",
              "requires_stop": true,
              "requires_restart": false
            },
            "VPN_MODE": {
              "value": "port-forwarding",
              "default": "port-forwarding",
              "source": "env",
              "requires_stop": false,
              "requires_restart": true
            }
          }
        }
        """
        let cfg = try JSONDecoder().decode(ConfigSnapshot.self, from: Data(configJSON.utf8))
        #expect(cfg.localTz == "Europe/Berlin")
        #expect(cfg.geoip.fresh)
        #expect(cfg.value(for: "DOWNLOADS_PATH") == "/Users/test/Torrents")
        #expect(cfg.settings["VPN_MODE"]?.requiresRestart == true)

        let countriesJSON = """
        {
          "schema_version": 1,
          "mode": "secure-core",
          "catalog_available": true,
          "catalog_timestamp": 1765900000,
          "selected": ["Switzerland", "Norway", "Costa Rica"],
          "incompatible_selected": ["Switzerland", "Costa Rica"],
          "smart_routing_selected": ["Costa Rica"],
          "defaults": ["Norway"],
          "countries": [
            {
              "name": "Norway",
              "compatible": true,
              "selected": true,
              "recommended": true,
              "server_count": 9,
              "privacy_rank": 3,
              "privacy_score": 86,
              "privacy_tier": "B",
              "intelligence_sharing": "9 Eyes",
              "routing": "physical",
              "smart_routing_via": null
            },
            {
              "name": "Argentina",
              "compatible": true,
              "selected": false,
              "recommended": true,
              "server_count": 6,
              "privacy_rank": 8,
              "privacy_score": 86,
              "privacy_tier": "A",
              "intelligence_sharing": null,
              "routing": "mixed",
              "smart_routing_via": "United States (Miami)"
            }
          ]
        }
        """
        let catalog = try JSONDecoder().decode(
            CountryCatalogResponse.self, from: Data(countriesJSON.utf8)
        )
        #expect(catalog.catalogAvailable)
        #expect(catalog.incompatibleSelected == ["Switzerland", "Costa Rica"])
        #expect(catalog.smartRoutingSelected == ["Costa Rica"])
        #expect(catalog.countries.first?.privacyTier == "B")
        #expect(catalog.countries.first?.serverCount == 9)
        #expect(catalog.countries.first?.isMixedRouting == false)
        #expect(catalog.countries.last?.isMixedRouting == true)
        #expect(catalog.countries.last?.smartRoutingVia == "United States (Miami)")

        let runtimeJSON = """
        {
          "schema_version": 1,
          "runtimes": [
            {
              "engine": "docker",
              "name": "desktop-linux",
              "label": "Docker Desktop",
              "endpoint": "unix:///Users/test/.docker/run/docker.sock",
              "installed": true,
              "running": true,
              "saved": true
            }
          ]
        }
        """
        let rtList = try JSONDecoder().decode(
            RuntimeListResponse.self, from: Data(runtimeJSON.utf8)
        )
        #expect(rtList.runtimes.count == 1)
        #expect(rtList.runtimes.first?.saved == true)
        #expect(rtList.runtimes.first?.cliFlags == ["--runtime", "docker", "--context", "desktop-linux"])
    }

    @Test("Rejects Downloads, Trash, and group-writable bundle locations")
    func untrustedDownloadsAndWritableBundleLocations() throws {
        let fakeHome = URL(fileURLWithPath: "/Users/alice")
        #expect(
            StackEnvironment.isUntrustedBundlePath(
                "/Users/alice/Downloads/Gluetun Stack.app",
                home: fakeHome
            )
        )
        #expect(
            StackEnvironment.isUntrustedBundlePath(
                "/Users/alice/.Trash/Gluetun Stack.app",
                home: fakeHome
            )
        )
        #expect(
            StackEnvironment.isUntrustedBundlePath(
                "/tmp/../Volumes/Gluetun Stack/Gluetun Stack.app",
                home: fakeHome
            )
        )

        let fm = FileManager.default
        let tempDir = fm.temporaryDirectory.appendingPathComponent(
            "gluetun-test-bundle-\(UUID().uuidString)"
        )
        try fm.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: tempDir) }
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: tempDir.path)
        #expect(!StackEnvironment.isUntrustedBundlePath(tempDir.path, home: fakeHome))

        try fm.setAttributes([.posixPermissions: 0o777], ofItemAtPath: tempDir.path)
        #expect(StackEnvironment.isUntrustedBundlePath(tempDir.path, home: fakeHome))
    }

    @Test("Validates GitHub release URLs against path traversal and userinfo")
    func validatesReleaseURLsAgainstTraversal() {
        #expect(
            UpdateChecker.isValidReleaseURL(
                "https://github.com/NicolasSchuler/gluetun-stack/releases/tag/v1.2.0"
            ) != nil
        )
        #expect(
            UpdateChecker.isValidReleaseURL(
                "https://github.com/NicolasSchuler/gluetun-stack/releases/../../evil/repo"
            ) == nil
        )
        #expect(
            UpdateChecker.isValidReleaseURL(
                "https://user@github.com/NicolasSchuler/gluetun-stack/releases/tag/v1.2.0"
            ) == nil
        )
        #expect(
            UpdateChecker.isValidReleaseURL(
                "https://github.com:8443/NicolasSchuler/gluetun-stack/releases/tag/v1.2.0"
            ) == nil
        )
        #expect(
            UpdateChecker.isValidReleaseURL(
                "http://github.com/NicolasSchuler/gluetun-stack/releases/tag/v1.2.0"
            ) == nil
        )
    }

    @MainActor
    @Test("Auto-update checks default to opt-in (false) and child env scrubs SHOW_IPS")
    func optInAutoUpdatesAndEnvScrubbing() throws {
        let suiteName = "local.gluetun-stack.tests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let env = StackEnvironment(
            codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
            stateDir: URL(fileURLWithPath: "/Users/test/.local/share/gluetun-stack"),
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin"
        )
        let controller = AppController(
            environment: env,
            services: .preview,
            defaults: defaults
        )
        #expect(!controller.autoUpdateChecksEnabled)
        #expect(controller.menuBarIconStyle == .monochrome)
        #expect(env.childEnvironment()["SHOW_IPS"] == nil)
        #expect(env.childEnvironment(extra: ["SHOW_IPS": "1"])["SHOW_IPS"] == "1")

        controller.menuBarIconStyle = .colorized
        let reloaded = AppController(
            environment: env,
            services: .preview,
            defaults: defaults
        )
        #expect(reloaded.menuBarIconStyle == .colorized)
    }

    @Test("Decodes auto_start_vm and identifies auto-wakeable runtimes")
    func decodesAutoStartVmAndSupportsAutoWake() throws {
        let sample = """
        {
          "downloads_path": "/Users/test/Torrents",
          "tz": "Europe/Berlin",
          "vpn_mode": "port-forwarding",
          "server_countries": "Switzerland",
          "qbt_unforwarded_port": null,
          "auto_start_vm": "1"
        }
        """
        let summary = try JSONDecoder().decode(StackConfigSummary.self, from: Data(sample.utf8))
        #expect(summary.autoStartVm == "1")

        #expect(RuntimeInfo(engine: "docker", name: "desktop-linux").supportsAutoWake)
        #expect(RuntimeInfo(engine: "docker", name: "colima").supportsAutoWake)
        #expect(RuntimeInfo(engine: "docker", name: "colima-work").supportsAutoWake)
        #expect(RuntimeInfo(engine: "podman", name: "podman-machine-default").supportsAutoWake)
        #expect(!RuntimeInfo(engine: "docker", name: "custom-remote").supportsAutoWake)
        #expect(!RuntimeInfo(engine: nil, name: nil).supportsAutoWake)
    }

    @Test("Decodes WireGuard preflight, completion hooks, cities, and MTU fields")
    func decodesWireGuardPreflightAndCompletionHooks() throws {
        let preflightJSON = """
        {
          "valid_private_key": true,
          "vpn_mode": "port-forwarding",
          "metadata": {
            "is_proton_conf": true,
            "nat_pmp": false,
            "moderate_nat": true,
            "netshield": 1,
            "vpn_accelerator": true,
            "bouncing": 0
          },
          "warnings": [
            {
              "severity": "warn",
              "code": "nat_pmp_disabled",
              "message": "NAT-PMP is off"
            }
          ]
        }
        """
        let preflight = try JSONDecoder().decode(
            WireGuardPreflightReport.self, from: Data(preflightJSON.utf8)
        )
        #expect(preflight.validPrivateKey)
        #expect(preflight.metadata.natPmp == false)
        #expect(preflight.metadata.netshield == 1)
        #expect(preflight.warnings.first?.code == "nat_pmp_disabled")

        let cfgJSON = """
        {
          "downloads_path": "/Users/test/Torrents",
          "server_countries": "Switzerland",
          "server_cities": "Zurich",
          "server_hostnames": "ch-01.protonvpn.net",
          "wireguard_mtu": "1320"
        }
        """
        let cfg = try JSONDecoder().decode(StackConfigSummary.self, from: Data(cfgJSON.utf8))
        #expect(cfg.serverCities == "Zurich")
        #expect(cfg.serverHostnames == "ch-01.protonvpn.net")
        #expect(cfg.wireguardMtu == "1320")

        let hooksJSON = """
        {
          "any_enabled": true,
          "finder_tag": "Green",
          "webhook_enabled": true,
          "webhook_format": "ntfy",
          "webhook_url_configured": true,
          "command_configured": false,
          "timeout_seconds": 30
        }
        """
        let hooksSummary = try JSONDecoder().decode(
            CompletionHooksSummary.self, from: Data(hooksJSON.utf8)
        )
        #expect(hooksSummary.anyEnabled)
        #expect(hooksSummary.finderTag == "Green")
        #expect(hooksSummary.webhookFormat == "ntfy")
    }

    @MainActor
    @Test("NSWorkspace.didWakeNotification triggers wake handler")
    func didWakeNotificationTriggersWakeHandler() async throws {
        let suiteName = "local.gluetun-stack.tests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let center = NotificationCenter()
        let env = StackEnvironment(
            codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
            stateDir: URL(fileURLWithPath: "/Users/test/.local/share/gluetun-stack"),
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin"
        )
        let controller = AppController(
            environment: env,
            services: .preview,
            defaults: defaults,
            workspaceNotificationCenter: center,
            wakeRefreshDelayNanoseconds: 0
        )
        controller.installWakeObserver()
        #expect(controller.wakeEventCount == 0)

        center.post(name: NSWorkspace.didWakeNotification, object: nil)
        await waitUntil { controller.wakeEventCount > 0 }
        #expect(controller.wakeEventCount == 1)
    }

    @Test("Decodes ImageUpgradeResult for upgraded and rolled_back outcomes")
    func decodesImageUpgradeResult() throws {
        let rolledBackJSON = """
        {
          "schema_version": 1,
          "status": "rolled_back",
          "was_running": true,
          "pull_only": false,
          "profile": "full",
          "images": [
            {
              "image": "docker.io/qbittorrentofficial/qbittorrent-nox:latest",
              "services": ["qbittorrent"],
              "before_id": "sha256:old",
              "before_digest": "sha256:aaaa",
              "after_id": "sha256:new",
              "after_digest": "sha256:bbbb",
              "changed": true
            }
          ],
          "rollback": {
            "attempted": true,
            "tags_restored": true,
            "config_restored": true,
            "verified_running": true
          },
          "failure": {
            "stage": "verify",
            "category": "qbt_config_migration",
            "summary": "Updated qBittorrent image expects an incompatible configuration format.",
            "hint": "Previous qBittorrent.conf was restored.",
            "matched_lines": ["FAIL: qBittorrent_new.conf migration error"]
          }
        }
        """
        let decoded = try JSONDecoder().decode(
            ImageUpgradeResult.self, from: Data(rolledBackJSON.utf8)
        )
        #expect(decoded.status == "rolled_back")
        #expect(decoded.wasRunning)
        #expect(decoded.images.count == 1)
        #expect(decoded.images.first?.changed == true)
        #expect(decoded.rollback.attempted)
        #expect(decoded.rollback.configRestored == true)
        #expect(decoded.rollback.verifiedRunning)
        #expect(decoded.failure?.category == "qbt_config_migration")
        #expect(BusyOperation.upgradingImages.label.contains("container images"))
        #expect(BusyOperation.exportingDiagnostics.label.contains("diagnostics"))
    }

    @Test("StackConfigSummary decodes torrent_watch_path")
    func stackConfigDecodesWatchPath() throws {
        let json = """
        {
          "downloads_path": "/Users/test/Torrents",
          "torrent_watch_path": "/Users/test/Torrents-Watch",
          "tz": "Europe/Berlin"
        }
        """
        let cfg = try JSONDecoder().decode(StackConfigSummary.self, from: Data(json.utf8))
        #expect(cfg.downloadsPath == "/Users/test/Torrents")
        #expect(cfg.torrentWatchPath == "/Users/test/Torrents-Watch")
    }

    @Test("Decodes ReconnectResult and checks BusyOperation.reconnecting label")
    func decodesReconnectResult() throws {
        let json = """
        {
          "schema_version": 1,
          "status": "reconnected",
          "previous_exit_ip": "185.159.157.10",
          "exit_ip": "185.159.157.42",
          "ip_changed": true,
          "mode": "secure-core",
          "countries": ["Argentina", "Chile"],
          "previous_mode": "port-forwarding",
          "previous_countries": ["Switzerland"],
          "config_changed": true,
          "reverted_config": false,
          "cancelled": false,
          "error": null
        }
        """
        let decoded = try JSONDecoder().decode(ReconnectResult.self, from: Data(json.utf8))
        #expect(decoded.status == "reconnected")
        #expect(decoded.previousExitIp == "185.159.157.10")
        #expect(decoded.exitIp == "185.159.157.42")
        #expect(decoded.ipChanged == true)
        #expect(decoded.configChanged)
        #expect(!decoded.revertedConfig)
        #expect(decoded.countries == ["Argentina", "Chile"])
        #expect(BusyOperation.reconnecting().label.contains("Reconnecting"))
        #expect(BusyOperation.reconnecting(detail: "Switching to Japan…").label == "Switching to Japan…")
    }

    @MainActor
    @Test("Quick switcher favorites, recents, saved pool, mode fallback, and copyExitIP")
    func quickSwitcherStateHelpers() {
        let suiteName = "GluetunQuickSwitcherTests-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let defaultsList = ["Switzerland", "Iceland", "Norway"]
        let catalog = CountryCatalogResponse(
            mode: "port-forwarding",
            catalogAvailable: true,
            selected: ["Switzerland", "Japan"],
            defaults: defaultsList,
            countries: [
                CountryEntry(name: "Switzerland"),
                CountryEntry(name: "Iceland"),
                CountryEntry(name: "Norway"),
                CountryEntry(name: "Japan"),
            ]
        )
        let controller = AppController.makePreview(
            defaults: defaults,
            initialStatus: StackStatus(
                state: .running,
                monitor: MonitorInfo(running: true, ready: true),
                vpn: VpnInfo(mode: "port-forwarding", exitIp: "185.159.157.42", country: "Switzerland", city: "Zurich")
            ),
            countryCatalog: catalog
        )

        // Favorites toggle + persistence
        #expect(controller.favoriteCountries.isEmpty)
        controller.toggleFavoriteCountry("Switzerland")
        controller.toggleFavoriteCountry("Iceland")
        #expect(controller.isFavoriteCountry("Switzerland"))
        #expect(defaults.stringArray(forKey: "favoriteCountries") == ["Switzerland", "Iceland"])
        controller.toggleFavoriteCountry("Switzerland")
        #expect(!controller.isFavoriteCountry("Switzerland"))

        // Recents order + max 4 cap
        for country in ["Japan", "Norway", "Chile", "Argentina", "Iceland", "Japan"] {
            controller.recordRecentCountry(country)
        }
        #expect(controller.recentCountries == ["Japan", "Iceland", "Argentina", "Chile"])

        // Saved pool preservation & summary label
        controller.rememberCustomPoolIfNeeded(currentSelection: ["Switzerland", "Japan"], defaults: defaultsList)
        #expect(controller.savedCountryPool == ["Switzerland", "Japan"])
        #expect(controller.hasDistinctSavedPool)
        #expect(controller.currentCountrySummaryLabel == "Saved Pool (2)")

        // Mode switch compatibility resolution
        let targetCatalog = CountryCatalogResponse(
            mode: "secure-core",
            catalogAvailable: true,
            selected: [],
            defaults: ["Norway", "Argentina"],
            countries: [
                CountryEntry(name: "Norway"),
                CountryEntry(name: "Argentina"),
            ]
        )
        let kept = AppController.resolveCountriesForModeSwitch(
            currentSelection: ["Switzerland", "Norway"],
            targetCatalog: targetCatalog
        )
        #expect(kept.countries == ["Norway"])
        #expect(!kept.fellBackToDefaults)
        #expect(kept.dropped == ["Switzerland"])

        let fallback = AppController.resolveCountriesForModeSwitch(
            currentSelection: ["Switzerland"],
            targetCatalog: targetCatalog
        )
        #expect(fallback.countries == ["Norway", "Argentina"])
        #expect(fallback.fellBackToDefaults)

        // copyExitIP writes exact exit IP
        var copied: String?
        let ok = controller.copyExitIP { copied = $0 }
        #expect(ok)
        #expect(copied == "185.159.157.42")
    }

    // MARK: - Security, Process Runner & Orchestration Regressions

    @Test("StackEnvironment allowlists child env, blocks unsafe bundle paths, and isolates defaults suite")
    func childEnvironmentAllowlistAndPathHardening() throws {
        let baseEnv: [String: String] = [
            "HOME": "/Users/alice",
            "USER": "alice",
            "LANG": "en_US.UTF-8",
            "LC_CTYPE": "UTF-8",
            "MONITOR_DISABLE": "1",
            "CHECK_ONLY": "1",
            "VPN_MODE": "secure-core",
            "PYTHONPATH": "/tmp/evil",
            "SHOW_IPS": "1",
            "HTTP_PROXY": "http://127.0.0.1:9999",
            "ALL_PROXY": "socks5://127.0.0.1:9999",
            "GLUETUN_STACK_DEFAULTS_SUITE": "local.gluetun.e2e.suite",
        ]
        let env = StackEnvironment.resolve(
            bundleURL: URL(fileURLWithPath: "/Applications/Gluetun Stack.app"),
            resourceURL: nil,
            processEnvironment: baseEnv
        )
        #expect(env.defaultsSuiteName == "local.gluetun.e2e.suite")

        let child = env.childEnvironment(baseEnvironment: baseEnv)
        #expect(child["MONITOR_DISABLE"] == nil)
        #expect(child["CHECK_ONLY"] == nil)
        #expect(child["VPN_MODE"] == nil)
        #expect(child["PYTHONPATH"] == nil)
        #expect(child["SHOW_IPS"] == nil)
        #expect(child["HTTP_PROXY"] == nil)
        #expect(child["ALL_PROXY"] == nil)
        #expect(child["PYTHONNOUSERSITE"] == "1")
        #expect(child["PYTHONSAFEPATH"] == "1")
        #expect(child["GLUETUN_PROGRESS_EVENTS"] == "1")
        #expect(child["HOME"] == "/Users/alice")
        #expect(child["LC_CTYPE"] == "UTF-8")

        // Untrusted shared/temp directories
        let fakeHome = URL(fileURLWithPath: "/Users/alice")
        #expect(StackEnvironment.isUntrustedBundlePath("/tmp/Gluetun Stack.app", home: fakeHome))
        #expect(StackEnvironment.isUntrustedBundlePath("/private/tmp/Gluetun Stack.app", home: fakeHome))
        #expect(StackEnvironment.isUntrustedBundlePath("/Users/Shared/Gluetun Stack.app", home: fakeHome))

        // Symlinked parent directory is rejected
        let fm = FileManager.default
        let tempBase = fm.temporaryDirectory.appendingPathComponent(
            "gluetun-symlink-bundle-\(UUID().uuidString)"
        )
        try fm.createDirectory(at: tempBase, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: tempBase) }
        let realTarget = tempBase.appendingPathComponent("real-dir")
        try fm.createDirectory(at: realTarget, withIntermediateDirectories: true)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: realTarget.path)
        let linkDir = tempBase.appendingPathComponent("link-dir")
        try fm.createSymbolicLink(at: linkDir, withDestinationURL: realTarget)
        #expect(
            StackEnvironment.isUntrustedBundlePath(
                linkDir.appendingPathComponent("Gluetun Stack.app").path,
                home: fakeHome
            )
        )

        // Bundled .app refuses GLUETUN_STACK_CODE_DIR override
        let bundled = StackEnvironment.resolve(
            bundleURL: URL(fileURLWithPath: "/Applications/Gluetun Stack.app"),
            resourceURL: nil,
            processEnvironment: ["GLUETUN_STACK_CODE_DIR": "/tmp/attacker-checkout"]
        )
        #expect(
            bundled.codeDir.path
                == "/Applications/Gluetun Stack.app/Contents/Resources/stack"
        )
    }

    @Test("StackConfigSummary decodes all 19 fields and schema validator rejects unsupported schema_version")
    func stackConfigSummaryDecodesAll19FieldsAndRejectsFutureSchema() throws {
        let fullConfigJSON = """
        {
          "downloads_path": "/Users/test/Torrents",
          "torrent_watch_path": "/Users/test/Watch",
          "tz": "Europe/Berlin",
          "vpn_mode": "port-forwarding",
          "server_countries": "Switzerland,Iceland",
          "server_cities": "Zurich",
          "server_hostnames": "ch-01.protonvpn.net",
          "wireguard_mtu": "1380",
          "qbt_unforwarded_port": "6881",
          "auto_start_vm": "1",
          "stack_profile": "full",
          "tracker_mode": "private",
          "vpn_proxy_enabled": "1",
          "vpn_proxy_port": "8888",
          "vpn_socks5_enabled": "1",
          "vpn_socks5_port": "1080",
          "dns_upstream_resolvers": "quad9,libredns",
          "dns_block_ads": "on",
          "dns_block_surveillance": "on"
        }
        """
        let summary = try JSONDecoder().decode(StackConfigSummary.self, from: Data(fullConfigJSON.utf8))
        #expect(summary.downloadsPath == "/Users/test/Torrents")
        #expect(summary.torrentWatchPath == "/Users/test/Watch")
        #expect(summary.vpnSocks5Enabled == "1")
        #expect(summary.vpnSocks5Port == "1080")
        #expect(summary.dnsUpstreamResolvers == "quad9,libredns")
        #expect(summary.dnsBlockAds == "on")
        #expect(summary.dnsBlockSurveillance == "on")

        // Future schema_version is rejected cleanly
        let futureStatus = Data(#"{"schema_version":99,"code_dir":"","state_dir":"","code_version":"9.0.0","state":"stopped","configured":{"env":false,"wireguard_key":false,"runtime_saved":false,"qbt_password_set":false},"lifecycle_lock":{"active":false},"monitor":{"running":false,"ready":false},"runtime":{},"config":{},"vpn":{},"webui":{"url":"http://127.0.0.1:8080","username":"admin","password_configured":false}}"#.utf8)
        #expect(throws: DecodingError.self) {
            _ = try JSONDecoder().decode(StackStatus.self, from: futureStatus)
        }
        let futureConfig = Data(#"{"schema_version":99,"state_dir":"","local_tz":"UTC","geoip":{"exists":false,"fresh":false},"settings":{}}"#.utf8)
        #expect(throws: DecodingError.self) {
            _ = try JSONDecoder().decode(ConfigSnapshot.self, from: futureConfig)
        }
        let futureCountries = Data(#"{"schema_version":99,"mode":"port-forwarding","catalog_available":false,"selected":[],"incompatible_selected":[],"defaults":[],"countries":[]}"#.utf8)
        #expect(throws: DecodingError.self) {
            _ = try JSONDecoder().decode(CountryCatalogResponse.self, from: futureCountries)
        }
        let futureRuntimes = Data(#"{"schema_version":99,"runtimes":[]}"#.utf8)
        #expect(throws: DecodingError.self) {
            _ = try JSONDecoder().decode(RuntimeListResponse.self, from: futureRuntimes)
        }
    }

    @Test("StackProcessRunner enforces streamStdout=false, output cap, timeouts, and process-group cancellation")
    func stackProcessRunnerProcessGroupTimeoutCapAndStreamToggle() async throws {
        let fm = FileManager.default
        let tempDir = fm.temporaryDirectory.appendingPathComponent(
            "gluetun-proc-runner-\(UUID().uuidString)"
        )
        try fm.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: tempDir) }

        let fakeCLI = tempDir.appendingPathComponent("gluetun-stack")
        let script = """
        #!/bin/sh
        set -eu
        case "${1:-}" in
          echo-both)
            printf '{"ok":true}\\n'
            printf 'err-line\\n' >&2
            ;;
          flood)
            i=0
            while [ "$i" -lt 400 ]; do
              printf '0123456789abcdef0123456789abcdef\\n'
              i=$((i + 1))
            done
            ;;
          hang-group)
            pidfile="$2"
            sleep 30 &
            child=$!
            printf '%s\\n' "$child" > "$pidfile"
            wait "$child"
            ;;
        esac
        """
        try script.write(to: fakeCLI, atomically: true, encoding: .utf8)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: fakeCLI.path)

        let env = StackEnvironment(
            codeDir: tempDir,
            stateDir: tempDir,
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin"
        )
        let runner = StackProcessRunner(environment: env, maxOutputBytes: 2048)

        // 1. streamStdout: false suppresses stdout callback lines while still capturing stdout & streaming stderr
        final class LineRecorder: @unchecked Sendable {
            private let lock = NSLock()
            var lines: [String] = []
            func append(_ line: String) {
                lock.lock(); defer { lock.unlock() }
                lines.append(line)
            }
        }
        let recorder = LineRecorder()
        let echoRes = try await runner.run(
            arguments: ["echo-both"],
            streamStdout: false,
            onOutputLine: { recorder.append($0) }
        )
        #expect(echoRes.exitCode == 0)
        #expect(echoRes.stdout.contains(#"{"ok":true}"#))
        #expect(!recorder.lines.contains(where: { $0.contains(#"{"ok":true}"#) }))
        #expect(recorder.lines.contains("err-line"))

        // 2. Output cap bounds oversized stdout cleanly
        let floodRes = try await runner.run(arguments: ["flood"], streamStdout: false)
        #expect(floodRes.exitCode == 0)
        #expect(floodRes.stdout.utf8.count <= 2048)

        // 3. Timeout kills entire process group including grandchild sleeper
        let pidFile = tempDir.appendingPathComponent("grandchild.pid")
        do {
            _ = try await runner.run(
                arguments: ["hang-group", pidFile.path],
                cancellable: true,
                timeoutSeconds: 0.6
            )
            Issue.record("Expected StackProcessError.timedOut")
        } catch let StackProcessError.timedOut(secs) {
            #expect(secs < 1.0)
        }
        if let pidText = try? String(contentsOf: pidFile, encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines),
           let grandchildPid = pid_t(pidText) {
            func hasExited() -> Bool { kill(grandchildPid, 0) != 0 && errno == ESRCH }
            await waitUntil { hasExited() }
            #expect(hasExited())
        }
    }

    @MainActor
    @Test("AppController coalesces overlapping status probes, guards webhook mutations, and builds typed config updates")
    func appControllerOrchestrationCoalescingAndMutationGuards() async throws {
        final class MockCLIRunner: StackCLIExecuting, @unchecked Sendable {
            private let lock = NSLock()
            var calls: [[String]] = []
            var delayNonProbeNanoseconds: UInt64 = 120_000_000
            var configSetResponse = #"{"schema_version":1,"updated":["DNS_UPSTREAM_RESOLVERS"],"requires_restart":false,"warnings":[]}"#
            var statusResponse = """
            {
              "schema_version": 1,
              "code_dir": "/Applications/Gluetun Stack.app/Contents/Resources/stack",
              "state_dir": "/Users/test/.local/share/gluetun-stack",
              "code_version": "1.5.0",
              "state": "running",
              "configured": {"env": true, "wireguard_key": true, "runtime_saved": true, "qbt_password_set": true},
              "lifecycle_lock": {"active": false},
              "monitor": {"running": true, "ready": true},
              "runtime": {"engine": "docker", "name": "desktop-linux", "available": true},
              "config": {"vpn_mode": "port-forwarding"},
              "vpn": {"mode": "port-forwarding", "exit_ip": "198.51.100.77"},
              "webui": {"url": "http://127.0.0.1:8080", "username": "admin", "password_configured": true}
            }
            """

            func run(
                arguments: [String],
                stdinText: String?,
                extraEnv: [String: String],
                cancellable: Bool,
                timeoutSeconds: TimeInterval?,
                streamStdout: Bool,
                onOutputLine: (@Sendable (String) -> Void)?
            ) async throws -> ProcessResult {
                let (delay, statusJSON, cfgSetJSON): (UInt64, String, String) = lock.withLock {
                    calls.append(arguments)
                    let d = arguments.contains("--probe") ? 0 : delayNonProbeNanoseconds
                    return (d, statusResponse, configSetResponse)
                }

                if arguments.first == "status" {
                    if delay > 0 {
                        try? await Task.sleep(nanoseconds: delay)
                    }
                    return ProcessResult(exitCode: 0, stdout: statusJSON, stderr: "")
                }
                if arguments.prefix(2) == ["config", "set"] {
                    return ProcessResult(exitCode: 0, stdout: cfgSetJSON, stderr: "")
                }
                return ProcessResult(exitCode: 0, stdout: #"{"schema_version":1}"#, stderr: "")
            }

            func cancelActive() {}
        }

        let suiteName = "local.gluetun.orch.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let mockRunner = MockCLIRunner()
        let liveNoOpServices = PlatformServices(
            clipboard: NoOpClipboardService(),
            workspace: NoOpWorkspaceLauncher(),
            notifications: NoOpNotificationService(),
            loginItem: NoOpLoginItemService(),
            isLiveEnvironment: true
        )
        let trustedEnv = StackEnvironment(
            codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
            stateDir: URL(fileURLWithPath: "/Users/test/.local/share/gluetun-stack"),
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin"
        )
        let controller = AppController(
            environment: trustedEnv,
            cliRunner: mockRunner,
            services: liveNoOpServices,
            defaults: defaults
        )

        // 1. Overlapping refreshStatus(probe: false) + refreshStatus(probe: true) runs the queued probe
        async let first: Void = controller.refreshStatus(probe: false)
        try? await Task.sleep(nanoseconds: 25_000_000)
        async let second: Void = controller.refreshStatus(probe: true)
        _ = await (first, second)

        #expect(controller.status.state == .running)
        #expect(mockRunner.calls.contains(where: { $0.contains("--probe") }))

        // 2. Typed StackConfigUpdate maps to exact CLI flags
        var update = StackConfigUpdate()
        update.set(.dnsUpstreamResolvers, "quad9,libredns")
        update.setOnOff(.completeWebhookViaProxy, true)
        let res = await controller.updateConfig(update)
        #expect(res != nil)
        let cfgSetCall = mockRunner.calls.first(where: { $0.prefix(2) == ["config", "set"] })
        #expect(cfgSetCall?.contains("--dns-resolvers") == true)
        #expect(cfgSetCall?.contains("quad9,libredns") == true)
        #expect(cfgSetCall?.contains("--complete-webhook-via-proxy") == true)
        #expect(cfgSetCall?.contains("on") == true)

        // 3. Untrusted DMG bundle blocks webhook secret mutation via canMutateStack
        let dmgEnv = StackEnvironment(
            codeDir: URL(fileURLWithPath: "/Volumes/Gluetun Stack/Gluetun Stack.app/Contents/Resources/stack"),
            stateDir: URL(fileURLWithPath: "/Users/test/.local/share/gluetun-stack"),
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Volumes/Gluetun Stack/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin"
        )
        let dmgController = AppController(
            environment: dmgEnv,
            cliRunner: mockRunner,
            services: liveNoOpServices,
            defaults: defaults
        )
        #expect(!dmgController.canMutateStack)
        let savedWebhook = await dmgController.saveCompletionWebhookURL("https://ntfy.sh/test")
        let clearedWebhook = await dmgController.clearCompletionWebhookURL()
        #expect(!savedWebhook)
        #expect(!clearedWebhook)
        controller.shutdown()
        dmgController.shutdown()
    }

    @Test("StackEnvironment allows safe symlinked Python while rejecting unsafe or escaping targets")
    func stackEnvironmentSymlinkedPythonTrustChecks() throws {
        let fm = FileManager.default
        let resolvedTempBase: URL
        if let rawReal = realpath(fm.temporaryDirectory.path, nil) {
            defer { free(rawReal) }
            resolvedTempBase = URL(fileURLWithPath: String(cString: rawReal))
        } else {
            resolvedTempBase = fm.temporaryDirectory
        }
        let tempRoot = resolvedTempBase
            .appendingPathComponent("gluetun-py-trust-\(UUID().uuidString)")
        try fm.createDirectory(at: tempRoot, withIntermediateDirectories: true)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: tempRoot.path)
        defer { try? fm.removeItem(at: tempRoot) }

        // 1. Bundled standalone Python symlink (python3 -> python3.13) inside .app is trusted
        let appURL = tempRoot.appendingPathComponent("Gluetun Stack.app")
        let resourcesURL = appURL.appendingPathComponent("Contents/Resources")
        let stackDir = resourcesURL.appendingPathComponent("stack")
        let bundledPyBin = resourcesURL.appendingPathComponent("python/bin")
        try fm.createDirectory(at: stackDir, withIntermediateDirectories: true)
        try fm.createDirectory(at: bundledPyBin, withIntermediateDirectories: true)
        for dir in [appURL, appURL.appendingPathComponent("Contents"), resourcesURL, stackDir,
                    resourcesURL.appendingPathComponent("python"), bundledPyBin] {
            try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: dir.path)
        }

        let cliFile = stackDir.appendingPathComponent("gluetun-stack")
        try Data("#!/bin/sh\n".utf8).write(to: cliFile)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: cliFile.path)

        let bundledPyReal = bundledPyBin.appendingPathComponent("python3.13")
        try Data("#!/bin/sh\n".utf8).write(to: bundledPyReal)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: bundledPyReal.path)

        let bundledPyLink = bundledPyBin.appendingPathComponent("python3")
        try fm.createSymbolicLink(atPath: bundledPyLink.path, withDestinationPath: "python3.13")

        let bundledEnv = StackEnvironment.resolve(
            bundleURL: appURL,
            resourceURL: resourcesURL,
            processEnvironment: [:]
        )
        #expect(bundledEnv.pythonExecutable == bundledPyLink.path)
        #expect(!bundledEnv.isRunningFromDiskImageOrTranslocation)

        // 2. Host Homebrew-style multi-hop symlinked Python is trusted when every hop is safe
        let hostRoot = tempRoot.appendingPathComponent("homebrew")
        let hostBin = hostRoot.appendingPathComponent("bin")
        let cellarBin = hostRoot.appendingPathComponent("Cellar/python/bin")
        let fwBin = hostRoot.appendingPathComponent("Cellar/python/Frameworks/bin")
        for dir in [hostRoot, hostBin, cellarBin, fwBin] {
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
            try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: dir.path)
        }
        let hostPyReal = fwBin.appendingPathComponent("python3.15")
        try Data("#!/bin/sh\n".utf8).write(to: hostPyReal)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: hostPyReal.path)
        let hostPyMid = cellarBin.appendingPathComponent("python3")
        try fm.createSymbolicLink(
            atPath: hostPyMid.path,
            withDestinationPath: "../Frameworks/bin/python3.15"
        )
        let hostPyLink = hostBin.appendingPathComponent("python3")
        try fm.createSymbolicLink(
            atPath: hostPyLink.path,
            withDestinationPath: "../Cellar/python/bin/python3"
        )

        let hostSymlinkEnv = StackEnvironment(
            codeDir: stackDir,
            stateDir: tempRoot.appendingPathComponent("state"),
            pythonExecutable: hostPyLink.path,
            bundlePath: appURL.path,
            runtimePath: "\(hostBin.path):/usr/bin:/bin"
        )
        #expect(!hostSymlinkEnv.isRunningFromDiskImageOrTranslocation)

        // 3. Bundled Python symlink escaping Contents/Resources/python/ fails closed
        try fm.removeItem(at: bundledPyLink)
        try fm.createSymbolicLink(atPath: bundledPyLink.path, withDestinationPath: hostPyReal.path)
        let escapedBundledEnv = StackEnvironment.resolve(
            bundleURL: appURL,
            resourceURL: resourcesURL,
            processEnvironment: [:]
        )
        #expect(escapedBundledEnv.isRunningFromDiskImageOrTranslocation)

        // Restore safe bundled symlink before checking other negative cases
        try fm.removeItem(at: bundledPyLink)
        try fm.createSymbolicLink(atPath: bundledPyLink.path, withDestinationPath: "python3.13")

        // 4. Symlinked Python pointing to world-writable target, dangling target, or loop fails closed
        let writablePy = hostBin.appendingPathComponent("python-writable")
        try Data("#!/bin/sh\n".utf8).write(to: writablePy)
        try fm.setAttributes([.posixPermissions: 0o777], ofItemAtPath: writablePy.path)
        let writableLink = hostBin.appendingPathComponent("python3-writable")
        try fm.createSymbolicLink(atPath: writableLink.path, withDestinationPath: "python-writable")
        #expect(StackEnvironment.hasUnsafeExecutable(at: writableLink.path, allowSymlinks: true))

        let danglingLink = hostBin.appendingPathComponent("python3-dangling")
        try fm.createSymbolicLink(atPath: danglingLink.path, withDestinationPath: "does-not-exist")
        #expect(StackEnvironment.hasUnsafeExecutable(at: danglingLink.path, allowSymlinks: true))

        let loopA = hostBin.appendingPathComponent("loop-a")
        let loopB = hostBin.appendingPathComponent("loop-b")
        try fm.createSymbolicLink(atPath: loopA.path, withDestinationPath: "loop-b")
        try fm.createSymbolicLink(atPath: loopB.path, withDestinationPath: "loop-a")
        #expect(StackEnvironment.hasUnsafeExecutable(at: loopA.path, allowSymlinks: true))

        // 5. Symlinked gluetun-stack CLI inside the bundle still fails closed
        let externalCli = tempRoot.appendingPathComponent("external-cli")
        try Data("#!/bin/sh\n".utf8).write(to: externalCli)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: externalCli.path)
        try fm.removeItem(at: cliFile)
        try fm.createSymbolicLink(atPath: cliFile.path, withDestinationPath: externalCli.path)
        let symlinkedCliEnv = StackEnvironment.resolve(
            bundleURL: appURL,
            resourceURL: resourcesURL,
            processEnvironment: [:]
        )
        #expect(symlinkedCliEnv.isRunningFromDiskImageOrTranslocation)
    }

    @Test("LogLineSanitizer strips ANSI escapes, resolves carriage returns, and keeps tabs")
    func logLineSanitizerCleansDockerProgressOutput() {
        #expect(LogLineSanitizer.sanitize("\u{001B}[32mPASS: healthy\u{001B}[0m") == "PASS: healthy")
        #expect(LogLineSanitizer.sanitize("\u{001B}[1A\u{001B}[2K\u{001B}[?25l") == "")
        #expect(LogLineSanitizer.sanitize("\u{001B}]0;window title\u{0007}Pulling image") == "Pulling image")
        #expect(LogLineSanitizer.sanitize("\u{001B}(B\u{001B}=\u{001B}7Pulling gluetun\u{001B}8") == "Pulling gluetun")
        #expect(LogLineSanitizer.sanitize("Downloading 12%\rDownloading 64%\rDownloading 100%") == "Downloading 100%")
        #expect(LogLineSanitizer.sanitize("gluetun\tPulled   \r\n") == "gluetun\tPulled")
        #expect(LogLineSanitizer.sanitize("foo\u{0008}bar") == "foobar")
    }

    @Test("childEnvironment forces plain non-color compose output and firstActionableError sanitizes ANSI")
    @MainActor
    func childEnvAndErrorBannerStripColorAndProgressNoise() {
        let env = StackEnvironment.resolve(
            bundleURL: URL(fileURLWithPath: "/tmp/dev-build"),
            resourceURL: nil,
            processEnvironment: [:]
        )
        let child = env.childEnvironment(baseEnvironment: [:])
        #expect(child["NO_COLOR"] == "1")
        #expect(child["COMPOSE_PROGRESS"] == "plain")

        let controller = AppController.makePreview()
        let result = ProcessResult(
            exitCode: 1,
            stdout: "",
            stderr: "Pulling 10%\r\u{001B}[31mFAIL: WireGuard handshake timed out\u{001B}[0m\n"
        )
        #expect(controller.firstActionableError(from: result) == "FAIL: WireGuard handshake timed out")
    }

    @Test("firstActionableError surfaces UNKNOWN and NOT READY instead of trailing SHOW_IPS lines")
    @MainActor
    func firstActionableErrorPrioritizesVerdictsOverTrailingIPSummary() {
        let controller = AppController.makePreview()

        let inconclusiveWithIPs = ProcessResult(
            exitCode: 2,
            stdout: """
            PASS: DNS and HTTPS work through Gluetun and the VPN exit differs from the host
            PASS: the VPN exit also differs from the container VM's own public address
            NOTE: state/servers.json does not list the exit address

            VPN exit IP:       198.51.100.20
            Approx. location:  Buenos Aires, Argentina (DB-IP Lite)
            Mac IP (no VPN):   203.0.113.10
            VM IP (no VPN):    203.0.113.10
            """,
            stderr: "UNKNOWN: could not confirm TCP and UDP service on 127.0.0.1:53 for wildcard DNS sockets\n"
        )
        #expect(
            controller.firstActionableError(from: inconclusiveWithIPs)
                == "UNKNOWN: could not confirm TCP and UDP service on 127.0.0.1:53 for wildcard DNS sockets"
        )

        let notReadyWithIPs = ProcessResult(
            exitCode: 5,
            stdout: "VPN exit IP:       198.51.100.20\nVM IP (no VPN):    203.0.113.10\n",
            stderr: "NOT READY: qBittorrent is parked on lo while the tunnel reconnects\n"
        )
        #expect(
            controller.firstActionableError(from: notReadyWithIPs)
                == "NOT READY: qBittorrent is parked on lo while the tunnel reconnects"
        )

        // Severity precedence: LEAK outranks FAIL, which outranks UNKNOWN.
        let leakAfterUnknown = ProcessResult(
            exitCode: 3,
            stdout: "",
            stderr: "UNKNOWN: transient probe hiccup\nFAIL: policy mismatch\nLEAK: VPN exit equals host\n"
        )
        #expect(controller.firstActionableError(from: leakAfterUnknown) == "LEAK: VPN exit equals host")

        // Without any verdict line, never expose informational or SHOW_IPS lines as errors.
        let ipsOnly = ProcessResult(
            exitCode: 2,
            stdout: "PASS: ok\nMac IP (no VPN): 203.0.113.10\nVM IP (no VPN): 203.0.113.10\n",
            stderr: ""
        )
        #expect(controller.firstActionableError(from: ipsOnly) == "Operation failed (exit 2)")

        // Plain unprefixed stderr errors still surface cleanly.
        let plainError = ProcessResult(exitCode: 1, stdout: "", stderr: "docker: permission denied\n")
        #expect(controller.firstActionableError(from: plainError) == "docker: permission denied")
    }

    @Test("AppController keeps monotonic liveLogEntries IDs when trimming liveLogLines past 250")
    @MainActor
    func appControllerLogStartIDAdvancesOnTrim() {
        let controller = AppController.makePreview()
        for i in 0..<260 {
            controller.appendLog("line \(i)")
        }
        controller.flushPendingLogLines()
        #expect(controller.liveLogLines.count == 250)
        #expect(controller.logStartID == 10)
        #expect(controller.liveLogLines.first == "line 10")
        #expect(controller.liveLogLines.last == "line 259")
        #expect(controller.liveLogEntries.count == 250)
        #expect(controller.liveLogEntries.first == LiveLogEntry(id: 10, text: "line 10"))
        #expect(controller.liveLogEntries.last == LiveLogEntry(id: 259, text: "line 259"))

        // Appending one more line preserves the ID of every surviving row.
        let prevLast = controller.liveLogEntries.last
        controller.appendLog("line 260")
        controller.flushPendingLogLines()
        #expect(controller.liveLogEntries.count == 250)
        #expect(controller.liveLogEntries.first == LiveLogEntry(id: 11, text: "line 11"))
        #expect(controller.liveLogEntries[248] == prevLast)
        #expect(controller.liveLogEntries.last == LiveLogEntry(id: 260, text: "line 260"))

        controller.clearLiveLogs()
        #expect(controller.liveLogLines.isEmpty)
        #expect(controller.liveLogEntries.isEmpty)
        #expect(controller.logStartID == 0)
    }

    @Test("Dismissable activity notices auto-clear and reset their timer on replacement")
    @MainActor
    func activityNoticesAutoDismiss() async {
        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("gluetun-notice-\(UUID().uuidString)")
        let manager = TorrentManager(
            stateDir: tempDir,
            services: .preview,
            noticeAutoDismissNanoseconds: 250_000_000
        )
        defer { manager.shutdown() }
        manager.noticeMessage = "Added Linux ISO."
        try? await Task.sleep(nanoseconds: 40_000_000)
        #expect(manager.noticeMessage == "Added Linux ISO.")

        // Replacing resets the timer so the newer notice stays visible longer.
        manager.noticeMessage = "Copied magnet link."
        try? await Task.sleep(nanoseconds: 40_000_000)
        #expect(manager.noticeMessage == "Copied magnet link.")

        await waitUntil { manager.noticeMessage == nil }
        #expect(manager.noticeMessage == nil)

        let controller = AppController(
            services: .preview,
            noticeAutoDismissNanoseconds: 120_000_000
        )
        defer { controller.shutdown() }
        controller.quickSwitchNotice = "Reconnected — Proton selected the same exit IP."
        #expect(controller.quickSwitchNotice != nil)
        await waitUntil { controller.quickSwitchNotice == nil }
        #expect(controller.quickSwitchNotice == nil)
    }
}
