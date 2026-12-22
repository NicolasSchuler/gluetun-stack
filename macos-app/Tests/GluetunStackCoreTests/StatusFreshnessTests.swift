import Foundation
@testable import GluetunStackCore
import Testing

/// Answers `status` calls from a script and everything else with an empty success,
/// and records the calls that change the stack.
private final class ScriptedStatusRunner: StackCLIExecuting, @unchecked Sendable {
    private let lock = NSLock()
    private var responses: [ProcessResult] = []
    private var _changes: [[String]] = []
    private var _changeResult = ProcessResult(exitCode: 0, stdout: "", stderr: "")

    /// The outcome of the next `start`, `stop` or `reconnect` calls.
    var changeResult: ProcessResult {
        get { lock.withLock { _changeResult } }
        set { lock.withLock { _changeResult = newValue } }
    }

    /// Every `start`, `stop` or `reconnect` call with its arguments.
    var changes: [[String]] { lock.withLock { _changes } }

    func enqueue(_ response: ProcessResult) {
        lock.withLock { responses.append(response) }
    }

    func run(
        arguments: [String],
        stdinText: String?,
        extraEnv: [String: String],
        cancellable: Bool,
        timeoutSeconds: TimeInterval?,
        streamStdout: Bool,
        onOutputLine: (@Sendable (String) -> Void)?
    ) async throws -> ProcessResult {
        guard arguments.first == "status" else {
            if let verb = arguments.first, ["start", "stop", "reconnect"].contains(verb) {
                return lock.withLock {
                    _changes.append(arguments)
                    return _changeResult
                }
            }
            return ProcessResult(exitCode: 0, stdout: "", stderr: "")
        }
        return lock.withLock {
            responses.isEmpty
                ? ProcessResult(exitCode: 1, stdout: "", stderr: "FAIL: no scripted status left")
                : responses.removeFirst()
        }
    }

    func cancelActive() {}
}

private final class RecordingNotificationService: NotificationService, @unchecked Sendable {
    struct Posted: Equatable {
        let title: String
        let body: String
        var isTimeSensitive = false
    }

    private let lock = NSLock()
    private var _authorizationRequests = 0
    private var _posted: [Posted] = []

    var authorizationRequests: Int { lock.withLock { _authorizationRequests } }
    var posted: [Posted] { lock.withLock { _posted } }

    func requestAuthorizationIfBundled() {
        lock.withLock { _authorizationRequests += 1 }
    }

    func postNotification(
        identifier: String,
        title: String,
        body: String,
        isTimeSensitive: Bool,
        categoryIdentifier: String?,
        userInfo: [String: String]
    ) {
        lock.withLock { _posted.append(Posted(title: title, body: body, isTimeSensitive: isTimeSensitive)) }
    }
}

@Suite("Status loading, staleness and alert text")
@MainActor
struct StatusFreshnessTests {
    private static func statusJSON(
        state: String,
        configured: Bool = true,
        lockActive: Bool = false,
        lastExitCode: Int = 0,
        lastAlert: String = "null"
    ) -> ProcessResult {
        let json = """
        {
          "schema_version": 1,
          "code_dir": "/Applications/Gluetun Stack.app/Contents/Resources/stack",
          "state_dir": "/Users/test/.local/share/gluetun-stack",
          "code_version": "1.7.1",
          "state": "\(state)",
          "configured": {"env": \(configured), "wireguard_key": \(configured), "runtime_saved": true, "qbt_password_set": true},
          "lifecycle_lock": {"active": \(lockActive)},
          "monitor": {"running": true, "ready": true, "last_exit_code": \(lastExitCode)},
          "runtime": {"engine": "docker", "name": "colima", "available": true},
          "config": {"vpn_mode": "port-forwarding"},
          "vpn": {"mode": "port-forwarding", "exit_ip": "203.0.113.24"},
          "webui": {"url": "http://127.0.0.1:8080", "username": "admin", "password_configured": true},
          "last_alert": \(lastAlert)
        }
        """
        return ProcessResult(exitCode: 0, stdout: json, stderr: "")
    }

    private func withController(
        _ body: (AppController, ScriptedStatusRunner, RecordingNotificationService) async throws -> Void
    ) async throws {
        let suiteName = "local.gluetun.freshness.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let runner = ScriptedStatusRunner()
        let notifications = RecordingNotificationService()
        let controller = AppController(
            environment: StackEnvironment(
                codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
                stateDir: FileManager.default.temporaryDirectory.appendingPathComponent(suiteName),
                pythonExecutable: "/usr/bin/python3",
                bundlePath: "/Applications/Gluetun Stack.app",
                runtimePath: "/usr/bin:/bin"
            ),
            cliRunner: runner,
            services: PlatformServices(
                clipboard: NoOpClipboardService(),
                workspace: NoOpWorkspaceLauncher(),
                notifications: notifications,
                loginItem: NoOpLoginItemService(),
                isLiveEnvironment: true
            ),
            defaults: defaults
        )
        defer { controller.shutdown() }
        try await body(controller, runner, notifications)
    }

    @Test("Launch reports loading, not a stopped stack that needs setup")
    func launchIsNotAFirstRun() async throws {
        try await withController { controller, runner, _ in
            #expect(controller.statusFreshness == .loading)
            #expect(!controller.shouldShowSetupWizard)
            #expect(!controller.canStartStack)

            runner.enqueue(Self.statusJSON(state: "stopped", configured: false))
            await controller.refreshStatus(probe: false)
            #expect(controller.statusFreshness == .current)
            #expect(controller.shouldShowSetupWizard)
            #expect(controller.canStartStack)
        }
    }

    @Test("A failed first read says so and never opens the wizard")
    func failedFirstRead() async throws {
        try await withController { controller, runner, _ in
            runner.enqueue(ProcessResult(exitCode: 1, stdout: "", stderr: "FAIL: python3 is missing"))
            await controller.refreshStatus(probe: true)
            #expect(controller.statusFreshness == .unavailable)
            #expect(controller.statusLoadError == "python3 is missing.")
            #expect(!controller.shouldShowSetupWizard)
            #expect(!controller.canStartStack)

            runner.enqueue(Self.statusJSON(state: "running"))
            await controller.retryStatusRead()
            #expect(controller.statusFreshness == .current)
            #expect(controller.statusLoadError == nil)
            #expect(!controller.isRetryingStatusRead)
            #expect(controller.status.state == .running)
        }
    }

    @Test("A later failure keeps the last status and marks it stale")
    func laterFailureIsStale() async throws {
        try await withController { controller, runner, _ in
            runner.enqueue(Self.statusJSON(state: "running"))
            await controller.refreshStatus(probe: false)
            #expect(controller.statusFreshness == .current)

            for broken in ["", "{\"schema_version\": 99}"] {
                runner.enqueue(ProcessResult(exitCode: 0, stdout: broken, stderr: ""))
                await controller.refreshStatus(probe: false)
                #expect(controller.statusFreshness == .stale)
                #expect(controller.status.state == .running)
                #expect(controller.statusLoadError?.isEmpty == false)
            }

            runner.enqueue(Self.statusJSON(state: "stopped"))
            await controller.refreshStatus(probe: false)
            #expect(controller.statusFreshness == .current)
        }
    }

    @Test("A state this version doesn't know decodes as unknown and keeps the alert")
    func unknownStateDecodes() async throws {
        try await withController { controller, runner, _ in
            let alert = #"{"id": 7, "timestamp": "2026-12-18T05:15:00Z", "severity": "leak", "message": "LEAK: x"}"#
            runner.enqueue(Self.statusJSON(state: "hibernating", lastAlert: alert))
            await controller.refreshStatus(probe: false)
            #expect(controller.statusFreshness == .current)
            #expect(controller.status.state == .unknown)
            #expect(controller.unacknowledgedAlert?.id == 7)
        }
    }

    @Test("A leak notification is a sentence with a next step")
    func leakNotificationText() async throws {
        try await withController { controller, runner, notifications in
            let alert = """
            {"id": 3, "timestamp": "2026-12-18T05:15:00Z", "severity": "leak", \
            "message": "LEAK: the live check detected a leak and stopped the stack (exit 3)"}
            """
            runner.enqueue(Self.statusJSON(state: "leak", lastAlert: alert))
            await controller.refreshStatus(probe: false)
            #expect(notifications.posted == [
                .init(
                    title: "Gluetun Stack: Leak Detected",
                    body: "The live check detected a leak and stopped the stack. "
                        + "Open Gluetun Stack to see what happened before you reconnect.",
                    isTimeSensitive: true
                ),
            ])
        }
    }

    @Test("A leak counts as contained only after a confirmed stop")
    func leakStopConfirmation() {
        func status(_ state: StackState, exitCode: Int?, containers: Int?) -> StackStatus {
            StackStatus(
                state: state,
                monitor: MonitorInfo(running: false, lastExitCode: exitCode),
                runtime: RuntimeInfo(runningContainerCount: containers)
            )
        }
        #expect(status(.leak, exitCode: 4, containers: nil).isLeakStopUnconfirmed)
        #expect(status(.leak, exitCode: 4, containers: 0).isLeakStopUnconfirmed)
        #expect(status(.leak, exitCode: 3, containers: 2).isLeakStopUnconfirmed)
        #expect(!status(.leak, exitCode: 3, containers: 0).isLeakStopUnconfirmed)
        #expect(!status(.leak, exitCode: 3, containers: nil).isLeakStopUnconfirmed)
        #expect(!status(.running, exitCode: 4, containers: 3).isLeakStopUnconfirmed)

        // Quitting asks and settings stay locked while containers may run.
        #expect(status(.leak, exitCode: 4, containers: nil).mayHaveRunningContainers)
        #expect(!status(.leak, exitCode: 3, containers: 0).mayHaveRunningContainers)
        #expect(status(.running, exitCode: 0, containers: 3).mayHaveRunningContainers)
        #expect(!status(.stopped, exitCode: 0, containers: 0).mayHaveRunningContainers)
    }

    @Test("After an unconfirmed leak stop, starting is refused and stopping is immediate")
    func unconfirmedLeakStopActions() async throws {
        try await withController { controller, runner, notifications in
            let alert = """
            {"id": 4, "timestamp": "2026-12-18T05:15:00Z", "severity": "leak", \
            "message": "LEAK: the checker detected a leak but could not stop every container"}
            """
            let uncontained = Self.statusJSON(state: "leak", lockActive: true, lastExitCode: 4, lastAlert: alert)
            runner.enqueue(uncontained)
            await controller.refreshStatus(probe: false)
            #expect(notifications.posted.first?.body.hasSuffix("choose Stop Everything Now.") == true)

            // The lock blocks everything except this stop.
            #expect(!controller.canMutateStack)
            #expect(!controller.canStartStack)
            #expect(controller.canStopStack)

            runner.enqueue(Self.statusJSON(state: "leak", lastExitCode: 4, lastAlert: alert))
            await controller.refreshStatus(probe: false)
            #expect(controller.canMutateStack)
            #expect(!controller.canStartStack)
            await controller.startStack()
            #expect(controller.lastErrorMessage?.contains(StackStatus.leakStopUnconfirmedExplanation) == true)

            runner.enqueue(uncontained)
            let intents = IntentRuntimeBridge(controller: controller)
            await #expect(throws: IntentActionError.self) { try await intents.startVPN() }
            #expect(runner.changes.isEmpty)

            // The script reports exit 3 once the stop is verified.
            runner.enqueue(Self.statusJSON(state: "leak", lastExitCode: 3, lastAlert: alert))
            await controller.stopStack()
            #expect(runner.changes == [["stop", "--timeout", "0"]])
            #expect(!controller.status.isLeakStopUnconfirmed)
            #expect(controller.canStartStack)
        }
    }

    @Test("Only a leak asks to be delivered through a Focus")
    func otherAlertsAreOrdinaryNotifications() async throws {
        try await withController { controller, runner, notifications in
            let alert = #"{"id": 5, "timestamp": "2026-12-18T05:15:00Z", "severity": "warning", "message": "the live check failed"}"#
            runner.enqueue(Self.statusJSON(state: "degraded", lastAlert: alert))
            await controller.refreshStatus(probe: false)
            #expect(notifications.posted.map(\.isTimeSensitive) == [false])
        }
    }

    @Test("An error carries the hint of the step that failed, and only for that error")
    func errorHintFollowsItsError() async throws {
        try await withController { controller, runner, _ in
            runner.enqueue(Self.statusJSON(state: "stopped"))
            await controller.refreshStatus(probe: false)
            #expect(controller.lastErrorHint == nil)

            runner.changeResult = ProcessResult(exitCode: 1, stdout: "", stderr: "FAIL: the runtime is not reachable")
            runner.enqueue(Self.statusJSON(state: "stopped"))
            await controller.startStack()
            #expect(controller.lastErrorMessage == "FAIL: the runtime is not reachable")
            #expect(controller.lastErrorHint?.contains("container runtime VM") == true)

            controller.lastErrorMessage = "FAIL: something else"
            #expect(controller.lastErrorHint == nil)
        }
    }

    @Test("Notification permission waits for the first running VPN and is asked once")
    func notificationPermissionTiming() async throws {
        try await withController { controller, runner, notifications in
            runner.enqueue(Self.statusJSON(state: "stopped"))
            await controller.refreshStatus(probe: false)
            #expect(notifications.authorizationRequests == 0)

            for _ in 0..<2 {
                runner.enqueue(Self.statusJSON(state: "running"))
                await controller.refreshStatus(probe: false)
            }
            #expect(notifications.authorizationRequests == 1)
        }
    }

    @Test("CLI verdict lines read as sentences without prefix or exit code")
    func cliMessageSentences() {
        #expect(
            CLIMessageText.sentence(from: "LEAK: the live check detected a leak and stopped the stack (exit 3)")
                == "The live check detected a leak and stopped the stack."
        )
        #expect(CLIMessageText.sentence(from: "FAIL: port 8080 is in use") == "Port 8080 is in use.")
        #expect(
            CLIMessageText.sentence(from: "Runtime: the saved machine doesn't exist")
                == "The saved machine doesn’t exist."
        )
        #expect(
            CLIMessageText.sentence(from: "monitor restarted after 2 inconclusive checks!")
                == "Monitor restarted after 2 inconclusive checks!"
        )
        #expect(
            CLIMessageText.sentence(
                from: "LEAK: the live check detected a leak and stopped the stack: "
                    + "the VPN exit address equals the Mac's public address"
            ) == "The live check detected a leak and stopped the stack: "
                + "the VPN exit address equals the Mac’s public address."
        )
        // Names keep their spelling.
        #expect(CLIMessageText.sentence(from: "FAIL: qBittorrent didn't start") == "qBittorrent didn’t start.")
        #expect(CLIMessageText.sentence(from: "FAIL: tun0 is missing") == "tun0 is missing.")
        #expect(
            CLIMessageText.sentence(
                from: "UNKNOWN: could not confirm TCP and UDP service on 127.0.0.1:53 for wildcard DNS sockets"
            ) == "Could not confirm TCP and UDP service on 127.0.0.1:53 for wildcard DNS sockets."
        )
        #expect(
            CLIMessageText.sentence(from: "NOT READY: qBittorrent is parked on lo")
                == "qBittorrent is parked on lo."
        )
        #expect(CLIMessageText.sentence(from: "WARN: automatic tracker list is empty") == "Automatic tracker list is empty.")
        #expect(CLIMessageText.sentence(from: "   ") == "   ")
    }
}
