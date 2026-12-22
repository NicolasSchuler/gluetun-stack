import Foundation
@testable import GluetunStackCore
import Testing

@Suite("Completion secrets")
@MainActor
struct CompletionSecretTests {
    @Test("The commands and the webhook address reach the CLI through stdin, one per call")
    func secretsGoThroughStdin() async throws {
        let cli = RecordingCLI { _ in ProcessResult(exitCode: 0, stdout: "", stderr: "") }
        try await withController(cli: cli) { controller in
            #expect(await controller.saveCompletionCommand("/bin/notify --token abc"))
            #expect(await controller.saveCompletionWebhookURL("https://ntfy.example/secret"))
            #expect(await controller.saveMonitorAlertCommand("/bin/alert --token xyz"))
            let item = TorrentItem(
                hash: "0123456789abcdef0123456789abcdef01234567",
                name: "Ubuntu ISO",
                size: 1_024,
                progress: 1.0,
                state: .uploading,
                savePath: "/downloads/linux",
                category: "Linux"
            )
            await controller.dispatchTorrentCompletion(item)
        }
        let sets = cli.calls.filter { $0.arguments.starts(with: ["config", "set"]) }
        #expect(sets.map(\.arguments) == [
            ["config", "set", "--complete-command-stdin", "--json"],
            ["config", "set", "--complete-webhook-url-stdin", "--json"],
            ["config", "set", "--monitor-alert-command-stdin", "--json"],
        ])
        #expect(sets.map(\.stdinText) == [
            "/bin/notify --token abc\n",
            "https://ntfy.example/secret\n",
            "/bin/alert --token xyz\n",
        ])
        let dispatch = cli.calls.first { $0.arguments.starts(with: ["torrent", "dispatch-completion"]) }
        #expect(dispatch?.arguments.contains("--category") == true)
        #expect(dispatch?.arguments.contains("Linux") == true)
    }
}
