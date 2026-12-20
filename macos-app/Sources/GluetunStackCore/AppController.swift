import AppKit
import Foundation
import ServiceManagement
import UserNotifications

public enum BusyOperation: Equatable, Sendable {
    case starting
    case stopping
    case reconnecting(detail: String? = nil)
    case checking
    case initializing
    case updatingSettings
    case upgradingImages
    case exportingDiagnostics

    public var label: String {
        switch self {
        case .starting: return "Starting VPN & verifying kill switch…"
        case .stopping: return "Stopping stack & verifying teardown…"
        case let .reconnecting(detail): return detail ?? "Reconnecting & verifying new tunnel…"
        case .checking: return "Running live verification…"
        case .initializing: return "Saving configuration & running preflight…"
        case .updatingSettings: return "Applying setting…"
        case .upgradingImages: return "Updating container images & verifying…"
        case .exportingDiagnostics: return "Collecting redacted diagnostics…"
        }
    }
}

@MainActor
public final class AppController: ObservableObject {
    @Published public var status: StackStatus
    @Published public var busyOperation: BusyOperation?
    @Published public var liveLogLines: [String] = []
    @Published public var lastErrorMessage: String?
    @Published public var availableUpdate: UpdateRelease?
    @Published public var updateCheckStatus: String?
    @Published public var isCheckingForUpdates: Bool = false
    @Published public var detectedRuntimes: [DetectedRuntime] = []
    @Published public var configSnapshot: ConfigSnapshot?
    @Published public var countryCatalog: CountryCatalogResponse?
    @Published public var pendingRestartToApply: Bool = false
    @Published public var launchdStatus: LaunchdStatus?
    @Published public var openAppAtLogin: Bool = false
    @Published public var showHostIPsInManualChecks: Bool {
        didSet {
            defaults.set(showHostIPsInManualChecks, forKey: Self.showIPsKey)
        }
    }
    @Published public var autoUpdateChecksEnabled: Bool {
        didSet {
            defaults.set(autoUpdateChecksEnabled, forKey: Self.autoUpdateKey)
            if !autoUpdateChecksEnabled {
                availableUpdate = nil
            }
        }
    }
    @Published public var menuBarIconStyle: MenuBarIconStyle {
        didSet {
            defaults.set(menuBarIconStyle.rawValue, forKey: Self.menuBarIconStyleKey)
        }
    }
    @Published public var acknowledgedAlertId: Int {
        didSet {
            defaults.set(acknowledgedAlertId, forKey: Self.ackAlertKey)
        }
    }
    @Published public var pendingInitialRuntime: DetectedRuntime?
    @Published public var showSetupWizardOverride: Bool = false
    @Published public var favoriteCountries: [String] {
        didSet {
            defaults.set(favoriteCountries, forKey: Self.favoriteCountriesKey)
        }
    }
    @Published public var recentCountries: [String] {
        didSet {
            defaults.set(recentCountries, forKey: Self.recentCountriesKey)
        }
    }
    @Published public var savedCountryPool: [String] {
        didSet {
            defaults.set(savedCountryPool, forKey: Self.savedCountryPoolKey)
        }
    }
    @Published public var quickSwitchNotice: String?
    @Published public private(set) var wakeEventCount: Int = 0

    public let environment: StackEnvironment
    public let torrents: TorrentManager
    private let runner: StackProcessRunner
    private let updateChecker: UpdateChecker
    private let defaults: UserDefaults
    private let workspaceNotificationCenter: NotificationCenter
    private let wakeRefreshDelayNanoseconds: UInt64
    nonisolated(unsafe) private var wakeObserver: NSObjectProtocol?
    private var wakeRefreshTask: Task<Void, Never>?
    private var watcher: MonitorStatusWatcher?
    private var hasBootstrapped = false
    private var refreshInFlight = false
    private var lastNotifiedAlertId: Int = 0
    private var updateTimer: Timer?
    private var startCancelled = false
    private let previewMode: Bool

    private static let autoUpdateKey = "autoUpdateChecksEnabled"
    private static let menuBarIconStyleKey = "menuBarIconStyle"
    private static let ackAlertKey = "acknowledgedAlertId"
    private static let showIPsKey = "showHostIPsInManualChecks"
    private static let favoriteCountriesKey = "favoriteCountries"
    private static let recentCountriesKey = "recentCountries"
    private static let savedCountryPoolKey = "savedCountryPool"
    private static let maxRecentCountries = 4

    public init(
        environment: StackEnvironment = .resolve(),
        updateChecker: UpdateChecker = UpdateChecker(),
        defaults: UserDefaults = .standard,
        initialStatus: StackStatus? = nil,
        previewMode: Bool = false,
        workspaceNotificationCenter: NotificationCenter = NSWorkspace.shared.notificationCenter,
        wakeRefreshDelayNanoseconds: UInt64 = 2_000_000_000,
        torrentManager: TorrentManager? = nil
    ) {
        self.environment = environment
        self.runner = StackProcessRunner(environment: environment)
        self.updateChecker = updateChecker
        self.defaults = defaults
        self.workspaceNotificationCenter = workspaceNotificationCenter
        self.wakeRefreshDelayNanoseconds = wakeRefreshDelayNanoseconds
        self.previewMode = previewMode
        let resolvedStatus = initialStatus ?? StackStatus(
            codeDir: environment.codeDir.path,
            stateDir: environment.stateDir.path
        )
        self.status = resolvedStatus
        self.torrents = torrentManager ?? TorrentManager(
            stateDir: environment.stateDir,
            defaults: defaults,
            previewMode: previewMode
        )
        self.showHostIPsInManualChecks = defaults.bool(forKey: Self.showIPsKey)
        if defaults.object(forKey: Self.autoUpdateKey) == nil {
            self.autoUpdateChecksEnabled = false
        } else {
            self.autoUpdateChecksEnabled = defaults.bool(forKey: Self.autoUpdateKey)
        }
        if let rawStyle = defaults.string(forKey: Self.menuBarIconStyleKey),
           let parsedStyle = MenuBarIconStyle(rawValue: rawStyle) {
            self.menuBarIconStyle = parsedStyle
        } else {
            self.menuBarIconStyle = .monochrome
        }
        self.acknowledgedAlertId = defaults.integer(forKey: Self.ackAlertKey)
        self.favoriteCountries = Self.deduplicatedCountries(
            defaults.stringArray(forKey: Self.favoriteCountriesKey) ?? []
        )
        self.recentCountries = Array(
            Self.deduplicatedCountries(
                defaults.stringArray(forKey: Self.recentCountriesKey) ?? []
            ).prefix(Self.maxRecentCountries)
        )
        self.savedCountryPool = Self.deduplicatedCountries(
            defaults.stringArray(forKey: Self.savedCountryPoolKey) ?? []
        )
        self.lastNotifiedAlertId = self.acknowledgedAlertId
        if !previewMode {
            self.openAppAtLogin = (SMAppService.mainApp.status == .enabled)
        }
        self.torrents.onRequestStartVPN = { [weak self] in
            guard let self else { return }
            Task { @MainActor [weak self] in
                guard let self else { return }
                let shouldWake = self.status.runtime.available == false
                    && self.status.runtime.supportsAutoWake
                await self.startStack(autoStartVM: shouldWake)
            }
        }
        self.torrents.handleStackStatusChange(resolvedStatus)
    }

    deinit {
        if let observer = wakeObserver {
            workspaceNotificationCenter.removeObserver(observer)
        }
    }

    public func installWakeObserver() {
        guard wakeObserver == nil else { return }
        wakeObserver = workspaceNotificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification,
            object: nil,
            queue: nil
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.handleSystemWake()
            }
        }
    }

    public func handleSystemWake() {
        wakeEventCount += 1
        wakeRefreshTask?.cancel()
        wakeRefreshTask = Task { @MainActor [weak self] in
            guard let self else { return }
            if self.wakeRefreshDelayNanoseconds > 0 {
                try? await Task.sleep(nanoseconds: self.wakeRefreshDelayNanoseconds)
            }
            guard !Task.isCancelled else { return }
            await self.refreshStatus(probe: true)
            await self.detectRuntimes()
        }
    }

    public var shouldShowSetupWizard: Bool {
        showSetupWizardOverride || !status.configured.isReadyForDashboard
    }

    public var unacknowledgedAlert: AlertRecord? {
        guard let alert = status.lastAlert else { return nil }
        return alert.id > acknowledgedAlertId ? alert : nil
    }

    public var canMutateStack: Bool {
        busyOperation == nil
            && !status.lifecycleLock.active
            && !environment.isRunningFromDiskImageOrTranslocation
    }

    public func bootstrap() {
        guard !previewMode,
              !hasBootstrapped,
              !environment.isRunningFromDiskImageOrTranslocation else {
            return
        }
        hasBootstrapped = true
        installWakeObserver()
        requestNotificationPermissionIfBundled()
        let watcher = MonitorStatusWatcher(monitorDir: environment.monitorDir) { [weak self] in
            Task { @MainActor [weak self] in
                await self?.refreshStatus(probe: false)
            }
        }
        watcher.start()
        self.watcher = watcher

        Task {
            await refreshStatus(probe: true)
            await detectRuntimes()
            await refreshConfig()
            await loadCountries(forMode: nil)
            await refreshLaunchdStatus()
            if autoUpdateChecksEnabled && !shouldShowSetupWizard {
                await checkForUpdates()
            }
        }

        // Periodic update check (~12h plus random jitter) while the app stays open.
        let jitteredInterval = 12 * 3600 + Double.random(in: 0...1800)
        updateTimer = Timer.scheduledTimer(withTimeInterval: jitteredInterval, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.autoUpdateChecksEnabled, !self.shouldShowSetupWizard else { return }
                await self.checkForUpdates()
            }
        }
    }

    public func acknowledgeAlert() {
        if let alert = status.lastAlert {
            acknowledgedAlertId = alert.id
        }
    }

    public func refreshStatus(probe: Bool) async {
        guard !previewMode, !refreshInFlight else { return }
        refreshInFlight = true
        defer { refreshInFlight = false }

        var args = ["status", "--json"]
        if probe { args.append("--probe") }
        do {
            let result = try await runner.run(arguments: args)
            guard result.exitCode == 0,
                  let data = result.stdout.data(using: .utf8),
                  let decoded = try? JSONDecoder().decode(StackStatus.self, from: data) else {
                return
            }
            self.status = decoded
            self.torrents.handleStackStatusChange(decoded)
            if let alert = decoded.lastAlert, alert.id > lastNotifiedAlertId {
                lastNotifiedAlertId = alert.id
                postSystemNotification(for: alert)
            }
        } catch {
            // Leave existing status visible if CLI could not be spawned.
        }
    }

    public func detectRuntimes() async {
        guard !previewMode else { return }
        do {
            let res = try await runner.run(arguments: ["runtime", "list", "--json"])
            if res.exitCode == 0,
               let data = res.stdout.data(using: .utf8),
               let decoded = try? JSONDecoder().decode(RuntimeListResponse.self, from: data) {
                self.detectedRuntimes = decoded.runtimes
            }
        } catch {}
    }

    public func refreshConfig() async {
        guard !previewMode else { return }
        do {
            let res = try await runner.run(arguments: ["config", "get", "--json"])
            if res.exitCode == 0,
               let data = res.stdout.data(using: .utf8),
               let decoded = try? JSONDecoder().decode(ConfigSnapshot.self, from: data) {
                self.configSnapshot = decoded
            }
        } catch {}
    }

    public func loadCountries(forMode mode: String?) async {
        guard !previewMode else { return }
        var args = ["countries", "--json"]
        if let mode, !mode.isEmpty {
            args.append(contentsOf: ["--mode", mode])
        }
        do {
            let res = try await runner.run(arguments: args)
            if res.exitCode == 0,
               let data = res.stdout.data(using: .utf8),
               let decoded = try? JSONDecoder().decode(CountryCatalogResponse.self, from: data) {
                self.countryCatalog = decoded
                rememberCustomPoolIfNeeded(
                    currentSelection: decoded.selected,
                    defaults: decoded.defaults
                )
            }
        } catch {}
    }

    private static func deduplicatedCountries(_ list: [String]) -> [String] {
        var seen = Set<String>()
        var result: [String] = []
        for item in list {
            let trimmed = item.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty, seen.insert(trimmed).inserted else { continue }
            result.append(trimmed)
        }
        return result
    }

    public func isFavoriteCountry(_ name: String) -> Bool {
        favoriteCountries.contains(name)
    }

    public func toggleFavoriteCountry(_ name: String) {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if let idx = favoriteCountries.firstIndex(of: trimmed) {
            favoriteCountries.remove(at: idx)
        } else {
            favoriteCountries.append(trimmed)
        }
    }

    public func recordRecentCountry(_ name: String) {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        var updated = recentCountries.filter { $0 != trimmed }
        updated.insert(trimmed, at: 0)
        recentCountries = Array(updated.prefix(Self.maxRecentCountries))
    }

    public func rememberCustomPoolIfNeeded(currentSelection: [String], defaults: [String]) {
        let cleaned = Self.deduplicatedCountries(currentSelection)
        guard cleaned.count > 1, Set(cleaned) != Set(defaults) else { return }
        savedCountryPool = cleaned
    }

    public var effectiveSelectedCountries: [String] {
        if let selected = countryCatalog?.selected, !selected.isEmpty {
            return selected
        }
        let raw = configSnapshot?.value(for: "SERVER_COUNTRIES")
            ?? status.config.serverCountries
            ?? ""
        return Self.deduplicatedCountries(
            raw.split(separator: ",").map(String.init)
        )
    }

    public var effectiveVpnMode: VpnModeOption {
        let raw = status.vpn.mode
            ?? configSnapshot?.value(for: "VPN_MODE")
            ?? status.config.vpnMode
            ?? VpnModeOption.portForwarding.rawValue
        return VpnModeOption(rawValue: raw) ?? .portForwarding
    }

    public var hasDistinctSavedPool: Bool {
        savedCountryPool.count > 1
            && Set(savedCountryPool) != Set(countryCatalog?.defaults ?? [])
    }

    public var currentCountrySummaryLabel: String {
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
            return "Privacy Defaults (\(selected.count))"
        }
        if savedCountryPool.count > 1, selectedSet == Set(savedCountryPool) {
            return "Saved Pool (\(selected.count))"
        }
        return "\(selected.count) Countries"
    }

    public static func resolveCountriesForModeSwitch(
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

    @discardableResult
    public func copyExitIP(writeToPasteboard: ((String) -> Void)? = nil) -> Bool {
        guard let ip = status.vpn.exitIp?.trimmingCharacters(in: .whitespacesAndNewlines),
              !ip.isEmpty else {
            return false
        }
        if let writeToPasteboard {
            writeToPasteboard(ip)
        } else {
            let pasteboard = NSPasteboard.general
            pasteboard.clearContents()
            pasteboard.setString(ip, forType: .string)
        }
        return true
    }

    public func updateConfig(arguments: [String]) async -> ConfigSetResult? {
        guard canMutateStack else { return nil }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(arguments: ["config", "set"] + arguments + ["--json"])
            if res.exitCode == 0,
               let data = res.stdout.data(using: .utf8),
               let decoded = try? JSONDecoder().decode(ConfigSetResult.self, from: data) {
                if decoded.requiresRestart && status.state.isActiveOrTransitioning {
                    pendingRestartToApply = true
                }
                await refreshConfig()
                await refreshStatus(probe: false)
                await loadCountries(forMode: configSnapshot?.value(for: "VPN_MODE"))
                return decoded
            }
            lastErrorMessage = firstActionableError(from: res)
            return nil
        } catch {
            lastErrorMessage = error.localizedDescription
            return nil
        }
    }

    public func resetConfig(keys: [String]) async -> Bool {
        guard canMutateStack, !keys.isEmpty else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(arguments: ["config", "reset"] + keys + ["--json"])
            if res.exitCode == 0 {
                if status.state.isActiveOrTransitioning {
                    pendingRestartToApply = true
                }
                await refreshConfig()
                await refreshStatus(probe: false)
                await loadCountries(forMode: configSnapshot?.value(for: "VPN_MODE"))
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    public func replaceWireguardKey(confPath: String) async -> Bool {
        guard canMutateStack else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(
                arguments: ["wireguard-key", "--wg-conf", confPath, "--force", "--json"]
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

    public func selectRuntime(_ runtime: DetectedRuntime) async -> Bool {
        guard canMutateStack else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(
                arguments: ["runtime", "select"] + runtime.cliFlags + ["--json"]
            )
            if res.exitCode == 0 {
                await detectRuntimes()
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

    public func refreshGeoIP() async -> Bool {
        guard busyOperation == nil else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(arguments: ["update-geoip"])
            if res.exitCode == 0 {
                await refreshConfig()
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    public func openDockerDesktop() {
        let appURL = URL(fileURLWithPath: "/Applications/Docker.app")
        if FileManager.default.fileExists(atPath: appURL.path) {
            NSWorkspace.shared.openApplication(at: appURL, configuration: .init())
        } else if let download = URL(string: "https://www.docker.com/products/docker-desktop/") {
            NSWorkspace.shared.open(download)
        }
    }

    public func runSetup(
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
        liveLogLines = []
        defer { busyOperation = nil }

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
                // Persist the verified runtime choice so restarting the app before
                // the first Start VPN never loses the selected runtime.
                _ = try? await runner.run(
                    arguments: ["runtime", "select"] + runtime.cliFlags + ["--json"]
                )
                pendingInitialRuntime = runtime
                showSetupWizardOverride = false
                await detectRuntimes()
                await refreshConfig()
                await loadCountries(forMode: vpnMode.rawValue)
                await refreshStatus(probe: true)
                return true
            }
            lastErrorMessage = firstActionableError(from: result)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    public func startStack(autoStartVM: Bool = false) async {
        guard canMutateStack else { return }
        busyOperation = .starting
        lastErrorMessage = nil
        liveLogLines = []
        startCancelled = false
        defer {
            startCancelled = false
            busyOperation = nil
        }

        var args = ["start"]
        if !status.configured.runtimeSaved, let initial = pendingInitialRuntime {
            args.append(contentsOf: initial.cliFlags)
        }
        let extraEnv: [String: String] = autoStartVM ? ["AUTO_START_VM": "1"] : [:]

        do {
            let result = try await runner.run(arguments: args, extraEnv: extraEnv, cancellable: true) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            if result.exitCode != 0 {
                let combined = result.stderr + "\n" + result.stdout
                let cleanCancel = startCancelled
                    && [129, 130, 143].contains(result.exitCode)
                    && !combined.contains("LEAK:")
                    && !combined.contains("FAIL:")
                if cleanCancel {
                    appendLog("Startup cancelled; stack rolled back cleanly.")
                } else {
                    lastErrorMessage = firstActionableError(from: result)
                }
            } else {
                pendingInitialRuntime = nil
                pendingRestartToApply = false
            }
            await refreshStatus(probe: true)
            await loadCountries(forMode: nil)
        } catch {
            lastErrorMessage = error.localizedDescription
        }
    }

    public func stopStack(timeoutSeconds: Int? = nil) async {
        guard canMutateStack else { return }
        busyOperation = .stopping
        lastErrorMessage = nil
        liveLogLines = []
        defer { busyOperation = nil }

        var args = ["stop"]
        if let timeoutSeconds {
            args.append(contentsOf: ["--timeout", String(timeoutSeconds)])
        }

        do {
            let result = try await runner.run(arguments: args, cancellable: false) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            if result.exitCode != 0 && result.exitCode != 2 {
                lastErrorMessage = firstActionableError(from: result)
            }
            await refreshStatus(probe: true)
        } catch {
            lastErrorMessage = error.localizedDescription
        }
    }

    public func restartStack() async {
        await stopStack()
        guard lastErrorMessage == nil, !status.state.isActiveOrTransitioning else { return }
        await startStack()
    }

    @discardableResult
    public func reconnectStack(
        mode: VpnModeOption? = nil,
        countries: [String]? = nil,
        trackerMode: TrackerMode? = nil,
        detail: String? = nil
    ) async -> ReconnectResult? {
        guard canMutateStack, status.state.isActiveOrTransitioning else { return nil }
        busyOperation = .reconnecting(detail: detail)
        lastErrorMessage = nil
        quickSwitchNotice = nil
        liveLogLines = []
        startCancelled = false
        defer {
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
            let result = try await runner.run(arguments: args, cancellable: true) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            let decoded: ReconnectResult? = result.stdout.data(using: .utf8).flatMap {
                try? JSONDecoder().decode(ReconnectResult.self, from: $0)
            }
            let cleanCancel = startCancelled
                || decoded?.cancelled == true
                || [129, 130, 143].contains(result.exitCode)
            if cleanCancel {
                if decoded?.revertedConfig == true {
                    quickSwitchNotice = "Reconnect cancelled; previous VPN settings restored."
                } else {
                    quickSwitchNotice = "Reconnect cancelled; stack is safely stopped."
                }
            } else if result.exitCode == 0, let decoded, decoded.status == "reconnected" {
                pendingRestartToApply = false
                if decoded.ipChanged == false {
                    quickSwitchNotice = "Reconnected — Proton selected the same exit IP."
                }
            } else {
                var errText = decoded?.error ?? firstActionableError(from: result)
                if decoded?.revertedConfig == true {
                    errText += " Previous VPN settings were restored."
                }
                lastErrorMessage = errText
            }
            await refreshStatus(probe: true)
            await refreshConfig()
            await loadCountries(forMode: nil)
            return decoded
        } catch {
            lastErrorMessage = error.localizedDescription
            return nil
        }
    }

    @discardableResult
    public func switchTrackerMode(to mode: TrackerMode) async -> Bool {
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
        return await updateConfig(arguments: ["--tracker-mode", mode.rawValue]) != nil
    }

    public func quickSelectCountries(_ countries: [String], label: String? = nil) async {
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
            _ = await updateConfig(arguments: ["--countries", cleaned.joined(separator: ",")])
        }
    }

    public func quickSelectMode(_ targetMode: VpnModeOption) async {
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
        if !previewMode {
            if let res = try? await runner.run(
                arguments: ["countries", "--json", "--mode", targetMode.rawValue]
            ),
               res.exitCode == 0,
               let data = res.stdout.data(using: .utf8),
               let decoded = try? JSONDecoder().decode(CountryCatalogResponse.self, from: data) {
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
            var args = ["--vpn-mode", targetMode.rawValue]
            if !resolved.countries.isEmpty {
                args.append(contentsOf: ["--countries", resolved.countries.joined(separator: ",")])
            }
            switchSucceeded = await updateConfig(arguments: args) != nil
        }
        if switchSucceeded && resolved.fellBackToDefaults {
            quickSwitchNotice = "Switched to \(targetMode.shortTitle) using Privacy Defaults (previous selection unsupported)."
        }
    }

    public func checkConnection() async {
        guard busyOperation == nil else { return }
        busyOperation = .checking
        lastErrorMessage = nil
        liveLogLines = []
        defer { busyOperation = nil }

        let extraEnv: [String: String] = showHostIPsInManualChecks ? ["SHOW_IPS": "1"] : [:]
        do {
            let result = try await runner.run(arguments: ["check"], extraEnv: extraEnv) { [weak self] line in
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

    public func cancelActiveOperation() {
        if busyOperation == .starting {
            startCancelled = true
        } else if case .reconnecting = busyOperation {
            startCancelled = true
        }
        appendLog("Sending SIGTERM for safe rollback…")
        runner.cancelActive()
    }

    public func updateQbtPassword(_ newPassword: String) async -> Bool {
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

    public func refreshLaunchdStatus() async {
        guard !previewMode else { return }
        do {
            let res = try await runner.run(arguments: ["launchd", "status", "--json"])
            if res.exitCode == 0,
               let data = res.stdout.data(using: .utf8),
               let decoded = try? JSONDecoder().decode(LaunchdStatus.self, from: data) {
                self.launchdStatus = decoded
            }
        } catch {}
    }

    public func setLaunchdInstalled(_ install: Bool) async {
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
            await refreshLaunchdStatus()
        } catch {
            lastErrorMessage = error.localizedDescription
        }
    }

    public func setOpenAppAtLogin(_ enabled: Bool) {
        guard !previewMode else {
            openAppAtLogin = enabled
            return
        }
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
            openAppAtLogin = (SMAppService.mainApp.status == .enabled)
        } catch {
            lastErrorMessage = "Could not update Login Item: \(error.localizedDescription)"
            openAppAtLogin = (SMAppService.mainApp.status == .enabled)
        }
    }

    public func checkForUpdates(userInitiated: Bool = false) async {
        guard !previewMode, !isCheckingForUpdates else { return }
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
                updateCheckStatus = "You're up to date."
            }
        case let .unavailable(message):
            availableUpdate = nil
            if userInitiated {
                updateCheckStatus = message
            }
        }
    }

    public func openWebUI() {
        guard status.profile == .full,
              let url = URL(string: status.webui.url),
              url.scheme == "http",
              url.host == "127.0.0.1" else {
            return
        }
        NSWorkspace.shared.open(url)
    }

    public func copyProxyURL() async -> Bool {
        await copyProxyCommandOutput(subcommand: "url")
    }

    public func copyProxyShellExport() async -> Bool {
        await copyProxyCommandOutput(subcommand: "env")
    }

    private func copyProxyCommandOutput(subcommand: String) async -> Bool {
        guard !previewMode, status.proxy.enabled else { return false }
        lastErrorMessage = nil
        do {
            let res = try await runner.run(arguments: ["proxy", subcommand])
            if res.exitCode == 0 {
                let text = res.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
                if !text.isEmpty {
                    let pasteboard = NSPasteboard.general
                    pasteboard.clearContents()
                    pasteboard.setString(text, forType: .string)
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

    public func rotateProxyCredentials() async -> Bool {
        guard canMutateStack else { return false }
        busyOperation = .updatingSettings
        lastErrorMessage = nil
        defer { busyOperation = nil }

        do {
            let res = try await runner.run(
                arguments: ["proxy", "rotate-credentials", "--json"]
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

    public func upgradeImages(pullOnly: Bool = false) async -> ImageUpgradeResult? {
        guard canMutateStack else { return nil }
        busyOperation = .upgradingImages
        lastErrorMessage = nil
        liveLogLines = []
        defer { busyOperation = nil }

        var args = ["upgrade-images", "--json"]
        if pullOnly {
            args.append("--pull-only")
        }
        do {
            let res = try await runner.run(arguments: args, cancellable: false) { [weak self] line in
                Task { @MainActor [weak self] in
                    self?.appendLog(line)
                }
            }
            let decoded: ImageUpgradeResult? = res.stdout.data(using: .utf8).flatMap {
                try? JSONDecoder().decode(ImageUpgradeResult.self, from: $0)
            }
            if let decoded {
                if decoded.status == "rolled_back" {
                    let summary = decoded.failure?.summary ?? "Post-upgrade verification failed."
                    lastErrorMessage = "\(summary) Rolled back to previous verified images."
                } else if decoded.status == "failed" || res.exitCode != 0 {
                    lastErrorMessage = decoded.failure?.summary ?? firstActionableError(from: res)
                }
            } else if res.exitCode != 0 {
                lastErrorMessage = firstActionableError(from: res)
            }
            await refreshStatus(probe: true)
            await refreshConfig()
            return decoded
        } catch {
            lastErrorMessage = error.localizedDescription
            return nil
        }
    }

    public func exportDiagnostics(to destinationURL: URL, includeCheck: Bool = false) async -> Bool {
        guard busyOperation == nil else { return false }
        busyOperation = .exportingDiagnostics
        lastErrorMessage = nil
        defer { busyOperation = nil }

        var args = ["diagnose", "--output", destinationURL.path]
        if includeCheck {
            args.append("--check")
        }
        do {
            let res = try await runner.run(arguments: args)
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

    public func copyDiagnosticsToClipboard(includeCheck: Bool = false) async -> Bool {
        guard busyOperation == nil else { return false }
        busyOperation = .exportingDiagnostics
        lastErrorMessage = nil
        defer { busyOperation = nil }

        var args = ["diagnose"]
        if includeCheck {
            args.append("--check")
        }
        do {
            let res = try await runner.run(arguments: args)
            if res.exitCode == 0 && !res.stdout.isEmpty {
                let pasteboard = NSPasteboard.general
                pasteboard.clearContents()
                pasteboard.setString(res.stdout, forType: .string)
                return true
            }
            lastErrorMessage = firstActionableError(from: res)
            return false
        } catch {
            lastErrorMessage = error.localizedDescription
            return false
        }
    }

    public func openDataFolder() {
        try? FileManager.default.createDirectory(
            at: environment.stateDir, withIntermediateDirectories: true
        )
        NSWorkspace.shared.open(environment.stateDir)
    }

    public func openMonitorLog() {
        if FileManager.default.fileExists(atPath: environment.monitorLogPath.path) {
            NSWorkspace.shared.open(environment.monitorLogPath)
        } else {
            openDataFolder()
        }
    }

    private func appendLog(_ line: String) {
        liveLogLines.append(line)
        if liveLogLines.count > 250 {
            liveLogLines.removeFirst(liveLogLines.count - 250)
        }
    }

    private func firstActionableError(from result: ProcessResult) -> String {
        let combined = (result.stderr + "\n" + result.stdout)
            .components(separatedBy: "\n")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        if let hit = combined.first(where: {
            $0.hasPrefix("LEAK:") || $0.hasPrefix("FAIL:") || $0.hasPrefix("Runtime:")
        }) {
            return hit
        }
        return combined.last ?? "Operation failed (exit \(result.exitCode))"
    }

    private func requestNotificationPermissionIfBundled() {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    private func postSystemNotification(for alert: AlertRecord) {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        let content = UNMutableNotificationContent()
        content.title = alert.severity == "leak"
            ? "Gluetun Stack: Leak Detected"
            : "Gluetun Stack Alert"
        content.body = alert.message
        content.sound = .default
        let req = UNNotificationRequest(
            identifier: "gluetun-alert-\(alert.id)",
            content: content,
            trigger: nil
        )
        UNUserNotificationCenter.current().add(req)
    }
}
