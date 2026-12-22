import Foundation
@testable import GluetunStackCore
import Testing

@Suite("History")
struct HistoryTests {
    private static func decode(_ records: String) throws -> [HistoryEntry] {
        let json = #"{"schema_version":1,"records":[\#(records)]}"#
        let response = try JSONDecoder().decode(HistoryResponse.self, from: Data(json.utf8))
        return HistoryEntry.entries(from: response.records)
    }

    @Test("Entries say what happened and why, newest first")
    func plainWords() throws {
        let entries = try Self.decode("""
        {"time":"2026-12-20T08:00:00Z","event":"start","exit":0},
        {"time":"2026-12-20T08:01:00Z","event":"check","exit":0,"trigger":"the system woke from sleep","server":"CH#12"},
        {"time":"2026-12-20T09:00:00Z","event":"check","exit":3,"trigger":"the backstop check is due","reason":"DNS left the tunnel"},
        {"time":"2026-12-20T09:00:05Z","event":"stop","exit":0,"by":"monitor"},
        {"time":"2026-12-20T09:00:06Z","event":"monitor-stop","cause":"finished: the stack was stopped after a verdict"}
        """)
        #expect(entries.map(\.title) == [
            "Safety monitor ended",
            "VPN stopped, removal verified",
            "Leak detected, everything was stopped",
            "Connection verified",
            "VPN started and verified",
        ])
        #expect(entries[1].detail == "The safety monitor stopped it.")
        #expect(entries[2].detail == "DNS left the tunnel. Scheduled check.")
        #expect(entries[2].severity == .leak)
        #expect(entries[3].detail == "Checked because the system woke from sleep. Exit CH#12.")
    }

    @Test("A monitor that vanished without a record is a problem, a normal restart isn’t")
    func vanishedMonitor() throws {
        let entries = try Self.decode("""
        {"time":"2026-12-20T08:00:00Z","event":"monitor-start"},
        {"time":"2026-12-20T09:00:00Z","event":"monitor-start"},
        {"time":"2026-12-20T10:00:00Z","event":"monitor-stop","cause":"finished: the stack is gone"},
        {"time":"2026-12-20T11:00:00Z","event":"monitor-start"}
        """)
        #expect(entries.map(\.severity.isProblem) == [false, false, true, false])
    }

    @Test("Filters separate problems, checks, and starts and stops")
    func filters() throws {
        let entries = try Self.decode("""
        {"time":"2026-12-20T08:00:00Z","event":"start","exit":1},
        {"time":"2026-12-20T08:01:00Z","event":"check","exit":0},
        {"time":"2026-12-20T08:02:00Z","event":"check","exit":2,"reason":"no answer"},
        {"time":"2026-12-20T08:03:00Z","event":"alert","severity":"warning","message":"check it"}
        """)
        #expect(entries.filter { $0.matches(.all) }.count == 4)
        #expect(entries.filter { $0.matches(.problems) }.count == 3)
        #expect(entries.filter { $0.matches(.checks) }.count == 2)
        #expect(entries.filter { $0.matches(.startsAndStops) }.count == 1)
    }

    @Test("Real self-test records render pass as success and fail as a leak problem")
    func selfTestRecords() throws {
        let entries = try Self.decode("""
        {"time":"2026-12-20T08:00:00Z","event":"self-test","result":"pass"},
        {"time":"2026-12-20T08:05:00Z","event":"self-test","result":"fail","failed":"kill_switch,emergency_stop"},
        {"time":"2026-12-20T08:10:00Z","event":"self-test","result":"unknown"}
        """)
        #expect(entries.count == 3)
        // Newest first
        #expect(entries[0].severity == .warning)
        #expect(entries[0].title == "Kill switch test couldn’t complete")
        #expect(entries[0].matches(.problems))
        #expect(entries[0].matches(.checks))

        #expect(entries[1].severity == .leak)
        #expect(entries[1].title == "Kill switch test failed")
        #expect(entries[1].detail == "Failed checks: kill switch, emergency stop.")
        #expect(entries[1].matches(.problems))
        #expect(entries[1].matches(.checks))

        #expect(entries[2].severity == .success)
        #expect(entries[2].title == "Kill switch test passed")
        #expect(!entries[2].matches(.problems))
        #expect(entries[2].matches(.checks))
    }

    @Test("Unknown events, odd fields and damaged records don’t hide the rest")
    func tolerantDecoding() throws {
        let entries = try Self.decode("""
        {"event":"check"},
        {"time":"yesterday","event":"check","exit":0},
        {"time":"2026-12-20T08:00:00Z","event":"future-check","exit":1,"message":"the kill switch is open"},
        {"time":"2026-12-20T08:00:00Z","event":"check","exit":"zero","checks":[["PASS"],["PASS","ok"]]},
        {"time":"2026-12-20T08:00:00Z","event":"check","exit":0,"checks":"none"}
        """)
        #expect(entries.count == 3)
        #expect(Set(entries.map(\.id)).count == 3)
        #expect(entries.last?.title == "Future check")
        #expect(entries.last?.detail == "The kill switch is open.")
        #expect(entries[1].checks.map(\.message) == ["ok"])
    }
}

@Suite("History loading")
@MainActor
struct HistoryLoadingTests {
    @Test("A history that can’t be read is reported without becoming an app error")
    func failureStaysLocal() async throws {
        let cli = RecordingCLI { _ in
            ProcessResult(exitCode: 1, stdout: "", stderr: "FAIL: the history folder isn't private")
        }
        try await withController(cli: cli) { controller in
            let result = await controller.loadHistory(period: .month)
            #expect(result == .failed("The history folder isn’t private."))
            #expect(controller.lastErrorMessage == nil)
        }
        #expect(cli.calls.last?.arguments == ["history", "--days", "30", "--json"])
    }
}
