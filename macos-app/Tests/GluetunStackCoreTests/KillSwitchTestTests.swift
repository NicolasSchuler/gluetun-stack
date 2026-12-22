import Foundation
@testable import GluetunStackCore
import Testing

@Suite("Kill switch test")
@MainActor
struct KillSwitchTestTests {
    private static func json(_ result: String) -> String {
        """
        {"schema_version":1,"result":"\(result)","checks":[
          {"id":"kill_switch","status":"\(result)","message":"every packet around the tunnel was refused"}]}
        """
    }

    @Test("A verdict needs the exit code and the JSON to agree; doubt never reads as safe", arguments: [
        (Int32(0), "pass", KillSwitchTestReport.Verdict.holds),
        (1, "fail", .open),
        (0, "fail", .open),
        (1, "pass", .open),
        (2, "unknown", .unknown),
        (2, "pass", .unknown),
        (0, "unknown", .unknown),
        (0, "something new", .unknown),
    ])
    func verdicts(exitCode: Int32, result: String, expected: KillSwitchTestReport.Verdict) {
        let report = KillSwitchTestReport(exitCode: exitCode, stdout: Self.json(result), failure: "why")
        #expect(report.verdict == expected)
        #expect(report.checks.count == 1)
        #expect(report.failure == nil)
    }

    @Test("A CLI without the command is no open kill switch")
    func missingCommand() {
        let report = KillSwitchTestReport(exitCode: 1, stdout: "", failure: "Unknown command.")
        #expect(report == KillSwitchTestReport(verdict: .unknown, failure: "Unknown command."))
    }

    @Test("The test runs only while the stack runs, and leaves its result")
    func runsThroughTheCLI() async throws {
        let answer = Self.json("fail")
        let cli = RecordingCLI { arguments in
            arguments.first == "self-test"
                ? ProcessResult(exitCode: 1, stdout: answer, stderr: "")
                : ProcessResult(exitCode: 0, stdout: "", stderr: "")
        }
        try await withController(cli: cli, status: StackStatus(state: .stopped)) { controller in
            await controller.testKillSwitch()
            #expect(controller.killSwitchTest == nil)
        }
        try await withController(cli: cli, status: StackStatus(state: .running)) { controller in
            await controller.testKillSwitch()
            #expect(controller.killSwitchTest?.verdict == .open)
            #expect(controller.busyOperation == nil)
        }
        let tests = cli.calls.filter { $0.arguments.first == "self-test" }
        #expect(tests.count == 1)
        #expect(tests.first?.arguments == ["self-test", "--json"])
        #expect((tests.first?.timeoutSeconds ?? 0) >= 300)
    }

    @Test("An uncontained kill switch failure keeps Stop enabled under lock and clears after stop")
    func uncontainedFailureKeepsStopEnabledAndBlocksTorrents() async throws {
        let openJson = """
        {"schema_version":1,"result":"fail","checks":[
          {"id":"kill_switch","status":"fail","message":"escaped"},
          {"id":"emergency_stop","status":"fail","message":"Stopping failed."}]}
        """
        let lockedRunning = StackStatus(
            state: .running,
            lifecycleLock: LifecycleLockInfo(active: true),
            runtime: RuntimeInfo(runningContainerCount: 1)
        )
        let stopped = StackStatus(state: .stopped, runtime: RuntimeInfo(runningContainerCount: 0))
        let encoder = JSONEncoder()
        let lockedJSON = String(decoding: try encoder.encode(lockedRunning), as: UTF8.self)
        let stoppedJSON = String(decoding: try encoder.encode(stopped), as: UTF8.self)
        final class Flag: @unchecked Sendable {
            private let lock = NSLock()
            private var value = false
            func get() -> Bool { lock.withLock { value } }
            func set(_ newValue: Bool) { lock.withLock { value = newValue } }
        }
        let isStopped = Flag()
        let cli = RecordingCLI { arguments in
            switch arguments.first {
            case "self-test":
                return ProcessResult(exitCode: 1, stdout: openJson, stderr: "")
            case "stop":
                isStopped.set(true)
                return ProcessResult(exitCode: 0, stdout: "", stderr: "")
            case "status":
                return ProcessResult(exitCode: 0, stdout: isStopped.get() ? stoppedJSON : lockedJSON, stderr: "")
            default:
                return ProcessResult(exitCode: 0, stdout: "", stderr: "")
            }
        }
        let suiteName = "ks-uncontained-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let liveServices = PlatformServices(
            clipboard: NoOpClipboardService(),
            workspace: NoOpWorkspaceLauncher(),
            notifications: NoOpNotificationService(),
            loginItem: NoOpLoginItemService(),
            isLiveEnvironment: true
        )
        let controller = AppController(
            environment: StackEnvironment(
                codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
                stateDir: FileManager.default.temporaryDirectory.appendingPathComponent(suiteName),
                pythonExecutable: "/usr/bin/python3",
                bundlePath: "/Applications/Gluetun Stack.app",
                runtimePath: "/usr/bin:/bin"
            ),
            cliRunner: cli,
            services: liveServices,
            defaults: defaults,
            initialStatus: StackStatus(state: .running, runtime: RuntimeInfo(runningContainerCount: 1)),
            meteredNetwork: MeteredNetworkGuard(defaults: defaults, provider: NoOpNetworkPathProvider())
        )
        defer { controller.shutdown() }
        await controller.testKillSwitch()
        #expect(controller.hasUncontainedKillSwitchFailure)
        #expect(controller.requiresEmergencyStop)
        #expect(controller.canStopStack)
        #expect(!controller.canStartStack)
        #expect(controller.torrents.isLeakStopUnconfirmed)

        // Adding a torrent during an uncontained leak must be refused even with skipAddConfirmation.
        controller.torrents.skipAddConfirmation = true
        let magnet = try #require(TorrentInputParser.parseMagnetURI(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Refused"
        ))
        await controller.torrents.submitOrQueue(
            source: magnet,
            options: AddTorrentOptions(),
            startVpnIfNeeded: false
        )
        #expect(controller.torrents.queuedTorrents.isEmpty)
        #expect(controller.torrents.errorMessage?.contains("disabled") == true)

        await controller.stopStack()
        #expect(!controller.hasUncontainedKillSwitchFailure)
        #expect(controller.killSwitchTest == nil)
        #expect(!controller.torrents.isLeakStopUnconfirmed)
    }
}
