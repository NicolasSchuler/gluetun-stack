import AppKit
import GluetunStackCore
import SwiftUI

/// The log in a short window: its last line, and a click away from the rest.
struct ActivityLogStrip: View {
    var controller: AppController
    var viewModel: DashboardViewModel

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let lastLine = controller.liveLogEntries.last?.text
        return Button {
            withAnimation(reduceMotion ? nil : Motion.stateChange) {
                viewModel.isLogExpandedInShortWindow = true
            }
        } label: {
            HStack(spacing: 8) {
                Text("Activity Log")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.primary)
                    .fixedSize()
                if let kind = lastLine.map(ActivityLogLineKind.classify), kind != .plain {
                    ActivityLogGlyph(kind: kind)
                }
                Text(lastLine ?? "No output from this session yet")
                    .font(.subheadline)
                    .foregroundStyle(Color.supportingText)
                    .lineLimit(1)
                    .truncationMode(.tail)
                Spacer(minLength: 8)
                Image(systemName: "chevron.up")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Show the whole Activity Log")
        .accessibilityHint("Shows the whole log")
    }
}

/// What the running or last stack command printed, with its verdicts marked.
struct ActivityLogSection: View {
    var controller: AppController
    var viewModel: DashboardViewModel
    let isShortWindow: Bool

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let entries = controller.liveLogEntries
        let firstFailure = entries.first { ActivityLogLineKind.classify($0.text) == .failure }?.id

        return ScrollViewReader { proxy in
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Text("Activity Log")
                        .font(.headline)
                    if isShortWindow {
                        Button {
                            withAnimation(reduceMotion ? nil : Motion.stateChange) {
                                viewModel.isLogExpandedInShortWindow = false
                            }
                        } label: {
                            Image(systemName: "chevron.down")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(.secondary)
                                .frame(width: 20, height: 20)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help("Collapse the log to one line")
                        .accessibilityLabel("Collapse Activity Log")
                    }
                    if let firstFailure {
                        Button("Jump to First Failure") {
                            withAnimation(reduceMotion ? nil : Motion.stateChange) {
                                proxy.scrollTo(firstFailure, anchor: .center)
                            }
                        }
                        .buttonStyle(.link)
                        .font(.subheadline)
                    }
                    Spacer()
                    if let exportedURL = viewModel.lastExportedDiagnosticsURL {
                        HStack(alignment: .firstTextBaseline, spacing: 4) {
                            Label {
                                Text("Saved").foregroundStyle(Color.supportingText)
                            } icon: {
                                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                            }
                            Button("Show in Finder") {
                                NSWorkspace.shared.activateFileViewerSelecting([exportedURL])
                            }
                            .buttonStyle(.link)
                        }
                        .font(.subheadline)
                    }
                    Button {
                        DiagnosticsExportHelper.presentSavePanel(controller: controller) { url in
                            viewModel.lastExportedDiagnosticsURL = url
                        }
                    } label: {
                        HStack(alignment: .firstTextBaseline, spacing: 4) {
                            Image(systemName: "square.and.arrow.up")
                                .imageScale(.small)
                            Text("Export Diagnostics…")
                        }
                    }
                    .buttonStyle(.link)
                    .font(.subheadline)
                    .disabled(controller.busyOperation != nil)
                    Button {
                        controller.openMonitorLog()
                    } label: {
                        HStack(alignment: .firstTextBaseline, spacing: 4) {
                            Image(systemName: "doc.text")
                                .imageScale(.small)
                            Text("Open Monitor Log")
                        }
                    }
                    .buttonStyle(.link)
                    .font(.subheadline)
                }

                ScrollView {
                    // Use VStack (not LazyVStack) with monotonic entry IDs: the buffer
                    // is capped at 250 lines, and LazyVStack can overlap wrapped rows
                    // when heights change or indices shift after trimming.
                    VStack(alignment: .leading, spacing: 4) {
                        if entries.isEmpty {
                            Text("No output from this session yet. Earlier checks are in the history (⌘Y).")
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                        } else {
                            ForEach(entries) { entry in
                                ActivityLogLineView(line: entry.text)
                                    .id(entry.id)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                }
                .frame(height: 104)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color(nsColor: .textBackgroundColor))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )
            }
            .onAppear {
                if let lastID = entries.last?.id {
                    proxy.scrollTo(lastID, anchor: .bottom)
                }
            }
            .onChange(of: entries.last?.id) { _, lastID in
                if let lastID {
                    proxy.scrollTo(lastID, anchor: .bottom)
                }
            }
        }
    }
}

/// One Activity Log line with its verdict marked: failures in bold with a red
/// stop sign, warnings with an orange triangle, passes with a green check.
private struct ActivityLogLineView: View {
    let line: String

    var body: some View {
        let kind = ActivityLogLineKind.classify(line)
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            ActivityLogGlyph(kind: kind)
            Text(line)
                .font(.system(.subheadline, design: .monospaced))
                .fontWeight(kind == .failure ? .semibold : .regular)
                .lineSpacing(1)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// The verdict mark of a log line. The line's own prefix says the same in words.
private struct ActivityLogGlyph: View {
    let kind: ActivityLogLineKind

    var body: some View {
        Group {
            switch kind {
            case .failure:
                Image(systemName: "xmark.octagon.fill").foregroundStyle(.red)
            case .warning:
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
            case .pass:
                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
            case .plain:
                Color.clear
            }
        }
        .font(.subheadline)
        .frame(width: 12, height: 12)
        .accessibilityHidden(true)
    }
}
