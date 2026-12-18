import GluetunStackCore
import SwiftUI

public struct StatusAppearance {
    public let title: String
    public let subtitle: String
    public let symbolName: String
    public let menuBarSymbol: String
    public let tint: Color

    public static func forStatus(_ status: StackStatus, busy: BusyOperation?) -> StatusAppearance {
        if let busy {
            return StatusAppearance(
                title: busy == .stopping ? "Stopping VPN…" : "Verifying VPN…",
                subtitle: busy.label,
                symbolName: "arrow.triangle.2.circlepath.circle.fill",
                menuBarSymbol: "shield.lefthalf.filled",
                tint: .accentColor
            )
        }
        switch status.state {
        case .running:
            let loc = status.vpn.locationLabel ?? "Proton VPN"
            let portText = status.vpn.forwardedPort.map { " · Port \($0)" } ?? ""
            return StatusAppearance(
                title: "Connected & Verified",
                subtitle: "\(loc)\(portText) · Kill switch active",
                symbolName: "checkmark.shield.fill",
                menuBarSymbol: "checkmark.shield.fill",
                tint: .green
            )
        case .runningUnmonitored:
            return StatusAppearance(
                title: "Running Without Monitor",
                subtitle: "Containers are up, but the host safety monitor is not watching.",
                symbolName: "exclamationmark.shield.fill",
                menuBarSymbol: "exclamationmark.shield",
                tint: .orange
            )
        case .starting:
            return StatusAppearance(
                title: "Starting…",
                subtitle: "Waiting for WireGuard handshake and initial monitor check.",
                symbolName: "shield.lefthalf.filled",
                menuBarSymbol: "shield.lefthalf.filled",
                tint: .accentColor
            )
        case .notReady:
            return StatusAppearance(
                title: "Reconnecting Safely",
                subtitle: "Kill switch active — traffic stays blocked while the tunnel recovers.",
                symbolName: "clock.badge.checkmark",
                menuBarSymbol: "shield.lefthalf.filled",
                tint: .orange
            )
        case .degraded:
            return StatusAppearance(
                title: "Degraded",
                subtitle: "Health check failed; monitor will stop the stack if it does not recover.",
                symbolName: "exclamationmark.triangle.fill",
                menuBarSymbol: "exclamationmark.shield",
                tint: .orange
            )
        case .stopping:
            return StatusAppearance(
                title: "Stopping…",
                subtitle: "Shutting down qBittorrent and Gluetun in order.",
                symbolName: "stop.circle.fill",
                menuBarSymbol: "shield.slash",
                tint: .secondary
            )
        case .leak:
            return StatusAppearance(
                title: "Leak Detected — Stack Stopped",
                subtitle: "Emergency shutdown triggered. Review logs before restarting.",
                symbolName: "xmark.shield.fill",
                menuBarSymbol: "xmark.shield.fill",
                tint: .red
            )
        case .unknown:
            return StatusAppearance(
                title: "Verification Inconclusive",
                subtitle: "Could not complete the last external or engine check.",
                symbolName: "questionmark.circle.fill",
                menuBarSymbol: "questionmark.diamond",
                tint: .orange
            )
        case .stopped:
            return StatusAppearance(
                title: "Stopped",
                subtitle: "No VPN or qBittorrent containers are running.",
                symbolName: "shield.slash",
                menuBarSymbol: "shield.slash",
                tint: .secondary
            )
        }
    }
}

public struct NoticeBanner: View {
    public let symbol: String
    public let tint: Color
    public let title: String
    public let message: String
    public let actionTitle: String?
    public let onAction: (() -> Void)?

    public init(
        symbol: String,
        tint: Color,
        title: String,
        message: String,
        actionTitle: String? = nil,
        onAction: (() -> Void)? = nil
    ) {
        self.symbol = symbol
        self.tint = tint
        self.title = title
        self.message = message
        self.actionTitle = actionTitle
        self.onAction = onAction
    }

    public var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: symbol)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(tint)
                .padding(.top, 1)

            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(.primary)
                Text(message)
                    .font(.callout)
                    .foregroundStyle(.primary.opacity(0.82))
                    .fixedSize(horizontal: false, vertical: true)
            }

            Spacer(minLength: 8)

            if let actionTitle, let onAction {
                Button(actionTitle, action: onAction)
                    .controlSize(.small)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(tint.opacity(0.11))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(tint.opacity(0.32), lineWidth: 1)
        )
    }
}
