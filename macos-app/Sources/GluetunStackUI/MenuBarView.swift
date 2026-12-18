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
                Image(systemName: appearance.symbolName)
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(appearance.tint)
                VStack(alignment: .leading, spacing: 2) {
                    Text(appearance.title)
                        .font(.callout.weight(.semibold))
                    Text(appearance.subtitle)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }
                Spacer(minLength: 0)
            }

            if let alert = controller.unacknowledgedAlert {
                NoticeBanner(
                    symbol: "xmark.shield.fill",
                    tint: alert.severity == "leak" ? .red : .orange,
                    title: alert.severity == "leak" ? "Leak Alert" : "Monitor Alert",
                    message: alert.message
                )
            }

            Divider()

            VStack(spacing: 6) {
                if controller.status.state.isActiveOrTransitioning {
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
                    Label("Open qBittorrent (admin)", systemImage: "safari")
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)
                .disabled(controller.status.state != .running)

                Button {
                    Task { await controller.checkConnection() }
                } label: {
                    Label("Verify Connection", systemImage: "checkmark.seal")
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.bordered)
                .disabled(controller.busyOperation != nil || !controller.status.state.isActiveOrTransitioning)
            }

            Divider()

            HStack {
                Button("Open Dashboard…", action: onOpenDashboard)
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.accentColor)
                Spacer()
                Button("Quit", action: onQuit)
                    .buttonStyle(.plain)
                    .foregroundStyle(.secondary)
            }
            .font(.callout)
        }
        .padding(14)
        .frame(width: 290)
    }
}
