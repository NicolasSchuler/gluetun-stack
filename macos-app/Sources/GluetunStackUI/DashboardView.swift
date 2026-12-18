import GluetunStackCore
import SwiftUI

@MainActor
public final class DashboardViewModel: ObservableObject {
    @Published public var showActivityLog: Bool
    @Published public var showSettingsSheet: Bool = false
    public let settingsModel = SettingsViewModel()

    public init(showActivityLog: Bool = false) {
        self.showActivityLog = showActivityLog
    }
}

public struct DashboardView: View {
    @ObservedObject var controller: AppController
    @ObservedObject var viewModel: DashboardViewModel

    public init(controller: AppController, initiallyShowLog: Bool = false) {
        self.controller = controller
        self.viewModel = DashboardViewModel(showActivityLog: initiallyShowLog)
    }

    public init(controller: AppController, viewModel: DashboardViewModel) {
        self.controller = controller
        self.viewModel = viewModel
    }

    public var body: some View {
        let appearance = StatusAppearance.forStatus(
            controller.status, busy: controller.busyOperation
        )

        VStack(spacing: 0) {
            // Top status bar
            HStack(spacing: 14) {
                ZStack {
                    Circle()
                        .fill(appearance.tint.opacity(0.14))
                        .frame(width: 44, height: 44)
                    Image(systemName: appearance.symbolName)
                        .font(.system(size: 21, weight: .semibold))
                        .foregroundStyle(appearance.tint)
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text(appearance.title)
                        .font(.title3.weight(.semibold))
                        .foregroundStyle(.primary)
                    Text(appearance.subtitle)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }

                Spacer(minLength: 12)

                primaryControl
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 16)
            .background(Color(nsColor: .controlBackgroundColor))

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    bannersSection
                    detailsSection
                    if viewModel.showActivityLog || !controller.liveLogLines.isEmpty {
                        activityLogSection
                    }
                }
                .padding(20)
            }

            Divider()

            // Bottom utility bar
            HStack(spacing: 10) {
                Button {
                    Task { await controller.checkConnection() }
                } label: {
                    Label("Verify Now", systemImage: "checkmark.seal")
                }
                .disabled(controller.busyOperation != nil || !controller.status.state.isActiveOrTransitioning)

                Button {
                    controller.openWebUI()
                } label: {
                    Label("Open qBittorrent", systemImage: "safari")
                }
                .disabled(controller.status.state != .running)

                Spacer()

                Button {
                    viewModel.showActivityLog.toggle()
                } label: {
                    Label(
                        viewModel.showActivityLog ? "Hide Log" : "Activity Log",
                        systemImage: "text.alignleft"
                    )
                }

                Button {
                    viewModel.settingsModel.syncFromController(controller, force: true)
                    viewModel.showSettingsSheet = true
                } label: {
                    Label("Settings", systemImage: "gearshape")
                }
            }
            .controlSize(.regular)
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            .background(Color(nsColor: .windowBackgroundColor))
        }
        .frame(minWidth: 560, minHeight: 390)
        .sheet(isPresented: $viewModel.showSettingsSheet) {
            SettingsView(
                controller: controller,
                model: viewModel.settingsModel,
                onDismiss: { viewModel.showSettingsSheet = false }
            )
            .frame(width: 650, height: 570)
        }
    }

    @ViewBuilder
    private var primaryControl: some View {
        if controller.busyOperation != nil {
            HStack(spacing: 8) {
                ProgressView()
                    .controlSize(.small)
                if controller.busyOperation == .starting {
                    Button("Cancel") {
                        controller.cancelActiveOperation()
                    }
                    .controlSize(.regular)
                }
            }
        } else if controller.status.state.isActiveOrTransitioning {
            Button("Stop VPN") {
                Task { await controller.stopStack() }
            }
            .buttonStyle(.borderedProminent)
            .tint(.red)
            .disabled(!controller.canMutateStack)
        } else {
            Button("Start VPN") {
                Task { await controller.startStack() }
            }
            .buttonStyle(.borderedProminent)
            .disabled(!controller.canMutateStack)
        }
    }

    @ViewBuilder
    private var bannersSection: some View {
        if let alert = controller.unacknowledgedAlert {
            NoticeBanner(
                symbol: alert.severity == "leak" ? "xmark.shield.fill" : "exclamationmark.triangle.fill",
                tint: alert.severity == "leak" ? .red : .orange,
                title: alert.severity == "leak" ? "Leak Protection Triggered" : "Safety Monitor Alert",
                message: "\(alert.message) (\(alert.timestamp))",
                actionTitle: "Acknowledge",
                onAction: { controller.acknowledgeAlert() }
            )
        }

        if let err = controller.lastErrorMessage {
            NoticeBanner(
                symbol: "exclamationmark.circle.fill",
                tint: .red,
                title: "Last Action Failed",
                message: err,
                actionTitle: "Dismiss",
                onAction: { controller.lastErrorMessage = nil }
            )
        }

        if controller.status.lifecycleLock.active && controller.busyOperation == nil {
            NoticeBanner(
                symbol: "lock.fill",
                tint: .accentColor,
                title: "Another Operation Is Active",
                message: "A Terminal command currently holds the stack lifecycle lock. Controls unlock automatically when it finishes."
            )
        }

        if controller.status.hasVersionSkew {
            NoticeBanner(
                symbol: "arrow.triangle.2.circlepath",
                tint: .orange,
                title: "Monitor Running Earlier Version",
                message: "The active monitor was started by version \(controller.status.monitorCodeVersion ?? "unknown") (installed: \(controller.status.codeVersion)). Stop and restart the VPN to align."
            )
        }

        if controller.pendingRestartToApply && controller.status.state.isActiveOrTransitioning {
            NoticeBanner(
                symbol: "arrow.triangle.2.circlepath",
                tint: .accentColor,
                title: "Settings Saved — Restart VPN to Apply",
                message: "Your updated mode, countries, timezone, or monitor settings will apply on the next verified start.",
                actionTitle: "Restart VPN",
                onAction: {
                    Task { await controller.restartStack() }
                }
            )
        }

        if let update = controller.availableUpdate {
            NoticeBanner(
                symbol: "arrow.down.circle.fill",
                tint: .accentColor,
                title: "Gluetun Stack \(update.version) Is Available",
                message: "Before replacing the app, stop the VPN and quit Gluetun Stack first.",
                actionTitle: "View Release",
                onAction: { NSWorkspace.shared.open(update.releaseURL) }
            )
        }
    }

    private var detailsSection: some View {
        VStack(alignment: .leading, spacing: 0) {
            detailRow(
                label: "VPN Exit",
                value: vpnExitSummary,
                monospaced: controller.status.vpn.exitIp != nil
            )
            Divider().padding(.leading, 14)
            detailRow(
                label: "Forwarded Port",
                value: forwardedPortSummary,
                monospaced: controller.status.vpn.forwardedPort != nil
            )
            Divider().padding(.leading, 14)
            detailRow(
                label: "Host Monitor",
                value: monitorSummary,
                monospaced: false
            )
            Divider().padding(.leading, 14)
            detailRow(
                label: "Container Runtime",
                value: controller.status.runtime.displayName,
                monospaced: false
            )
            Divider().padding(.leading, 14)
            detailRow(
                label: "qBittorrent Web UI",
                value: "\(controller.status.webui.url) · Username: \(controller.status.webui.username)",
                monospaced: true
            )
            Divider().padding(.leading, 14)
            detailRow(
                label: "Downloads Folder",
                value: controller.status.config.downloadsPath ?? "Not configured",
                monospaced: false
            )
        }
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
    }

    private func detailRow(label: String, value: String, monospaced: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(label)
                .font(.callout)
                .foregroundStyle(.secondary)
                .frame(width: 140, alignment: .leading)
            Text(value)
                .font(monospaced ? .callout.monospacedDigit() : .callout)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .lineLimit(1)
                .truncationMode(.middle)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
    }

    private var vpnExitSummary: String {
        let loc = controller.status.vpn.locationLabel
        let ip = controller.status.vpn.exitIp
        switch (loc, ip) {
        case let (l?, i?): return "\(l) (\(i))"
        case let (l?, nil): return l
        case let (nil, i?): return i
        case (nil, nil): return "Not connected"
        }
    }

    private var forwardedPortSummary: String {
        if let port = controller.status.vpn.forwardedPort {
            return "\(port) · Mode: \(controller.status.vpn.mode ?? "port-forwarding")"
        }
        if let mode = controller.status.vpn.mode {
            return "None · Mode: \(mode)"
        }
        return "None"
    }

    private var monitorSummary: String {
        if controller.status.monitor.running {
            let pid = controller.status.monitor.pid.map { "PID \($0)" } ?? "active"
            let readiness = controller.status.monitor.ready ? "Ready" : "Initial check"
            return "Watching (\(pid) · \(readiness))"
        }
        return "Not running"
    }

    private var activityLogSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("Activity Output")
                    .font(.callout.weight(.semibold))
                Spacer()
                Button("Open Monitor Log") {
                    controller.openMonitorLog()
                }
                .buttonStyle(.link)
                .font(.callout)
            }

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 3) {
                    if controller.liveLogLines.isEmpty {
                        Text("No output from this session yet. Click Open Monitor Log to view historical checks.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else {
                        ForEach(Array(controller.liveLogLines.enumerated()), id: \.offset) { _, line in
                            Text(line)
                                .font(.system(.caption, design: .monospaced))
                                .foregroundStyle(.primary)
                                .textSelection(.enabled)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
            }
            .frame(height: 120)
            .background(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(Color(nsColor: .textBackgroundColor))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
            )
        }
    }
}
