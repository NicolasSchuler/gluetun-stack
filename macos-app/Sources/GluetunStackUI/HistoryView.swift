import AppKit
import GluetunStackCore
import SwiftUI

/// What the History window shows. It lives as long as the app, so the filter and the
/// loaded entries survive closing the window.
@MainActor
@Observable
public final class HistoryViewModel {
    public var filter: HistoryFilter = .all
    public var period: HistoryPeriod = .week
    public private(set) var entries: [HistoryEntry] = []
    public private(set) var errorMessage: String?
    public private(set) var hasLoaded = false

    /// Previews pass their own entries.
    public init(entries: [HistoryEntry] = []) {
        self.entries = entries
        hasLoaded = !entries.isEmpty
    }

    /// Reads the history again. A failed read keeps the entries from before.
    public func load(from controller: AppController) async {
        let requested = period
        let result = await controller.loadHistory(period: requested)
        guard requested == period, !Task.isCancelled else { return }
        show(result)
    }

    func show(_ result: HistoryLoadResult) {
        hasLoaded = true
        switch result {
        case let .loaded(loaded):
            entries = loaded
            errorMessage = nil
        case let .failed(message):
            errorMessage = message
        }
    }

    var days: [HistoryDay] {
        HistoryDay.group(entries.filter { $0.matches(filter) })
    }
}

/// The entries of one local calendar day, newest first.
struct HistoryDay: Identifiable, Equatable {
    let id: Date
    let entries: [HistoryEntry]

    static func group(_ entries: [HistoryEntry], calendar: Calendar = .current) -> [HistoryDay] {
        var days: [HistoryDay] = []
        var current: [HistoryEntry] = []
        var day: Date?
        for entry in entries {
            let start = calendar.startOfDay(for: entry.date)
            if start != day, let finished = day {
                days.append(HistoryDay(id: finished, entries: current))
                current = []
            }
            day = start
            current.append(entry)
        }
        if let day {
            days.append(HistoryDay(id: day, entries: current))
        }
        return days
    }

    var title: String {
        if Calendar.current.isDateInToday(id) { return "Today" }
        if Calendar.current.isDateInYesterday(id) { return "Yesterday" }
        return id.formatted(.dateTime.weekday(.wide).day().month(.wide).year())
    }
}

/// The History window: checks, starts, stops and alerts recorded on this Mac.
public struct HistoryView: View {
    public static let windowID = "history"

    var controller: AppController
    @Bindable var model: HistoryViewModel

    public init(controller: AppController, model: HistoryViewModel) {
        self.controller = controller
        self.model = model
    }

    /// Everything that can add a record while the window is open.
    private struct ReloadTrigger: Equatable {
        let period: HistoryPeriod
        let isBusy: Bool
        let state: StackState
        let alertID: Int?
    }

    public var body: some View {
        VStack(spacing: 0) {
            controls
            if let error = model.errorMessage {
                NoticeBanner(
                    symbol: "exclamationmark.triangle.fill",
                    tint: .orange,
                    title: "Couldn’t Read the History",
                    message: error,
                    actionTitle: "Retry",
                    onAction: { Task { await model.load(from: controller) } }
                )
                .padding(.horizontal, 16)
                .padding(.bottom, 10)
            }
            Divider()
            content
            Divider()
            footer
        }
        .frame(minWidth: 520, minHeight: 360)
        .task(id: ReloadTrigger(
            period: model.period,
            isBusy: controller.busyOperation != nil,
            state: controller.status.state,
            alertID: controller.status.lastAlert?.id
        )) {
            await model.load(from: controller)
        }
    }

    private var controls: some View {
        HStack(spacing: 12) {
            Picker("Show", selection: $model.filter) {
                ForEach(HistoryFilter.allCases) { filter in
                    Text(filter.title).tag(filter)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .fixedSize()
            .accessibilityLabel("Show")

            Spacer(minLength: 8)

            Picker("Period", selection: $model.period) {
                ForEach(HistoryPeriod.allCases) { period in
                    Text(period.title).tag(period)
                }
            }
            .labelsHidden()
            .fixedSize()
            .accessibilityLabel("Period")
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
    }

    @ViewBuilder
    private var content: some View {
        let days = model.days
        if !model.hasLoaded {
            ProgressView("Reading the history…")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if days.isEmpty {
            ContentUnavailableView {
                Label(emptyTitle, systemImage: emptySymbol)
            } description: {
                Text(emptyMessage)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            List {
                ForEach(days) { day in
                    Section(day.title) {
                        ForEach(day.entries) { entry in
                            HistoryRow(entry: entry)
                        }
                    }
                }
            }
            .listStyle(.inset)
        }
    }

    private var isFilteredEmpty: Bool { !model.entries.isEmpty }

    private var emptyTitle: String {
        guard isFilteredEmpty else { return "Nothing Recorded Yet" }
        return model.filter == .problems ? "No Problems" : "No Matching Entries"
    }

    private var emptySymbol: String {
        isFilteredEmpty && model.filter == .problems ? "checkmark.shield" : "clock"
    }

    private var emptyMessage: String {
        guard isFilteredEmpty else {
            return "Starts, stops, connection checks and alerts appear here once they happen."
        }
        return model.filter == .problems
            ? "Nothing failed in the \(model.period.title.lowercased())."
            : "Choose Everything to see all entries of this period."
    }

    private var footer: some View {
        HStack(spacing: 8) {
            Text("Stays on this Mac. Contains no IP addresses or torrent names.")
                .font(.subheadline)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 8)
            Button("Open Monitor Log") { controller.openMonitorLog() }
            Button("Export Diagnostics…") {
                DiagnosticsExportHelper.presentSavePanel(controller: controller) { url in
                    NSWorkspace.shared.activateFileViewerSelecting([url])
                }
            }
            .disabled(controller.busyOperation != nil)
        }
        .controlSize(.small)
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
    }
}

private struct HistoryRow: View {
    let entry: HistoryEntry

    @State private var isExpanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Image(systemName: entry.severity.symbolName)
                    .foregroundStyle(entry.severity.tint)
                    .frame(width: 18)
                    .accessibilityLabel(entry.severity.accessibilityLabel)
                VStack(alignment: .leading, spacing: 2) {
                    Text(entry.title)
                        .fontWeight(entry.severity.isProblem ? .semibold : .regular)
                    if let detail = entry.detail, !detail.isEmpty {
                        Text(detail)
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                    }
                }
                Spacer(minLength: 8)
                if !entry.checks.isEmpty {
                    Button {
                        isExpanded.toggle()
                    } label: {
                        Label(
                            entry.checks.count == 1 ? "1 result" : "\(entry.checks.count) results",
                            systemImage: isExpanded ? "chevron.down" : "chevron.right"
                        )
                        .font(.subheadline)
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.supportingText)
                    .accessibilityHint(isExpanded ? "Hides the individual results" : "Shows the individual results")
                }
                Text(entry.date, format: .dateTime.hour().minute())
                    .monospacedDigit()
                    .foregroundStyle(Color.supportingText)
                    .help(entry.date.formatted(date: .long, time: .standard))
            }
            if isExpanded {
                CheckResultList(results: entry.checks)
                    .padding(.leading, 28)
            }
        }
        .padding(.vertical, 4)
        // Below the text; by default it would start at the "results" button.
        .alignmentGuide(.listRowSeparatorLeading) { _ in 28 }
        .accessibilityElement(children: .contain)
    }
}

/// The individual results of a check, one line each.
struct CheckResultList: View {
    let results: [HistoryCheckResult]

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(Array(results.enumerated()), id: \.offset) { _, result in
                let severity = HistorySeverity(resultKind: result.kind)
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: severity.symbolName)
                        .foregroundStyle(severity.tint)
                        .frame(width: 16)
                        .accessibilityLabel(severity.accessibilityLabel)
                    Text(CLIMessageText.sentence(from: result.message))
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
                .font(.subheadline)
            }
        }
    }
}

extension HistorySeverity {
    init(resultKind: String) {
        switch resultKind.uppercased() {
        case "PASS": self = .success
        case "FAIL": self = .failure
        case "LEAK": self = .leak
        case "UNKNOWN", "NOT READY": self = .warning
        default: self = .info
        }
    }

    var symbolName: String {
        switch self {
        case .leak: return "xmark.shield.fill"
        case .failure: return "xmark.circle.fill"
        case .warning: return "exclamationmark.triangle.fill"
        case .success: return "checkmark.circle.fill"
        case .info: return "info.circle"
        }
    }

    var tint: Color {
        switch self {
        case .leak, .failure: return .red
        case .warning: return .orange
        case .success: return .green
        case .info: return .secondary
        }
    }

    var accessibilityLabel: String {
        switch self {
        case .leak: return "Leak"
        case .failure: return "Failed"
        case .warning: return "Warning"
        case .success: return "Passed"
        case .info: return "Information"
        }
    }
}
