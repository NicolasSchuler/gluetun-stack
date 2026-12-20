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
            defaults: defaults,
            previewMode: true
        )
        #expect(!controller.autoUpdateChecksEnabled)
        #expect(controller.menuBarIconStyle == .monochrome)
        #expect(env.childEnvironment()["SHOW_IPS"] == nil)
        #expect(env.childEnvironment(extra: ["SHOW_IPS": "1"])["SHOW_IPS"] == "1")

        controller.menuBarIconStyle = .colorized
        let reloaded = AppController(
            environment: env,
            defaults: defaults,
            previewMode: true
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
            defaults: defaults,
            previewMode: true,
            workspaceNotificationCenter: center,
            wakeRefreshDelayNanoseconds: 0
        )
        controller.installWakeObserver()
        #expect(controller.wakeEventCount == 0)

        center.post(name: NSWorkspace.didWakeNotification, object: nil)
        for _ in 0..<20 where controller.wakeEventCount == 0 {
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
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

        let controller = AppController(
            defaults: defaults,
            initialStatus: StackStatus(
                state: .running,
                vpn: VpnInfo(mode: "port-forwarding", exitIp: "185.159.157.42", country: "Switzerland", city: "Zurich")
            ),
            previewMode: true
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
        let defaultsList = ["Switzerland", "Iceland", "Norway"]
        controller.countryCatalog = CountryCatalogResponse(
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
}
