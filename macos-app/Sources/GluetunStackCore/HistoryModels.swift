import Foundation

/// One result inside a recorded connection check, such as `PASS` / "DNS is tunnelled".
public struct HistoryCheckResult: Equatable, Sendable {
    public let kind: String
    public let message: String

    public init(kind: String, message: String) {
        self.kind = kind
        self.message = message
    }
}

/// One line of the local history, as `gluetun-stack history --json` prints it.
/// Every field except the time and the event is optional, so a record written by a
/// newer stack still shows up.
public struct HistoryRecord: Decodable, Equatable, Sendable {
    public let time: String
    public let event: String
    public let exit: Int?
    public let trigger: String?
    public let reason: String?
    public let country: String?
    public let server: String?
    public let by: String?
    public let cause: String?
    public let severity: String?
    public let message: String?
    public let result: String?
    public let failed: String?
    public let checks: [HistoryCheckResult]

    enum CodingKeys: String, CodingKey {
        case time, event, exit, trigger, reason, country, server, by, cause, severity, message, result, failed, checks
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func text(_ key: CodingKeys) -> String? {
            guard let value = try? c.decode(String.self, forKey: key) else { return nil }
            let clean = LogLineSanitizer.sanitize(value)
            return clean.isEmpty ? nil : clean
        }
        time = try c.decode(String.self, forKey: .time)
        event = try c.decode(String.self, forKey: .event)
        exit = try? c.decode(Int.self, forKey: .exit)
        trigger = text(.trigger)
        reason = text(.reason)
        country = text(.country)
        server = text(.server)
        by = text(.by)
        cause = text(.cause)
        severity = text(.severity)
        message = text(.message)
        result = text(.result)
        failed = text(.failed)
        let rows = (try? c.decode([[String]].self, forKey: .checks)) ?? []
        checks = rows.filter { $0.count >= 2 }.map {
            HistoryCheckResult(kind: $0[0], message: LogLineSanitizer.sanitize($0[1]))
        }
    }
}

public struct HistoryResponse: Decodable, Equatable, Sendable {
    public let records: [HistoryRecord]

    private struct Lossy: Decodable {
        let record: HistoryRecord?
        init(from decoder: Decoder) throws { record = try? HistoryRecord(from: decoder) }
    }

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case records
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        try SchemaCompatibility.validate(try c.decode(Int.self, forKey: .schemaVersion), codingPath: c.codingPath)
        records = try c.decode([Lossy].self, forKey: .records).compactMap(\.record)
    }
}

/// How serious a history entry is. It decides the symbol and the "Problems" filter.
public enum HistorySeverity: Equatable, Sendable {
    case leak
    case failure
    case warning
    case success
    case info

    public var isProblem: Bool {
        switch self {
        case .leak, .failure, .warning: return true
        case .success, .info: return false
        }
    }
}

public enum HistoryFilter: String, CaseIterable, Identifiable, Sendable {
    case all
    case problems
    case checks
    case startsAndStops

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .all: return "Everything"
        case .problems: return "Problems"
        case .checks: return "Checks"
        case .startsAndStops: return "Starts & Stops"
        }
    }
}

public enum HistoryPeriod: Int, CaseIterable, Identifiable, Sendable {
    case week = 7
    case month = 30
    case quarter = 90

    public var id: Int { rawValue }

    public var title: String { "Last \(rawValue) Days" }
}

/// A history record in plain words: what happened, when, and why.
public struct HistoryEntry: Identifiable, Equatable, Sendable {
    /// Stays the same when the list is read again, so a row keeps its expansion.
    public let id: String
    public let date: Date
    public let event: String
    public let severity: HistorySeverity
    public let title: String
    public let detail: String?
    public let checks: [HistoryCheckResult]

    public func matches(_ filter: HistoryFilter) -> Bool {
        switch filter {
        case .all: return true
        case .problems: return severity.isProblem
        case .checks: return event == "check" || event == "self-test"
        case .startsAndStops: return event == "start" || event == "stop"
        }
    }

    /// Turns records, oldest first, into entries, newest first. Records with an
    /// unreadable time are left out: they can't be placed on the timeline.
    public static func entries(from records: [HistoryRecord]) -> [HistoryEntry] {
        let parser = ISO8601DateFormatter()
        parser.formatOptions = [.withInternetDateTime]
        var seen: [String: Int] = [:]
        var monitorIsWatching = false
        var entries: [HistoryEntry] = []
        entries.reserveCapacity(records.count)
        for record in records {
            guard let date = parser.date(from: record.time) else { continue }
            let key = "\(record.time) \(record.event)"
            let occurrence = seen[key, default: 0]
            seen[key] = occurrence + 1
            let words = describe(record, monitorWasWatching: monitorIsWatching)
            entries.append(HistoryEntry(
                id: "\(key) \(occurrence)",
                date: date,
                event: record.event,
                severity: words.severity,
                title: words.title,
                detail: words.detail,
                checks: record.checks
            ))
            switch record.event {
            case "monitor-start": monitorIsWatching = true
            case "monitor-stop": monitorIsWatching = false
            default: break
            }
        }
        return entries.reversed()
    }

    private typealias Words = (severity: HistorySeverity, title: String, detail: String?)

    private static func describe(_ record: HistoryRecord, monitorWasWatching: Bool) -> Words {
        switch record.event {
        case "check": return describeCheck(record)
        case "self-test": return describeSelfTest(record)
        case "start":
            guard record.exit == 0 else {
                return (.failure, "Start failed", "Everything that had started was stopped again.")
            }
            return (.success, "VPN started and verified", nil)
        case "stop": return describeStop(record)
        case "monitor-start":
            guard !monitorWasWatching else {
                return (
                    .warning, "Safety monitor started",
                    "The monitor before it ended without a record, for example because the Mac was switched off."
                )
            }
            return (.info, "Safety monitor started", nil)
        case "monitor-stop": return describeMonitorEnd(record)
        case "alert":
            let message = record.message.map(CLIMessageText.sentence(from:))
            return record.severity == "leak"
                ? (.leak, "Leak alert", message)
                : (.warning, "Safety monitor alert", message)
        default:
            let name = record.event.replacingOccurrences(of: "-", with: " ")
            return (
                (record.exit ?? 0) == 0 ? .info : .warning,
                name.prefix(1).uppercased() + name.dropFirst(),
                (record.message ?? record.reason).map(CLIMessageText.sentence(from:))
            )
        }
    }

    private static func describeCheck(_ record: HistoryRecord) -> Words {
        let occasion = occasionText(record.trigger)
        let why = record.reason.map(CLIMessageText.sentence(from:))
        let detail = [why, occasion].compactMap(\.self).joined(separator: " ")
        switch record.exit {
        case 0:
            let place = (record.server ?? record.country).map { "Exit \($0)." }
            return (
                .success, "Connection verified",
                [occasion, place].compactMap(\.self).joined(separator: " ")
            )
        case 1: return (.failure, "Connection check failed", detail)
        case 2: return (.warning, "Check couldn’t reach a verdict", detail)
        case 3: return (.leak, "Leak detected, everything was stopped", detail)
        case 4: return (.leak, "Leak detected, stopping wasn’t confirmed", detail)
        case 5: return (.warning, "Stack wasn’t ready to be checked", detail)
        default: return (.warning, "Check ended unexpectedly", detail)
        }
    }

    private static func describeSelfTest(_ record: HistoryRecord) -> Words {
        switch record.result {
        case "pass":
            return (.success, "Kill switch test passed", "Every attempt to send data around the VPN was blocked.")
        case "fail":
            let detail: String
            if let failed = record.failed {
                let readable = failed
                    .split(separator: ",")
                    .map { $0.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: "_", with: " ") }
                    .filter { !$0.isEmpty }
                    .joined(separator: ", ")
                detail = readable.isEmpty
                    ? "Data could leave outside the VPN tunnel."
                    : "Failed checks: \(readable)."
            } else if let msg = record.message {
                detail = CLIMessageText.sentence(from: msg)
            } else {
                detail = "Data could leave outside the VPN tunnel."
            }
            return (.leak, "Kill switch test failed", detail)
        default:
            if (record.exit ?? 0) != 0 {
                let detail = (record.message ?? record.reason).map(CLIMessageText.sentence(from:))
                return (.leak, "Kill switch test failed", detail)
            }
            let detail = (record.message ?? record.reason).map(CLIMessageText.sentence(from:))
            return (.warning, "Kill switch test couldn’t complete", detail)
        }
    }

    private static func describeStop(_ record: HistoryRecord) -> Words {
        let who: String
        switch record.by {
        case "monitor": who = "The safety monitor stopped it."
        case "startup rollback": who = "The start before it had failed."
        case nil, "command": who = "Requested in the app or in Terminal."
        case let other?: who = CLIMessageText.sentence(from: other)
        }
        switch record.exit {
        case 0:
            return (record.by == "monitor" ? .warning : .success, "VPN stopped, removal verified", who)
        case 2:
            return (.warning, "VPN stopped, but a service didn’t exit cleanly", who)
        default:
            return (.failure, "Stop incomplete", "\(who) Something may still be running.")
        }
    }

    private static func describeMonitorEnd(_ record: HistoryRecord) -> Words {
        let title = "Safety monitor ended"
        switch record.cause {
        case let cause? where cause.contains("the stack is gone"):
            return (.info, title, "The VPN had been stopped.")
        case let cause? where cause.contains("after a verdict"):
            return (.warning, title, "It had stopped the VPN after a failed check.")
        case let cause? where cause.hasPrefix("signal HUP"):
            return (.warning, title, "You logged out, or its Terminal window was closed.")
        case let cause? where cause.hasPrefix("signal INT"):
            return (.warning, title, "It was interrupted in Terminal.")
        case let cause? where cause.hasPrefix("signal TERM"):
            return (.info, title, "It was asked to stop, as in every normal stop.")
        case let cause?:
            return (.warning, title, CLIMessageText.sentence(from: cause))
        case nil:
            return (.warning, title, nil)
        }
    }

    private static func occasionText(_ trigger: String?) -> String {
        switch trigger {
        case nil, "manual check": return "Checked on request."
        case "startup": return "Checked while starting."
        case "the backstop check is due": return "Scheduled check."
        case let other?: return "Checked because \(other)."
        }
    }
}

/// The history, or why it can't be shown. It never touches `lastErrorMessage`:
/// a history that can't be read is no problem of the VPN.
public enum HistoryLoadResult: Equatable, Sendable {
    case loaded([HistoryEntry])
    case failed(String)
}

public extension AppController {
    func loadHistory(period: HistoryPeriod) async -> HistoryLoadResult {
        do {
            let res = try await runner.run(
                arguments: ["history", "--days", String(period.rawValue), "--json"],
                streamStdout: false
            )
            guard res.exitCode == 0 else {
                return .failed(CLIMessageText.sentence(from: firstActionableError(from: res)))
            }
            guard let response = await Self.decodeJSONOffMain(HistoryResponse.self, from: res.stdout) else {
                return .failed(
                    period == .week
                        ? "The recorded history couldn’t be read."
                        : "The recorded history couldn’t be read. Try a shorter period."
                )
            }
            return .loaded(HistoryEntry.entries(from: response.records))
        } catch {
            return .failed(error.localizedDescription)
        }
    }
}
