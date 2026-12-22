import GluetunStackCore
import SwiftUI

/// The window behind "Test Kill Switch…": explains the test, runs it, lists what it found.
public struct KillSwitchTestView: View {
    public static let windowID = "kill-switch-test"

    var controller: AppController
    @Environment(\.dismissWindow) private var dismissWindow

    public init(controller: AppController) {
        self.controller = controller
    }

    private var isRunning: Bool { controller.busyOperation == .testingKillSwitch }

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("A separate, short-lived container joins the VPN container’s network and tries to send data past the VPN tunnel. The kill switch has to refuse every attempt. The attempts go to addresses that belong to nobody.")
                .font(.callout)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)

            if isRunning {
                HStack(spacing: 10) {
                    ProgressView()
                        .controlSize(.small)
                    Text("Testing… The first test downloads a small image and can take up to 90 seconds.")
                        .fixedSize(horizontal: false, vertical: true)
                }
                .font(.callout)
            } else if let report = controller.killSwitchTest {
                resultView(report)
            } else if !controller.canTestKillSwitch {
                Label(unavailableReason, systemImage: "info.circle")
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: 8) {
                Spacer()
                Button("Close") { dismissWindow(id: Self.windowID) }
                    .keyboardShortcut(.cancelAction)
                if controller.killSwitchTest?.verdict == .open, !isRunning {
                    testButton("Test Again", isProminent: false)
                    let stop = StackCommand.stopEverythingNow(controller)
                    Button(stop.title, action: stop.perform)
                        .buttonStyle(.borderedProminent)
                        .tint(.red)
                        .keyboardShortcut(.defaultAction)
                        .disabled(!stop.isEnabled || !controller.status.mayHaveRunningContainers)
                } else {
                    testButton(controller.killSwitchTest == nil ? "Start Test" : "Test Again", isProminent: true)
                }
            }
        }
        .padding(20)
        .frame(width: 460)
    }

    @ViewBuilder
    private func testButton(_ title: String, isProminent: Bool) -> some View {
        let button = Button(title) { Task { await controller.testKillSwitch() } }
            .disabled(isRunning || !controller.canTestKillSwitch)
        if isProminent {
            button.buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
        } else {
            button
        }
    }

    private var unavailableReason: String {
        controller.busyOperation != nil || controller.status.lifecycleLock.active
            ? "Wait until the current operation finishes."
            : "Start the VPN first. The test needs a running stack."
    }

    private func resultView(_ report: KillSwitchTestReport) -> some View {
        let info = KillSwitchTestPresentation(
            report: report,
            stillRunning: controller.status.mayHaveRunningContainers
        )
        return VStack(alignment: .leading, spacing: 10) {
            NoticeBanner(
                symbol: info.severity.symbolName,
                tint: info.severity.tint,
                title: info.title,
                message: info.message
            )
            if !report.checks.isEmpty {
                CheckResultList(results: report.checks.map {
                    HistoryCheckResult(kind: $0.status, message: $0.message)
                })
                .padding(.horizontal, 12)
            }
        }
    }
}

/// The headline for a test result.
struct KillSwitchTestPresentation: Equatable {
    let severity: HistorySeverity
    let title: String
    let message: String

    init(report: KillSwitchTestReport, stillRunning: Bool = true) {
        switch report.verdict {
        case .holds:
            severity = .success
            title = "The Kill Switch Holds"
            message = "Nothing got past the VPN tunnel."
        case .open:
            severity = .leak
            title = "The Kill Switch Is Open"
            let autoStopped = !stillRunning
                && report.checks.contains { $0.id == "emergency_stop" && $0.status == "pass" }
            message = autoStopped
                ? "Data could leave outside the VPN tunnel. The VPN and qBittorrent were stopped automatically. Update Gluetun Stack and the images before you start again."
                : "Data could leave outside the VPN tunnel. Stop everything now, then update Gluetun Stack and the images before you start again."
        case .unknown:
            severity = .warning
            title = "Couldn’t Test the Kill Switch"
            message = report.failure
                ?? "This says nothing about the kill switch itself, which the regular check verifies too. Try again later."
        }
    }
}
