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
        #expect((tests.first?.timeoutSeconds ?? 0) > 90)
    }
}
