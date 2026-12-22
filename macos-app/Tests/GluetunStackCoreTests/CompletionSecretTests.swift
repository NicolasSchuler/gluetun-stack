import Foundation
@testable import GluetunStackCore
import Testing

@Suite("Completion secrets")
@MainActor
struct CompletionSecretTests {
    @Test("The command and the webhook address reach the CLI through stdin, one per call")
    func secretsGoThroughStdin() async throws {
        let cli = RecordingCLI { _ in ProcessResult(exitCode: 0, stdout: "", stderr: "") }
        try await withController(cli: cli) { controller in
            #expect(await controller.saveCompletionCommand("/bin/notify --token abc"))
            #expect(await controller.saveCompletionWebhookURL("https://ntfy.example/secret"))
        }
        let sets = cli.calls.filter { $0.arguments.starts(with: ["config", "set"]) }
        #expect(sets.map(\.arguments) == [
            ["config", "set", "--complete-command-stdin", "--json"],
            ["config", "set", "--complete-webhook-url-stdin", "--json"],
        ])
        #expect(sets.map(\.stdinText) == ["/bin/notify --token abc\n", "https://ntfy.example/secret\n"])
    }
}
