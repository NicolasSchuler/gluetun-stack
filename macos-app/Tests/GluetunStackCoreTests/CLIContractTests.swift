import Darwin
import Foundation
import Testing
@testable import GluetunStackCore

/// Real-process CLI <-> Swift JSON contract suite.
///
/// Runs the actual `gluetun-stack` shell/Python entry point in an isolated
/// temporary `GLUETUN_STACK_HOME` (zero container VM or VPN required) and
/// decodes live stdout directly into Swift domain models so schema drift is
/// caught immediately in CI.
@Suite("CLIContract")
struct CLIContractTests {
    private static func locateRepoRoot() -> URL {
        // .../macos-app/Tests/GluetunStackCoreTests/CLIContractTests.swift -> repo root
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
    }

    private func makeIsolatedHome() throws -> (stateDir: URL, downloadsDir: URL, wgConfPath: URL) {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent(
            "gluetun-cli-contract-\(UUID().uuidString)"
        )
        let stateDir = root.appendingPathComponent("state")
        let downloadsDir = root.appendingPathComponent("downloads")
        let secretsDir = stateDir.appendingPathComponent("secrets")
        try fm.createDirectory(at: secretsDir, withIntermediateDirectories: true)
        try fm.createDirectory(at: downloadsDir, withIntermediateDirectories: true)
        chmod(secretsDir.path, 0o700)

        // Valid 44-char base64 dummy WireGuard key (32 bytes of 0x42).
        let dummyKey = Data(repeating: 0x42, count: 32).base64EncodedString()
        let keyURL = secretsDir.appendingPathComponent("wireguard_private_key")
        try Data((dummyKey + "\n").utf8).write(to: keyURL)
        chmod(keyURL.path, 0o600)

        let envContent = """
        DOWNLOADS_PATH=\(downloadsDir.path)
        TZ=Europe/Berlin
        STACK_PROFILE=full
        TRACKER_MODE=public
        VPN_MODE=port-forwarding
        SERVER_COUNTRIES=Switzerland,Iceland
        SERVER_CITIES=Zurich
        SERVER_HOSTNAMES=ch-01.protonvpn.net
        WIREGUARD_MTU=1380
        QBT_UNFORWARDED_PORT=6881
        AUTO_START_VM=0
        VPN_PROXY_ENABLED=1
        VPN_PROXY_PORT=8888
        VPN_SOCKS5_ENABLED=1
        VPN_SOCKS5_PORT=1080
        DNS_UPSTREAM_RESOLVERS=quad9,libredns
        DNS_BLOCK_ADS=on
        DNS_BLOCK_SURVEILLANCE=on
        TORRENT_COMPLETE_FINDER_TAG=Green
        TORRENT_COMPLETE_WEBHOOK_ENABLED=0
        TORRENT_COMPLETE_WEBHOOK_FORMAT=ntfy
        TORRENT_COMPLETE_WEBHOOK_VIA_PROXY=1
        TORRENT_COMPLETE_TIMEOUT_SECONDS=30
        """
        let envURL = stateDir.appendingPathComponent(".env")
        try Data((envContent + "\n").utf8).write(to: envURL)
        chmod(envURL.path, 0o600)

        let wgConf = """
        [Interface]
        # Key for contract test
        # Bouncing = 0
        # NetShield = 1
        # Moderate NAT = off
        # NAT-PMP (Port Forwarding) = on
        # VPN Accelerator = on
        PrivateKey = \(dummyKey)
        Address = 10.2.0.2/32
        DNS = 10.2.0.1

        [Peer]
        PublicKey = \(Data(repeating: 0x24, count: 32).base64EncodedString())
        AllowedIPs = 0.0.0.0/0
        Endpoint = 198.51.100.1:51820
        """
        let wgConfURL = root.appendingPathComponent("sample-proton-wg.conf")
        try Data(wgConf.utf8).write(to: wgConfURL)
        return (stateDir, downloadsDir, wgConfURL)
    }

    @Test("Real gluetun-stack JSON outputs decode cleanly into all Swift Core contracts")
    func realCLICommandsMatchSwiftModels() async throws {
        let repoRoot = Self.locateRepoRoot()
        let cliPath = repoRoot.appendingPathComponent("gluetun-stack")
        #expect(FileManager.default.isExecutableFile(atPath: cliPath.path))

        let (stateDir, downloadsDir, wgConfURL) = try makeIsolatedHome()
        let rootDir = stateDir.deletingLastPathComponent()
        defer { try? FileManager.default.removeItem(at: rootDir) }

        let pythonExec = FileManager.default.isExecutableFile(atPath: "/opt/homebrew/bin/python3")
            ? "/opt/homebrew/bin/python3"
            : "/usr/bin/python3"
        let env = StackEnvironment(
            codeDir: repoRoot,
            stateDir: stateDir,
            pythonExecutable: pythonExec,
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: StackEnvironment.defaultRuntimePath(),
            isRunningFromDiskImageOrTranslocation: false
        )
        let runner = StackProcessRunner(environment: env)
        let decoder = JSONDecoder()

        // 1. status --json (offline, probe=false)
        let statusRes = try await runner.run(arguments: ["status", "--json"], streamStdout: false)
        #expect(statusRes.exitCode == 0)
        let status = try decoder.decode(StackStatus.self, from: Data(statusRes.stdout.utf8))
        #expect(status.schemaVersion == 1)
        #expect(status.state == .stopped)
        #expect(status.profile == .full)
        #expect(status.trackerMode == .publicTrackers)
        #expect(status.configured.env)
        #expect(status.configured.wireguardKey)
        #expect(status.config.downloadsPath == downloadsDir.path)
        #expect(status.config.tz == "Europe/Berlin")
        #expect(status.config.vpnMode == "port-forwarding")
        #expect(status.config.serverCountries == "Switzerland,Iceland")
        #expect(status.config.serverCities == "Zurich")
        #expect(status.config.serverHostnames == "ch-01.protonvpn.net")
        #expect(status.config.wireguardMtu == "1380")
        #expect(status.config.vpnProxyEnabled == "1")
        #expect(status.config.vpnProxyPort == "8888")
        #expect(status.config.vpnSocks5Enabled == "1")
        #expect(status.config.vpnSocks5Port == "1080")
        #expect(status.config.dnsUpstreamResolvers == "quad9,libredns")
        #expect(status.config.dnsBlockAds == "on")
        #expect(status.config.dnsBlockSurveillance == "on")
        #expect(status.proxy.enabled)
        #expect(status.proxy.socks5Enabled)
        #expect(status.proxy.socks5Port == 1080)
        #expect(status.completionHooks.finderTag == "Green")
        #expect(status.completionHooks.webhookViaProxy)

        // 2. config get --json
        let cfgGetRes = try await runner.run(arguments: ["config", "get", "--json"], streamStdout: false)
        #expect(cfgGetRes.exitCode == 0)
        let cfgSnap = try decoder.decode(ConfigSnapshot.self, from: Data(cfgGetRes.stdout.utf8))
        #expect(cfgSnap.schemaVersion == 1)
        #expect(cfgSnap.value(for: .dnsUpstreamResolvers) == "quad9,libredns")
        #expect(cfgSnap.value(for: .completeWebhookViaProxy) == "1")
        #expect(cfgSnap.requiresStop(for: .downloadsPath))
        #expect(!cfgSnap.requiresStop(for: .timezone))

        // 3. config set --json using typed StackConfigUpdate
        var update = StackConfigUpdate()
        update.set(.timezone, "UTC")
        update.setOnOff(.completeWebhookViaProxy, false)
        let cfgSetRes = try await runner.run(
            arguments: ["config", "set"] + update.cliArguments() + ["--json"],
            streamStdout: false
        )
        #expect(cfgSetRes.exitCode == 0)
        let cfgSet = try decoder.decode(ConfigSetResult.self, from: Data(cfgSetRes.stdout.utf8))
        #expect(cfgSet.schemaVersion == 1)
        #expect(cfgSet.updated.contains("TZ"))
        #expect(cfgSet.updated.contains("TORRENT_COMPLETE_WEBHOOK_VIA_PROXY"))

        // 4. countries --json
        let countriesRes = try await runner.run(arguments: ["countries", "--json"], streamStdout: false)
        #expect(countriesRes.exitCode == 0)
        let countries = try decoder.decode(
            CountryCatalogResponse.self, from: Data(countriesRes.stdout.utf8)
        )
        #expect(countries.schemaVersion == 1)
        #expect(countries.mode == "port-forwarding")
        #expect(!countries.defaults.isEmpty)

        // 5. wireguard-key inspect --json
        let wgRes = try await runner.run(
            arguments: [
                "wireguard-key", "inspect",
                "--wg-conf", wgConfURL.path,
                "--vpn-mode", "port-forwarding",
                "--json",
            ],
            streamStdout: false
        )
        #expect(wgRes.exitCode == 0)
        let wgPreflight = try decoder.decode(
            WireGuardPreflightReport.self, from: Data(wgRes.stdout.utf8)
        )
        #expect(wgPreflight.validPrivateKey)
        #expect(wgPreflight.metadata.isProtonConf)
        #expect(wgPreflight.metadata.natPmp == true)

        // 6. proxy status --json
        let proxyRes = try await runner.run(
            arguments: ["proxy", "status", "--json"],
            streamStdout: false
        )
        #expect(proxyRes.exitCode == 0)
        let proxyInfo = try decoder.decode(ProxyInfo.self, from: Data(proxyRes.stdout.utf8))
        #expect(proxyInfo.enabled)
        #expect(proxyInfo.port == 8888)
        #expect(proxyInfo.socks5Enabled)
        #expect(proxyInfo.socks5Port == 1080)

        // 7. diagnose --json (schema_version == 1 and zero raw secret leakage)
        let diagRes = try await runner.run(
            arguments: ["diagnose", "--json"],
            streamStdout: false
        )
        #expect(diagRes.exitCode == 0)
        let dummyKey = Data(repeating: 0x42, count: 32).base64EncodedString()
        #expect(!diagRes.stdout.contains(dummyKey))
        let diagObj = try JSONSerialization.jsonObject(with: Data(diagRes.stdout.utf8)) as? [String: Any]
        #expect((diagObj?["schema_version"] as? Int) == 1)

        // 8. launchd status --json
        let launchdRes = try await runner.run(
            arguments: ["launchd", "status", "--json"],
            streamStdout: false
        )
        #expect(launchdRes.exitCode == 0)
        let launchd = try decoder.decode(LaunchdStatus.self, from: Data(launchdRes.stdout.utf8))
        #expect(!launchd.label.isEmpty)
        #expect(!launchd.plistPath.isEmpty)
    }

    @Test("Recorded history decodes into entries the History window can show")
    func historyMatchesSwiftModels() async throws {
        let repoRoot = Self.locateRepoRoot()
        let (stateDir, _, _) = try makeIsolatedHome()
        defer { try? FileManager.default.removeItem(at: stateDir.deletingLastPathComponent()) }

        let monitorDir = stateDir.appendingPathComponent(".monitor")
        try FileManager.default.createDirectory(at: monitorDir, withIntermediateDirectories: true)
        chmod(monitorDir.path, 0o700)
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        let now = formatter.string(from: Date())
        let lines = """
        {"time":"\(now)","event":"start","exit":0,"prev":null}
        {"time":"\(now)","event":"check","exit":0,"trigger":"startup","checks":[["PASS","DNS is tunnelled"]],"prev":"x"}

        """
        let historyURL = monitorDir.appendingPathComponent("history-\(now.prefix(7)).jsonl")
        try Data(lines.utf8).write(to: historyURL)
        chmod(historyURL.path, 0o600)

        let runner = StackProcessRunner(environment: StackEnvironment(
            codeDir: repoRoot,
            stateDir: stateDir,
            pythonExecutable: FileManager.default.isExecutableFile(atPath: "/opt/homebrew/bin/python3")
                ? "/opt/homebrew/bin/python3" : "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: StackEnvironment.defaultRuntimePath(),
            isRunningFromDiskImageOrTranslocation: false
        ))
        let res = try await runner.run(arguments: ["history", "--days", "7", "--json"], streamStdout: false)
        #expect(res.exitCode == 0, "\(res.stderr)")
        let response = try JSONDecoder().decode(HistoryResponse.self, from: Data(res.stdout.utf8))
        let entries = HistoryEntry.entries(from: response.records)
        #expect(entries.map(\.title) == ["Connection verified", "VPN started and verified"])
        #expect(entries.first?.checks.first?.message == "DNS is tunnelled")
    }
}
