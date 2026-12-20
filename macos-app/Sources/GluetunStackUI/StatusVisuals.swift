import AppKit
import GluetunStackCore
import SwiftUI

public enum MenuBarIcon: String, CaseIterable, Equatable, Sendable {
    case connected
    case transitioning
    case stopped
    case warning
    case leak
    case unknown

    public var previewLabel: String {
        switch self {
        case .connected: return "Connected"
        case .transitioning: return "Transitioning"
        case .stopped: return "Stopped"
        case .warning: return "Warning"
        case .leak: return "Leak"
        case .unknown: return "Unknown"
        }
    }

    public var resourceName: String {
        resourceName(for: .monochrome)
    }

    public func resourceName(for style: MenuBarIconStyle) -> String {
        switch style {
        case .monochrome:
            return "menubar-\(rawValue)"
        case .colorized:
            return "menubar-color-\(rawValue)"
        }
    }

    public var fallbackSymbolName: String {
        switch self {
        case .connected: return "checkmark.shield.fill"
        case .transitioning: return "shield.lefthalf.filled"
        case .stopped: return "shield.slash"
        case .warning: return "exclamationmark.shield"
        case .leak: return "xmark.shield.fill"
        case .unknown: return "questionmark.diamond"
        }
    }
}

public enum MenuBarIconLoader {
    public static let pointSize = NSSize(width: 18, height: 18)

    private struct CacheKey: Hashable {
        let icon: MenuBarIcon
        let style: MenuBarIconStyle
        let accessibilityDescription: String?
    }

    private static let lock = NSLock()
    private static var cache: [CacheKey: NSImage] = [:]

    /// Loads the custom Tunnel Crab image for `icon` and `style` from bundled
    /// multi-scale PNG assets (`@1x`, `@2x`, `@3x`). Returns `nil` only if the
    /// bundled PNG resources cannot be read.
    public static func loadBundledImage(
        for icon: MenuBarIcon,
        style: MenuBarIconStyle = .monochrome
    ) -> NSImage? {
        let image = NSImage(size: pointSize)
        let baseName = icon.resourceName(for: style)
        var loadedCount = 0
        for suffix in ["", "@2x", "@3x"] {
            guard let url = Bundle.module.url(
                forResource: "\(baseName)\(suffix)",
                withExtension: "png",
                subdirectory: "MenuBarIcons"
            ),
                let data = try? Data(contentsOf: url),
                let rep = NSBitmapImageRep(data: data) else {
                continue
            }
            rep.size = pointSize
            image.addRepresentation(rep)
            loadedCount += 1
        }
        guard loadedCount > 0 else { return nil }
        image.isTemplate = (style == .monochrome)
        return image
    }

    /// Returns a cached `NSImage` for the macOS menu bar in the requested style
    /// and accessibility description without per-tick `NSImage.copy()` churn,
    /// falling back to the monochrome bundle or an SF Symbol only if bundled
    /// artwork is unavailable.
    public static func image(
        for icon: MenuBarIcon,
        style: MenuBarIconStyle = .monochrome,
        accessibilityDescription: String? = nil
    ) -> NSImage {
        let fullKey = CacheKey(
            icon: icon,
            style: style,
            accessibilityDescription: accessibilityDescription
        )
        lock.lock()
        if let cached = cache[fullKey] {
            lock.unlock()
            return cached
        }
        let baseKey = CacheKey(icon: icon, style: style, accessibilityDescription: nil)
        let existingBase = cache[baseKey]
        lock.unlock()

        let base: NSImage
        if let existingBase {
            base = existingBase
        } else {
            let resolved = loadBundledImage(for: icon, style: style)
                ?? (style == .colorized ? loadBundledImage(for: icon, style: .monochrome) : nil)
                ?? fallbackSymbolImage(for: icon)
            lock.lock()
            if let raced = cache[baseKey] {
                base = raced
            } else {
                cache[baseKey] = resolved
                base = resolved
            }
            lock.unlock()
        }

        guard let accessibilityDescription else {
            return base
        }

        let labeled: NSImage
        if let copied = base.copy() as? NSImage {
            copied.isTemplate = base.isTemplate
            copied.accessibilityDescription = accessibilityDescription
            labeled = copied
        } else {
            labeled = base
        }
        lock.lock()
        if let raced = cache[fullKey] {
            lock.unlock()
            return raced
        }
        cache[fullKey] = labeled
        lock.unlock()
        return labeled
    }

    private static func fallbackSymbolImage(for icon: MenuBarIcon) -> NSImage {
        let img = NSImage(
            systemSymbolName: icon.fallbackSymbolName,
            accessibilityDescription: nil
        ) ?? NSImage(size: pointSize)
        img.isTemplate = true
        return img
    }
}

public struct StatusAppearance {
    public let title: String
    public let subtitle: String
    public let menuBarPrimaryLine: String
    public let menuBarSecondaryLine: String?
    public let symbolName: String
    public let menuBarSymbol: String
    public let menuBarIcon: MenuBarIcon
    public let tint: Color

    public var menuBarAccessibilityLabel: String {
        "Gluetun Stack: \(title)"
    }

    public func makeMenuBarImage(style: MenuBarIconStyle = .monochrome) -> NSImage {
        MenuBarIconLoader.image(
            for: menuBarIcon,
            style: style,
            accessibilityDescription: menuBarAccessibilityLabel
        )
    }

    public init(
        title: String,
        subtitle: String,
        menuBarPrimaryLine: String? = nil,
        menuBarSecondaryLine: String? = nil,
        symbolName: String,
        menuBarSymbol: String,
        menuBarIcon: MenuBarIcon = .stopped,
        tint: Color
    ) {
        self.title = title
        self.subtitle = subtitle
        self.menuBarPrimaryLine = menuBarPrimaryLine ?? subtitle
        self.menuBarSecondaryLine = menuBarSecondaryLine
        self.symbolName = symbolName
        self.menuBarSymbol = menuBarSymbol
        self.menuBarIcon = menuBarIcon
        self.tint = tint
    }

    public static func forStatus(_ status: StackStatus, busy: BusyOperation?) -> StatusAppearance {
        if let busy {
            let busyTitle: String
            switch busy {
            case .stopping:
                busyTitle = "Stopping VPN…"
            case .reconnecting:
                busyTitle = "Reconnecting VPN…"
            case .upgradingImages:
                busyTitle = "Updating Images…"
            case .exportingDiagnostics:
                busyTitle = "Exporting Diagnostics…"
            default:
                busyTitle = "Verifying VPN…"
            }
            return StatusAppearance(
                title: busyTitle,
                subtitle: busy.label,
                symbolName: "arrow.triangle.2.circlepath.circle.fill",
                menuBarSymbol: "shield.lefthalf.filled",
                menuBarIcon: .transitioning,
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
                menuBarIcon: .connected,
                tint: .green
            )
        case .runningUnmonitored:
            return StatusAppearance(
                title: "Running Without Monitor",
                subtitle: "Containers are up, but the host safety monitor is not watching.",
                symbolName: "exclamationmark.shield.fill",
                menuBarSymbol: "exclamationmark.shield",
                menuBarIcon: .warning,
                tint: .orange
            )
        case .starting:
            return StatusAppearance(
                title: "Starting…",
                subtitle: "Waiting for WireGuard handshake and initial monitor check.",
                symbolName: "shield.lefthalf.filled",
                menuBarSymbol: "shield.lefthalf.filled",
                menuBarIcon: .transitioning,
                tint: .accentColor
            )
        case .notReady:
            return StatusAppearance(
                title: "Reconnecting Safely",
                subtitle: "Kill switch active — traffic stays blocked while the tunnel recovers.",
                symbolName: "clock.badge.checkmark",
                menuBarSymbol: "shield.lefthalf.filled",
                menuBarIcon: .transitioning,
                tint: .orange
            )
        case .degraded:
            return StatusAppearance(
                title: "Degraded",
                subtitle: "Health check failed; monitor will stop the stack if it does not recover.",
                symbolName: "exclamationmark.triangle.fill",
                menuBarSymbol: "exclamationmark.shield",
                menuBarIcon: .warning,
                tint: .orange
            )
        case .stopping:
            return StatusAppearance(
                title: "Stopping…",
                subtitle: "Shutting down qBittorrent and Gluetun in order.",
                symbolName: "stop.circle.fill",
                menuBarSymbol: "shield.lefthalf.filled",
                menuBarIcon: .transitioning,
                tint: .secondary
            )
        case .leak:
            return StatusAppearance(
                title: "Leak Detected — Stack Stopped",
                subtitle: "Emergency shutdown triggered. Review logs before restarting.",
                symbolName: "xmark.shield.fill",
                menuBarSymbol: "xmark.shield.fill",
                menuBarIcon: .leak,
                tint: .red
            )
        case .unknown:
            return StatusAppearance(
                title: "Verification Inconclusive",
                subtitle: "Could not complete the last external or engine check.",
                symbolName: "questionmark.circle.fill",
                menuBarSymbol: "questionmark.diamond",
                menuBarIcon: .unknown,
                tint: .orange
            )
        case .stopped:
            return StatusAppearance(
                title: "Stopped",
                subtitle: "No VPN or qBittorrent containers are running.",
                symbolName: "shield.slash",
                menuBarSymbol: "shield.slash",
                menuBarIcon: .stopped,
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

private enum AlertTimestampFormatters {
    private static let lock = NSLock()
    private static let isoParser: ISO8601DateFormatter = {
        let parser = ISO8601DateFormatter()
        parser.formatOptions = [.withInternetDateTime]
        return parser
    }()
    private static let displayFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter
    }()

    static func format(_ iso: String) -> String {
        lock.lock()
        defer { lock.unlock() }
        guard let date = isoParser.date(from: iso) else { return iso }
        return displayFormatter.string(from: date)
    }
}

public func formatAlertTimestamp(_ iso: String) -> String {
    AlertTimestampFormatters.format(iso)
}

public extension VpnModeOption {
    var menuBarShortTitle: String {
        switch self {
        case .portForwarding: return "Port Fwd"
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

public func privacyTierColor(_ tier: String) -> Color {
    switch tier.uppercased() {
    case "A": return .green
    case "B": return .accentColor
    case "C": return .orange
    default: return .secondary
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
