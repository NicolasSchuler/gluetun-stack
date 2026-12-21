import AppKit
import Foundation
import Observation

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

/// One live Activity Log line with a monotonic identity that remains stable
/// across 250-line ring-buffer trims so SwiftUI reuses existing rows.
public struct LiveLogEntry: Identifiable, Equatable, Sendable {
    public let id: Int
    public let text: String
}

@MainActor
@Observable
public final class AppController {
    public private(set) var status: StackStatus
    public internal(set) var busyOperation: BusyOperation?
    public var liveLogEntries: [LiveLogEntry] {
        liveLogLines.enumerated().map { idx, text in
            LiveLogEntry(id: logStartID + idx, text: text)
        }
    }

    public internal(set) var liveLogLines: [String] = []
    /// Monotonic ID assigned to `liveLogLines[0]` so SwiftUI rows retain stable
    /// identities when older lines are trimmed from the 250-line buffer.
    public private(set) var logStartID: Int = 0
    public var lastErrorMessage: String?
    public internal(set) var availableUpdate: UpdateRelease?
    public internal(set) var updateCheckStatus: String?
    public internal(set) var isCheckingForUpdates: Bool = false
    public private(set) var detectedRuntimes: [DetectedRuntime] = []
    public private(set) var configSnapshot: ConfigSnapshot?
    public private(set) var countryCatalog: CountryCatalogResponse?
    public internal(set) var pendingRestartToApply: Bool = false
    public private(set) var launchdStatus: LaunchdStatus?
    public private(set) var openAppAtLogin: Bool = false
    public var showHostIPsInManualChecks: Bool {
        didSet {
            guard showHostIPsInManualChecks != oldValue else { return }
            defaults.set(showHostIPsInManualChecks, forKey: Self.showIPsKey)
        }
    }
    public var autoUpdateChecksEnabled: Bool {
        didSet {
            guard autoUpdateChecksEnabled != oldValue else { return }
            defaults.set(autoUpdateChecksEnabled, forKey: Self.autoUpdateKey)
            if !autoUpdateChecksEnabled {
                availableUpdate = nil
            }
        }
    }
    public var menuBarIconStyle: MenuBarIconStyle {
        didSet {
            guard menuBarIconStyle != oldValue else { return }
            defaults.set(menuBarIconStyle.rawValue, forKey: Self.menuBarIconStyleKey)
        }
    }
    public var acknowledgedAlertId: Int {
        didSet {
            guard acknowledgedAlertId != oldValue else { return }
            defaults.set(acknowledgedAlertId, forKey: Self.ackAlertKey)
        }
    }
    public internal(set) var pendingInitialRuntime: DetectedRuntime?
    public var showSetupWizardOverride: Bool = false
    public var favoriteCountries: [String] {
        didSet {
            guard favoriteCountries != oldValue else { return }
            defaults.set(favoriteCountries, forKey: Self.favoriteCountriesKey)
        }
    }
    public var recentCountries: [String] {
        didSet {
            guard recentCountries != oldValue else { return }
            defaults.set(recentCountries, forKey: Self.recentCountriesKey)
        }
    }
    public var savedCountryPool: [String] {
        didSet {
            guard savedCountryPool != oldValue else { return }
            defaults.set(savedCountryPool, forKey: Self.savedCountryPoolKey)
        }
    }
    public var quickSwitchNotice: String? {
        didSet {
            scheduleQuickSwitchNoticeAutoDismiss()
        }
    }
    internal private(set) var wakeEventCount: Int = 0
    public var operationProgress: OperationProgressTracker = OperationProgressTracker()
    public var showCountryFlags: Bool {
        didSet {
            guard showCountryFlags != oldValue else { return }
            defaults.set(showCountryFlags, forKey: Self.showCountryFlagsKey)
        }
    }

    @ObservationIgnored public let environment: StackEnvironment
    @ObservationIgnored public let torrents: TorrentManager
    @ObservationIgnored public let powerGuard: PowerGuardManager
    @ObservationIgnored public let diskGuard: DiskGuardManager
    @ObservationIgnored internal let dockProgress: any DockProgressPresenting
    @ObservationIgnored internal let runner: any StackCLIExecuting
    @ObservationIgnored internal let services: PlatformServices
    @ObservationIgnored internal let updateChecker: UpdateChecker
    @ObservationIgnored internal let defaults: UserDefaults
    @ObservationIgnored private let workspaceNotificationCenter: NotificationCenter
    @ObservationIgnored private let wakeRefreshDelayNanoseconds: UInt64
    @ObservationIgnored private let noticeAutoDismissNanoseconds: UInt64
    @ObservationIgnored nonisolated(unsafe) private var wakeObserver: NSObjectProtocol?
    @ObservationIgnored private var wakeRefreshTask: Task<Void, Never>?
    @ObservationIgnored private var watcher: MonitorStatusWatcher?
    @ObservationIgnored private var hasBootstrapped = false
    @ObservationIgnored private var inFlightRefreshTask: Task<Void, Never>?
    @ObservationIgnored private var pendingProbeRefresh = false
    @ObservationIgnored private var lastStatusUpdatedAt: Date?
    @ObservationIgnored internal var lastConfigFetchedAt: Date?
    @ObservationIgnored internal var lastCountriesFetchedAt: Date?
    @ObservationIgnored internal var lastCountriesFetchedMode: String?
    @ObservationIgnored internal var lastRuntimesFetchedAt: Date?
    @ObservationIgnored internal var lastLaunchdFetchedAt: Date?
    @ObservationIgnored private var lastNotifiedAlertId: Int = 0
    @ObservationIgnored private var updateTimer: Timer?
    @ObservationIgnored internal var startCancelled = false
    @ObservationIgnored private var pendingLogBuffer: [String] = []
    @ObservationIgnored private var logFlushTask: Task<Void, Never>?
    @ObservationIgnored private var quickSwitchNoticeDismissTask: Task<Void, Never>?

    internal static let cacheTTLSeconds: TimeInterval = 45
    private static let autoUpdateKey = "autoUpdateChecksEnabled"
    private static let menuBarIconStyleKey = "menuBarIconStyle"
    private static let ackAlertKey = "acknowledgedAlertId"
    private static let showIPsKey = "showHostIPsInManualChecks"
    private static let favoriteCountriesKey = "favoriteCountries"
    private static let recentCountriesKey = "recentCountries"
    private static let savedCountryPoolKey = "savedCountryPool"
    private static let showCountryFlagsKey = "showCountryFlags"
    private static let maxRecentCountries = 4

    public init(
        environment: StackEnvironment = .resolve(),
        cliRunner: (any StackCLIExecuting)? = nil,
        services: PlatformServices = .live,
        dockProgress: (any DockProgressPresenting)? = nil,
        updateChecker: UpdateChecker = UpdateChecker(),
        defaults: UserDefaults? = nil,
        initialStatus: StackStatus? = nil,
        workspaceNotificationCenter: NotificationCenter = NSWorkspace.shared.notificationCenter,
        wakeRefreshDelayNanoseconds: UInt64 = 2_000_000_000,
        noticeAutoDismissNanoseconds: UInt64 = 8_000_000_000,
        torrentManager: TorrentManager? = nil,
        powerGuard: PowerGuardManager? = nil,
        diskGuard: DiskGuardManager? = nil
    ) {
        let resolvedDefaults = defaults ?? environment.resolvedUserDefaults()
        self.environment = environment
        self.runner = cliRunner ?? StackProcessRunner(environment: environment)
        self.services = services
        self.dockProgress = dockProgress ?? NoOpDockProgressPresenter()
        self.updateChecker = updateChecker
        self.defaults = resolvedDefaults
        self.workspaceNotificationCenter = workspaceNotificationCenter
        self.wakeRefreshDelayNanoseconds = wakeRefreshDelayNanoseconds
        self.noticeAutoDismissNanoseconds = noticeAutoDismissNanoseconds

        let resolvedStatus = initialStatus ?? StackStatus(
            codeDir: environment.codeDir.path,
            stateDir: environment.stateDir.path
        )
        self.status = resolvedStatus
        self.torrents = torrentManager ?? TorrentManager(
            stateDir: environment.stateDir,
            defaults: resolvedDefaults,
            services: services
        )
        self.powerGuard = powerGuard ?? PowerGuardManager(
            defaults: resolvedDefaults,
            sleepClient: services.isLiveEnvironment
                ? ProcessInfoSleepAssertionClient()
                : NoOpSleepAssertionClient(),
            powerProvider: services.isLiveEnvironment
                ? IOKitPowerSourceProvider()
                : StaticPowerSourceProvider(),
            notifications: services.notifications
        )
        self.diskGuard = diskGuard ?? DiskGuardManager(
            defaults: resolvedDefaults,
            workspaceNotificationCenter: workspaceNotificationCenter,
            notifications: services.notifications,
            asyncProbingEnabled: services.isLiveEnvironment
        )

        if resolvedDefaults.object(forKey: Self.showCountryFlagsKey) == nil {
            self.showCountryFlags = true
        } else {
            self.showCountryFlags = resolvedDefaults.bool(forKey: Self.showCountryFlagsKey)
        }
        self.showHostIPsInManualChecks = resolvedDefaults.bool(forKey: Self.showIPsKey)
        if resolvedDefaults.object(forKey: Self.autoUpdateKey) == nil {
            self.autoUpdateChecksEnabled = false
        } else {
            self.autoUpdateChecksEnabled = resolvedDefaults.bool(forKey: Self.autoUpdateKey)
        }
        if let rawStyle = resolvedDefaults.string(forKey: Self.menuBarIconStyleKey),
           let parsedStyle = MenuBarIconStyle(rawValue: rawStyle) {
            self.menuBarIconStyle = parsedStyle
        } else {
            self.menuBarIconStyle = .monochrome
        }
        self.acknowledgedAlertId = resolvedDefaults.integer(forKey: Self.ackAlertKey)
        self.favoriteCountries = Self.deduplicatedCountries(
            resolvedDefaults.stringArray(forKey: Self.favoriteCountriesKey) ?? []
        )
        self.recentCountries = Array(
            Self.deduplicatedCountries(
                resolvedDefaults.stringArray(forKey: Self.recentCountriesKey) ?? []
            ).prefix(Self.maxRecentCountries)
        )
        self.savedCountryPool = Self.deduplicatedCountries(
            resolvedDefaults.stringArray(forKey: Self.savedCountryPoolKey) ?? []
        )
        self.lastNotifiedAlertId = self.acknowledgedAlertId
        self.openAppAtLogin = services.loginItem.isEnabled

        wireChildCallbacks()
        self.torrents.handleStackStatusChange(resolvedStatus)
        self.reconcilePowerGuard()
        self.reconcileDiskGuard()
        self.updateDockProgress()
    }

    /// Clean fixture initializer for previews, Snapshotter, and offline UI tests.
    public static func makePreview(
        environment: StackEnvironment = .resolve(),
        defaults: UserDefaults? = nil,
        initialStatus: StackStatus? = nil,
        configSnapshot: ConfigSnapshot? = nil,
        countryCatalog: CountryCatalogResponse? = nil,
        detectedRuntimes: [DetectedRuntime] = [],
        launchdStatus: LaunchdStatus? = nil,
        openAppAtLogin: Bool = false,
        busyOperation: BusyOperation? = nil,
        liveLogLines: [String] = [],
        availableUpdate: UpdateRelease? = nil,
        acknowledgedAlertId: Int? = nil,
        torrentManager: TorrentManager? = nil,
        workspaceNotificationCenter: NotificationCenter = NotificationCenter(),
        wakeRefreshDelayNanoseconds: UInt64 = 0
    ) -> AppController {
        let controller = AppController(
            environment: environment,
            services: .preview,
            dockProgress: NoOpDockProgressPresenter(),
            defaults: defaults,
            initialStatus: initialStatus,
            workspaceNotificationCenter: workspaceNotificationCenter,
            wakeRefreshDelayNanoseconds: wakeRefreshDelayNanoseconds,
            torrentManager: torrentManager
        )
        controller.configSnapshot = configSnapshot
        controller.countryCatalog = countryCatalog
        controller.detectedRuntimes = detectedRuntimes
        controller.launchdStatus = launchdStatus
        controller.openAppAtLogin = openAppAtLogin
        controller.busyOperation = busyOperation
        controller.liveLogLines = liveLogLines
        controller.availableUpdate = availableUpdate
        if let ack = acknowledgedAlertId {
            controller.acknowledgedAlertId = ack
        }
        return controller
    }

    deinit {
        if let observer = wakeObserver {
            workspaceNotificationCenter.removeObserver(observer)
        }
        watcher?.stop()
        updateTimer?.invalidate()
        wakeRefreshTask?.cancel()
        logFlushTask?.cancel()
        quickSwitchNoticeDismissTask?.cancel()
    }

    public func shutdown() {
        watcher?.stop()
        watcher = nil
        updateTimer?.invalidate()
        updateTimer = nil
        wakeRefreshTask?.cancel()
        wakeRefreshTask = nil
        logFlushTask?.cancel()
        logFlushTask = nil
        quickSwitchNoticeDismissTask?.cancel()
        quickSwitchNoticeDismissTask = nil
        if let observer = wakeObserver {
            workspaceNotificationCenter.removeObserver(observer)
            wakeObserver = nil
        }
        powerGuard.stopMonitoring()
        diskGuard.stopMonitoring()
        torrents.shutdown()
        dockProgress.clear()
    }

    private func wireChildCallbacks() {
        self.torrents.onRequestStartVPN = { [weak self] in
            guard let self else { return }
            Task { @MainActor [weak self] in
                guard let self else { return }
                let shouldWake = self.status.runtime.available == false
                    && self.status.runtime.supportsAutoWake
                await self.startStack(autoStartVM: shouldWake)
            }
        }
        self.torrents.onTransferStateChanged = { [weak self] in
            self?.reconcilePowerGuard()
            self?.reconcileDiskGuard()
            self?.updateDockProgress()
        }
        self.torrents.onTorrentCompleted = { [weak self] item in
            guard let self else { return }
            guard self.status.completionHooks.anyEnabled else { return }
            Task { @MainActor [weak self] in
                await self?.dispatchTorrentCompletion(item)
            }
        }
        self.torrents.externalBackgroundPollingRequired = { [weak self] in
            guard let self else { return false }
            return self.powerGuard.requiresBackgroundPolling
                || self.diskGuard.requiresBackgroundPolling
                || self.status.completionHooks.anyEnabled
        }
        self.powerGuard.onStateChanged = { [weak self] in
            self?.torrents.updatePollingSchedule()
        }
        self.powerGuard.onRequestAutoStop = { [weak self] in
            guard let self else { return }
            Task { @MainActor [weak self] in
                await self?.performAutoStopWhenDone()
            }
        }
        self.diskGuard.onPauseActiveDownloads = { [weak self] hashes in
            guard let self else { return }
            Task { @MainActor [weak self] in
                await self?.torrents.pause(hashes: hashes)
            }
        }
        self.diskGuard.onStateChanged = { [weak self] in
            self?.torrents.updatePollingSchedule()
        }
    }

    // MARK: - Wake & Lifecycle Bootstrap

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
        invalidateMetadataCaches()
        wakeRefreshTask?.cancel()
        wakeRefreshTask = Task { @MainActor [weak self] in
            guard let self else { return }
            if self.wakeRefreshDelayNanoseconds > 0 {
                try? await Task.sleep(nanoseconds: self.wakeRefreshDelayNanoseconds)
            }
            guard !Task.isCancelled else { return }
            await self.refreshStatus(probe: true)
            await self.detectRuntimes(force: true)
        }
    }

    public func invalidateMetadataCaches() {
        lastConfigFetchedAt = nil
        lastCountriesFetchedAt = nil
        lastRuntimesFetchedAt = nil
        lastLaunchdFetchedAt = nil
    }

    public func hasFreshMonitorStatus(within seconds: TimeInterval) -> Bool {
        guard let last = lastStatusUpdatedAt,
              status.configured.isReadyForDashboard,
              status.monitor.running else {
            return false
        }
        return Date().timeIntervalSince(last) <= seconds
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
        guard services.isLiveEnvironment,
              !hasBootstrapped,
              !environment.isRunningFromDiskImageOrTranslocation else {
            return
        }
        hasBootstrapped = true
        installWakeObserver()
        powerGuard.startMonitoring()
        diskGuard.startMonitoring()
        services.notifications.requestAuthorizationIfBundled()

        let watcher = MonitorStatusWatcher(monitorDir: environment.monitorDir) { [weak self] in
            Task { @MainActor [weak self] in
                await self?.refreshStatus(probe: false)
            }
        }
        watcher.start()
        self.watcher = watcher

        Task { [weak self] in
            guard let self else { return }
            async let statusTask: Void = self.refreshStatus(probe: true)
            async let configTask: Void = self.refreshConfig(force: true)
            async let countriesTask: Void = self.loadCountries(forMode: nil, force: true)
            async let launchdTask: Void = self.refreshLaunchdStatus(force: true)
            _ = await (statusTask, configTask, countriesTask, launchdTask)
            if self.shouldShowSetupWizard {
                await self.detectRuntimes(force: true)
            }
            if self.autoUpdateChecksEnabled && !self.shouldShowSetupWizard {
                await self.checkForUpdates()
            }
        }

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

    // MARK: - Coalescing Status Refresh

    /// Refreshes status from the CLI, coalescing concurrent callers so cold-start
    /// App Intents and post-lifecycle probes never return prematurely on stale state.
    public func refreshStatus(probe: Bool) async {
        guard services.isLiveEnvironment else { return }

        if probe {
            pendingProbeRefresh = true
        }

        if let existing = inFlightRefreshTask {
            await existing.value
            while let followUp = inFlightRefreshTask {
                await followUp.value
            }
            if pendingProbeRefresh {
                await refreshStatus(probe: true)
            }
            return
        }

        var runProbe = probe || pendingProbeRefresh
        pendingProbeRefresh = false

        while true {
            let currentProbe = runProbe
            let task = Task { @MainActor [weak self] in
                guard let self else { return }
                defer { self.inFlightRefreshTask = nil }
                await self.performStatusRefresh(probe: currentProbe)
            }
            inFlightRefreshTask = task
            await task.value

            if pendingProbeRefresh {
                pendingProbeRefresh = false
                runProbe = true
                continue
            }
            break
        }
    }

    private func performStatusRefresh(probe: Bool) async {
        var args = ["status", "--json"]
        if probe { args.append("--probe") }
        do {
            let result = try await runner.run(arguments: args, streamStdout: false)
            guard result.exitCode == 0,
                  let decoded: StackStatus = await Self.decodeJSONOffMain(StackStatus.self, from: result.stdout) else {
                return
            }
            lastStatusUpdatedAt = Date()
            if self.status != decoded {
                self.status = decoded
            }
            self.torrents.handleStackStatusChange(decoded)
            self.reconcilePowerGuard()
            self.reconcileDiskGuard()
            self.updateDockProgress()
            if let alert = decoded.lastAlert, alert.id > lastNotifiedAlertId {
                lastNotifiedAlertId = alert.id
                postSystemNotification(for: alert)
            }
        } catch {
            // Leave existing status visible if CLI could not be spawned.
        }
    }

    // MARK: - Cached Metadata Queries

    public func detectRuntimes(force: Bool = false) async {
        guard services.isLiveEnvironment else { return }
        if !force,
           let fetchedAt = lastRuntimesFetchedAt,
           !detectedRuntimes.isEmpty,
           Date().timeIntervalSince(fetchedAt) < Self.cacheTTLSeconds {
            return
        }
        do {
            let res = try await runner.run(arguments: ["runtime", "list", "--json"], streamStdout: false)
            if res.exitCode == 0,
               let decoded: RuntimeListResponse = await Self.decodeJSONOffMain(RuntimeListResponse.self, from: res.stdout) {
                lastRuntimesFetchedAt = Date()
                if self.detectedRuntimes != decoded.runtimes {
                    self.detectedRuntimes = decoded.runtimes
                }
            }
        } catch {}
    }

    public func refreshConfig(force: Bool = false) async {
        guard services.isLiveEnvironment else { return }
        if !force,
           let fetchedAt = lastConfigFetchedAt,
           configSnapshot != nil,
           Date().timeIntervalSince(fetchedAt) < Self.cacheTTLSeconds {
            return
        }
        do {
            let res = try await runner.run(arguments: ["config", "get", "--json"], streamStdout: false)
            if res.exitCode == 0,
               let decoded: ConfigSnapshot = await Self.decodeJSONOffMain(ConfigSnapshot.self, from: res.stdout) {
                lastConfigFetchedAt = Date()
                if self.configSnapshot != decoded {
                    self.configSnapshot = decoded
                }
            }
        } catch {}
    }

    public func loadCountries(forMode mode: String?, force: Bool = false) async {
        guard services.isLiveEnvironment else { return }
        let requestedMode = (mode?.isEmpty == false) ? mode : nil
        if !force,
           let fetchedAt = lastCountriesFetchedAt,
           countryCatalog != nil,
           lastCountriesFetchedMode == requestedMode,
           Date().timeIntervalSince(fetchedAt) < Self.cacheTTLSeconds {
            return
        }
        var args = ["countries", "--json"]
        if let requestedMode {
            args.append(contentsOf: ["--mode", requestedMode])
        }
        do {
            let res = try await runner.run(arguments: args, streamStdout: false)
            if res.exitCode == 0,
               let decoded: CountryCatalogResponse = await Self.decodeJSONOffMain(CountryCatalogResponse.self, from: res.stdout) {
                lastCountriesFetchedAt = Date()
                lastCountriesFetchedMode = requestedMode
                if self.countryCatalog != decoded {
                    self.countryCatalog = decoded
                }
                rememberCustomPoolIfNeeded(
                    currentSelection: decoded.selected,
                    defaults: decoded.defaults
                )
            }
        } catch {}
    }

    public func refreshLaunchdStatus(force: Bool = false) async {
        guard services.isLiveEnvironment else { return }
        if !force,
           let fetchedAt = lastLaunchdFetchedAt,
           launchdStatus != nil,
           Date().timeIntervalSince(fetchedAt) < Self.cacheTTLSeconds {
            return
        }
        do {
            let res = try await runner.run(arguments: ["launchd", "status", "--json"], streamStdout: false)
            if res.exitCode == 0,
               let decoded: LaunchdStatus = await Self.decodeJSONOffMain(LaunchdStatus.self, from: res.stdout) {
                lastLaunchdFetchedAt = Date()
                if self.launchdStatus != decoded {
                    self.launchdStatus = decoded
                }
            }
        } catch {}
    }

    // MARK: - Helpers

    internal static func decodeJSONOffMain<T: Decodable & Sendable>(
        _ type: T.Type,
        from text: String
    ) async -> T? {
        guard !text.isEmpty else { return nil }
        return await Task.detached(priority: .userInitiated) {
            guard let data = text.data(using: .utf8) else { return nil }
            return try? JSONDecoder().decode(type, from: data)
        }.value
    }

    internal func clearLiveLogs() {
        pendingLogBuffer.removeAll(keepingCapacity: true)
        logFlushTask?.cancel()
        logFlushTask = nil
        liveLogLines = []
        logStartID = 0
    }

    internal func appendLog(_ rawLine: String) {
        let line = LogLineSanitizer.sanitize(rawLine)
        guard !line.isEmpty else { return }
        operationProgress.consumeLine(line)
        // Keep machine-readable PROGRESS_EVENT lines out of the human Activity Log.
        if OperationProgressTracker.isStructuredProgressEvent(line) {
            return
        }
        pendingLogBuffer.append(line)
        guard logFlushTask == nil else { return }
        logFlushTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 75_000_000)
            self?.flushPendingLogLines()
        }
    }

    internal func flushPendingLogLines() {
        logFlushTask?.cancel()
        logFlushTask = nil
        guard !pendingLogBuffer.isEmpty else { return }
        liveLogLines.append(contentsOf: pendingLogBuffer)
        pendingLogBuffer.removeAll(keepingCapacity: true)
        if liveLogLines.count > 250 {
            let overflow = liveLogLines.count - 250
            liveLogLines.removeFirst(overflow)
            logStartID += overflow
        }
    }

    private func scheduleQuickSwitchNoticeAutoDismiss() {
        quickSwitchNoticeDismissTask?.cancel()
        quickSwitchNoticeDismissTask = nil
        guard quickSwitchNotice != nil, noticeAutoDismissNanoseconds > 0 else { return }
        let delay = noticeAutoDismissNanoseconds
        quickSwitchNoticeDismissTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: delay)
            guard !Task.isCancelled else { return }
            self?.quickSwitchNoticeDismissTask = nil
            self?.quickSwitchNotice = nil
        }
    }

    internal func firstActionableError(from result: ProcessResult) -> String {
        let combined = (result.stderr + "\n" + result.stdout)
            .components(separatedBy: "\n")
            .map { LogLineSanitizer.sanitize($0).trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty && !OperationProgressTracker.isStructuredProgressEvent($0) }
        if let hit = combined.first(where: {
            $0.hasPrefix("LEAK:") || $0.hasPrefix("FAIL:") || $0.hasPrefix("Runtime:")
        }) {
            return hit
        }
        return combined.last ?? "Operation failed (exit \(result.exitCode))"
    }

    public func setOpenAppAtLogin(_ enabled: Bool) {
        guard services.isLiveEnvironment else {
            openAppAtLogin = enabled
            return
        }
        do {
            try services.loginItem.setEnabled(enabled)
            openAppAtLogin = services.loginItem.isEnabled
        } catch {
            lastErrorMessage = "Could not update Login Item: \(error.localizedDescription)"
            openAppAtLogin = services.loginItem.isEnabled
        }
    }

    public func reconcilePowerGuard() {
        let hasQueuedOrDraft = !torrents.queuedTorrents.isEmpty || torrents.pendingAddDraft != nil
        powerGuard.reconcile(
            PowerGuardInputs(
                stackState: status.state,
                stackProfile: status.profile,
                authState: torrents.authState,
                activeDownloadingCount: torrents.activeDownloadingCount,
                activeUploadingCount: torrents.activeUploadingCount,
                hasQueuedOrDraftTorrents: hasQueuedOrDraft
            )
        )
    }

    public func reconcileDiskGuard() {
        guard services.isLiveEnvironment else { return }
        diskGuard.reconcile(
            DiskGuardInputs(
                stackState: status.state,
                stackProfile: status.profile,
                authState: torrents.authState,
                downloadsPath: status.config.downloadsPath,
                containerFreeBytes: torrents.transferInfo.freeSpaceOnDisk,
                activeDownloadingHashes: torrents.activeDownloadingHashes
            )
        )
    }

    public func updateDockProgress() {
        guard torrents.showDockProgressBar else {
            dockProgress.clear()
            return
        }
        dockProgress.update(
            progress: torrents.aggregateDownloadProgress,
            enabled: true
        )
    }

    public func countryFlagPrefix(for countryName: String?) -> String? {
        guard showCountryFlags else { return nil }
        return CountryFlagLookup.flag(forCountryName: countryName)
    }

    internal func performAutoStopWhenDone() async {
        guard canMutateStack, status.state == .running else { return }
        await stopStack()
        if lastErrorMessage == nil && !status.state.isActiveOrTransitioning {
            services.notifications.postNotification(
                identifier: "gluetun-auto-stop-complete",
                title: "Downloads Finished — VPN Stopped",
                body: "All active downloads completed and Gluetun Stack verified a clean teardown."
            )
        }
    }

    private func postSystemNotification(for alert: AlertRecord) {
        services.notifications.postNotification(
            identifier: "gluetun-alert-\(alert.id)",
            title: alert.severity == "leak"
                ? "Gluetun Stack: Leak Detected"
                : "Gluetun Stack Alert",
            body: alert.message
        )
    }

    internal static func deduplicatedCountries(_ list: [String]) -> [String] {
        var seen = Set<String>()
        var result: [String] = []
        for item in list {
            let trimmed = item.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty, seen.insert(trimmed).inserted else { continue }
            result.append(trimmed)
        }
        return result
    }
}
