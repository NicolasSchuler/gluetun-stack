import Foundation
@testable import GluetunStackCore

/// A CLI that answers from a closure and records every call with what it got on stdin.
final class RecordingCLI: StackCLIExecuting, @unchecked Sendable {
    struct Call: Equatable {
        let arguments: [String]
        let stdinText: String?
        let timeoutSeconds: TimeInterval?
    }

    private let lock = NSLock()
    private var _calls: [Call] = []
    private let answer: @Sendable ([String]) -> ProcessResult

    init(answer: @escaping @Sendable ([String]) -> ProcessResult) {
        self.answer = answer
    }

    var calls: [Call] { lock.withLock { _calls } }

    func run(
        arguments: [String],
        stdinText: String?,
        extraEnv: [String: String],
        cancellable: Bool,
        timeoutSeconds: TimeInterval?,
        streamStdout: Bool,
        onOutputLine: (@Sendable (String) -> Void)?
    ) async throws -> ProcessResult {
        lock.withLock {
            _calls.append(Call(arguments: arguments, stdinText: stdinText, timeoutSeconds: timeoutSeconds))
        }
        return answer(arguments)
    }

    func cancelActive() {}
}

/// Runs `body` with a controller that talks to `cli`, keeps its defaults to itself and
/// touches nothing on this Mac.
@MainActor
func withController(
    cli: RecordingCLI,
    status: StackStatus? = nil,
    _ body: (AppController) async throws -> Void
) async throws {
    let suiteName = "local.gluetun.recording.\(UUID().uuidString)"
    guard let defaults = UserDefaults(suiteName: suiteName) else { return }
    defer { defaults.removePersistentDomain(forName: suiteName) }
    let controller = AppController(
        environment: StackEnvironment(
            codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
            stateDir: FileManager.default.temporaryDirectory.appendingPathComponent(suiteName),
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin"
        ),
        cliRunner: cli,
        services: .preview,
        defaults: defaults,
        initialStatus: status
    )
    defer { controller.shutdown() }
    try await body(controller)
}
