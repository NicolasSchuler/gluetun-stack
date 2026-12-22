import Foundation

public enum TurtleModeAction: String, CaseIterable, Equatable, Sendable {
    case toggle
    case enable
    case disable
}

public enum FocusTransferAction: String, CaseIterable, Equatable, Sendable {
    case noChange
    case pauseActiveTorrents
    case stopVPN
}

public struct VPNStatusSummary: Equatable, Sendable {
    public let state: String
    public let isRunning: Bool
    public let exitIP: String?
    public let location: String?
    public let vpnMode: String?
    public let forwardedPort: Int?
    public let profile: String
    public let activeDownloads: Int
    public let turtleModeEnabled: Bool
    public let isLeakStopUnconfirmed: Bool

    public init(
        state: String,
        isRunning: Bool,
        exitIP: String?,
        location: String?,
        vpnMode: String?,
        forwardedPort: Int?,
        profile: String,
        activeDownloads: Int,
        turtleModeEnabled: Bool,
        isLeakStopUnconfirmed: Bool = false
    ) {
        self.state = state
        self.isRunning = isRunning
        self.exitIP = exitIP
        self.location = location
        self.vpnMode = vpnMode
        self.forwardedPort = forwardedPort
        self.profile = profile
        self.activeDownloads = activeDownloads
        self.turtleModeEnabled = turtleModeEnabled
        self.isLeakStopUnconfirmed = isLeakStopUnconfirmed
    }

    public var dialogSummary: String {
        if isRunning {
            let ipPart = exitIP ?? "unknown IP"
            let locPart = location.map { " (\($0))" } ?? ""
            let portPart = forwardedPort.map { ", port \($0)" } ?? ""
            let turtlePart = turtleModeEnabled ? ", Turtle Mode on" : ""
            return "VPN is running via \(ipPart)\(locPart)\(portPart)\(turtlePart)."
        }
        if isLeakStopUnconfirmed {
            return "A leak was detected, and the stop isn’t confirmed. \(StackStatus.leakStopUnconfirmedExplanation)"
        }
        if state == StackState.leak.rawValue {
            return "A leak was detected, and the stack was stopped."
        }
        return "VPN is \(state)."
    }
}

/// Totals for Shortcuts. A shortcut can pass its result on to other apps and services,
/// so this never names a torrent.
public struct TransferSummary: Equatable, Sendable {
    public let total: Int
    public let downloading: Int
    public let seeding: Int
    public let paused: Int
    public let downloadBytesPerSecond: Int64
    public let uploadBytesPerSecond: Int64

    public init(torrents: [TorrentItem], transferInfo: GlobalTransferInfo) {
        let running = torrents.filter { !$0.state.isPaused && !$0.state.isError }
        total = torrents.count
        downloading = running.count { !$0.state.isCompleted }
        seeding = running.count { $0.state.isCompleted }
        paused = torrents.count { $0.state.isPaused }
        downloadBytesPerSecond = transferInfo.dlInfoSpeed
        uploadBytesPerSecond = transferInfo.upInfoSpeed
    }

    public var dialogSummary: String {
        guard total > 0 else { return "No torrents are loaded." }
        let speeds = "Down \(TorrentFormatters.formatSpeed(downloadBytesPerSecond)), "
            + "up \(TorrentFormatters.formatSpeed(uploadBytesPerSecond))."
        return "\(downloading) downloading, \(seeding) seeding, \(paused) paused. \(speeds)"
    }
}

public struct RotateIPSummary: Equatable, Sendable {
    public let previousExitIP: String?
    public let newExitIP: String?
    public let ipChanged: Bool

    public init(previousExitIP: String?, newExitIP: String?, ipChanged: Bool) {
        self.previousExitIP = previousExitIP
        self.newExitIP = newExitIP
        self.ipChanged = ipChanged
    }

    public var dialogSummary: String {
        let newIP = newExitIP ?? "unknown IP"
        if ipChanged {
            return "Rotated VPN exit IP to \(newIP)."
        }
        return "Reconnected VPN (exit IP remained \(newIP))."
    }
}

public struct SwitchCountrySummary: Equatable, Sendable {
    public let country: String
    public let reconnected: Bool
    public let exitIP: String?

    public init(country: String, reconnected: Bool, exitIP: String?) {
        self.country = country
        self.reconnected = reconnected
        self.exitIP = exitIP
    }

    public var dialogSummary: String {
        if reconnected {
            let ipPart = exitIP.map { " (\($0))" } ?? ""
            return "Switched VPN country to \(country)\(ipPart)."
        }
        return "Saved \(country) for the next VPN start."
    }
}

public enum IntentActionError: LocalizedError, Equatable, Sendable {
    case appTranslocated
    case notConfigured
    case busy(String)
    case vpnNotRunning(String)
    case vpnOnlyProfile(String)
    case invalidInput(String)
    case operationFailed(String)

    public var errorDescription: String? {
        switch self {
        case .appTranslocated:
            return "Move Gluetun Stack.app into /Applications before running Shortcuts actions."
        case .notConfigured:
            return "Complete the Gluetun Stack Setup Wizard before running Shortcuts actions."
        case let .busy(detail):
            return detail
        case let .vpnNotRunning(detail):
            return detail
        case let .vpnOnlyProfile(detail):
            return detail
        case let .invalidInput(detail):
            return detail
        case let .operationFailed(detail):
            return detail
        }
    }
}

/// Fail-closed bridge between macOS AppIntents / Focus Filters and `AppController`.
///
/// Cold-started intents wait for bootstrap before mutating stack state, refuse
/// unsafe operations (e.g. adding torrents in `.vpnOnly` or while unverified), and
/// persist Focus Filter changes in `UserDefaults` so leaving a Focus mode reverts
/// only the Turtle Mode or torrent pauses that the filter itself applied.
@MainActor
public final class IntentRuntimeBridge: @unchecked Sendable {
    public let controller: AppController

    private static let focusTurtleKey = "focusFilterEnabledTurtleMode"
    private static let focusPausedHashesKey = "focusFilterPausedTorrentHashes"

    private var focusEnabledTurtleMode: Bool {
        get { controller.defaults.bool(forKey: Self.focusTurtleKey) }
        set { controller.defaults.set(newValue, forKey: Self.focusTurtleKey) }
    }

    private var focusPausedTorrentHashes: [String] {
        get { controller.defaults.stringArray(forKey: Self.focusPausedHashesKey) ?? [] }
        set {
            if newValue.isEmpty {
                controller.defaults.removeObject(forKey: Self.focusPausedHashesKey)
            } else {
                controller.defaults.set(newValue, forKey: Self.focusPausedHashesKey)
            }
        }
    }

    public init(controller: AppController) {
        self.controller = controller
    }

    public func clearPersistedFocusState() {
        focusEnabledTurtleMode = false
        focusPausedTorrentHashes = []
    }

    public func ensureReady(probe: Bool = true) async throws {
        if controller.environment.isRunningFromDiskImageOrTranslocation {
            throw IntentActionError.appTranslocated
        }
        controller.bootstrap()
        let shouldProbe = probe || !controller.hasFreshMonitorStatus(within: 15)
        await controller.refreshStatus(probe: shouldProbe)
        if !controller.hasLoadedStatus || controller.statusLoadError != nil {
            let reason = controller.statusLoadError ?? "The status hasn’t loaded yet."
            throw IntentActionError.operationFailed("Couldn’t read the stack status. \(reason)")
        }
        if !controller.status.configured.isReadyForDashboard {
            throw IntentActionError.notConfigured
        }
    }

    public func statusSummary() -> VPNStatusSummary {
        let s = controller.status
        return VPNStatusSummary(
            state: s.state.rawValue,
            isRunning: s.state == .running,
            exitIP: s.vpn.exitIp,
            location: s.vpn.locationLabel,
            vpnMode: s.vpn.mode ?? s.config.vpnMode,
            forwardedPort: s.vpn.forwardedPort,
            profile: s.profile.rawValue,
            activeDownloads: controller.torrents.activeDownloadingCount,
            turtleModeEnabled: controller.torrents.isTurtleModeEnabled,
            isLeakStopUnconfirmed: s.isLeakStopUnconfirmed
        )
    }

    public func getStatus() async throws -> VPNStatusSummary {
        if controller.environment.isRunningFromDiskImageOrTranslocation {
            throw IntentActionError.appTranslocated
        }
        controller.bootstrap()
        await controller.refreshStatus(probe: !controller.hasFreshMonitorStatus(within: 15))
        if !controller.hasLoadedStatus || controller.statusLoadError != nil {
            let reason = controller.statusLoadError ?? "The status hasn’t loaded yet."
            throw IntentActionError.operationFailed("Couldn’t read the stack status. \(reason)")
        }
        if controller.status.isVerifiedForTorrents {
            if controller.torrents.authState != .authenticated {
                await controller.torrents.attemptAutomaticLoginOnce()
            }
            if controller.torrents.authState == .authenticated {
                await controller.torrents.refreshNow()
            }
        }
        return statusSummary()
    }

    public func startVPN(wakeVM: Bool = false) async throws -> VPNStatusSummary {
        try await ensureReady(probe: true)
        if controller.status.state == .running {
            return statusSummary()
        }
        try requireConfirmedLeakStop()
        guard controller.canMutateStack else {
            throw IntentActionError.busy("Another Gluetun Stack operation is already in progress.")
        }
        await controller.startStack(autoStartVM: wakeVM)
        if let err = controller.lastErrorMessage {
            throw IntentActionError.operationFailed(err)
        }
        guard controller.status.state == .running else {
            throw IntentActionError.operationFailed(
                "VPN did not reach verified running state (current state: \(controller.status.state.rawValue))."
            )
        }
        return statusSummary()
    }

    /// Refuses to start while a leaked stack may still be running.
    private func requireConfirmedLeakStop() throws {
        guard !controller.status.isLeakStopUnconfirmed else {
            throw IntentActionError.operationFailed(
                "A leak was detected, and the stop isn’t confirmed. \(StackStatus.leakStopUnconfirmedExplanation)"
            )
        }
    }

    public func stopVPN() async throws -> VPNStatusSummary {
        try await ensureReady(probe: true)
        clearPersistedFocusState()
        if !controller.status.mayHaveRunningContainers {
            return statusSummary()
        }
        guard controller.canStopStack else {
            throw IntentActionError.busy("Another Gluetun Stack operation is already in progress.")
        }
        await controller.stopStack()
        if let err = controller.lastErrorMessage {
            throw IntentActionError.operationFailed(err)
        }
        try requireConfirmedLeakStop()
        return statusSummary()
    }

    public func rotateExitIP() async throws -> RotateIPSummary {
        try await ensureReady(probe: true)
        guard controller.status.state.isActiveOrTransitioning else {
            throw IntentActionError.vpnNotRunning("Start the VPN before rotating the exit IP.")
        }
        guard controller.canMutateStack else {
            throw IntentActionError.busy("Another Gluetun Stack operation is already in progress.")
        }
        let previousIP = controller.status.vpn.exitIp
        guard let result = await controller.reconnectStack(detail: "Rotating exit IP…") else {
            throw IntentActionError.operationFailed(
                controller.lastErrorMessage ?? "Could not rotate VPN exit IP."
            )
        }
        if result.status != "reconnected" {
            throw IntentActionError.operationFailed(
                result.error ?? controller.lastErrorMessage ?? "VPN reconnect did not succeed."
            )
        }
        return RotateIPSummary(
            previousExitIP: result.previousExitIp ?? previousIP,
            newExitIP: result.exitIp ?? controller.status.vpn.exitIp,
            ipChanged: result.ipChanged ?? ((result.previousExitIp ?? previousIP) != (result.exitIp ?? controller.status.vpn.exitIp))
        )
    }

    public func availableCountries() async -> [CountryEntry] {
        controller.bootstrap()
        if controller.countryCatalog == nil {
            await controller.loadCountries(forMode: nil)
        }
        return controller.countryCatalog?.countries ?? []
    }

    public func switchCountry(_ rawCountry: String) async throws -> SwitchCountrySummary {
        try await ensureReady(probe: true)
        let trimmed = rawCountry.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw IntentActionError.invalidInput("Choose a VPN country.")
        }
        guard controller.canMutateStack else {
            throw IntentActionError.busy("Another Gluetun Stack operation is already in progress.")
        }
        if controller.countryCatalog == nil {
            await controller.loadCountries(forMode: nil)
        }
        if let catalog = controller.countryCatalog,
           !catalog.countries.isEmpty,
           !catalog.countries.contains(where: { $0.name.caseInsensitiveCompare(trimmed) == .orderedSame }) {
            throw IntentActionError.invalidInput(
                "\(trimmed) is not supported in the current VPN mode (\(controller.effectiveVpnMode.shortTitle))."
            )
        }
        let canonical = controller.countryCatalog?.countries.first(
            where: { $0.name.caseInsensitiveCompare(trimmed) == .orderedSame }
        )?.name ?? trimmed

        let wasRunning = controller.status.state.isActiveOrTransitioning
        await controller.quickSelectCountries([canonical], label: canonical)
        if let err = controller.lastErrorMessage {
            throw IntentActionError.operationFailed(err)
        }
        return SwitchCountrySummary(
            country: canonical,
            reconnected: wasRunning && controller.status.state == .running,
            exitIP: controller.status.vpn.exitIp
        )
    }

    @discardableResult
    public func setTurtleMode(_ action: TurtleModeAction) async throws -> Bool {
        try await requireTransfers(purpose: "changing Turtle Mode")
        do {
            switch action {
            case .toggle:
                return try await controller.torrents.toggleTurtleMode()
            case .enable:
                return try await controller.torrents.setTurtleMode(enabled: true)
            case .disable:
                return try await controller.torrents.setTurtleMode(enabled: false)
            }
        } catch {
            throw IntentActionError.operationFailed(error.localizedDescription)
        }
    }

    /// Everything that reads or changes transfers needs a verified tunnel and a session.
    private func requireTransfers(purpose: String) async throws {
        try await ensureReady(probe: false)
        guard controller.status.profile == .full else {
            throw IntentActionError.vpnOnlyProfile("qBittorrent is off in the VPN Only profile.")
        }
        guard controller.status.isVerifiedForTorrents else {
            throw IntentActionError.vpnNotRunning("Start the VPN before \(purpose).")
        }
        if controller.torrents.authState != .authenticated {
            await controller.torrents.attemptAutomaticLoginOnce()
        }
        guard controller.torrents.authState == .authenticated else {
            throw IntentActionError.operationFailed(
                "Gluetun Stack isn’t signed in to qBittorrent. Open the app and enter the Web UI password."
            )
        }
    }

    public func pauseAllTorrents() async throws -> TransferSummary {
        try await requireTransfers(purpose: "pausing torrents")
        do {
            try await controller.torrents.pauseHashes(["all"])
        } catch {
            throw IntentActionError.operationFailed(error.localizedDescription)
        }
        // Otherwise leaving a Focus would resume what this asked to pause.
        focusPausedTorrentHashes = []
        return transferSummary()
    }

    public func resumeAllTorrents() async throws -> TransferSummary {
        try await requireTransfers(purpose: "resuming torrents")
        do {
            try await controller.torrents.resumeHashes(["all"])
        } catch {
            throw IntentActionError.operationFailed(error.localizedDescription)
        }
        return transferSummary()
    }

    public func currentTransferSummary() async throws -> TransferSummary {
        try await requireTransfers(purpose: "asking for transfers")
        await controller.torrents.refreshNow()
        return transferSummary()
    }

    private func transferSummary() -> TransferSummary {
        TransferSummary(torrents: controller.torrents.torrents, transferInfo: controller.torrents.transferInfo)
    }

    public func addTorrent(
        magnetURI: String? = nil,
        torrentData: Data? = nil,
        filename: String? = nil,
        subfolder: String = "",
        startPaused: Bool = false,
        startVPNIfStopped: Bool = false
    ) async throws -> String {
        try await ensureReady(probe: false)
        guard controller.status.profile == .full else {
            throw IntentActionError.vpnOnlyProfile("Torrents are disabled in VPN-only profile.")
        }
        if case let .failure(err) = TorrentInputParser.validateSubfolder(subfolder) {
            throw IntentActionError.invalidInput(err.localizedDescription)
        }

        let source: IncomingTorrentSource
        if let data = torrentData, !data.isEmpty {
            do {
                source = try TorrentInputParser.parseTorrentData(
                    data,
                    filename: filename ?? "Shortcut.torrent"
                )
            } catch {
                throw IntentActionError.invalidInput(error.localizedDescription)
            }
        } else if let magnet = magnetURI?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !magnet.isEmpty {
            guard let parsed = TorrentInputParser.parseMagnetURI(magnet) else {
                throw IntentActionError.invalidInput(TorrentInputError.invalidMagnet.localizedDescription)
            }
            source = parsed
        } else {
            throw IntentActionError.invalidInput("Provide either a magnet link or a .torrent file.")
        }
        try requireConfirmedLeakStop()

        if controller.status.isVerifiedForTorrents && controller.torrents.authState != .authenticated {
            await controller.torrents.attemptAutomaticLoginOnce()
        }

        let options = AddTorrentOptions(subfolder: subfolder, startPaused: startPaused)
        await controller.torrents.submitOrQueue(
            source: source,
            options: options,
            startVpnIfNeeded: startVPNIfStopped
        )
        if let err = controller.torrents.errorMessage {
            throw IntentActionError.operationFailed(err)
        }
        if controller.status.isVerifiedForTorrents && controller.torrents.authState == .authenticated {
            return "Added \(source.displayName)."
        }
        if startVPNIfStopped {
            return "Queued \(source.displayName) and started VPN verification."
        }
        return "Queued \(source.displayName) safely until the VPN is running."
    }

    public func applyFocusFilter(
        enableTurtleMode: Bool,
        transferAction: FocusTransferAction
    ) async throws {
        try await ensureReady(probe: transferAction == .stopVPN)

        if transferAction == .stopVPN {
            clearPersistedFocusState()
            if controller.status.mayHaveRunningContainers && controller.canStopStack {
                await controller.stopStack()
            }
            return
        }

        guard controller.status.isVerifiedForTorrents else {
            if !enableTurtleMode || controller.status.state == .leak || controller.status.state == .stopped {
                focusEnabledTurtleMode = false
            }
            if transferAction == .noChange || controller.status.state == .leak || controller.status.state == .stopped {
                focusPausedTorrentHashes = []
            }
            return
        }

        if controller.torrents.authState != .authenticated {
            await controller.torrents.attemptAutomaticLoginOnce()
        }
        guard controller.torrents.authState == .authenticated else {
            return
        }

        if enableTurtleMode {
            if !controller.torrents.isTurtleModeEnabled {
                _ = try await controller.torrents.setTurtleMode(enabled: true)
                focusEnabledTurtleMode = true
            }
        } else if focusEnabledTurtleMode {
            _ = try await controller.torrents.setTurtleMode(enabled: false)
            focusEnabledTurtleMode = false
        }

        switch transferAction {
        case .pauseActiveTorrents:
            await controller.torrents.refreshNow()
            let activeHashes = controller.torrents.activeTorrentHashes()
            if !activeHashes.isEmpty {
                try await controller.torrents.pauseHashes(activeHashes)
                focusPausedTorrentHashes = activeHashes
            }
        case .noChange:
            let saved = focusPausedTorrentHashes
            if !saved.isEmpty {
                focusPausedTorrentHashes = []
                try await controller.torrents.resumeHashes(saved)
            }
        case .stopVPN:
            break
        }
    }
}
