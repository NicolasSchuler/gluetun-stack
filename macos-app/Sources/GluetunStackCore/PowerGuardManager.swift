import Foundation
import IOKit.ps
import Observation

public enum PowerSourceKind: String, Equatable, Sendable {
    case acPower
    case battery
    case unknown
}

public struct BatterySnapshot: Equatable, Sendable {
    public let hasBattery: Bool
    public let powerSource: PowerSourceKind
    public let percentage: Int?
    public let isCharging: Bool
    /// Low Power Mode can also be on while the Mac is plugged in.
    public let isLowPowerModeEnabled: Bool

    public init(
        hasBattery: Bool = false,
        powerSource: PowerSourceKind = .acPower,
        percentage: Int? = nil,
        isCharging: Bool = false,
        isLowPowerModeEnabled: Bool = false
    ) {
        self.hasBattery = hasBattery
        self.powerSource = powerSource
        self.percentage = percentage
        self.isCharging = isCharging
        self.isLowPowerModeEnabled = isLowPowerModeEnabled
    }

    /// Background work should run less often. Nothing the user is looking at slows down.
    public var shouldSaveEnergy: Bool {
        isLowPowerModeEnabled || isOnUnpluggedBattery
    }

    public var isOnUnpluggedBattery: Bool {
        hasBattery && powerSource == .battery && !isCharging
    }

    public var summaryLabel: String {
        guard hasBattery else {
            return "Desktop Mac (AC power)"
        }
        let pct = percentage.map { "\($0)%" } ?? "—"
        if powerSource == .acPower || isCharging {
            return "Plugged in (\(pct))"
        }
        return "On battery (\(pct))"
    }
}

public enum AutoStopState: Equatable, Sendable {
    case off
    case armed
    case countdown(remainingSeconds: Int)

    public var isArmedOrCountingDown: Bool {
        switch self {
        case .off: return false
        case .armed, .countdown: return true
        }
    }

    public var remainingCountdownSeconds: Int? {
        if case let .countdown(secs) = self {
            return secs
        }
        return nil
    }
}

public protocol SleepAssertionClient: AnyObject {
    func beginIdleSleepPrevention(reason: String) -> NSObjectProtocol
    func endIdleSleepPrevention(_ token: NSObjectProtocol)
}

public final class ProcessInfoSleepAssertionClient: SleepAssertionClient {
    public init() {}

    public func beginIdleSleepPrevention(reason: String) -> NSObjectProtocol {
        ProcessInfo.processInfo.beginActivity(
            options: [.idleSystemSleepDisabled],
            reason: reason
        )
    }

    public func endIdleSleepPrevention(_ token: NSObjectProtocol) {
        ProcessInfo.processInfo.endActivity(token)
    }
}

public final class NoOpSleepAssertionClient: SleepAssertionClient {
    private final class DummyToken: NSObject {}
    public init() {}
    public func beginIdleSleepPrevention(reason: String) -> NSObjectProtocol { DummyToken() }
    public func endIdleSleepPrevention(_ token: NSObjectProtocol) {}
}

public protocol PowerSourceProvider: AnyObject {
    func currentSnapshot() -> BatterySnapshot
    func startObserving(_ handler: @escaping @Sendable () -> Void)
    func stopObserving()
}

public final class StaticPowerSourceProvider: PowerSourceProvider {
    private let snapshot: BatterySnapshot
    public init(snapshot: BatterySnapshot = BatterySnapshot()) {
        self.snapshot = snapshot
    }
    public func currentSnapshot() -> BatterySnapshot { snapshot }
    public func startObserving(_ handler: @escaping @Sendable () -> Void) {}
    public func stopObserving() {}
}

private final class PowerSourceCallbackBox {
    let handler: @Sendable () -> Void
    init(_ handler: @escaping @Sendable () -> Void) {
        self.handler = handler
    }
}

public final class IOKitPowerSourceProvider: PowerSourceProvider {
    private var runLoopSource: CFRunLoopSource?
    // periphery:ignore - retained strongly for the unretained IOKit RunLoop context pointer
    private var callbackBox: PowerSourceCallbackBox?
    private var lowPowerModeObserver: NSObjectProtocol?

    public init() {}

    deinit {
        stopObserving()
    }

    public func currentSnapshot() -> BatterySnapshot {
        let isLowPowerModeEnabled = ProcessInfo.processInfo.isLowPowerModeEnabled
        guard let snapshot = IOPSCopyPowerSourcesInfo()?.takeRetainedValue(),
              let list = IOPSCopyPowerSourcesList(snapshot)?.takeRetainedValue() as? [CFTypeRef] else {
            return BatterySnapshot(isLowPowerModeEnabled: isLowPowerModeEnabled)
        }

        for source in list {
            guard let desc = IOPSGetPowerSourceDescription(snapshot, source)?.takeUnretainedValue() as? [String: Any] else {
                continue
            }
            let type = desc[kIOPSTypeKey as String] as? String
            if let type, type != kIOPSInternalBatteryType {
                continue
            }
            let current = desc[kIOPSCurrentCapacityKey as String] as? Int
            let maxCap = desc[kIOPSMaxCapacityKey as String] as? Int
            let pct: Int?
            if let current, let maxCap, maxCap > 0 {
                pct = min(max(Int((Double(current) / Double(maxCap)) * 100.0), 0), 100)
            } else {
                pct = nil
            }
            let isCharging = (desc[kIOPSIsChargingKey as String] as? Bool) ?? false
            let state = desc[kIOPSPowerSourceStateKey as String] as? String
            let powerSource: PowerSourceKind
            if state == kIOPSBatteryPowerValue {
                powerSource = .battery
            } else if state == kIOPSACPowerValue {
                powerSource = .acPower
            } else {
                powerSource = .unknown
            }
            return BatterySnapshot(
                hasBattery: true,
                powerSource: powerSource,
                percentage: pct,
                isCharging: isCharging,
                isLowPowerModeEnabled: isLowPowerModeEnabled
            )
        }

        return BatterySnapshot(isLowPowerModeEnabled: isLowPowerModeEnabled)
    }

    public func startObserving(_ handler: @escaping @Sendable () -> Void) {
        guard runLoopSource == nil else { return }
        lowPowerModeObserver = NotificationCenter.default.addObserver(
            forName: .NSProcessInfoPowerStateDidChange, object: nil, queue: nil
        ) { _ in handler() }
        let box = PowerSourceCallbackBox(handler)
        let context = Unmanaged.passUnretained(box).toOpaque()
        let callback: IOPowerSourceCallbackType = { rawContext in
            guard let rawContext else { return }
            let box = Unmanaged<PowerSourceCallbackBox>.fromOpaque(rawContext).takeUnretainedValue()
            box.handler()
        }
        guard let source = IOPSNotificationCreateRunLoopSource(callback, context)?.takeRetainedValue() else {
            return
        }
        self.callbackBox = box
        self.runLoopSource = source
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
    }

    public func stopObserving() {
        if let source = runLoopSource {
            CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes)
            runLoopSource = nil
        }
        callbackBox = nil
        if let observer = lowPowerModeObserver {
            NotificationCenter.default.removeObserver(observer)
            lowPowerModeObserver = nil
        }
    }
}

public struct PowerGuardInputs: Equatable, Sendable {
    public let stackState: StackState
    public let stackProfile: StackProfile
    public let authState: TorrentAuthState
    public let activeDownloadingCount: Int
    public let activeUploadingCount: Int
    public let hasQueuedOrDraftTorrents: Bool

    public init(
        stackState: StackState = .stopped,
        stackProfile: StackProfile = .full,
        authState: TorrentAuthState = .unknown,
        activeDownloadingCount: Int = 0,
        activeUploadingCount: Int = 0,
        hasQueuedOrDraftTorrents: Bool = false
    ) {
        self.stackState = stackState
        self.stackProfile = stackProfile
        self.authState = authState
        self.activeDownloadingCount = activeDownloadingCount
        self.activeUploadingCount = activeUploadingCount
        self.hasQueuedOrDraftTorrents = hasQueuedOrDraftTorrents
    }
}

/// Manages opt-in idle-sleep prevention, Battery Guard, and Auto-Stop When Done.
///
/// - Idle sleep is prevented via `ProcessInfo.beginActivity` only when enabled and
///   transfers are active, and paused automatically when unplugged battery drops
///   below `batteryGuardThresholdPercent`.
/// - Auto-Stop When Done runs a 15-second grace countdown after active downloads
///   reach zero (allowing final tracker announces) and cancels immediately if new
///   downloads or queued/draft torrents appear.
@MainActor
@Observable
public final class PowerGuardManager {
    public var preventIdleSleepWhileDownloading: Bool {
        didSet {
            guard preventIdleSleepWhileDownloading != oldValue else { return }
            defaults.set(preventIdleSleepWhileDownloading, forKey: Self.preventSleepDownloadingKey)
            reconcileWithLastInputs()
        }
    }

    public var preventIdleSleepWhileSeeding: Bool {
        didSet {
            guard preventIdleSleepWhileSeeding != oldValue else { return }
            defaults.set(preventIdleSleepWhileSeeding, forKey: Self.preventSleepSeedingKey)
            reconcileWithLastInputs()
        }
    }

    public var batteryGuardEnabled: Bool {
        didSet {
            guard batteryGuardEnabled != oldValue else { return }
            defaults.set(batteryGuardEnabled, forKey: Self.batteryGuardEnabledKey)
            reconcileWithLastInputs()
        }
    }

    public var batteryGuardThresholdPercent: Int {
        didSet {
            let clamped = Self.clampThreshold(batteryGuardThresholdPercent)
            if clamped != batteryGuardThresholdPercent {
                batteryGuardThresholdPercent = clamped
                return
            }
            guard clamped != oldValue else { return }
            defaults.set(clamped, forKey: Self.batteryGuardThresholdKey)
            reconcileWithLastInputs()
        }
    }

    public private(set) var isPreventingSleep: Bool = false
    public private(set) var sleepBlockedByBatteryGuard: Bool = false
    public private(set) var batterySnapshot: BatterySnapshot
    public private(set) var autoStopState: AutoStopState = .off

    @ObservationIgnored public var onRequestAutoStop: (() -> Void)?
    @ObservationIgnored public var onStateChanged: (() -> Void)?

    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let sleepClient: any SleepAssertionClient
    @ObservationIgnored private let powerProvider: any PowerSourceProvider
    @ObservationIgnored private let notifications: any NotificationService
    @ObservationIgnored private let autoStopGraceSeconds: Int
    @ObservationIgnored private let countdownTickNanoseconds: UInt64

    @ObservationIgnored private var sleepToken: NSObjectProtocol?
    @ObservationIgnored private var countdownTask: Task<Void, Never>?
    @ObservationIgnored private var lastInputs = PowerGuardInputs()
    @ObservationIgnored private var batteryGuardNotified = false
    @ObservationIgnored private var isMonitoringPower = false
    @ObservationIgnored private var lastReportedRequiresBackgroundPolling = false
    @ObservationIgnored private var lastReportedAutoStopState: AutoStopState = .off
    @ObservationIgnored private var lastReportedShouldSaveEnergy = false

    public static let thresholdOptions: [Int] = [10, 15, 20, 25, 30]

    private static let preventSleepDownloadingKey = "powerPreventIdleSleepWhileDownloading"
    private static let preventSleepSeedingKey = "powerPreventIdleSleepWhileSeeding"
    private static let batteryGuardEnabledKey = "powerBatteryGuardEnabled"
    private static let batteryGuardThresholdKey = "powerBatteryGuardThresholdPercent"

    public init(
        defaults: UserDefaults = .standard,
        sleepClient: any SleepAssertionClient = ProcessInfoSleepAssertionClient(),
        powerProvider: any PowerSourceProvider = IOKitPowerSourceProvider(),
        notifications: any NotificationService = SystemNotificationService(),
        autoStopGraceSeconds: Int = 15,
        countdownTickNanoseconds: UInt64 = 1_000_000_000
    ) {
        self.defaults = defaults
        self.sleepClient = sleepClient
        self.powerProvider = powerProvider
        self.notifications = notifications
        self.autoStopGraceSeconds = max(autoStopGraceSeconds, 1)
        self.countdownTickNanoseconds = countdownTickNanoseconds

        self.preventIdleSleepWhileDownloading = defaults.bool(forKey: Self.preventSleepDownloadingKey)
        self.preventIdleSleepWhileSeeding = defaults.bool(forKey: Self.preventSleepSeedingKey)
        if defaults.object(forKey: Self.batteryGuardEnabledKey) == nil {
            self.batteryGuardEnabled = true
        } else {
            self.batteryGuardEnabled = defaults.bool(forKey: Self.batteryGuardEnabledKey)
        }
        let savedThreshold = defaults.object(forKey: Self.batteryGuardThresholdKey) as? Int ?? 20
        self.batteryGuardThresholdPercent = Self.clampThreshold(savedThreshold)
        self.batterySnapshot = powerProvider.currentSnapshot()
    }

    deinit {
        if let token = sleepToken {
            sleepClient.endIdleSleepPrevention(token)
        }
        powerProvider.stopObserving()
        countdownTask?.cancel()
    }

    public static func clampThreshold(_ value: Int) -> Int {
        min(max(value, 5), 50)
    }

    public var isAutoStopActive: Bool {
        autoStopState.isArmedOrCountingDown
    }

    public var requiresBackgroundPolling: Bool {
        if isAutoStopActive || isPreventingSleep {
            return true
        }
        if preventIdleSleepWhileDownloading && lastInputs.activeDownloadingCount > 0 {
            return true
        }
        if preventIdleSleepWhileSeeding && lastInputs.activeUploadingCount > 0 {
            return true
        }
        return false
    }

    public var canArmAutoStop: Bool {
        lastInputs.stackState == .running
            && lastInputs.stackProfile == .full
            && lastInputs.authState == .authenticated
            && lastInputs.activeDownloadingCount > 0
    }

    public func startMonitoring() {
        guard !isMonitoringPower else { return }
        isMonitoringPower = true
        let initial = powerProvider.currentSnapshot()
        if batterySnapshot != initial {
            batterySnapshot = initial
        }
        powerProvider.startObserving { [weak self] in
            Task { @MainActor [weak self] in
                self?.refreshBatterySnapshot()
            }
        }
        reconcileWithLastInputs()
    }

    public func stopMonitoring() {
        if isMonitoringPower {
            powerProvider.stopObserving()
            isMonitoringPower = false
        }
        cancelCountdown()
        if autoStopState != .off {
            autoStopState = .off
        }
        releaseSleepAssertionIfHeld()
        emitStateChangeIfNeeded()
    }

    public func refreshBatterySnapshot() {
        let next = powerProvider.currentSnapshot()
        guard next != batterySnapshot else { return }
        batterySnapshot = next
        reconcileWithLastInputs()
    }

    @discardableResult
    public func setAutoStopWhenDone(_ armed: Bool) -> Bool {
        if !armed {
            cancelCountdown()
            if autoStopState != .off {
                autoStopState = .off
                emitStateChangeIfNeeded()
            }
            return true
        }
        guard canArmAutoStop else {
            return false
        }
        cancelCountdown()
        autoStopState = .armed
        emitStateChangeIfNeeded()
        return true
    }

    public func cancelAutoStop() {
        _ = setAutoStopWhenDone(false)
    }

    public func reconcile(_ inputs: PowerGuardInputs) {
        lastInputs = inputs
        reconcileWithLastInputs()
    }

    private func reconcileWithLastInputs() {
        let inputs = lastInputs
        let vpnReadyForTransfers = inputs.stackState == .running
            && inputs.stackProfile == .full
            && inputs.authState == .authenticated

        let wantsSleepForDownload = preventIdleSleepWhileDownloading && inputs.activeDownloadingCount > 0
        let wantsSleepForSeed = preventIdleSleepWhileDownloading
            && preventIdleSleepWhileSeeding
            && inputs.activeUploadingCount > 0
        let wantsSleepAssertion = vpnReadyForTransfers && (wantsSleepForDownload || wantsSleepForSeed)

        let batteryLow = batteryGuardEnabled
            && batterySnapshot.isOnUnpluggedBattery
            && (batterySnapshot.percentage.map { $0 <= batteryGuardThresholdPercent } ?? false)

        let batteryRecovered = !batterySnapshot.isOnUnpluggedBattery
            || (batterySnapshot.percentage.map { $0 >= batteryGuardThresholdPercent + 5 } ?? true)
        if batteryRecovered {
            batteryGuardNotified = false
        }

        if wantsSleepAssertion && batteryLow {
            releaseSleepAssertionIfHeld()
            if !sleepBlockedByBatteryGuard {
                sleepBlockedByBatteryGuard = true
                if !batteryGuardNotified {
                    batteryGuardNotified = true
                    postBatteryGuardNotification(percentage: batterySnapshot.percentage)
                }
            }
        } else if wantsSleepAssertion {
            if sleepBlockedByBatteryGuard {
                sleepBlockedByBatteryGuard = false
            }
            acquireSleepAssertionIfNeeded(
                downloadingCount: inputs.activeDownloadingCount,
                uploadingCount: inputs.activeUploadingCount
            )
        } else {
            if sleepBlockedByBatteryGuard {
                sleepBlockedByBatteryGuard = false
            }
            releaseSleepAssertionIfHeld()
        }

        if inputs.stackState == .leak || !inputs.stackState.isActiveOrTransitioning || inputs.stackProfile != .full {
            if autoStopState != .off {
                cancelCountdown()
                autoStopState = .off
            }
        } else if vpnReadyForTransfers {
            switch autoStopState {
            case .off:
                break
            case .armed:
                if inputs.activeDownloadingCount == 0 && !inputs.hasQueuedOrDraftTorrents {
                    startAutoStopCountdown()
                }
            case .countdown:
                if inputs.activeDownloadingCount > 0 || inputs.hasQueuedOrDraftTorrents {
                    cancelCountdown()
                    autoStopState = .armed
                }
            }
        }

        emitStateChangeIfNeeded()
    }

    private func emitStateChangeIfNeeded() {
        let reqBg = requiresBackgroundPolling
        let saveEnergy = batterySnapshot.shouldSaveEnergy
        if reqBg != lastReportedRequiresBackgroundPolling
            || autoStopState != lastReportedAutoStopState
            || saveEnergy != lastReportedShouldSaveEnergy {
            lastReportedRequiresBackgroundPolling = reqBg
            lastReportedShouldSaveEnergy = saveEnergy
            lastReportedAutoStopState = autoStopState
            onStateChanged?()
        }
    }

    private func acquireSleepAssertionIfNeeded(downloadingCount: Int, uploadingCount: Int) {
        guard sleepToken == nil else { return }
        let reason: String
        if downloadingCount > 0 {
            reason = "Gluetun Stack active VPN downloads (\(downloadingCount))"
        } else {
            reason = "Gluetun Stack active VPN uploads (\(uploadingCount))"
        }
        sleepToken = sleepClient.beginIdleSleepPrevention(reason: reason)
        if !isPreventingSleep {
            isPreventingSleep = true
        }
    }

    private func releaseSleepAssertionIfHeld() {
        if let token = sleepToken {
            sleepClient.endIdleSleepPrevention(token)
            sleepToken = nil
        }
        if isPreventingSleep {
            isPreventingSleep = false
        }
    }

    private func startAutoStopCountdown() {
        cancelCountdown()
        autoStopState = .countdown(remainingSeconds: autoStopGraceSeconds)
        countdownTask = Task { @MainActor [weak self] in
            guard let self else { return }
            var remaining = self.autoStopGraceSeconds
            while remaining > 0 {
                try? await Task.sleep(nanoseconds: self.countdownTickNanoseconds)
                guard !Task.isCancelled else { return }
                remaining -= 1
                if remaining > 0 {
                    self.autoStopState = .countdown(remainingSeconds: remaining)
                }
            }
            guard !Task.isCancelled else { return }
            self.countdownTask = nil
            self.autoStopState = .off
            self.releaseSleepAssertionIfHeld()
            self.emitStateChangeIfNeeded()
            self.onRequestAutoStop?()
        }
    }

    private func cancelCountdown() {
        countdownTask?.cancel()
        countdownTask = nil
    }

    private func postBatteryGuardNotification(percentage: Int?) {
        let body: String
        if let percentage {
            body = "Mac battery is at \(percentage)% (threshold \(batteryGuardThresholdPercent)%). Idle sleep is allowed again."
        } else {
            body = "Mac battery is low. Idle sleep is allowed again."
        }
        notifications.postNotification(
            identifier: "gluetun-battery-guard",
            title: "Sleep Prevention Paused (Battery Guard)",
            body: body
        )
    }
}
