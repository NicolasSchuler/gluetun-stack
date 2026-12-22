import Foundation
import Testing
@testable import GluetunStackCore

private final class FakeSleepToken: NSObject {}

private final class FakeSleepAssertionClient: SleepAssertionClient {
    var beginCount = 0
    var endCount = 0
    var activeCount = 0

    func beginIdleSleepPrevention(reason: String) -> NSObjectProtocol {
        _ = reason
        beginCount += 1
        activeCount += 1
        return FakeSleepToken()
    }

    func endIdleSleepPrevention(_ token: NSObjectProtocol) {
        endCount += 1
        activeCount = max(activeCount - 1, 0)
    }
}

private final class FakePowerSourceProvider: PowerSourceProvider {
    var snapshot: BatterySnapshot
    var isObserving = false

    init(snapshot: BatterySnapshot = BatterySnapshot(hasBattery: true, powerSource: .acPower, percentage: 100, isCharging: true)) {
        self.snapshot = snapshot
    }

    func currentSnapshot() -> BatterySnapshot {
        snapshot
    }

    func startObserving(_ handler: @escaping @Sendable () -> Void) {
        _ = handler
        isObserving = true
    }

    func stopObserving() {
        isObserving = false
    }
}

@Suite("PowerGuardAndIntents")
struct PowerGuardAndIntentTests {
    private func makeIsolatedDefaults() -> UserDefaults {
        let suite = "gluetun-power-test-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        return defaults
    }

    private func makeStatus(
        state: StackState = .running,
        profile: StackProfile = .full,
        configured: Bool = true,
        exitIp: String? = "198.51.100.42"
    ) throws -> StackStatus {
        let json = """
        {
          "schema_version": 1,
          "code_dir": "/tmp/code",
          "state_dir": "/tmp/state",
          "code_version": "1.0.0",
          "profile": "\(profile.rawValue)",
          "tracker_mode": "public",
          "state": "\(state.rawValue)",
          "configured": {
            "env": \(configured),
            "wireguard_key": \(configured),
            "runtime_saved": \(configured),
            "qbt_password_set": \(configured)
          },
          "lifecycle_lock": { "active": false },
          "monitor": { "running": \(state == .running), "ready": \(state == .running) },
          "runtime": {},
          "config": { "vpn_mode": "port-forwarding" },
          "vpn": { "exit_ip": \(exitIp.map { "\"\($0)\"" } ?? "null"), "mode": "port-forwarding", "forwarded_port": 51234 },
          "webui": { "url": "http://127.0.0.1:8080", "username": "admin", "password_configured": true }
        }
        """
        return try JSONDecoder().decode(StackStatus.self, from: Data(json.utf8))
    }

    @Test("Idle-sleep prevention is opt-in by default and acquires/releases cleanly")
    @MainActor
    func sleepAssertionLifecycle() {
        let defaults = makeIsolatedDefaults()
        let sleepClient = FakeSleepAssertionClient()
        let powerProvider = FakePowerSourceProvider()
        let manager = PowerGuardManager(
            defaults: defaults,
            sleepClient: sleepClient,
            powerProvider: powerProvider
        )

        // Opt-in default
        #expect(manager.preventIdleSleepWhileDownloading == false)
        #expect(manager.preventIdleSleepWhileSeeding == false)
        #expect(manager.batteryGuardEnabled == true)
        #expect(manager.batteryGuardThresholdPercent == 20)

        let activeInputs = PowerGuardInputs(
            stackState: .running,
            stackProfile: .full,
            authState: .authenticated,
            activeDownloadingCount: 2,
            activeUploadingCount: 0,
            hasQueuedOrDraftTorrents: false
        )
        manager.reconcile(activeInputs)
        #expect(sleepClient.activeCount == 0)
        #expect(manager.isPreventingSleep == false)

        // Opt in -> acquires assertion immediately
        manager.preventIdleSleepWhileDownloading = true
        #expect(sleepClient.beginCount == 1)
        #expect(sleepClient.activeCount == 1)
        #expect(manager.isPreventingSleep == true)

        // Downloads complete -> releases immediately
        manager.reconcile(
            PowerGuardInputs(
                stackState: .running,
                stackProfile: .full,
                authState: .authenticated,
                activeDownloadingCount: 0,
                activeUploadingCount: 1,
                hasQueuedOrDraftTorrents: false
            )
        )
        #expect(sleepClient.endCount == 1)
        #expect(sleepClient.activeCount == 0)
        #expect(manager.isPreventingSleep == false)

        // Opt into active uploading -> acquires only when activeUploadingCount > 0
        manager.preventIdleSleepWhileSeeding = true
        #expect(sleepClient.activeCount == 1)
        #expect(manager.isPreventingSleep == true)

        // Leak or stop -> releases immediately
        manager.reconcile(
            PowerGuardInputs(
                stackState: .leak,
                stackProfile: .full,
                authState: .authenticated,
                activeDownloadingCount: 1,
                activeUploadingCount: 1,
                hasQueuedOrDraftTorrents: false
            )
        )
        #expect(sleepClient.activeCount == 0)
        #expect(manager.isPreventingSleep == false)
    }

    @Test("Battery Guard pauses sleep assertion below threshold and ignores desktop Macs")
    @MainActor
    func batteryGuardReleasesAndRecovers() {
        let defaults = makeIsolatedDefaults()
        let sleepClient = FakeSleepAssertionClient()
        let powerProvider = FakePowerSourceProvider(
            snapshot: BatterySnapshot(hasBattery: true, powerSource: .battery, percentage: 50, isCharging: false)
        )
        let manager = PowerGuardManager(
            defaults: defaults,
            sleepClient: sleepClient,
            powerProvider: powerProvider
        )
        manager.preventIdleSleepWhileDownloading = true
        manager.reconcile(
            PowerGuardInputs(
                stackState: .running,
                stackProfile: .full,
                authState: .authenticated,
                activeDownloadingCount: 1
            )
        )
        #expect(manager.isPreventingSleep == true)
        #expect(manager.sleepBlockedByBatteryGuard == false)

        // Drop to 20% on unplugged battery -> Battery Guard trips
        powerProvider.snapshot = BatterySnapshot(hasBattery: true, powerSource: .battery, percentage: 20, isCharging: false)
        manager.refreshBatterySnapshot()
        #expect(manager.isPreventingSleep == false)
        #expect(manager.sleepBlockedByBatteryGuard == true)
        #expect(sleepClient.activeCount == 0)

        // Plug back in -> resumes sleep prevention
        powerProvider.snapshot = BatterySnapshot(hasBattery: true, powerSource: .acPower, percentage: 20, isCharging: true)
        manager.refreshBatterySnapshot()
        #expect(manager.isPreventingSleep == true)
        #expect(manager.sleepBlockedByBatteryGuard == false)
        #expect(sleepClient.activeCount == 1)

        // Desktop Mac (no battery) -> never trips Battery Guard
        powerProvider.snapshot = BatterySnapshot(hasBattery: false, powerSource: .acPower, percentage: nil, isCharging: false)
        manager.refreshBatterySnapshot()
        #expect(manager.isPreventingSleep == true)
        #expect(manager.sleepBlockedByBatteryGuard == false)
    }

    @Test("Auto-Stop When Done counts down, cancels on new downloads, and triggers stop")
    @MainActor
    func autoStopStateMachine() async {
        let defaults = makeIsolatedDefaults()
        let sleepClient = FakeSleepAssertionClient()
        let powerProvider = FakePowerSourceProvider()
        let manager = PowerGuardManager(
            defaults: defaults,
            sleepClient: sleepClient,
            powerProvider: powerProvider,
            autoStopGraceSeconds: 2,
            countdownTickNanoseconds: 25_000_000
        )

        var stopTriggerCount = 0
        manager.onRequestAutoStop = {
            stopTriggerCount += 1
        }

        // Cannot arm when there are no active downloads
        manager.reconcile(
            PowerGuardInputs(
                stackState: .running,
                stackProfile: .full,
                authState: .authenticated,
                activeDownloadingCount: 0
            )
        )
        #expect(manager.setAutoStopWhenDone(true) == false)
        #expect(manager.autoStopState == .off)

        // Arm with 1 active download
        manager.reconcile(
            PowerGuardInputs(
                stackState: .running,
                stackProfile: .full,
                authState: .authenticated,
                activeDownloadingCount: 1
            )
        )
        #expect(manager.setAutoStopWhenDone(true) == true)
        #expect(manager.autoStopState == .armed)
        #expect(manager.requiresBackgroundPolling == true)

        // Finish download -> enters countdown
        manager.reconcile(
            PowerGuardInputs(
                stackState: .running,
                stackProfile: .full,
                authState: .authenticated,
                activeDownloadingCount: 0
            )
        )
        #expect(manager.autoStopState == .countdown(remainingSeconds: 2))

        // New torrent queued mid-countdown -> cancels countdown back to armed
        manager.reconcile(
            PowerGuardInputs(
                stackState: .running,
                stackProfile: .full,
                authState: .authenticated,
                activeDownloadingCount: 0,
                hasQueuedOrDraftTorrents: true
            )
        )
        #expect(manager.autoStopState == .armed)
        #expect(stopTriggerCount == 0)

        // Queue clears -> countdown finishes and invokes stop callback
        manager.reconcile(
            PowerGuardInputs(
                stackState: .running,
                stackProfile: .full,
                authState: .authenticated,
                activeDownloadingCount: 0,
                hasQueuedOrDraftTorrents: false
            )
        )
        await waitUntil { stopTriggerCount > 0 }
        #expect(stopTriggerCount == 1)
        #expect(manager.autoStopState == .off)
    }

    @Test("QbtWebAPIClient and TorrentManager support idempotent Turtle Mode over loopback")
    @MainActor
    func turtleModeLoopbackAPI() async throws {
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.4")
        defer { server.stop() }

        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("gluetun-turtle-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)
        let manager = TorrentManager(
            stateDir: tempDir,
            client: client,
            defaults: makeIsolatedDefaults()
        )
        manager.handleStackStatusChange(try makeStatus(state: .running, profile: .full))
        let signedIn = await manager.signInAndSave(password: "good")
        #expect(signedIn == true)
        #expect(manager.isTurtleModeEnabled == false)

        let enabled = try await manager.setTurtleMode(enabled: true)
        #expect(enabled == true)
        #expect(manager.isTurtleModeEnabled == true)

        // Setting true again is idempotent
        let stillEnabled = try await manager.setTurtleMode(enabled: true)
        #expect(stillEnabled == true)

        let toggled = try await manager.toggleTurtleMode()
        #expect(toggled == false)
        #expect(manager.isTurtleModeEnabled == false)
    }

    @Test("IntentRuntimeBridge enforces fail-closed guards and Focus Filter restores only filter changes")
    @MainActor
    func intentBridgeGuardsAndFocusFilter() async throws {
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.4")
        defer { server.stop() }

        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("gluetun-intent-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let defaults = makeIsolatedDefaults()
        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)
        let torrents = TorrentManager(stateDir: tempDir, client: client, defaults: defaults)

        // 1. Stopped stack refuses Rotate IP and queues magnets safely in memory
        let stoppedEnv = StackEnvironment(
            codeDir: tempDir,
            stateDir: tempDir,
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin"
        )
        let stoppedController = AppController(
            environment: stoppedEnv,
            services: .preview,
            defaults: defaults,
            initialStatus: try makeStatus(state: .stopped, profile: .full),
            torrentManager: torrents
        )
        let stoppedBridge = IntentRuntimeBridge(controller: stoppedController)

        await #expect(throws: IntentActionError.self) {
            _ = try await stoppedBridge.rotateExitIP()
        }
        await #expect(throws: IntentActionError.self) {
            _ = try await stoppedBridge.setTurtleMode(.enable)
        }

        let magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Ubuntu"
        let queuedMsg = try await stoppedBridge.addTorrent(magnetURI: magnet)
        #expect(queuedMsg.contains("Queued"))
        #expect(torrents.queuedTorrents.count == 1)

        // 2. Running stack Focus Filter enables & reverts Turtle Mode and pauses/resumes only filter-paused torrents
        let runningController = AppController(
            environment: stoppedEnv,
            services: .preview,
            defaults: defaults,
            initialStatus: try makeStatus(state: .running, profile: .full),
            torrentManager: torrents
        )
        torrents.clearQueuedTorrents()
        torrents.handleStackStatusChange(try makeStatus(state: .running, profile: .full))
        let signedIn = await torrents.signInAndSave(password: "good")
        #expect(signedIn == true)

        let runningBridge = IntentRuntimeBridge(controller: runningController)
        try await runningBridge.applyFocusFilter(
            enableTurtleMode: true,
            transferAction: .pauseActiveTorrents
        )
        #expect(torrents.isTurtleModeEnabled == true)
        #expect(server.recordedPaths.contains("/api/v2/torrents/stop"))

        // Exiting Focus across a NEW IntentRuntimeBridge instance (simulating separate Shortcuts/Focus process)
        // restores persisted Turtle Mode and filter-paused hashes from UserDefaults!
        let restoredBridge = IntentRuntimeBridge(controller: runningController)
        try await restoredBridge.applyFocusFilter(
            enableTurtleMode: false,
            transferAction: .noChange
        )
        #expect(torrents.isTurtleModeEnabled == false)
        #expect(server.recordedPaths.contains("/api/v2/torrents/start"))

        // 3. Pause All, Resume All and the summary, which never names a torrent
        await #expect(throws: IntentActionError.self) {
            _ = try await stoppedBridge.pauseAllTorrents()
        }
        try await runningBridge.applyFocusFilter(enableTurtleMode: false, transferAction: .pauseActiveTorrents)
        _ = try await runningBridge.pauseAllTorrents()
        let lastPause = server.recordedRequests.last { $0.path == "/api/v2/torrents/stop" }
        #expect(lastPause?.body.contains("hashes=all") == true)
        // Leaving the Focus must not resume what the user paused on purpose.
        func startRequests() -> Int { server.recordedPaths.filter { $0 == "/api/v2/torrents/start" }.count }
        let startsBefore = startRequests()
        try await runningBridge.applyFocusFilter(enableTurtleMode: false, transferAction: .noChange)
        #expect(startRequests() == startsBefore)
        _ = try await runningBridge.resumeAllTorrents()
        #expect(startRequests() == startsBefore + 1)
        let summary = try await runningBridge.currentTransferSummary()
        #expect(summary.total == torrents.torrents.count)
        #expect(torrents.torrents.allSatisfy { !summary.dialogSummary.contains($0.name) })

        // 4. The metered-connection action uses the same session and offers to undo itself
        let applied = await runningController.performMeteredNetworkAction(.turtleMode)
        #expect(applied == .changed(.turnedOnTurtleMode))
        #expect(torrents.isTurtleModeEnabled)
        let repeated = await runningController.performMeteredNetworkAction(.turtleMode)
        #expect(repeated == .nothingToDo)
        let stopped = await stoppedController.performMeteredNetworkAction(.stopVPN)
        #expect(stopped == .nothingToDo)
        _ = try await torrents.setTurtleMode(enabled: false)
    }

    @Test("Transfer summaries count by state and stay readable when empty")
    func transferSummaryCounts() {
        func item(_ hash: String, _ state: TorrentState) -> TorrentItem {
            TorrentItem(hash: hash, name: "secret-\(hash)", size: 1, progress: 0.5, state: state)
        }
        let summary = TransferSummary(
            torrents: [item("a", .downloading), item("b", .stalledUP), item("c", .stoppedDL), item("d", .error)],
            transferInfo: GlobalTransferInfo(dlInfoSpeed: 2_000_000, upInfoSpeed: 0)
        )
        #expect(summary.total == 4)
        #expect(summary.downloading == 1)
        #expect(summary.seeding == 1)
        #expect(summary.paused == 1)
        #expect(!summary.dialogSummary.contains("secret"))
        #expect(TransferSummary(torrents: [], transferInfo: GlobalTransferInfo()).dialogSummary == "No torrents are loaded.")
    }

    @Test("Background polls run less often on battery or in Low Power Mode, foreground polls don't change")
    @MainActor
    func backgroundPollingSavesEnergy() {
        let manager = TorrentManager(
            stateDir: FileManager.default.temporaryDirectory,
            defaults: makeIsolatedDefaults(),
            services: .preview
        )
        manager.externalBackgroundPollingRequired = { true }
        var power = BatterySnapshot(hasBattery: true, powerSource: .acPower, percentage: 80, isCharging: true)
        manager.shouldSaveEnergy = { power.shouldSaveEnergy }
        #expect(manager.desiredPollInterval == 5_000_000_000)
        power = BatterySnapshot(hasBattery: true, powerSource: .battery, percentage: 80)
        #expect(manager.desiredPollInterval == 15_000_000_000)
        power = BatterySnapshot(isLowPowerModeEnabled: true)
        #expect(manager.desiredPollInterval == 15_000_000_000)
        manager.setMenuBarOpen(true)
        #expect(manager.desiredPollInterval == 2_000_000_000)
    }

    @Test("The key age is optional and warns from the same day as the CLI")
    func wireguardKeyAge() throws {
        func status(_ value: String) throws -> StackStatus {
            var object = try #require(
                JSONSerialization.jsonObject(with: JSONEncoder().encode(StackStatus())) as? [String: Any]
            )
            object["wireguard_key_age_days"] = try JSONSerialization.jsonObject(
                with: Data(value.utf8), options: .fragmentsAllowed
            )
            return try JSONDecoder().decode(StackStatus.self, from: JSONSerialization.data(withJSONObject: object))
        }
        #expect(try status("null").wireguardKeyAgeDays == nil)
        #expect(try status(#""old""#).wireguardKeyAgeDays == nil)
        #expect(try !status("334").wireguardKeyNeedsRenewal)
        #expect(try status("335").wireguardKeyNeedsRenewal)
        #expect(!StackStatus().wireguardKeyNeedsRenewal)
    }

    @Test("Shortcuts fail closed when status cannot be read on cold or warm refresh")
    @MainActor
    func intentBridgeFailsClosedOnStatusError() async throws {
        let runningStatus = try makeStatus(state: .running, profile: .full)
        let runningJSON = String(decoding: try JSONEncoder().encode(runningStatus), as: UTF8.self)
        final class SyncFlag: @unchecked Sendable {
            private let lock = NSLock()
            private var value: Bool
            init(_ initial: Bool) { self.value = initial }
            func get() -> Bool { lock.withLock { value } }
            func set(_ newValue: Bool) { lock.withLock { value = newValue } }
        }
        let failStatus = SyncFlag(true)
        let cli = RecordingCLI { arguments in
            if arguments.first == "status" {
                if failStatus.get() {
                    return ProcessResult(exitCode: 1, stdout: "", stderr: "FAIL: engine unreachable")
                }
                return ProcessResult(exitCode: 0, stdout: runningJSON, stderr: "")
            }
            return ProcessResult(exitCode: 0, stdout: "", stderr: "")
        }
        let env = StackEnvironment(
            codeDir: FileManager.default.temporaryDirectory,
            stateDir: FileManager.default.temporaryDirectory,
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin",
            isRunningFromDiskImageOrTranslocation: false
        )
        let liveServices = PlatformServices(
            clipboard: NoOpClipboardService(),
            workspace: NoOpWorkspaceLauncher(),
            notifications: NoOpNotificationService(),
            loginItem: NoOpLoginItemService(),
            isLiveEnvironment: true
        )
        let defaults = makeIsolatedDefaults()
        let controller = AppController(
            environment: env,
            cliRunner: cli,
            services: liveServices,
            defaults: defaults,
            initialStatus: nil,
            meteredNetwork: MeteredNetworkGuard(defaults: defaults, provider: NoOpNetworkPathProvider())
        )
        defer { controller.shutdown() }
        let bridge = IntentRuntimeBridge(controller: controller)

        // Cold failure: getStatus and startVPN must fail closed, never return placeholder stopped.
        await #expect(throws: IntentActionError.self) {
            _ = try await bridge.getStatus()
        }
        await #expect(throws: IntentActionError.self) {
            _ = try await bridge.startVPN()
        }

        // Metered Stop VPN before any status is loaded stays .notReady instead of claiming .nothingToDo.
        let coldMetered = await controller.performMeteredNetworkAction(.stopVPN)
        #expect(coldMetered == .notReady)

        // Warm load succeeds once, then subsequent status reads fail -> stale must also fail closed.
        failStatus.set(false)
        let ok = try await bridge.getStatus()
        #expect(ok.isRunning)

        failStatus.set(true)
        await #expect(throws: IntentActionError.self) {
            _ = try await bridge.getStatus()
        }
        await #expect(throws: IntentActionError.self) {
            _ = try await bridge.stopVPN()
        }
        await #expect(throws: IntentActionError.self) {
            _ = try await bridge.addTorrent(
                magnetURI: "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Blocked"
            )
        }
    }

    @Test("Clearing busyOperation retries a pending metered-network stop action")
    @MainActor
    func clearingBusyOperationDrainsPendingMeteredAction() async throws {
        final class SyncFlag: @unchecked Sendable {
            private let lock = NSLock()
            private var value = false
            func get() -> Bool { lock.withLock { value } }
            func set(_ newValue: Bool) { lock.withLock { value = newValue } }
        }
        let runningStatus = try makeStatus(state: .running, profile: .full)
        let stoppedStatus = try makeStatus(state: .stopped, profile: .full)
        let encoder = JSONEncoder()
        let runningJSON = String(decoding: try encoder.encode(runningStatus), as: UTF8.self)
        let stoppedJSON = String(decoding: try encoder.encode(stoppedStatus), as: UTF8.self)
        let stopped = SyncFlag()
        let cli = RecordingCLI { arguments in
            switch arguments.first {
            case "stop":
                stopped.set(true)
                return ProcessResult(exitCode: 0, stdout: "", stderr: "")
            case "status":
                return ProcessResult(exitCode: 0, stdout: stopped.get() ? stoppedJSON : runningJSON, stderr: "")
            default:
                return ProcessResult(exitCode: 0, stdout: "", stderr: "")
            }
        }
        let defaults = makeIsolatedDefaults()
        let liveServices = PlatformServices(
            clipboard: NoOpClipboardService(),
            workspace: NoOpWorkspaceLauncher(),
            notifications: NoOpNotificationService(),
            loginItem: NoOpLoginItemService(),
            isLiveEnvironment: true
        )
        let controller = AppController(
            environment: StackEnvironment(
                codeDir: FileManager.default.temporaryDirectory,
                stateDir: FileManager.default.temporaryDirectory,
                pythonExecutable: "/usr/bin/python3",
                bundlePath: "/Applications/Gluetun Stack.app",
                runtimePath: "/usr/bin:/bin",
                isRunningFromDiskImageOrTranslocation: false
            ),
            cliRunner: cli,
            services: liveServices,
            defaults: defaults,
            initialStatus: runningStatus,
            meteredNetwork: MeteredNetworkGuard(defaults: defaults, provider: NoOpNetworkPathProvider())
        )
        defer { controller.shutdown() }
        controller.meteredNetwork.action = .stopVPN
        controller.meteredNetwork.startMonitoring()
        controller.meteredNetwork.pathChanged(to: NetworkPathSnapshot(isExpensive: false))
        controller.busyOperation = .checking
        // Switching to a metered path while busy records a pending action (.notReady).
        controller.meteredNetwork.pathChanged(to: NetworkPathSnapshot(isExpensive: true))
        for _ in 0..<20 { await Task.yield() }
        #expect(!cli.calls.contains { $0.arguments.first == "stop" })

        // Clearing busyOperation triggers runPendingAction() and stops the VPN.
        controller.busyOperation = nil
        await waitUntil { cli.calls.contains { $0.arguments.first == "stop" } }
        #expect(cli.calls.contains { $0.arguments.first == "stop" })
    }
}
