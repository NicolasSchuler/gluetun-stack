import Foundation

/// One attempt of `gluetun-stack self-test`, in the CLI's own words.
public struct KillSwitchTestCheck: Decodable, Equatable, Identifiable, Sendable {
    public let id: String
    public let status: String
    public let message: String

    public init(id: String, status: String, message: String) {
        self.id = id
        self.status = status
        self.message = message
    }

    enum CodingKeys: String, CodingKey { case id, status, message }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        status = (try? c.decode(String.self, forKey: .status)) ?? "unknown"
        message = LogLineSanitizer.sanitize((try? c.decode(String.self, forKey: .message)) ?? id)
    }
}

/// What an independent container found out about the kill switch.
public struct KillSwitchTestReport: Equatable, Sendable {
    public enum Verdict: Equatable, Sendable {
        case holds
        case open
        case unknown
    }

    public let verdict: Verdict
    public let checks: [KillSwitchTestCheck]
    /// Why there is no verdict, when the CLI reported none.
    public let failure: String?

    public init(verdict: Verdict, checks: [KillSwitchTestCheck] = [], failure: String? = nil) {
        self.verdict = verdict
        self.checks = checks
        self.failure = failure
    }

    private struct Response: Decodable {
        let schemaVersion: Int
        let result: String
        let checks: [KillSwitchTestCheck]?

        enum CodingKeys: String, CodingKey {
            case schemaVersion = "schema_version"
            case result
            case checks
        }
    }

    /// "Holds" needs both the exit code and the JSON to say so. Either one is enough for
    /// "open", but exit code 1 alone isn't: any command can fail that way.
    init(exitCode: Int32, stdout: String, failure: @autoclosure () -> String) {
        guard let response = try? JSONDecoder().decode(Response.self, from: Data(stdout.utf8)),
              response.schemaVersion == 1 else {
            self.init(verdict: .unknown, failure: failure())
            return
        }
        let checks = response.checks ?? []
        if response.result == "fail" || exitCode == 1 {
            self.init(verdict: .open, checks: checks)
        } else if response.result == "pass" && exitCode == 0 {
            self.init(verdict: .holds, checks: checks)
        } else {
            self.init(verdict: .unknown, checks: checks)
        }
    }
}

public extension AppController {
    /// True when the kill switch test proved data can escape and containers may still be up.
    var hasUncontainedKillSwitchFailure: Bool {
        killSwitchTest?.verdict == .open && status.mayHaveRunningContainers
    }

    /// True whenever an emergency stop is needed (either `status.json` or `self-test`
    /// reports an uncontained leak).
    var requiresEmergencyStop: Bool {
        status.isLeakStopUnconfirmed || hasUncontainedKillSwitchFailure
    }

    /// The test joins the network of a running stack, so there has to be one.
    var canTestKillSwitch: Bool {
        canMutateStack && [.running, .runningUnmonitored].contains(status.state)
    }

    /// Runs the test and keeps its result in `killSwitchTest`. The first run downloads a
    /// small image, and an emergency stop on failure has its own 180s budget.
    func testKillSwitch() async {
        guard canTestKillSwitch else { return }
        busyOperation = .testingKillSwitch
        killSwitchTest = nil
        defer { busyOperation = nil }
        do {
            let res = try await runner.run(
                arguments: ["self-test", "--json"],
                timeoutSeconds: 330,
                streamStdout: false
            )
            killSwitchTest = KillSwitchTestReport(
                exitCode: res.exitCode,
                stdout: res.stdout,
                failure: CLIMessageText.sentence(from: firstActionableError(from: res))
            )
        } catch {
            killSwitchTest = KillSwitchTestReport(verdict: .unknown, failure: error.localizedDescription)
        }
        await refreshStatus(probe: true)
        if hasUncontainedKillSwitchFailure {
            torrents.setUncontainedLeak(true)
        }
    }
}
