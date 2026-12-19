import GluetunStackCore
import SwiftUI

public struct StatusAppearance {
    public let title: String
    public let subtitle: String
    public let menuBarPrimaryLine: String
    public let menuBarSecondaryLine: String?
    public let symbolName: String
    public let menuBarSymbol: String
    public let tint: Color

    public init(
        title: String,
        subtitle: String,
        menuBarPrimaryLine: String? = nil,
        menuBarSecondaryLine: String? = nil,
        symbolName: String,
        menuBarSymbol: String,
        tint: Color
    ) {
        self.title = title
        self.subtitle = subtitle
        self.menuBarPrimaryLine = menuBarPrimaryLine ?? subtitle
        self.menuBarSecondaryLine = menuBarSecondaryLine
        self.symbolName = symbolName
        self.menuBarSymbol = menuBarSymbol
        self.tint = tint
    }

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
                menuBarPrimaryLine: "\(loc)\(portText)",
                menuBarSecondaryLine: "Kill switch active",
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

public struct StatusIconBadge: View {
    public let symbol: String
    public let tint: Color
    public let size: CGFloat

    public init(symbol: String, tint: Color, size: CGFloat = 44) {
        self.symbol = symbol
        self.tint = tint
        self.size = size
    }

    public var body: some View {
        ZStack {
            Circle()
                .fill(tint.opacity(0.14))
                .frame(width: size, height: size)
            Image(systemName: symbol)
                .font(.system(size: round(size * 0.47), weight: .semibold))
                .foregroundStyle(tint)
        }
        .accessibilityHidden(true)
    }
}

public func formatAlertTimestamp(_ iso: String) -> String {
    let isoParser = ISO8601DateFormatter()
    isoParser.formatOptions = [.withInternetDateTime]
    if let date = isoParser.date(from: iso) {
        let formatter = DateFormatter()
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: date)
    }
    return iso
}

public extension VpnModeOption {
    var shortTitle: String {
        switch self {
        case .portForwarding: return "Port Forwarding"
        case .portForwardingOff: return "Standard"
        case .secureCore: return "Secure Core"
        }
    }

    var displayTitle: String {
        switch self {
        case .portForwarding: return "Port Forwarding"
        case .portForwardingOff: return "Standard (No Port Forwarding)"
        case .secureCore: return "Secure Core (Multi-Hop)"
        }
    }

    var badgeText: String? {
        switch self {
        case .portForwarding: return "Recommended"
        case .portForwardingOff, .secureCore: return nil
        }
    }

    var symbolName: String {
        switch self {
        case .portForwarding: return "arrow.left.arrow.right.circle"
        case .portForwardingOff: return "network"
        case .secureCore: return "lock.shield"
        }
    }
}

public struct VpnModePickerList: View {
    @Binding public var selection: VpnModeOption
    public var onSelect: ((VpnModeOption) -> Void)?

    public init(
        selection: Binding<VpnModeOption>,
        onSelect: ((VpnModeOption) -> Void)? = nil
    ) {
        self._selection = selection
        self.onSelect = onSelect
    }

    public var body: some View {
        VStack(spacing: 0) {
            ForEach(Array(VpnModeOption.allCases.enumerated()), id: \.element.id) { idx, option in
                let isSelected = selection == option
                Button {
                    if selection != option {
                        selection = option
                        onSelect?(option)
                    }
                } label: {
                    HStack(alignment: .top, spacing: 10) {
                        Image(
                            systemName: isSelected
                                ? "largecircle.fill.circle"
                                : "circle"
                        )
                        .font(.system(size: 14))
                        .foregroundStyle(isSelected ? Color.accentColor : .secondary)
                        .padding(.top, 2)

                        Image(systemName: option.symbolName)
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(isSelected ? Color.accentColor : .secondary)
                            .frame(width: 18, alignment: .center)
                            .padding(.top, 2)

                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(option.displayTitle)
                                    .font(.callout.weight(.medium))
                                    .foregroundStyle(.primary)
                                if let badge = option.badgeText {
                                    Text(badge)
                                        .font(.caption2.weight(.semibold))
                                        .foregroundStyle(Color.accentColor)
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 1.5)
                                        .background(
                                            Capsule(style: .continuous)
                                                .fill(Color.accentColor.opacity(0.14))
                                        )
                                }
                            }
                            Text(option.subtitle)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                    .padding(.horizontal, 12)
                    .padding(.vertical, 9)
                    .background(
                        isSelected ? Color.accentColor.opacity(0.06) : Color.clear
                    )
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(isSelected ? [.isSelected] : [])

                if idx < VpnModeOption.allCases.count - 1 {
                    Divider().padding(.leading, 36)
                }
            }
        }
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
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
                    .foregroundStyle(.primary.opacity(0.84))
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
