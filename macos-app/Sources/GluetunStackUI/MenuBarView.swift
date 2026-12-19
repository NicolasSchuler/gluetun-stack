import GluetunStackCore
import SwiftUI

public struct MenuBarView: View {
    @ObservedObject var controller: AppController
    public var onOpenDashboard: () -> Void
    public var onQuit: () -> Void

    public init(
        controller: AppController,
        onOpenDashboard: @escaping () -> Void,
        onQuit: @escaping () -> Void
    ) {
        self.controller = controller
        self.onOpenDashboard = onOpenDashboard
        self.onQuit = onQuit
    }

    public var body: some View {
        let appearance = StatusAppearance.forStatus(
            controller.status, busy: controller.busyOperation
        )

        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                StatusIconBadge(
                    symbol: appearance.symbolName,
                    tint: appearance.tint,
                    size: 34
                )
                VStack(alignment: .leading, spacing: 2) {
                    Text(appearance.title)
                        .font(.callout.weight(.semibold))
                    Text(appearance.menuBarPrimaryLine)
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                    if let secondary = appearance.menuBarSecondaryLine {
                        Text(secondary)
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(appearance.tint)
                    }
                }
                Spacer(minLength: 0)
            }

            if let alert = controller.unacknowledgedAlert {
                NoticeBanner(
                    symbol: alert.severity == "leak" ? "xmark.shield.fill" : "exclamationmark.triangle.fill",
                    tint: alert.severity == "leak" ? .red : .orange,
                    title: alert.severity == "leak" ? "Leak Alert" : "Monitor Alert",
                    message: alert.message
                )
            }

            Divider()

            VStack(spacing: 6) {
                if let busy = controller.busyOperation {
                    HStack(spacing: 8) {
                        ProgressView()
                            .controlSize(.small)
                        Text(busy.label)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                        Spacer(minLength: 0)
                        if busy == .starting {
                            Button("Cancel") {
                                controller.cancelActiveOperation()
                            }
                            .controlSize(.small)
                        }
                    }
                    .padding(.vertical, 4)
                } else if controller.status.state.isActiveOrTransitioning {
                    Button {
                        Task { await controller.stopStack() }
                    } label: {
                        Label("Stop VPN", systemImage: "stop.fill")
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.red)
                    .disabled(!controller.canMutateStack)
                } else {
                    Button {
                        Task { await controller.startStack() }
                    } label: {
                        Label("Start VPN", systemImage: "play.fill")
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(!controller.canMutateStack || !controller.status.configured.isReadyForDashboard)
                }

                Button {
                    controller.openWebUI()
                } label: {
                    Label("Open qBittorrent", systemImage: "safari")
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)
                .disabled(controller.status.state != .running)

                Button {
                    Task { await controller.checkConnection() }
                } label: {
                    Label("Verify Now", systemImage: "checkmark.seal")
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)
                .disabled(controller.busyOperation != nil || !controller.status.state.isActiveOrTransitioning)
            }

            Divider()

            HStack {
                Button(action: onOpenDashboard) {
                    Label("Open Dashboard…", systemImage: "macwindow")
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.accentColor)
                Spacer()
                Button(action: onQuit) {
                    Label("Quit", systemImage: "power")
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
            }
            .font(.callout)
        }
        .padding(14)
        .frame(width: 304)
    }
}
