import AppKit
import Darwin
import Foundation
import Observation

public struct DiskVolumeSnapshot: Equatable, Sendable {
    public let pathExists: Bool
    public let isWritable: Bool
    public let isExternalVolume: Bool
    public let volumeName: String?
    public let volumeIdentifier: String?
    public let deviceID: Int32?
    public let hostAvailableBytes: Int64?

    public init(
        pathExists: Bool = true,
        isWritable: Bool = true,
        isExternalVolume: Bool = false,
        volumeName: String? = nil,
        volumeIdentifier: String? = nil,
        deviceID: Int32? = nil,
        hostAvailableBytes: Int64? = nil
    ) {
        self.pathExists = pathExists
        self.isWritable = isWritable
        self.isExternalVolume = isExternalVolume
        self.volumeName = volumeName
        self.volumeIdentifier = volumeIdentifier
        self.deviceID = deviceID
        self.hostAvailableBytes = hostAvailableBytes
    }
}

public protocol VolumeProbeProvider: AnyObject, Sendable {
    func probe(downloadsPath: String) -> DiskVolumeSnapshot
}

public final class HostVolumeProbeProvider: VolumeProbeProvider, @unchecked Sendable {
    public init() {}

    public func probe(downloadsPath: String) -> DiskVolumeSnapshot {
        let fm = FileManager.default
        let isVolumesPath = downloadsPath.hasPrefix("/Volumes/")
        let inferredVolumeName: String? = {
            guard isVolumesPath else { return nil }
            let rest = downloadsPath.dropFirst("/Volumes/".count)
            let name = rest.split(separator: "/", maxSplits: 1).first.map(String.init)
            return (name?.isEmpty == false) ? name : nil
        }()

        var isDir: ObjCBool = false
        let exists = fm.fileExists(atPath: downloadsPath, isDirectory: &isDir) && isDir.boolValue
        guard exists else {
            return DiskVolumeSnapshot(
                pathExists: false,
                isWritable: false,
                isExternalVolume: isVolumesPath,
                volumeName: inferredVolumeName,
                volumeIdentifier: nil,
                deviceID: nil,
                hostAvailableBytes: nil
            )
        }

        let writable = fm.isWritableFile(atPath: downloadsPath)
        var st = stat()
        let devID: Int32? = (stat(downloadsPath, &st) == 0) ? st.st_dev : nil

        let url = URL(fileURLWithPath: downloadsPath)
        let keys: Set<URLResourceKey> = [
            .volumeAvailableCapacityKey,
            .volumeNameKey,
            .volumeUUIDStringKey,
            .volumeIsRemovableKey,
            .volumeIsInternalKey,
        ]
        let values = try? url.resourceValues(forKeys: keys)
        let hostFree = values?.volumeAvailableCapacity.map { Int64($0) }
        let volName = values?.volumeName ?? inferredVolumeName
        let volUUID = values?.volumeUUIDString
        let isExternal = isVolumesPath
            || (values?.volumeIsRemovable == true)
            || (values?.volumeIsInternal == false)

        return DiskVolumeSnapshot(
            pathExists: true,
            isWritable: writable,
            isExternalVolume: isExternal,
            volumeName: volName,
            volumeIdentifier: volUUID,
            deviceID: devID,
            hostAvailableBytes: hostFree
        )
    }
}

public enum DiskGuardAlertState: Equatable, Sendable {
    case healthy
    case lowDiskWarning(freeBytes: Int64)
    case lowDiskPaused(freeBytes: Int64, pausedCount: Int)
    case driveDetachedWhileStopped(volumeName: String)
    case driveDetachedWhileRunning(volumeName: String, reconnectedNeedsRestart: Bool)
}

public struct DiskGuardInputs: Equatable, Sendable {
    public let stackState: StackState
    public let stackProfile: StackProfile
    public let authState: TorrentAuthState
    public let downloadsPath: String?
    public let containerFreeBytes: Int64?
    public let activeDownloadingHashes: [String]

    public init(
        stackState: StackState = .stopped,
        stackProfile: StackProfile = .full,
        authState: TorrentAuthState = .unknown,
        downloadsPath: String? = nil,
        containerFreeBytes: Int64? = nil,
        activeDownloadingHashes: [String] = []
    ) {
        self.stackState = stackState
        self.stackProfile = stackProfile
        self.authState = authState
        self.downloadsPath = downloadsPath
        self.containerFreeBytes = containerFreeBytes
        self.activeDownloadingHashes = activeDownloadingHashes
    }
}

/// Guards downloads against low disk space and detached external volumes.
///
/// Combines host `URLResourceValues` volume probes with qBittorrent's reported
/// `/downloads` free space (`min(host, container)`), applies a 2 GB hysteresis
/// band before clearing warnings, and auto-pauses active downloads if an external
/// `/Volumes/...` mount detaches while the container bind mount is live.
@MainActor
@Observable
public final class DiskGuardManager {
    public static let warnThresholdOptionsGB: [Int] = [5, 10, 20, 50]
    public static let pauseThresholdOptionsGB: [Int] = [2, 5, 10, 20]
    private static let hysteresisGB: Int64 = 2
    private static let bytesPerGB: Int64 = 1_000_000_000

    public var lowDiskSafetyPauseEnabled: Bool {
        didSet {
            guard lowDiskSafetyPauseEnabled != oldValue else { return }
            defaults.set(lowDiskSafetyPauseEnabled, forKey: Self.lowDiskEnabledKey)
            evaluate(with: volumeSnapshot)
        }
    }

    public var warnThresholdGB: Int {
        didSet {
            let clamped = max(warnThresholdGB, pauseThresholdGB + 1)
            if clamped != warnThresholdGB {
                warnThresholdGB = clamped
                return
            }
            guard clamped != oldValue else { return }
            defaults.set(clamped, forKey: Self.warnThresholdKey)
            evaluate(with: volumeSnapshot)
        }
    }

    public var pauseThresholdGB: Int {
        didSet {
            let clamped = min(max(pauseThresholdGB, 1), 100)
            if clamped != pauseThresholdGB {
                pauseThresholdGB = clamped
                return
            }
            guard clamped != oldValue else { return }
            defaults.set(clamped, forKey: Self.pauseThresholdKey)
            if warnThresholdGB <= clamped {
                warnThresholdGB = clamped + 5
            }
            evaluate(with: volumeSnapshot)
        }
    }

    public private(set) var effectiveFreeBytes: Int64?
    public private(set) var volumeSnapshot: DiskVolumeSnapshot = DiskVolumeSnapshot()
    public private(set) var alertState: DiskGuardAlertState = .healthy
    public private(set) var autoPausedHashes: [String] = []

    @ObservationIgnored public var onPauseActiveDownloads: (([String]) -> Void)?
    @ObservationIgnored public var onStateChanged: (() -> Void)?

    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let probeProvider: any VolumeProbeProvider
    @ObservationIgnored private let workspaceNotificationCenter: NotificationCenter
    @ObservationIgnored private let notifications: any NotificationService
    @ObservationIgnored private let asyncProbingEnabled: Bool
    @ObservationIgnored private let probeThrottleSeconds: TimeInterval
    @ObservationIgnored private let probeQueue = DispatchQueue(
        label: "io.github.nicolasschuler.gluetun-stack.disk-probe",
        qos: .utility
    )

    @ObservationIgnored nonisolated(unsafe) private var mountObserver: NSObjectProtocol?
    @ObservationIgnored nonisolated(unsafe) private var unmountObserver: NSObjectProtocol?

    @ObservationIgnored private var lastInputs = DiskGuardInputs()
    @ObservationIgnored private var lastProbedPath: String?
    @ObservationIgnored private var lastProbeTimestamp: Date?
    @ObservationIgnored private var probeInFlight = false
    @ObservationIgnored private var runningBaselineDeviceID: Int32?
    @ObservationIgnored private var runningBaselineVolumeID: String?
    @ObservationIgnored private var detachedWhileRunning = false
    @ObservationIgnored private var detachedVolumeName: String?
    @ObservationIgnored private var lowDiskPausedNotified = false
    @ObservationIgnored private var isMonitoringVolumes = false
    @ObservationIgnored private var lastReportedRequiresBackgroundPolling = false
    @ObservationIgnored private var lastReportedAlertState: DiskGuardAlertState = .healthy

    private static let lowDiskEnabledKey = "diskGuardLowDiskPauseEnabled"
    // The key names predate decimal gigabytes; the saved numbers carry over.
    private static let warnThresholdKey = "diskGuardWarnThresholdGiB"
    private static let pauseThresholdKey = "diskGuardPauseThresholdGiB"

    public init(
        defaults: UserDefaults = .standard,
        probeProvider: any VolumeProbeProvider = HostVolumeProbeProvider(),
        workspaceNotificationCenter: NotificationCenter = NSWorkspace.shared.notificationCenter,
        notifications: any NotificationService = SystemNotificationService(),
        asyncProbingEnabled: Bool = true,
        probeThrottleSeconds: TimeInterval = 10.0
    ) {
        self.defaults = defaults
        self.probeProvider = probeProvider
        self.workspaceNotificationCenter = workspaceNotificationCenter
        self.notifications = notifications
        self.asyncProbingEnabled = asyncProbingEnabled
        self.probeThrottleSeconds = max(probeThrottleSeconds, 0)

        self.lowDiskSafetyPauseEnabled = defaults.bool(forKey: Self.lowDiskEnabledKey)
        let savedPause = max(defaults.object(forKey: Self.pauseThresholdKey) as? Int ?? 5, 1)
        let savedWarn = defaults.object(forKey: Self.warnThresholdKey) as? Int ?? 10
        self.pauseThresholdGB = savedPause
        self.warnThresholdGB = max(savedWarn, savedPause + 1)
    }

    deinit {
        if let obs = mountObserver {
            workspaceNotificationCenter.removeObserver(obs)
        }
        if let obs = unmountObserver {
            workspaceNotificationCenter.removeObserver(obs)
        }
    }

    public var isDriveDetachedWhileStopped: Bool {
        if case .driveDetachedWhileStopped = alertState { return true }
        return false
    }

    public var isLowDiskWarningOrPaused: Bool {
        switch alertState {
        case .lowDiskWarning, .lowDiskPaused:
            return true
        default:
            return false
        }
    }

    public var requiresBackgroundPolling: Bool {
        lowDiskSafetyPauseEnabled && !lastInputs.activeDownloadingHashes.isEmpty
    }

    public func startMonitoring() {
        guard !isMonitoringVolumes else { return }
        isMonitoringVolumes = true
        mountObserver = workspaceNotificationCenter.addObserver(
            forName: NSWorkspace.didMountNotification,
            object: nil,
            queue: nil
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.recheckNow()
            }
        }
        unmountObserver = workspaceNotificationCenter.addObserver(
            forName: NSWorkspace.didUnmountNotification,
            object: nil,
            queue: nil
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.recheckNow()
            }
        }
    }

    public func stopMonitoring() {
        if let obs = mountObserver {
            workspaceNotificationCenter.removeObserver(obs)
            mountObserver = nil
        }
        if let obs = unmountObserver {
            workspaceNotificationCenter.removeObserver(obs)
            unmountObserver = nil
        }
        isMonitoringVolumes = false
    }

    public func recheckNow() {
        lastProbeTimestamp = nil
        triggerProbeAndEvaluate(forceProbe: true)
    }

    public func clearAutoPausedHashes() {
        if !autoPausedHashes.isEmpty {
            autoPausedHashes = []
        }
        lowDiskPausedNotified = false
        if case .lowDiskPaused(let freeBytes, _) = alertState {
            let warnBytes = Int64(warnThresholdGB) * Self.bytesPerGB
            let next: DiskGuardAlertState = freeBytes <= warnBytes ? .lowDiskWarning(freeBytes: freeBytes) : .healthy
            if alertState != next {
                alertState = next
            }
        }
        emitStateChangeIfNeeded()
    }

    public func reconcile(_ inputs: DiskGuardInputs) {
        let stateChanged = inputs.stackState != lastInputs.stackState
            || inputs.downloadsPath != lastInputs.downloadsPath
            || inputs.stackProfile != lastInputs.stackProfile
        lastInputs = inputs
        triggerProbeAndEvaluate(forceProbe: stateChanged)
    }

    private func triggerProbeAndEvaluate(forceProbe: Bool) {
        let inputs = lastInputs
        guard inputs.stackProfile == .full else {
            evaluate(with: DiskVolumeSnapshot())
            return
        }
        guard let path = inputs.downloadsPath, !path.isEmpty else {
            evaluate(with: DiskVolumeSnapshot())
            return
        }

        if !asyncProbingEnabled {
            let probed = probeProvider.probe(downloadsPath: path)
            lastProbedPath = path
            lastProbeTimestamp = Date()
            evaluate(with: probed)
            return
        }

        let now = Date()
        let shouldProbe: Bool
        if forceProbe || lastProbedPath != path || lastProbeTimestamp == nil {
            shouldProbe = true
        } else if let last = lastProbeTimestamp, now.timeIntervalSince(last) >= probeThrottleSeconds {
            shouldProbe = true
        } else {
            shouldProbe = false
        }

        if !shouldProbe || probeInFlight {
            evaluate(with: volumeSnapshot)
            return
        }

        probeInFlight = true
        let provider = probeProvider
        let targetPath = path
        probeQueue.async { [weak self] in
            let probed = provider.probe(downloadsPath: targetPath)
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.probeInFlight = false
                self.lastProbedPath = targetPath
                self.lastProbeTimestamp = Date()
                self.evaluate(with: probed)
            }
        }
    }

    private func evaluate(with probed: DiskVolumeSnapshot) {
        let inputs = lastInputs
        guard inputs.stackProfile == .full else {
            if effectiveFreeBytes != nil { effectiveFreeBytes = nil }
            if alertState != .healthy { alertState = .healthy }
            resetRunningBaseline()
            emitStateChangeIfNeeded()
            return
        }

        if volumeSnapshot != probed {
            volumeSnapshot = probed
        }

        let computedFree = Self.combinedFreeBytes(
            hostBytes: probed.hostAvailableBytes,
            containerBytes: inputs.containerFreeBytes
        )
        if effectiveFreeBytes != computedFree {
            effectiveFreeBytes = computedFree
        }

        if !inputs.stackState.isActiveOrTransitioning {
            resetRunningBaseline()
            let nextAlert: DiskGuardAlertState
            if let path = inputs.downloadsPath, !path.isEmpty, (!probed.pathExists || !probed.isWritable) {
                let vol = probed.volumeName ?? URL(fileURLWithPath: path).lastPathComponent
                nextAlert = .driveDetachedWhileStopped(volumeName: vol)
            } else {
                nextAlert = .healthy
            }
            if alertState != nextAlert {
                alertState = nextAlert
            }
            emitStateChangeIfNeeded()
            return
        }

        if inputs.stackState == .running, let path = inputs.downloadsPath, !path.isEmpty {
            if runningBaselineDeviceID == nil && probed.pathExists {
                runningBaselineDeviceID = probed.deviceID
                runningBaselineVolumeID = probed.volumeIdentifier
            }

            let deviceChanged: Bool = {
                if let baseDev = runningBaselineDeviceID, let curDev = probed.deviceID, baseDev != curDev {
                    return true
                }
                if let baseVol = runningBaselineVolumeID, let curVol = probed.volumeIdentifier, baseVol != curVol {
                    return true
                }
                return false
            }()

            if !probed.pathExists || !probed.isWritable || deviceChanged {
                let vol = probed.volumeName ?? detachedVolumeName ?? URL(fileURLWithPath: path).lastPathComponent
                if !detachedWhileRunning {
                    detachedWhileRunning = true
                    detachedVolumeName = vol
                    if !inputs.activeDownloadingHashes.isEmpty {
                        onPauseActiveDownloads?(inputs.activeDownloadingHashes)
                    }
                    notifications.postNotification(
                        identifier: "gluetun-drive-detached",
                        title: "Downloads Drive Disconnected",
                        body: "Paused active downloads because \(vol) became unavailable. Reconnect the drive and restart the VPN."
                    )
                }
                let nextAlert: DiskGuardAlertState = .driveDetachedWhileRunning(
                    volumeName: vol,
                    reconnectedNeedsRestart: probed.pathExists && probed.isWritable && deviceChanged
                )
                if alertState != nextAlert {
                    alertState = nextAlert
                }
                emitStateChangeIfNeeded()
                return
            } else if detachedWhileRunning {
                let vol = probed.volumeName ?? detachedVolumeName ?? "Downloads drive"
                let nextAlert: DiskGuardAlertState = .driveDetachedWhileRunning(
                    volumeName: vol,
                    reconnectedNeedsRestart: true
                )
                if alertState != nextAlert {
                    alertState = nextAlert
                }
                emitStateChangeIfNeeded()
                return
            }
        }

        guard let freeBytes = computedFree else {
            if alertState != .healthy { alertState = .healthy }
            emitStateChangeIfNeeded()
            return
        }

        let warnBytes = Int64(warnThresholdGB) * Self.bytesPerGB
        let pauseBytes = Int64(pauseThresholdGB) * Self.bytesPerGB
        let recoveryBytes = warnBytes + (Self.hysteresisGB * Self.bytesPerGB)

        if freeBytes >= recoveryBytes {
            lowDiskPausedNotified = false
        }

        if lowDiskSafetyPauseEnabled && inputs.stackState == .running && inputs.authState == .authenticated {
            if freeBytes <= pauseBytes {
                let toPause = inputs.activeDownloadingHashes.filter { !autoPausedHashes.contains($0) }
                if !toPause.isEmpty {
                    autoPausedHashes.append(contentsOf: toPause)
                    onPauseActiveDownloads?(toPause)
                    if !lowDiskPausedNotified {
                        lowDiskPausedNotified = true
                        notifications.postNotification(
                            identifier: "gluetun-low-disk-pause",
                            title: "Low Disk Space — Downloads Paused",
                            body: "Free space dropped to \(TorrentFormatters.formatBytes(freeBytes)) (threshold \(pauseThresholdGB) GB). Active downloads were paused."
                        )
                    }
                }
                let nextAlert: DiskGuardAlertState = !autoPausedHashes.isEmpty
                    ? .lowDiskPaused(freeBytes: freeBytes, pausedCount: autoPausedHashes.count)
                    : .lowDiskWarning(freeBytes: freeBytes)
                if alertState != nextAlert {
                    alertState = nextAlert
                }
                emitStateChangeIfNeeded()
                return
            }
        }

        let nextAlert: DiskGuardAlertState
        if !autoPausedHashes.isEmpty {
            nextAlert = .lowDiskPaused(freeBytes: freeBytes, pausedCount: autoPausedHashes.count)
        } else if freeBytes <= warnBytes {
            nextAlert = .lowDiskWarning(freeBytes: freeBytes)
        } else if case .lowDiskWarning = alertState, freeBytes < recoveryBytes {
            nextAlert = .lowDiskWarning(freeBytes: freeBytes)
        } else {
            nextAlert = .healthy
        }
        if alertState != nextAlert {
            alertState = nextAlert
        }
        emitStateChangeIfNeeded()
    }

    private func emitStateChangeIfNeeded() {
        let reqBg = requiresBackgroundPolling
        if reqBg != lastReportedRequiresBackgroundPolling || alertState != lastReportedAlertState {
            lastReportedRequiresBackgroundPolling = reqBg
            lastReportedAlertState = alertState
            onStateChanged?()
        }
    }

    private func resetRunningBaseline() {
        runningBaselineDeviceID = nil
        runningBaselineVolumeID = nil
        detachedWhileRunning = false
        detachedVolumeName = nil
        if !autoPausedHashes.isEmpty {
            autoPausedHashes = []
        }
        lowDiskPausedNotified = false
    }

    public static func combinedFreeBytes(hostBytes: Int64?, containerBytes: Int64?) -> Int64? {
        let validHost = hostBytes.flatMap { $0 >= 0 ? $0 : nil }
        let validContainer = containerBytes.flatMap { $0 >= 0 ? $0 : nil }
        switch (validHost, validContainer) {
        case let (h?, c?): return min(h, c)
        case let (h?, nil): return h
        case let (nil, c?): return c
        case (nil, nil): return nil
        }
    }
}
