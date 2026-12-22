import Foundation
@testable import GluetunStackCore
import Testing

private final class FakeNetworkPathProvider: NetworkPathProvider, @unchecked Sendable {
    private(set) var isObserving = false

    func startObserving(_ handler: @escaping @Sendable (NetworkPathSnapshot) -> Void) {
        isObserving = true
    }

    func stopObserving() {
        isObserving = false
    }
}

@MainActor
@Suite("Metered connections")
struct MeteredNetworkGuardTests {
    private let normal = NetworkPathSnapshot()
    private let hotspot = NetworkPathSnapshot(isExpensive: true)
    private let lowData = NetworkPathSnapshot(isConstrained: true)
    private let offline = NetworkPathSnapshot(isConnected: false)

    private final class Recorder {
        var actions: [MeteredNetworkAction] = []
        var outcome: MeteredNetworkOutcome = .changed(.turnedOnTurtleMode)
    }

    private func makeGuard(_ action: MeteredNetworkAction) -> (MeteredNetworkGuard, FakeNetworkPathProvider, Recorder) {
        let suite = "gluetun-metered-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        defaults.set(action.rawValue, forKey: "meteredNetworkAction")
        let provider = FakeNetworkPathProvider()
        let recorder = Recorder()
        let guardManager = MeteredNetworkGuard(defaults: defaults, provider: provider)
        guardManager.perform = { action in
            recorder.actions.append(action)
            return recorder.outcome
        }
        guardManager.startMonitoring()
        return (guardManager, provider, recorder)
    }

    /// Lets the guard's own task run to its end.
    private func settle() async {
        for _ in 0..<20 { await Task.yield() }
    }

    @Test("Off by default, and the network isn't watched while off")
    func optIn() {
        let (guardManager, provider, _) = makeGuard(.none)
        #expect(!provider.isObserving)
        guardManager.action = .pauseTransfers
        #expect(provider.isObserving)
        guardManager.action = .none
        #expect(!provider.isObserving)
    }

    @Test("Acts once per metered connection and never on the way back")
    func oncePerTransition() async {
        let (guardManager, _, recorder) = makeGuard(.turtleMode)
        guardManager.pathChanged(to: normal)
        await settle()
        #expect(recorder.actions.isEmpty)

        guardManager.pathChanged(to: hotspot)
        await settle()
        #expect(recorder.actions == [.turtleMode])
        #expect(guardManager.change == .turnedOnTurtleMode)

        // Losing the hotspot for a moment, or a second reason to call it metered, isn't new.
        for path in [offline, hotspot, lowData] {
            guardManager.pathChanged(to: path)
            guardManager.runPendingAction()
            await settle()
        }
        #expect(recorder.actions.count == 1)

        guardManager.pathChanged(to: normal)
        await settle()
        #expect(recorder.actions.count == 1)
        #expect(!guardManager.isMetered)
        #expect(guardManager.change == .turnedOnTurtleMode)

        guardManager.pathChanged(to: lowData)
        await settle()
        #expect(recorder.actions.count == 2)
    }

    @Test("An action that isn't possible yet is tried again, one that found nothing is not")
    func retriesOnlyWhenNotReady() async {
        let (guardManager, _, recorder) = makeGuard(.pauseTransfers)
        recorder.outcome = .notReady
        guardManager.pathChanged(to: hotspot)
        await settle()
        recorder.outcome = .nothingToDo
        guardManager.runPendingAction()
        await settle()
        #expect(recorder.actions.count == 2)
        #expect(guardManager.change == nil)
        guardManager.runPendingAction()
        await settle()
        #expect(recorder.actions.count == 2)
    }

    @Test("A VPN that already runs on a hotspot when the app opens keeps running")
    func stopNeedsAJoinedNetwork() async {
        let (guardManager, _, recorder) = makeGuard(.stopVPN)
        guardManager.pathChanged(to: hotspot)
        await settle()
        #expect(recorder.actions.isEmpty)
        guardManager.pathChanged(to: normal)
        guardManager.pathChanged(to: hotspot)
        await settle()
        #expect(recorder.actions == [.stopVPN])
    }

    @Test("Choosing a slower mode on a hotspot applies now; choosing Stop VPN waits")
    func choosingWhileMetered() async {
        let (guardManager, _, recorder) = makeGuard(.stopVPN)
        guardManager.pathChanged(to: hotspot)
        guardManager.action = .pauseTransfers
        await settle()
        #expect(recorder.actions == [.pauseTransfers])
        guardManager.action = .stopVPN
        await settle()
        #expect(recorder.actions == [.pauseTransfers])
    }

    @Test("Changing the action while a previous action is in flight runs the new action next")
    func changingActionMidFlightReruns() async {
        let suite = "gluetun-metered-inflight-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        defaults.set(MeteredNetworkAction.pauseTransfers.rawValue, forKey: "meteredNetworkAction")
        let provider = FakeNetworkPathProvider()
        let guardManager = MeteredNetworkGuard(defaults: defaults, provider: provider)
        var seen: [MeteredNetworkAction] = []
        var releaseFirst: CheckedContinuation<Void, Never>?
        guardManager.perform = { action in
            seen.append(action)
            if action == .pauseTransfers {
                await withCheckedContinuation { cont in releaseFirst = cont }
            }
            return .changed(.turnedOnTurtleMode)
        }
        guardManager.startMonitoring()
        guardManager.pathChanged(to: hotspot)
        await settle()
        #expect(seen == [.pauseTransfers])

        // Switch action while pauseTransfers is still running.
        guardManager.action = .turtleMode
        releaseFirst?.resume()
        await settle()
        #expect(seen == [.pauseTransfers, .turtleMode])
    }
}
