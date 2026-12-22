import Foundation
import Network
import Observation

/// What to do when the Mac joins a metered connection. Opt-in.
public enum MeteredNetworkAction: String, CaseIterable, Identifiable, Sendable {
    case none
    case turtleMode
    case pauseTransfers
    case stopVPN

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .none: return "Do Nothing"
        case .turtleMode: return "Turn On Turtle Mode"
        case .pauseTransfers: return "Pause All Transfers"
        case .stopVPN: return "Stop the VPN"
        }
    }
}

/// The parts of `NWPath` the guard needs.
public struct NetworkPathSnapshot: Equatable, Sendable {
    public let isConnected: Bool
    /// Cellular and personal hotspots.
    public let isExpensive: Bool
    /// Low Data Mode is on for this network.
    public let isConstrained: Bool

    public init(isConnected: Bool = true, isExpensive: Bool = false, isConstrained: Bool = false) {
        self.isConnected = isConnected
        self.isExpensive = isExpensive
        self.isConstrained = isConstrained
    }

    public var isMetered: Bool { isExpensive || isConstrained }
}

public protocol NetworkPathProvider: AnyObject {
    func startObserving(_ handler: @escaping @Sendable (NetworkPathSnapshot) -> Void)
    func stopObserving()
}

public final class NoOpNetworkPathProvider: NetworkPathProvider {
    public init() {}
    public func startObserving(_ handler: @escaping @Sendable (NetworkPathSnapshot) -> Void) {}
    public func stopObserving() {}
}

public final class SystemNetworkPathProvider: NetworkPathProvider {
    private var monitor: NWPathMonitor?

    public init() {}

    deinit {
        stopObserving()
    }

    public func startObserving(_ handler: @escaping @Sendable (NetworkPathSnapshot) -> Void) {
        stopObserving()
        // A cancelled monitor can't be started again.
        let monitor = NWPathMonitor()
        monitor.pathUpdateHandler = { path in
            handler(
                NetworkPathSnapshot(
                    isConnected: path.status == .satisfied,
                    isExpensive: path.isExpensive,
                    isConstrained: path.isConstrained
                )
            )
        }
        monitor.start(queue: DispatchQueue(label: "io.github.nicolasschuler.gluetun-stack.network-path", qos: .utility))
        self.monitor = monitor
    }

    public func stopObserving() {
        monitor?.cancel()
        monitor = nil
    }
}

/// What the guard changed, so that the app can offer to undo exactly that.
public enum MeteredNetworkChange: Equatable, Sendable {
    case turnedOnTurtleMode
    case pausedTransfers(hashes: [String])
    case stoppedVPN
}

public enum MeteredNetworkOutcome: Equatable, Sendable {
    /// Not possible yet, for example while the stack starts. Tried again later.
    case notReady
    /// Settled without a change: nothing was running, or it was already slowed down.
    case nothingToDo
    case changed(MeteredNetworkChange)
}

/// Acts once each time the Mac joins a metered or Low Data Mode connection.
///
/// It never resumes anything by itself: going back to a normal network only changes what
/// the notice says. Losing the network isn't a transition, so a hotspot that drops for a
/// moment doesn't trigger a second action after the user chose to resume.
@MainActor
@Observable
public final class MeteredNetworkGuard {
    public var action: MeteredNetworkAction {
        didSet {
            guard action != oldValue else { return }
            defaults.set(action.rawValue, forKey: Self.actionKey)
            isPending = false
            updateObservation()
            // Slowing down applies right away on a hotspot. Stopping the VPN from a
            // settings menu would be a surprise, so that waits for the next network.
            if isMetered && (action == .turtleMode || action == .pauseTransfers) {
                isPending = true
                runPendingAction()
            }
        }
    }

    public private(set) var isMetered = false
    /// What the last action changed, until the user undoes or dismisses it.
    public private(set) var change: MeteredNetworkChange?

    /// Carries out the action. Set by `AppController`, which owns the stack.
    @ObservationIgnored public var perform: ((MeteredNetworkAction) async -> MeteredNetworkOutcome)?

    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let provider: any NetworkPathProvider
    @ObservationIgnored private var isMonitoring = false
    @ObservationIgnored private var isObserving = false
    @ObservationIgnored private var isPending = false
    @ObservationIgnored private var hasSeenNetwork = false
    @ObservationIgnored private var runningTask: Task<Void, Never>?

    private static let actionKey = "meteredNetworkAction"

    public init(defaults: UserDefaults = .standard, provider: any NetworkPathProvider = SystemNetworkPathProvider()) {
        self.defaults = defaults
        self.provider = provider
        self.action = defaults.string(forKey: Self.actionKey).flatMap(MeteredNetworkAction.init) ?? .none
    }

    public func startMonitoring() {
        isMonitoring = true
        updateObservation()
    }

    public func stopMonitoring() {
        isMonitoring = false
        updateObservation()
        runningTask?.cancel()
        runningTask = nil
    }

    /// The network is watched only while there is something to do about it.
    private func updateObservation() {
        let shouldObserve = isMonitoring && action != .none
        guard shouldObserve != isObserving else { return }
        isObserving = shouldObserve
        if shouldObserve {
            hasSeenNetwork = false
            provider.startObserving { [weak self] path in
                Task { @MainActor [weak self] in
                    self?.pathChanged(to: path)
                }
            }
        } else {
            provider.stopObserving()
            isMetered = false
            isPending = false
        }
    }

    internal func pathChanged(to path: NetworkPathSnapshot) {
        guard isObserving, path.isConnected else { return }
        let isFirstNetwork = !hasSeenNetwork
        hasSeenNetwork = true
        guard path.isMetered != isMetered else { return }
        isMetered = path.isMetered
        // The network the app starts on was not just joined, so a VPN that already runs
        // there was somebody's choice. Slowing down is still what they asked for.
        isPending = isMetered && !(isFirstNetwork && action == .stopVPN)
        runPendingAction()
    }

    /// Also called when the stack or the qBittorrent session changes, which is when an
    /// action that wasn't possible yet may have become possible.
    public func runPendingAction() {
        guard isPending, runningTask == nil, let perform else { return }
        let action = action
        runningTask = Task { @MainActor [weak self] in
            let outcome = await perform(action)
            guard let self, !Task.isCancelled else { return }
            self.runningTask = nil
            // The network or the setting changed meanwhile; this result is still real.
            if case let .changed(change) = outcome {
                self.change = change
            }
            if outcome != .notReady && action == self.action {
                self.isPending = false
            } else if self.isPending && action != self.action {
                self.runPendingAction()
            }
        }
    }

    public func dismissChange() {
        change = nil
    }
}

public extension AppController {
    /// Carries out the metered-connection action at most once per connection.
    internal func performMeteredNetworkAction(_ action: MeteredNetworkAction) async -> MeteredNetworkOutcome {
        guard hasLoadedStatus else { return .notReady }
        if action == .stopVPN {
            // Starting the VPN on a hotspot later on is a decision, not something to undo.
            guard status.state.isActiveOrTransitioning else { return .nothingToDo }
            guard canMutateStack else { return .notReady }
            await stopStack()
            guard !status.mayHaveRunningContainers else { return .nothingToDo }
            postMeteredNotice(title: "Metered Connection — VPN Stopped")
            return .changed(.stoppedVPN)
        }
        guard status.profile == .full else { return .nothingToDo }
        guard torrents.isVPNReadyForTorrents, torrents.authState == .authenticated else { return .notReady }
        do {
            switch action {
            case .turtleMode:
                guard !torrents.isTurtleModeEnabled else { return .nothingToDo }
                _ = try await torrents.setTurtleMode(enabled: true)
                postMeteredNotice(title: "Metered Connection — Turtle Mode On")
                return .changed(.turnedOnTurtleMode)
            case .pauseTransfers:
                await torrents.refreshNow()
                let hashes = torrents.activeTorrentHashes()
                guard !hashes.isEmpty else { return .nothingToDo }
                try await torrents.pauseHashes(hashes)
                postMeteredNotice(title: "Metered Connection — Transfers Paused")
                return .changed(.pausedTransfers(hashes: hashes))
            case .none, .stopVPN:
                return .nothingToDo
            }
        } catch {
            return .notReady
        }
    }

    /// Undoes what the guard did, on the user's request.
    func undoMeteredNetworkChange() async {
        guard let change = meteredNetwork.change else { return }
        meteredNetwork.dismissChange()
        switch change {
        case .turnedOnTurtleMode:
            do {
                _ = try await torrents.setTurtleMode(enabled: false)
            } catch {
                torrents.errorMessage = error.localizedDescription
            }
        case let .pausedTransfers(hashes):
            await torrents.resume(hashes: hashes)
        case .stoppedVPN:
            await startStack(autoStartVM: status.runtime.available == false && status.runtime.supportsAutoWake)
        }
    }

    /// Withdraws the offer to undo once somebody has undone it elsewhere.
    internal func reconcileMeteredNetworkChange() {
        switch meteredNetwork.change {
        case nil:
            return
        case .stoppedVPN:
            if status.state.isActiveOrTransitioning { meteredNetwork.dismissChange() }
        case .turnedOnTurtleMode:
            if torrents.authState == .authenticated && !torrents.isTurtleModeEnabled {
                meteredNetwork.dismissChange()
            }
        case let .pausedTransfers(hashes):
            let paused = Set(torrents.torrents.filter(\.state.isPaused).map(\.hash))
            if torrents.authState == .authenticated && !torrents.torrents.isEmpty && paused.isDisjoint(with: hashes) {
                meteredNetwork.dismissChange()
            }
        }
    }

    private func postMeteredNotice(title: String) {
        services.notifications.postNotification(
            identifier: "gluetun-metered-network",
            title: title,
            body: "Your Mac joined a hotspot or a network in Low Data Mode. Open Gluetun Stack to undo this."
        )
    }
}
