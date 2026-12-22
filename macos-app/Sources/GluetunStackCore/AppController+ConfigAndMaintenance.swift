import Foundation

public extension AppController {
    // MARK: - Country Pool & Quick Switch State

    func isFavoriteCountry(_ name: String) -> Bool {
        favoriteCountries.contains(name)
    }

    func toggleFavoriteCountry(_ name: String) {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if let idx = favoriteCountries.firstIndex(of: trimmed) {
            favoriteCountries.remove(at: idx)
        } else {
            favoriteCountries.append(trimmed)
        }
    }

    func recordRecentCountry(_ name: String) {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        var updated = recentCountries.filter { $0 != trimmed }
        updated.insert(trimmed, at: 0)
        recentCountries = Array(updated.prefix(4))
    }

    func rememberCustomPoolIfNeeded(currentSelection: [String], defaults: [String]) {
        let cleaned = Self.deduplicatedCountries(currentSelection)
        guard cleaned.count > 1, Set(cleaned) != Set(defaults) else { return }
        savedCountryPool = cleaned
    }

    var effectiveSelectedCountries: [String] {
        if let selected = countryCatalog?.selected, !selected.isEmpty {
            return selected
        }
        let raw = configSnapshot?.value(for: .serverCountries)
            ?? status.config.serverCountries
            ?? ""
        return Self.deduplicatedCountries(
            raw.split(separator: ",").map(String.init)
        )
    }

    var effectiveVpnMode: VpnModeOption {
        let raw = status.vpn.mode
            ?? configSnapshot?.value(for: .vpnMode)
            ?? status.config.vpnMode
            ?? VpnModeOption.portForwarding.rawValue
        return VpnModeOption(rawValue: raw) ?? .portForwarding
    }

    var hasDistinctSavedPool: Bool {
        savedCountryPool.count > 1
            && Set(savedCountryPool) != Set(countryCatalog?.defaults ?? [])
    }

    var currentCountrySummaryLabel: String {
        let selected = effectiveSelectedCountries
        if selected.count == 1 {
            return selected[0]
        }
        if selected.isEmpty {
            return "Select Country"
        }
        let selectedSet = Set(selected)
        if let defaults = countryCatalog?.defaults,
           !defaults.isEmpty,
           selectedSet == Set(defaults) {
            return "Privacy Defaults"
        }
        if savedCountryPool.count > 1, selectedSet == Set(savedCountryPool) {
            return "Saved Pool (\(selected.count))"
        }
        return "\(selected.count) Countries"
    }

    static func resolveCountriesForModeSwitch(
        currentSelection: [String],
        targetCatalog: CountryCatalogResponse
    ) -> (countries: [String], fellBackToDefaults: Bool, dropped: [String]) {
        let offered = Set(targetCatalog.countries.map(\.name))
        guard !offered.isEmpty else {
            return (currentSelection, false, [])
        }
        let compatible = currentSelection.filter { offered.contains($0) }
        let dropped = currentSelection.filter { !offered.contains($0) }
        if compatible.isEmpty {
            return (targetCatalog.defaults, true, currentSelection)
        }
        return (compatible, false, dropped)
    }

    // MARK: - Typed Config Client

    func updateConfig(_ update: StackConfigUpdate) async -> ConfigSetResult? {
        guard !update.isEmpty else { return nil }
        return await updateConfig(arguments: update.cliArguments())
    }

    func updateConfig(arguments: [String]) async -> ConfigSetResult? {
        guard canMutateStack else { return nil }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(
                arguments: ["config", "set"] + arguments + ["--json"],
                streamStdout: false
            )
            if res.exitCode == 0,
               let decoded: ConfigSetResult = await Self.decodeJSONOffMain(
                   ConfigSetResult.self, from: res.stdout
               ) {
                if decoded.requiresRestart && status.state.isActiveOrTransitioning {
                    pendingRestartToApply = true
                }
                invalidateMetadataCaches()
                await refreshConfig(force: true)
                await refreshStatus(probe: false)
                await loadCountries(forMode: configSnapshot?.value(for: .vpnMode), force: true)
                return decoded
            }
            lastErrorMessage = firstActionableError(from: res)
            return nil
        } catch {
            lastErrorMessage = error.localizedDescription
            return nil
        }
    }

    func resetConfig(_ keys: [StackConfigKey]) async -> Bool {
        await resetConfig(keys: keys.map(\.rawValue))
    }

    func resetConfig(keys: [String]) async -> Bool {
        guard canMutateStack, !keys.isEmpty else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(
                arguments: ["config", "reset"] + keys + ["--json"],
                streamStdout: false
            )
            if res.exitCode == 0 {
                if status.state.isActiveOrTransitioning {
                    pendingRestartToApply = true
                }
                invalidateMetadataCaches()
                await refreshConfig(force: true)
                await refreshStatus(probe: false)
                await loadCountries(forMode: configSnapshot?.value(for: .vpnMode), force: true)
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    // MARK: - Secrets, Hooks, Runtimes & Maintenance

    func inspectWireguardConf(
        confPath: String, vpnMode: String? = nil
    ) async -> WireGuardPreflightReport? {
        var args = ["wireguard-key", "inspect", "--wg-conf", confPath]
        if let vpnMode, !vpnMode.isEmpty {
            args.append(contentsOf: ["--vpn-mode", vpnMode])
        }
        args.append("--json")
        do {
            let res = try await runner.run(arguments: args, streamStdout: false)
            guard res.exitCode == 0 else { return nil }
            return await Self.decodeJSONOffMain(WireGuardPreflightReport.self, from: res.stdout)
        } catch {
            return nil
        }
    }

    /// The address often contains a token, so it goes through stdin: any process of
    /// this user can read another's arguments.
    func saveCompletionWebhookURL(_ url: String) async -> Bool {
        await changeCompletionSecret(["--complete-webhook-url-stdin"], stdinText: url + "\n")
    }

    func clearCompletionWebhookURL() async -> Bool {
        await changeCompletionSecret(["--clear-complete-webhook-url"], stdinText: nil)
    }

    /// The command may carry a token too, so it takes the same way as the address.
    func saveCompletionCommand(_ command: String) async -> Bool {
        await changeCompletionSecret(["--complete-command-stdin"], stdinText: command + "\n")
    }

    /// `MONITOR_ALERT_COMMAND` may carry a webhook URL or bearer token, so it travels on stdin.
    func saveMonitorAlertCommand(_ command: String) async -> Bool {
        await changeCompletionSecret(["--monitor-alert-command-stdin"], stdinText: command + "\n")
    }

    /// One secret per call: each `-stdin` flag reads the whole input.
    private func changeCompletionSecret(_ flags: [String], stdinText: String?) async -> Bool {
        guard canMutateStack else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }
        do {
            let res = try await runner.run(
                arguments: ["config", "set"] + flags + ["--json"],
                stdinText: stdinText,
                streamStdout: false
            )
            if res.exitCode == 0 {
                invalidateMetadataCaches()
                await refreshStatus(probe: false)
                await refreshConfig(force: true)
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func testCompletionHooks() async -> (ok: Bool, message: String) {
        do {
            let res = try await runner.run(
                arguments: ["torrent", "test-hooks", "--json"],
                streamStdout: false
            )
            if res.exitCode == 0 {
                return (true, "Completion hook test succeeded.")
            }
            return (false, firstActionableError(from: res))
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func dispatchTorrentCompletion(_ item: TorrentItem) async {
        var args = [
            "torrent", "dispatch-completion",
            "--hash", item.hash,
            "--name", item.name,
            "--size", String(max(0, item.size)),
            "--json",
        ]
        if let contentPath = item.contentPath, !contentPath.isEmpty {
            args.append(contentsOf: ["--content-path", contentPath])
        }
        if !item.savePath.isEmpty {
            args.append(contentsOf: ["--save-path", item.savePath])
        }
        if !item.category.isEmpty {
            args.append(contentsOf: ["--category", item.category])
        }
        _ = try? await runner.run(arguments: args, streamStdout: false)
    }

    func replaceWireguardKey(confPath: String) async -> Bool {
        guard canMutateStack else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(
                arguments: ["wireguard-key", "--wg-conf", confPath, "--force", "--json"],
                streamStdout: false
            )
            if res.exitCode == 0 {
                await refreshStatus(probe: false)
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func selectRuntime(_ runtime: DetectedRuntime) async -> Bool {
        guard canMutateStack else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(
                arguments: ["runtime", "select"] + runtime.cliFlags + ["--json"],
                streamStdout: false
            )
            if res.exitCode == 0 {
                invalidateMetadataCaches()
                await detectRuntimes(force: true)
                await refreshStatus(probe: true)
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func refreshGeoIP() async -> Bool {
        guard busyOperation == nil else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(arguments: ["update-geoip"], timeoutSeconds: 180)
            if res.exitCode == 0 {
                invalidateMetadataCaches()
                await refreshConfig(force: true)
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func updateQbtPassword(_ newPassword: String) async -> Bool {
        guard canMutateStack else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let result = try await runner.run(
                arguments: ["qbt-password", "--password-stdin"],
                stdinText: newPassword + "\n"
            )
            if result.exitCode == 0 {
                self.torrents.notifyPasswordUpdated()
                await refreshStatus(probe: false)
                return true
            }
            lastErrorMessage = firstActionableError(from: result)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func setLaunchdInstalled(_ install: Bool) async {
        guard busyOperation == nil else { return }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        let action = install ? "install" : "uninstall"
        do {
            let res = try await runner.run(arguments: ["launchd", action])
            if res.exitCode != 0 {
                lastErrorMessage = firstActionableError(from: res)
            }
            await refreshLaunchdStatus(force: true)
        } catch {
            lastErrorMessage = error.localizedDescription
        }
    }

    func checkForUpdates(userInitiated: Bool = false) async {
        guard services.isLiveEnvironment, !isCheckingForUpdates else { return }
        if userInitiated {
            isCheckingForUpdates = true
            updateCheckStatus = "Checking…"
        }
        defer {
            if userInitiated {
                isCheckingForUpdates = false
            }
        }
        switch await updateChecker.checkLatestResult(currentVersion: status.codeVersion) {
        case let .updateAvailable(release):
            availableUpdate = release
            if userInitiated {
                updateCheckStatus = "Version \(release.version) is available."
            }
        case .upToDate:
            availableUpdate = nil
            if userInitiated {
                updateCheckStatus = "You’re up to date."
            }
        case let .unavailable(message):
            availableUpdate = nil
            if userInitiated {
                updateCheckStatus = message
            }
        }
    }

    // MARK: - Clipboard, Workspace & Diagnostics

    @discardableResult
    func copyExitIP(writeToPasteboard: ((String) -> Void)? = nil) -> Bool {
        guard let ip = status.vpn.exitIp?.trimmingCharacters(in: .whitespacesAndNewlines),
              !ip.isEmpty else {
            return false
        }
        if let writeToPasteboard {
            writeToPasteboard(ip)
        } else {
            services.clipboard.copyString(ip)
        }
        return true
    }

    func openDockerDesktop() {
        let appURL = URL(fileURLWithPath: "/Applications/Docker.app")
        if FileManager.default.fileExists(atPath: appURL.path) {
            services.workspace.openApplication(at: appURL)
        } else if let download = URL(string: "https://www.docker.com/products/docker-desktop/") {
            services.workspace.openURL(download)
        }
    }

    func openWebUI() {
        guard status.profile == .full,
              let url = status.webui.validatedLoopbackURL else {
            return
        }
        services.workspace.openURL(url)
    }

    func copyProxyURL() async -> Bool {
        await copyProxyCommandOutput(arguments: ["proxy", "url"])
    }

    func copySocks5ProxyURL() async -> Bool {
        guard status.proxy.socks5Enabled else { return false }
        return await copyProxyCommandOutput(arguments: ["proxy", "url", "--socks5"])
    }

    func copyProxyShellExport() async -> Bool {
        await copyProxyCommandOutput(arguments: ["proxy", "env"])
    }

    private func copyProxyCommandOutput(arguments: [String]) async -> Bool {
        guard services.isLiveEnvironment, status.proxy.enabled else { return false }
        lastErrorMessage = nil
        do {
            let res = try await runner.run(arguments: arguments, streamStdout: false)
            if res.exitCode == 0 {
                let text = res.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
                if !text.isEmpty {
                    services.clipboard.copySecret(text)
                    return true
                }
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func rotateProxyCredentials() async -> Bool {
        guard canMutateStack else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(
                arguments: ["proxy", "rotate-credentials", "--json"],
                streamStdout: false
            )
            if res.exitCode == 0 {
                await refreshStatus(probe: false)
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func exportDiagnostics(to destinationURL: URL, includeCheck: Bool = false) async -> Bool {
        guard busyOperation == nil else { return false }
        busyOperation = .exportingDiagnostics
        lastErrorMessage = nil
        defer { busyOperation = nil }

        var args = ["diagnose", "--output", destinationURL.path]
        if includeCheck {
            args.append("--check")
        }
        do {
            let res = try await runner.run(
                arguments: args,
                timeoutSeconds: includeCheck ? 180 : 60
            )
            if res.exitCode == 0 {
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func copyDiagnosticsToClipboard(includeCheck: Bool = false) async -> Bool {
        guard busyOperation == nil else { return false }
        busyOperation = .exportingDiagnostics
        lastErrorMessage = nil
        defer { busyOperation = nil }

        var args = ["diagnose"]
        if includeCheck {
            args.append("--check")
        }
        do {
            let res = try await runner.run(
                arguments: args,
                timeoutSeconds: includeCheck ? 180 : 60,
                streamStdout: false
            )
            if res.exitCode == 0 && !res.stdout.isEmpty {
                services.clipboard.copyString(res.stdout)
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func openDataFolder() {
        try? FileManager.default.createDirectory(
            at: environment.stateDir, withIntermediateDirectories: true
        )
        services.workspace.openURL(environment.stateDir)
    }

    func openMonitorLog() {
        if FileManager.default.fileExists(atPath: environment.monitorLogPath.path) {
            services.workspace.openURL(environment.monitorLogPath)
        } else {
            openDataFolder()
        }
    }

    func resumeDiskGuardPausedDownloads() async {
        let hashes = diskGuard.autoPausedHashes
        guard !hashes.isEmpty else { return }
        diskGuard.clearAutoPausedHashes()
        await torrents.resume(hashes: hashes)
    }
}
