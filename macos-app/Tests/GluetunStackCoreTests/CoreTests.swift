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
}
