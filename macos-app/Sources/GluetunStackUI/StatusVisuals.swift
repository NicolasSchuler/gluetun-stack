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
    public let menuBarIcon: MenuBarIcon
    public let tint: Color

    public var menuBarAccessibilityLabel: String {
        "Gluetun Stack: \(title)"
    }

    /// The menu bar style actually drawn for `style`. Leaks and warnings always use
    /// the colorized glyph: in monochrome they differ from Connected only by a badge
    /// of about 6 pt, too little for the one signal people glance at. In progress and
    /// unknown have their own shape and stay monochrome.
    public static func effectiveMenuBarStyle(
        for icon: MenuBarIcon,
        requested style: MenuBarIconStyle
    ) -> MenuBarIconStyle {
        icon == .leak || icon == .warning ? .colorized : style
    }

    public func makeMenuBarImage(style: MenuBarIconStyle = .monochrome) -> NSImage {
        MenuBarIconLoader.image(
            for: menuBarIcon,
            style: Self.effectiveMenuBarStyle(for: menuBarIcon, requested: style),
            accessibilityDescription: menuBarAccessibilityLabel
        )
    }

    public init(
        title: String,
        subtitle: String,
        menuBarPrimaryLine: String? = nil,
        menuBarSecondaryLine: String? = nil,
        menuBarIcon: MenuBarIcon = .stopped,
        tint: Color
    ) {
        self.title = title
        self.subtitle = subtitle
        self.menuBarPrimaryLine = menuBarPrimaryLine ?? subtitle
        self.menuBarSecondaryLine = menuBarSecondaryLine
        self.menuBarIcon = menuBarIcon
        self.tint = tint
    }

    /// Title and subtitle for a running operation. The subtitle states what
    /// stays protected meanwhile; the step tracker card owns the step detail,
    /// so the header no longer repeats `busy.label` beneath it.
    static func busyCopy(for busy: BusyOperation) -> (title: String, subtitle: String) {
        switch busy {
        case .starting:
            return ("Starting VPN…", "Bringing up WireGuard, then verifying the kill switch.")
        case .stopping:
            return ("Stopping VPN…", "Shutting down qBittorrent and Gluetun, then verifying teardown.")
        case .reconnecting:
            return ("Reconnecting VPN…", "Transfers resume once the new tunnel is verified.")
        case .checking:
            return ("Verifying VPN…", "Running the live connection check.")
        case .initializing:
            return ("Preparing Stack…", "Saving configuration and running preflight checks.")
        case .updatingSettings:
            return ("Applying Setting…", busy.label)
        case .upgradingImages:
            return ("Updating Images…", "Pulling new container images, then verifying the stack.")
        case .exportingDiagnostics:
            return ("Exporting Diagnostics…", "Collecting redacted diagnostics.")
        case .testingKillSwitch:
            return ("Testing Kill Switch…", "A separate container tries to get past the VPN tunnel.")
        }
    }

    /// What the VPN covers. "Connected" alone suggests the whole Mac is protected.
    public static func scopeExplanation(for profile: StackProfile) -> String {
        switch profile {
        case .full:
            return "Only qBittorrent, and apps you point at the optional proxy, use the VPN. Safari and other apps keep using your normal connection."
        case .vpnOnly:
            return "Only apps you point at the shared proxy use the VPN. Safari and other apps keep using your normal connection."
        }
    }

    /// The appearance of the controller's status, including when there is none to
    /// show yet or the last one can no longer be confirmed.
    @MainActor
    public static func current(for controller: AppController) -> StatusAppearance {
        forStatus(
            controller.status,
            busy: controller.busyOperation,
            freshness: controller.statusFreshness,
            uncontainedKillSwitchFailure: controller.hasUncontainedKillSwitchFailure
        )
    }

    public static func forStatus(
        _ status: StackStatus,
        busy: BusyOperation?,
        freshness: StatusFreshness = .current,
        uncontainedKillSwitchFailure: Bool = false
    ) -> StatusAppearance {
        if let busy {
            let copy = busyCopy(for: busy)
            return StatusAppearance(
                title: copy.title,
                subtitle: copy.subtitle,
                menuBarIcon: .transitioning,
                tint: StatusPalette.inProgress
            )
        }
        if uncontainedKillSwitchFailure {
            return StatusAppearance(
                title: "Leak Detected — Stop Not Confirmed",
                subtitle: StackStatus.leakStopUnconfirmedExplanation,
                menuBarIcon: .leak,
                tint: .red
            )
        }
        switch freshness {
        case .current:
            break
        case .loading:
            return StatusAppearance(
                title: "Checking Stack Status…",
                subtitle: "Finding out whether the VPN is running.",
                menuBarIcon: .transitioning,
                tint: StatusPalette.inProgress
            )
        case .unavailable:
            return StatusAppearance(
                title: "Stack Status Unknown",
                subtitle: "The app can’t tell whether the VPN is running.",
                menuBarIcon: .warning,
                tint: .orange
            )
        case .stale:
            // A leak stays a leak; every other last known state loses its verdict.
            guard status.state != .leak else { break }
            let lastKnown = forStatus(status, busy: nil)
            return StatusAppearance(
                title: "Status May Be Out of Date",
                subtitle: "Last known: \(lastKnown.title)",
                menuBarIcon: .warning,
                tint: .orange
            )
        }
        switch status.state {
        case .running:
            let loc = status.vpn.locationLabel ?? "Proton VPN"
            let portText = status.vpn.forwardedPort.map { " · Port \($0)" } ?? ""
            let coverage = status.profile == .full
                ? "Torrents protected · Kill switch active"
                : "Kill switch active"
            return StatusAppearance(
                title: "Connected & Verified",
                subtitle: "\(loc) · \(coverage)",
                menuBarPrimaryLine: "\(loc)\(portText)",
                menuBarSecondaryLine: coverage,
                menuBarIcon: .connected,
                tint: .green
            )
        case .runningUnmonitored:
            return StatusAppearance(
                title: "Running Without Monitor",
                subtitle: "Containers are up, but the host safety monitor is not watching.",
                menuBarIcon: .warning,
                tint: .orange
            )
        case .starting:
            return StatusAppearance(
                title: "Starting…",
                subtitle: "Waiting for WireGuard handshake and initial monitor check.",
                menuBarIcon: .transitioning,
                tint: StatusPalette.inProgress
            )
        case .notReady:
            return StatusAppearance(
                title: "Reconnecting Safely",
                subtitle: "Kill switch active — traffic stays blocked while the tunnel recovers.",
                menuBarIcon: .transitioning,
                tint: .orange
            )
        case .degraded:
            return StatusAppearance(
                title: "Degraded",
                subtitle: "Health check failed; monitor will stop the stack if it does not recover.",
                menuBarIcon: .warning,
                tint: .orange
            )
        case .leak where status.isLeakStopUnconfirmed:
            return StatusAppearance(
                title: "Leak Detected — Stop Not Confirmed",
                subtitle: StackStatus.leakStopUnconfirmedExplanation,
                menuBarIcon: .leak,
                tint: .red
            )
        case .leak:
            return StatusAppearance(
                title: "Leak Detected — Stack Stopped",
                subtitle: "Emergency shutdown complete. Review the history before starting again.",
                menuBarIcon: .leak,
                tint: .red
            )
        case .unknown:
            return StatusAppearance(
                title: "Verification Inconclusive",
                subtitle: "Could not complete the last external or engine check.",
                menuBarIcon: .unknown,
                tint: .orange
            )
        case .stopped:
            return StatusAppearance(
                title: "Stopped",
                subtitle: "No VPN or qBittorrent containers are running.",
                menuBarIcon: .stopped,
                tint: .secondary
            )
        }
    }
}

/// Fixed hues for status and data. They never follow the user's accent color:
/// with a green accent "Starting" would read as "Connected", with graphite as
/// "Stopped". The accent stays reserved for selection and controls.
public enum StatusPalette {
    /// Transitional states, informational notices, and in-progress work.
    public static let inProgress: Color = .blue
    /// Download rate series and downloading progress.
    public static let download: Color = .blue
    /// Upload rate series. Green is taken by "verified" and "done".
    public static let upload: Color = .teal
}

/// The Tunnel Crab state glyph in a tinted disc. It draws the same six glyphs
/// as the menu bar, so the window and the menu bar share one icon language.
/// Entering Connected plays a single ring pulse, the app's one authored
/// moment; Reduce Motion keeps only the crossfade.
public struct StatusIconBadge: View {
    public let icon: MenuBarIcon
    public let tint: Color
    public let size: CGFloat

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var pulseTrigger = 0

    public init(icon: MenuBarIcon, tint: Color, size: CGFloat = 44) {
        self.icon = icon
        self.tint = tint
        self.size = size
    }

    public var body: some View {
        // The glyph art is 18 pt with @3x (54 px) pixels, which stays sharp up
        // to about 27 pt on a Retina display.
        let glyphSize = min((size * 0.6).rounded(), 27)
        ZStack {
            Circle()
                .fill(tint.opacity(0.14))
            Image(nsImage: MenuBarIconLoader.image(for: icon, style: .monochrome))
                .renderingMode(.template)
                .resizable()
                .interpolation(.high)
                .aspectRatio(contentMode: .fit)
                .frame(width: glyphSize, height: glyphSize)
                .foregroundStyle(tint)
                .id(icon)
                .transition(reduceMotion ? .opacity : .opacity.combined(with: .scale(scale: 0.86)))
        }
        .frame(width: size, height: size)
        .overlay {
            if !reduceMotion {
                Circle()
                    .stroke(tint, lineWidth: 2)
                    .keyframeAnimator(initialValue: BadgePulseFrame(), trigger: pulseTrigger) { ring, frame in
                        ring
                            .scaleEffect(frame.scale)
                            .opacity(frame.opacity)
                    } keyframes: { _ in
                        KeyframeTrack(\.scale) {
                            LinearKeyframe(1.0, duration: 0.01)
                            CubicKeyframe(1.5, duration: 0.75)
                        }
                        KeyframeTrack(\.opacity) {
                            LinearKeyframe(0.55, duration: 0.01)
                            CubicKeyframe(0, duration: 0.75)
                        }
                    }
                    .allowsHitTesting(false)
            }
        }
        .animation(.easeOut(duration: 0.25), value: icon)
        .onChange(of: icon) { _, newIcon in
            if newIcon == .connected {
                pulseTrigger += 1
            }
        }
        .accessibilityHidden(true)
    }
}

private struct BadgePulseFrame {
    var scale: CGFloat = 1
    var opacity: Double = 0
}

/// The app icon, which the packaged app draws from the full-colour Tunnel
/// Crab artwork. First-run and install screens lead with it because no stack
/// state exists yet for a state glyph to report.
public struct AppIconView: View {
    public let size: CGFloat

    public init(size: CGFloat = 48) {
        self.size = size
    }

    public var body: some View {
        let icon = NSApplication.shared.applicationIconImage
            ?? NSWorkspace.shared.icon(for: .applicationBundle)
        Image(nsImage: icon)
            .resizable()
            .interpolation(.high)
            .aspectRatio(contentMode: .fit)
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

/// The one Start button shared by the Dashboard header and the menu bar. It
/// absorbs what used to be competing buttons ("Wake VM & Start VPN" in a
/// banner, "Start VPN & Add (2)" in the queue banner) into a single label.
public struct VPNStartPlan: Equatable {
    public let title: String
    /// Pass to `startStack(autoStartVM:)`: the container VM is stopped and
    /// the runtime can wake it for this start.
    public let wakesVM: Bool

    public init(runtime: RuntimeInfo, queuedTorrentCount: Int) {
        wakesVM = runtime.available == false && runtime.supportsAutoWake
        if wakesVM {
            title = "Wake VM & Start"
        } else if queuedTorrentCount > 0 {
            title = "Start VPN & Add \(queuedTorrentCount)"
        } else {
            title = "Start VPN"
        }
    }
}

/// Why the transfer list is hidden, worded for the actual state. Telling
/// someone to "start the VPN" while it is reconnecting or running without its
/// monitor sends them to the wrong control.
public struct TransfersUnavailableMessage: Equatable {
    public let symbolName: String
    public let text: String

    public static func forState(
        _ state: StackState,
        busy: BusyOperation?,
        isLeakStopUnconfirmed: Bool = false
    ) -> TransfersUnavailableMessage {
        switch busy {
        case .starting?:
            return Self.starting
        case .reconnecting?:
            return TransfersUnavailableMessage(
                symbolName: "arrow.triangle.2.circlepath",
                text: "Transfers resume once the new tunnel is verified."
            )
        case .stopping?:
            return Self.stopping
        default:
            break
        }
        switch state {
        case .stopped, .running:
            return TransfersUnavailableMessage(
                symbolName: "shield.slash",
                text: "Start the VPN to see live transfers. Torrents you add now are queued safely and added once the tunnel is verified."
            )
        case .starting:
            return Self.starting
        case .notReady:
            return TransfersUnavailableMessage(
                symbolName: "arrow.triangle.2.circlepath",
                text: "The tunnel is reconnecting. The kill switch keeps traffic blocked, so transfers wait until it recovers."
            )
        case .degraded:
            return TransfersUnavailableMessage(
                symbolName: "exclamationmark.triangle",
                text: "Transfers are hidden while the health check is failing. The monitor stops the stack if the tunnel does not recover."
            )
        case .runningUnmonitored:
            return TransfersUnavailableMessage(
                symbolName: "eye.slash",
                text: "Transfers are hidden until the safety monitor is watching again. Use Restart Monitor above."
            )
        case .leak where isLeakStopUnconfirmed:
            return TransfersUnavailableMessage(
                symbolName: "xmark.shield",
                text: "Transfers may still be running outside the VPN. Choose Stop Everything Now above."
            )
        case .leak:
            return TransfersUnavailableMessage(
                symbolName: "xmark.shield",
                text: "Transfers are offline because leak protection stopped the stack. Review the alert above before starting again."
            )
        case .unknown:
            return TransfersUnavailableMessage(
                symbolName: "questionmark.circle",
                text: "Transfers are hidden until the tunnel is verified. Choose Verify Connection (⌘R) to check again."
            )
        }
    }

    private static let starting = TransfersUnavailableMessage(
        symbolName: "hourglass",
        text: "Transfers appear once the tunnel is verified. Torrents you add now are queued safely."
    )

    private static let stopping = TransfersUnavailableMessage(
        symbolName: "stop.circle",
        text: "Transfers are shutting down with the stack."
    )
}

/// Banner presentation for `AppController.lastErrorMessage`, distinguishing
/// inconclusive or mid-transition verdicts from hard failures and leaks.
public struct ActionErrorPresentation: Equatable {
    public let title: String
    public let message: String
    public let symbolName: String
    public let tint: Color

    public init(rawMessage: String) {
        let trimmed = rawMessage.trimmingCharacters(in: .whitespacesAndNewlines)
        message = CLIMessageText.sentence(from: rawMessage)
        if trimmed.hasPrefix("LEAK:") {
            title = "Leak Detected"
            symbolName = "xmark.shield.fill"
            tint = .red
        } else if trimmed.hasPrefix("UNKNOWN:") {
            title = "Verification Inconclusive"
            symbolName = "exclamationmark.triangle.fill"
            tint = .orange
        } else if trimmed.hasPrefix("NOT READY:") {
            title = "Stack Not Ready Yet"
            symbolName = "arrow.triangle.2.circlepath"
            tint = .orange
        } else {
            title = "Last Action Failed"
            symbolName = "exclamationmark.circle.fill"
            tint = .red
        }
    }
}

/// One presentation of a monitor alert for the Dashboard and the menu bar,
/// so the same event carries the same name, icon, and wording everywhere.
public struct SafetyAlertPresentation: Equatable {
    public let isLeak: Bool
    public let title: String
    public let message: String
    public let symbolName: String
    public let recordedAt: String

    public init(alert: AlertRecord) {
        isLeak = alert.isLeak
        title = isLeak ? "Leak Protection Triggered" : "Safety Monitor Alert"
        symbolName = isLeak ? "xmark.shield.fill" : "exclamationmark.triangle.fill"
        message = CLIMessageText.sentence(from: alert.message)
        recordedAt = formatAlertTimestamp(alert.timestamp)
    }

    public var tint: Color { isLeak ? .red : .orange }
}

/// The banner for a status that couldn't be read, shared by the Dashboard and the
/// menu bar. `nil` while the status is current or still loading for the first time.
public struct StatusLoadAlertPresentation: Equatable {
    public let title: String
    public let message: String

    public init?(freshness: StatusFreshness, reason: String?) {
        guard let reason else { return nil }
        switch freshness {
        case .loading, .current:
            return nil
        case .unavailable:
            title = "Couldn’t Read Stack Status"
            message = "\(reason) If the VPN is running, its safety monitor keeps watching without this app."
        case .stale:
            title = "Couldn’t Refresh Stack Status"
            message = "\(reason) Details below are from the last successful check."
        }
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
        case .portForwarding: return "Port Forwarding"
        case .portForwardingOff: return "Port Forwarding Off"
        case .secureCore: return "Secure Core"
        }
    }

    var displayTitle: String {
        switch self {
        case .portForwarding: return "Port Forwarding"
        case .portForwardingOff: return "Port Forwarding Off"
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
    /// False inside a grouped `Form`, whose section already draws the box.
    public var framed: Bool
    public var onSelect: ((VpnModeOption) -> Void)?

    public init(
        selection: Binding<VpnModeOption>,
        framed: Bool = true,
        onSelect: ((VpnModeOption) -> Void)? = nil
    ) {
        self._selection = selection
        self.framed = framed
        self.onSelect = onSelect
    }

    public var body: some View {
        if framed {
            rows
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Color(nsColor: .controlBackgroundColor))
                )
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )
        } else {
            // No clip here: inside a grouped Form a clip shape renders the
            // selected radio glyph without its accent colour.
            rows
        }
    }

    private var rows: some View {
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
                                        .foregroundStyle(.primary)
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 1.5)
                                        .background(
                                            Capsule(style: .continuous)
                                                .fill(Color.accentColor.opacity(0.14))
                                        )
                                }
                            }
                            Text(option.subtitle)
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                    .padding(.horizontal, framed ? 12 : 0)
                    .padding(.vertical, framed ? 9 : 7)
                    .background(
                        framed && isSelected ? Color.accentColor.opacity(0.06) : Color.clear
                    )
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(isSelected ? [.isSelected] : [])

                if idx < VpnModeOption.allCases.count - 1 {
                    Divider().padding(.leading, framed ? 36 : 24)
                }
            }
        }
    }
}

public func privacyTierColor(_ tier: String) -> Color {
    switch tier.uppercased() {
    case "A": return .green
    case "B": return .blue
    case "C": return .orange
    default: return .secondary
    }
}

/// The tinted background and border shared by banners and the progress card.
/// Increase Contrast strengthens both, so the panel keeps a visible edge.
private struct TintedPanelModifier: ViewModifier {
    let tint: Color
    @Environment(\.colorSchemeContrast) private var contrast

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: 8, style: .continuous)
        content
            .background(shape.fill(tint.opacity(contrast == .increased ? 0.18 : 0.11)))
            .overlay(shape.strokeBorder(tint.opacity(contrast == .increased ? 0.6 : 0.32), lineWidth: 1))
    }
}

extension View {
    func tintedPanel(_ tint: Color) -> some View {
        modifier(TintedPanelModifier(tint: tint))
    }
}

/// A button offered by a `NoticeBanner`. At most one action per banner should
/// be prominent: the step the user most likely wants next.
public struct NoticeAction: Identifiable {
    public let title: String
    public let isProminent: Bool
    public let isDisabled: Bool
    public let perform: () -> Void

    public var id: String { title }

    public init(
        _ title: String,
        isProminent: Bool = false,
        isDisabled: Bool = false,
        perform: @escaping () -> Void
    ) {
        self.title = title
        self.isProminent = isProminent
        self.isDisabled = isDisabled
        self.perform = perform
    }
}

public struct NoticeBanner: View {
    public let symbol: String
    public let tint: Color
    public let title: String
    public let message: String
    public let footnote: String?
    public let actions: [NoticeAction]

    public init(
        symbol: String,
        tint: Color,
        title: String,
        message: String,
        footnote: String? = nil,
        actionTitle: String? = nil,
        onAction: (() -> Void)? = nil
    ) {
        var actions: [NoticeAction] = []
        if let actionTitle, let onAction {
            actions.append(NoticeAction(actionTitle, perform: onAction))
        }
        self.init(
            symbol: symbol,
            tint: tint,
            title: title,
            message: message,
            footnote: footnote,
            actions: actions
        )
    }

    public init(
        symbol: String,
        tint: Color,
        title: String,
        message: String,
        footnote: String? = nil,
        actions: [NoticeAction]
    ) {
        self.symbol = symbol
        self.tint = tint
        self.title = title
        self.message = message
        self.footnote = footnote
        self.actions = actions
    }

    /// A single secondary action sits beside the title, so the message keeps the
    /// full width. Several actions, or the one that fixes the problem, get a row
    /// beneath: in the 336 pt popover a prominent button would be truncated.
    private var actionsBelowText: Bool {
        actions.count > 1 || actions.contains(where: \.isProminent)
    }

    public var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: symbol)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(tint)
                .padding(.top, 1)
                .accessibilityHidden(true)

            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(title)
                        .font(.callout.weight(.semibold))
                        .foregroundStyle(.primary)
                    Spacer(minLength: 0)
                    if !actionsBelowText, let action = actions.first {
                        actionButton(action)
                    }
                }
                Text(message)
                    .font(.callout)
                    .foregroundStyle(.primary.opacity(0.84))
                    .fixedSize(horizontal: false, vertical: true)
                if let footnote {
                    Text(footnote)
                        .font(.subheadline)
                        .foregroundStyle(.primary.opacity(0.7))
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.top, 1)
                }
                if actionsBelowText {
                    HStack(spacing: 8) {
                        ForEach(actions) { action in
                            actionButton(action)
                        }
                    }
                    .padding(.top, 6)
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .tintedPanel(tint)
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder
    private func actionButton(_ action: NoticeAction) -> some View {
        if action.isProminent {
            Button(action.title, action: action.perform)
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .fixedSize()
                .disabled(action.isDisabled)
        } else {
            Button(action.title, action: action.perform)
                .buttonStyle(.bordered)
                .controlSize(.small)
                .fixedSize()
                .disabled(action.isDisabled)
        }
    }
}
