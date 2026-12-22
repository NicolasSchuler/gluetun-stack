import Foundation

public extension AppController {
    // MARK: - Lifecycle Operations

    func runSetup(
        runtime: DetectedRuntime,
        downloadsPath: String,
        wgConfPath: String,
        vpnMode: VpnModeOption,
        trackerMode: TrackerMode = .publicTrackers,
        qbtPassword: String,
        force: Bool = false
    ) async -> Bool {
        guard busyOperation == nil else { return false }
        busyOperation = .initializing
        lastErrorMessage = nil
        clearLiveLogs()
        defer {
            flushPendingLogLines()
            busyOperation = nil
        }

        var args = [
            "init",
            "--non-interactive",
            "--downloads", downloadsPath,
            "--wg-conf", wgConfPath,
            "--mode", vpnMode.rawValue,
            "--tracker-mode", trackerMode.rawValue,
        ]
        args.append(contentsOf: runtime.cliFlags)
        if force { args.append("--force") }
        let stdinText: String?
        if qbtPassword.isEmpty {
            args.append("--skip-qbt-password")
            stdinText = nil
        } else {
            args.append("--qbt-password-stdin")
            stdinText = qbtPassword + "\n"
        }

        do {
            let result = try await runner.run(arguments: args, stdinText: stdinText) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            if result.exitCode == 0 {
                _ = try? await runner.run(
                    arguments: ["runtime", "select"] + runtime.cliFlags + ["--json"],
                    streamStdout: false
                )
                pendingInitialRuntime = runtime
                showSetupWizardOverride = false
                invalidateMetadataCaches()
                async let r1: Void = detectRuntimes(force: true)
                async let r2: Void = refreshConfig(force: true)
                async let r3: Void = loadCountries(forMode: vpnMode.rawValue, force: true)
                async let r4: Void = refreshStatus(probe: true)
                _ = await (r1, r2, r3, r4)
                return true
            }
            lastErrorMessage = firstActionableError(from: result)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    func startStack(autoStartVM: Bool = false) async {
        guard canMutateStack else { return }
        guard !requiresEmergencyStop else {
            lastErrorMessage = "The VPN can’t start after an unconfirmed stop. \(StackStatus.leakStopUnconfirmedExplanation)"
            return
        }
        busyOperation = .starting
        killSwitchTest = nil
        lastErrorMessage = nil
        clearLiveLogs()
        startCancelled = false
        operationProgress.begin(
            operation: .starting,
            vpnMode: effectiveVpnMode,
            profile: status.profile
        )
        defer {
            flushPendingLogLines()
            startCancelled = false
            busyOperation = nil
        }

        var args = ["start"]
        if !status.configured.runtimeSaved, let initial = pendingInitialRuntime {
            args.append(contentsOf: initial.cliFlags)
        }
        let extraEnv: [String: String] = autoStartVM ? ["AUTO_START_VM": "1"] : [:]

        do {
            let result = try await runner.run(
                arguments: args,
                extraEnv: extraEnv,
                cancellable: true
            ) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            flushPendingLogLines()
            if result.exitCode != 0 {
                let combined = result.stderr + "\n" + result.stdout
                let cleanCancel = startCancelled
                    && [129, 130, 143].contains(result.exitCode)
                    && !combined.contains("LEAK:")
                    && !combined.contains("FAIL:")
                if cleanCancel {
                    appendLog("Startup cancelled; stack rolled back cleanly.")
                    flushPendingLogLines()
                    operationProgress.reset()
                } else {
                    lastErrorMessage = firstActionableError(from: result)
                    operationProgress.markFailed(errorMessage: lastErrorMessage)
                }
            } else {
                pendingInitialRuntime = nil
                pendingRestartToApply = false
                operationProgress.reset()
            }
            invalidateMetadataCaches()
            await refreshStatus(probe: true)
            await loadCountries(forMode: nil, force: true)
        } catch {
            lastErrorMessage = error.localizedDescription
            operationProgress.markFailed(errorMessage: lastErrorMessage)
        }
    }

    /// Stops the stack and verifies the teardown. `nil` gives qBittorrent the script's
    /// grace period. After an uncontained leak every stop is immediate, whoever asks.
    func stopStack(timeoutSeconds: Int? = nil) async {
        guard canStopStack else { return }
        let timeoutSeconds = requiresEmergencyStop ? 0 : timeoutSeconds
        busyOperation = .stopping
        lastErrorMessage = nil
        clearLiveLogs()
        defer {
            flushPendingLogLines()
            busyOperation = nil
        }

        var args = ["stop"]
        if let timeoutSeconds {
            args.append(contentsOf: ["--timeout", String(timeoutSeconds)])
        }

        do {
            let result = try await runner.run(
                arguments: args,
                cancellable: false,
                timeoutSeconds: StackProcessRunner.defaultLifecycleTimeoutSeconds
            ) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            if result.exitCode != 0 && result.exitCode != 2 {
                lastErrorMessage = firstActionableError(from: result)
            }
            await refreshStatus(probe: true)
            if !status.mayHaveRunningContainers {
                killSwitchTest = nil
                torrents.setUncontainedLeak(false)
            }
        } catch {
            lastErrorMessage = error.localizedDescription
        }
    }

    func restartStack() async {
        await stopStack()
        guard lastErrorMessage == nil, !status.mayHaveRunningContainers else { return }
        await startStack()
    }

    @discardableResult
    func reconnectStack(
        mode: VpnModeOption? = nil,
        countries: [String]? = nil,
        trackerMode: TrackerMode? = nil,
        detail: String? = nil
    ) async -> ReconnectResult? {
        guard canMutateStack, status.state.isActiveOrTransitioning else { return nil }
        busyOperation = .reconnecting(detail: detail)
        killSwitchTest = nil
        lastErrorMessage = nil
        quickSwitchNotice = nil
        clearLiveLogs()
        startCancelled = false
        operationProgress.begin(
            operation: .reconnecting(detail: detail),
            vpnMode: mode ?? effectiveVpnMode,
            profile: status.profile
        )
        defer {
            flushPendingLogLines()
            startCancelled = false
            busyOperation = nil
        }

        var args = ["reconnect", "--json"]
        if let mode {
            args.append(contentsOf: ["--mode", mode.rawValue])
        }
        if let countries, !countries.isEmpty {
            args.append(contentsOf: ["--countries", countries.joined(separator: ",")])
        }
        if let trackerMode {
            args.append(contentsOf: ["--tracker-mode", trackerMode.rawValue])
        }

        do {
            let result = try await runner.run(
                arguments: args,
                cancellable: true,
                streamStdout: false
            ) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            flushPendingLogLines()
            let decoded: ReconnectResult? = await Self.decodeJSONOffMain(
                ReconnectResult.self, from: result.stdout
            )
            let cleanCancel = startCancelled
                || decoded?.cancelled == true
                || [129, 130, 143].contains(result.exitCode)
            if cleanCancel {
                operationProgress.reset()
                if decoded?.revertedConfig == true {
                    quickSwitchNotice = "Reconnect cancelled; previous VPN settings restored."
                } else {
                    quickSwitchNotice = "Reconnect cancelled; stack is safely stopped."
                }
            } else if result.exitCode == 0, let decoded, decoded.status == "reconnected" {
                pendingRestartToApply = false
                operationProgress.reset()
                if decoded.ipChanged == false {
                    quickSwitchNotice = "Reconnected — Proton selected the same exit IP."
                }
            } else {
                var errText = decoded?.error ?? firstActionableError(from: result)
                if decoded?.revertedConfig == true {
                    errText += " Previous VPN settings were restored."
                }
                lastErrorMessage = errText
                operationProgress.markFailed(errorMessage: lastErrorMessage)
            }
            invalidateMetadataCaches()
            async let s1: Void = refreshStatus(probe: true)
            async let s2: Void = refreshConfig(force: true)
            async let s3: Void = loadCountries(forMode: nil, force: true)
            _ = await (s1, s2, s3)
            return decoded
        } catch {
            lastErrorMessage = error.localizedDescription
            operationProgress.markFailed(errorMessage: lastErrorMessage)
            return nil
        }
    }

    @discardableResult
    func switchTrackerMode(to mode: TrackerMode) async -> Bool {
        guard canMutateStack else { return false }
        if status.state.isActiveOrTransitioning {
            guard let res = await reconnectStack(
                trackerMode: mode,
                detail: "Switching to \(mode.title)…"
            ) else {
                return false
            }
            return res.status == "reconnected"
        }
        return await updateConfig(StackConfigUpdate([(.trackerMode, mode.rawValue)])) != nil
    }

    func quickSelectCountries(_ countries: [String], label: String? = nil) async {
        let cleaned = Self.deduplicatedCountries(countries)
        guard !cleaned.isEmpty, canMutateStack else { return }
        rememberCustomPoolIfNeeded(
            currentSelection: effectiveSelectedCountries,
            defaults: countryCatalog?.defaults ?? []
        )
        if cleaned.count == 1 {
            recordRecentCountry(cleaned[0])
        }
        let display = label ?? (cleaned.count == 1 ? cleaned[0] : "\(cleaned.count) countries")
        if status.state.isActiveOrTransitioning {
            await reconnectStack(
                countries: cleaned,
                detail: "Switching to \(display)…"
            )
        } else {
            _ = await updateConfig(
                StackConfigUpdate([(.serverCountries, cleaned.joined(separator: ","))])
            )
        }
    }

    func quickSelectMode(_ targetMode: VpnModeOption) async {
        guard canMutateStack else { return }
        if status.profile == .vpnOnly && targetMode == .portForwarding {
            lastErrorMessage = "Port Forwarding is unavailable in VPN Only profile."
            return
        }
        guard targetMode != effectiveVpnMode else { return }
        let currentSelection = effectiveSelectedCountries
        rememberCustomPoolIfNeeded(
            currentSelection: currentSelection,
            defaults: countryCatalog?.defaults ?? []
        )

        var targetCatalog = countryCatalog
        if services.isLiveEnvironment {
            if let res = try? await runner.run(
                arguments: ["countries", "--json", "--mode", targetMode.rawValue],
                streamStdout: false
            ),
               res.exitCode == 0,
               let decoded: CountryCatalogResponse = await Self.decodeJSONOffMain(
                   CountryCatalogResponse.self, from: res.stdout
               ) {
                targetCatalog = decoded
            }
        }

        let resolved: (countries: [String], fellBackToDefaults: Bool, dropped: [String])
        if let targetCatalog {
            resolved = Self.resolveCountriesForModeSwitch(
                currentSelection: currentSelection,
                targetCatalog: targetCatalog
            )
        } else {
            resolved = (currentSelection, false, [])
        }

        let switchSucceeded: Bool
        if status.state.isActiveOrTransitioning {
            let result = await reconnectStack(
                mode: targetMode,
                countries: resolved.countries.isEmpty ? nil : resolved.countries,
                detail: "Switching to \(targetMode.shortTitle)…"
            )
            switchSucceeded = result?.status == "reconnected"
        } else {
            var update = StackConfigUpdate([(.vpnMode, targetMode.rawValue)])
            if !resolved.countries.isEmpty {
                update.set(.serverCountries, resolved.countries.joined(separator: ","))
            }
            switchSucceeded = await updateConfig(update) != nil
        }
        if switchSucceeded && resolved.fellBackToDefaults {
            quickSwitchNotice = "Switched to \(targetMode.shortTitle) using Privacy Defaults (previous selection unsupported)."
        }
    }

    func checkConnection() async {
        guard busyOperation == nil else { return }
        busyOperation = .checking
        lastErrorMessage = nil
        clearLiveLogs()
        defer {
            flushPendingLogLines()
            busyOperation = nil
        }

        let extraEnv: [String: String] = showHostIPsInManualChecks ? ["SHOW_IPS": "1"] : [:]
        do {
            let result = try await runner.run(
                arguments: ["check"],
                extraEnv: extraEnv,
                timeoutSeconds: 180
            ) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            if result.exitCode != 0 {
                lastErrorMessage = firstActionableError(from: result)
            }
            await refreshStatus(probe: true)
        } catch {
            lastErrorMessage = error.localizedDescription
        }
    }

    func cancelActiveOperation() {
        if busyOperation == .starting {
            startCancelled = true
        } else if case .reconnecting = busyOperation {
            startCancelled = true
        }
        appendLog("Sending SIGTERM for safe rollback…")
        flushPendingLogLines()
        runner.cancelActive()
    }

    func upgradeImages(pullOnly: Bool = false) async -> ImageUpgradeResult? {
        guard canMutateStack else { return nil }
        busyOperation = .upgradingImages
        lastErrorMessage = nil
        clearLiveLogs()
        if !pullOnly {
            operationProgress.begin(
                operation: .upgradingImages,
                vpnMode: effectiveVpnMode,
                profile: status.profile
            )
        }
        defer {
            flushPendingLogLines()
            busyOperation = nil
        }

        var args = ["upgrade-images", "--json"]
        if pullOnly {
            args.append("--pull-only")
        }
        do {
            let res = try await runner.run(
                arguments: args,
                cancellable: false,
                timeoutSeconds: StackProcessRunner.defaultLifecycleTimeoutSeconds,
                streamStdout: false
            ) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            flushPendingLogLines()
            let decoded: ImageUpgradeResult? = await Self.decodeJSONOffMain(
                ImageUpgradeResult.self, from: res.stdout
            )
            if let decoded {
                if decoded.status == "rolled_back" {
                    let summary = decoded.failure?.summary ?? "Post-upgrade verification failed."
                    lastErrorMessage = "\(summary) Rolled back to previous verified images."
                    operationProgress.markFailed(errorMessage: lastErrorMessage)
                } else if decoded.status == "failed" || res.exitCode != 0 {
                    lastErrorMessage = decoded.failure?.summary ?? firstActionableError(from: res)
                    operationProgress.markFailed(errorMessage: lastErrorMessage)
                } else {
                    operationProgress.reset()
                }
            } else if res.exitCode != 0 {
                lastErrorMessage = firstActionableError(from: res)
                operationProgress.markFailed(errorMessage: lastErrorMessage)
            } else {
                operationProgress.reset()
            }
            invalidateMetadataCaches()
            await refreshStatus(probe: true)
            await refreshConfig(force: true)
            return decoded
        } catch {
            lastErrorMessage = error.localizedDescription
            operationProgress.markFailed(errorMessage: lastErrorMessage)
            return nil
        }
    }
}
