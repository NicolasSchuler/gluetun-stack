import GluetunStackCore
import SwiftUI

// MARK: - 5-Minute Live Speed Sparkline (In-Memory Only)

public struct SpeedSparklineView: View {
    public let history: SpeedHistoryBuffer
    public let downloadCapBytesPerSec: Int64
    public let uploadCapBytesPerSec: Int64
    public let isTurtleMode: Bool

    public init(
        history: SpeedHistoryBuffer,
        downloadCapBytesPerSec: Int64 = 0,
        uploadCapBytesPerSec: Int64 = 0,
        isTurtleMode: Bool = false
    ) {
        self.history = history
        self.downloadCapBytesPerSec = downloadCapBytesPerSec
        self.uploadCapBytesPerSec = uploadCapBytesPerSec
        self.isTurtleMode = isTurtleMode
    }

    /// Text for the highest download or upload rate actually measured in the
    /// window, or nil before any traffic. The chart's vertical scale also
    /// covers an active cap and a 64 KB/s floor, so the scale ceiling is not a
    /// measurement and is never labelled as one.
    public static func measuredPeakText(maxRateBytesPerSec: Int64) -> String? {
        guard maxRateBytesPerSec > 0 else {
            return nil
        }
        return "5-min peak \(TorrentFormatters.formatSpeed(maxRateBytesPerSec))"
    }

    private var downloadTint: Color {
        isTurtleMode ? .orange : StatusPalette.download
    }

    public var body: some View {
        let samples = history.samples
        let activeCap = max(downloadCapBytesPerSec, uploadCapBytesPerSec)
        let scaleCeiling = max(max(history.maxRateBytesPerSec, activeCap), 64 * 1_024)
        let peakText = Self.measuredPeakText(maxRateBytesPerSec: history.maxRateBytesPerSec)

        ZStack(alignment: .topLeading) {
            Canvas { context, size in
                guard size.width > 4, size.height > 4 else { return }
                let width = size.width
                let height = size.height
                let topPad: CGFloat = 17
                let bottomPad: CGFloat = 2
                let usableH = max(height - topPad - bottomPad, 1)

                func yPos(for rate: Int64) -> CGFloat {
                    let ratio = min(max(Double(rate) / Double(scaleCeiling), 0), 1)
                    return topPad + usableH * (1.0 - CGFloat(ratio))
                }

                // Subtle dashed cap line when a global or Turtle speed limit is active.
                if downloadCapBytesPerSec > 0 {
                    let capY = yPos(for: downloadCapBytesPerSec)
                    var capPath = Path()
                    capPath.move(to: CGPoint(x: 0, y: capY))
                    capPath.addLine(to: CGPoint(x: width, y: capY))
                    context.stroke(
                        capPath,
                        with: .color(downloadTint.opacity(0.55)),
                        style: StrokeStyle(lineWidth: 1, dash: [4, 3])
                    )
                }

                guard !samples.isEmpty else {
                    var flat = Path()
                    flat.move(to: CGPoint(x: 0, y: height - bottomPad))
                    flat.addLine(to: CGPoint(x: width, y: height - bottomPad))
                    context.stroke(flat, with: .color(Color.secondary.opacity(0.25)), lineWidth: 1)
                    return
                }

                let count = samples.count
                let stepX: CGFloat = count > 1 ? width / CGFloat(max(history.capacity - 1, count - 1)) : 0
                let startX: CGFloat = count > 1 ? max(0, width - stepX * CGFloat(count - 1)) : 0

                func buildLinePath(_ keyPath: KeyPath<SpeedSample, Int64>) -> Path {
                    var p = Path()
                    if count == 1 {
                        let y = yPos(for: samples[0][keyPath: keyPath])
                        p.move(to: CGPoint(x: 0, y: y))
                        p.addLine(to: CGPoint(x: width, y: y))
                        return p
                    }
                    for (idx, sample) in samples.enumerated() {
                        let x = startX + CGFloat(idx) * stepX
                        let y = yPos(for: sample[keyPath: keyPath])
                        if idx == 0 {
                            p.move(to: CGPoint(x: x, y: y))
                        } else {
                            p.addLine(to: CGPoint(x: x, y: y))
                        }
                    }
                    return p
                }

                // Download filled area + stroke
                let dlStroke = buildLinePath(\.downloadBytesPerSec)
                var dlArea = dlStroke
                let lastX = count == 1 ? width : startX + CGFloat(count - 1) * stepX
                let firstX = count == 1 ? 0 : startX
                dlArea.addLine(to: CGPoint(x: lastX, y: height - bottomPad))
                dlArea.addLine(to: CGPoint(x: firstX, y: height - bottomPad))
                dlArea.closeSubpath()

                context.fill(
                    dlArea,
                    with: .linearGradient(
                        Gradient(colors: [downloadTint.opacity(0.24), downloadTint.opacity(0.02)]),
                        startPoint: CGPoint(x: 0, y: 0),
                        endPoint: CGPoint(x: 0, y: height)
                    )
                )
                context.stroke(dlStroke, with: .color(downloadTint), lineWidth: 1.4)

                // Upload stroke
                let ulStroke = buildLinePath(\.uploadBytesPerSec)
                context.stroke(ulStroke, with: .color(StatusPalette.upload), lineWidth: 1.2)
            }
            .frame(height: 46)

            HStack(spacing: 10) {
                if downloadCapBytesPerSec > 0 {
                    HStack(spacing: 3) {
                        Image(systemName: isTurtleMode ? "tortoise.fill" : "arrow.down.to.line")
                            .foregroundStyle(downloadTint)
                        Text("Download cap \(TorrentFormatters.formatSpeed(downloadCapBytesPerSec))")
                            .foregroundStyle(Color.supportingText)
                    }
                }
                if let peakText {
                    Text(peakText)
                        .foregroundStyle(Color.supportingText)
                }
                if peakText == nil {
                    Text("No traffic yet")
                        .foregroundStyle(Color.supportingText)
                }
                Spacer()
                legendItem("Download", tint: downloadTint)
                legendItem("Upload", tint: StatusPalette.upload)
            }
            .font(.subheadline.monospacedDigit())
            .padding(.horizontal, 7)
            .padding(.top, 3)
        }
        .background(
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .fill(Color(nsColor: .windowBackgroundColor).opacity(0.65))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor).opacity(0.6), lineWidth: 0.75)
        )
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Transfer speed, last 5 minutes")
        .accessibilityValue(peakText ?? "No traffic yet")
        .help(
            isTurtleMode
                ? "Transfer speed over the last 5 minutes. The dashed line is the Turtle Mode speed cap."
                : "Transfer speed over the last 5 minutes. A dashed line marks a speed cap."
        )
    }

    private func legendItem(_ title: String, tint: Color) -> some View {
        HStack(spacing: 4) {
            Capsule()
                .fill(tint)
                .frame(width: 10, height: 3)
            Text(title)
                .foregroundStyle(Color.supportingText)
        }
    }
}

// MARK: - Inline 4-Step Operation Stepper

public struct OperationStepperCardView: View {
    public let tracker: OperationProgressTracker
    public let isRunning: Bool
    public let onShowLog: () -> Void
    public let onDismiss: (() -> Void)?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    public init(
        tracker: OperationProgressTracker,
        isRunning: Bool,
        onShowLog: @escaping () -> Void,
        onDismiss: (() -> Void)? = nil
    ) {
        self.tracker = tracker
        self.isRunning = isRunning
        self.onShowLog = onShowLog
        self.onDismiss = onDismiss
    }

    public var body: some View {
        let hasFailure = tracker.failedStepIndex != nil
        let borderTint: Color = hasFailure ? .red : StatusPalette.inProgress
        let title = tracker.operation?.label ?? "Operation Progress"

        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: hasFailure ? "exclamationmark.triangle.fill" : "shield.lefthalf.filled")
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(borderTint)
                    .accessibilityHidden(true)
                Text(title)
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(.primary)
                Spacer()
                if isRunning, let started = tracker.startedAt {
                    TimelineView(.periodic(from: started, by: 1)) { ctx in
                        let secs = max(0, Int(ctx.date.timeIntervalSince(started)))
                        Text("\(secs)s")
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(Color.supportingText)
                            .accessibilityLabel("\(secs) seconds elapsed")
                    }
                }
                if hasFailure {
                    Button("Show Log", action: onShowLog)
                        .buttonStyle(.link)
                        .font(.subheadline)
                    if let onDismiss {
                        Button("Dismiss", action: onDismiss)
                            .controlSize(.small)
                    }
                }
            }

            HStack(spacing: 0) {
                ForEach(Array(tracker.steps.enumerated()), id: \.element.id) { idx, step in
                    if idx > 0 {
                        Rectangle()
                            .fill(connectorColor(after: tracker.steps[idx - 1].state))
                            .frame(height: 1.5)
                            .frame(maxWidth: .infinity)
                            .padding(.horizontal, 4)
                    }
                    HStack(spacing: 5) {
                        stepGlyph(for: step.state, number: idx + 1)
                        Text(step.title)
                            .font(.subheadline.weight(step.state == .active || step.state == .failed ? .semibold : .regular))
                            .foregroundStyle(step.state == .pending ? .secondary : .primary)
                            .lineLimit(1)
                    }
                    .fixedSize()
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel("Step \(idx + 1), \(step.title), \(stepStateDescription(step.state))")
                }
            }

            // The detail starts as the operation label; showing it twice in
            // one card adds nothing, so it appears only once it says more.
            if !tracker.statusDetail.isEmpty && tracker.statusDetail != title {
                Text(tracker.statusDetail)
                    .font(.subheadline)
                    .foregroundStyle(hasFailure ? Color.primary : Color.supportingText)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let hint = tracker.failureHint, !hint.isEmpty {
                HStack(alignment: .top, spacing: 6) {
                    Image(systemName: "lightbulb.fill")
                        .font(.subheadline)
                        .foregroundStyle(.orange)
                        .padding(.top, 1)
                        .accessibilityHidden(true)
                    Text(hint)
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .tintedPanel(borderTint)
        .animation(reduceMotion ? nil : Motion.stateChange, value: tracker.steps)
        .animation(reduceMotion ? nil : Motion.stateChange, value: hasFailure)
    }

    @ViewBuilder
    private func stepGlyph(for state: OperationStepState, number: Int) -> some View {
        switch state {
        case .completed:
            Image(systemName: "checkmark.circle.fill")
                .font(.system(size: 14))
                .foregroundStyle(.green)
                .transition(.opacity)
        case .active where reduceMotion:
            Image(systemName: "circle.dotted.circle.fill")
                .font(.system(size: 14))
                .foregroundStyle(StatusPalette.inProgress)
        case .active:
            ProgressView()
                .controlSize(.mini)
                .frame(width: 14, height: 14)
        case .failed:
            Image(systemName: "xmark.circle.fill")
                .font(.system(size: 14))
                .foregroundStyle(.red)
                .transition(.opacity)
        case .pending:
            Text("\(number)")
                .font(.caption2.weight(.semibold).monospacedDigit())
                .foregroundStyle(.secondary)
                .frame(width: 15, height: 15)
                .background(
                    Circle()
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )
        }
    }

    private func stepStateDescription(_ state: OperationStepState) -> String {
        switch state {
        case .completed: return "done"
        case .active: return "in progress"
        case .failed: return "failed"
        case .pending: return "waiting"
        }
    }

    private func connectorColor(after state: OperationStepState) -> Color {
        switch state {
        case .completed: return .green.opacity(0.6)
        case .failed: return .red.opacity(0.45)
        default: return Color(nsColor: .separatorColor)
        }
    }
}

// MARK: - Frosted Drag-and-Drop Overlay

public struct FrostedDropOverlayView: View {
    public let stackProfile: StackProfile
    public let vpnReadyAndAuthed: Bool
    public let isLeakStopUnconfirmed: Bool
    public let compact: Bool

    public init(
        stackProfile: StackProfile,
        vpnReadyAndAuthed: Bool,
        isLeakStopUnconfirmed: Bool = false,
        compact: Bool = false
    ) {
        self.stackProfile = stackProfile
        self.vpnReadyAndAuthed = vpnReadyAndAuthed
        self.isLeakStopUnconfirmed = isLeakStopUnconfirmed
        self.compact = compact
    }

    private var tint: Color {
        if stackProfile == .vpnOnly || isLeakStopUnconfirmed { return .red }
        return vpnReadyAndAuthed ? .accentColor : .orange
    }

    private var symbol: String {
        if stackProfile == .vpnOnly || isLeakStopUnconfirmed { return "nosign" }
        return vpnReadyAndAuthed ? "arrow.down.doc.fill" : "lock.shield.fill"
    }

    private var title: String {
        if isLeakStopUnconfirmed {
            return "Adding Torrents Disabled"
        }
        if stackProfile == .vpnOnly {
            return "Torrents Disabled in VPN-Only Profile"
        }
        return vpnReadyAndAuthed
            ? "Drop to Add via Verified VPN"
            : "Drop to Queue Safely"
    }

    private var subtitle: String {
        if isLeakStopUnconfirmed {
            return "Stop the leaked stack and confirm removal before adding torrents."
        }
        if stackProfile == .vpnOnly {
            return "Switch to the Full profile in Settings → VPN to accept torrents."
        }
        return vpnReadyAndAuthed
            ? "Added directly to qBittorrent over Proton WireGuard."
            : "Held in memory — will add automatically once the VPN verifies."
    }

    public var body: some View {
        ZStack {
            Rectangle()
                .fill(Color(nsColor: .windowBackgroundColor).opacity(0.42))
            Rectangle()
                .fill(.ultraThinMaterial)

            VStack(spacing: compact ? 6 : 10) {
                Image(systemName: symbol)
                    .font(.system(size: compact ? 22 : 30, weight: .semibold))
                    .foregroundStyle(tint)
                    .accessibilityHidden(true)
                Text(title)
                    .font(compact ? .callout.weight(.semibold) : .headline)
                    .foregroundStyle(.primary)
                    .multilineTextAlignment(.center)
                Text(subtitle)
                    .font(.subheadline)
                    .foregroundStyle(Color.supportingText)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: compact ? 250 : 340)
            }
            .padding(compact ? 14 : 24)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color(nsColor: .windowBackgroundColor).opacity(0.94))
                    .shadow(color: .black.opacity(0.22), radius: 14, y: 6)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(tint, style: StrokeStyle(lineWidth: 2, dash: [7, 4]))
            )
            .padding(compact ? 10 : 20)
        }
        .allowsHitTesting(false)
    }
}

// MARK: - Mode-Aware Connection Reachability Pill

public struct ConnectionReachabilityPill: View {
    public struct Presentation: Equatable {
        public let label: String
        public let symbol: String
        public let tint: Color
        public let help: String
    }

    public let connectionStatus: String
    public let vpnMode: VpnModeOption

    public init(connectionStatus: String, vpnMode: VpnModeOption) {
        self.connectionStatus = connectionStatus.lowercased()
        self.vpnMode = vpnMode
    }

    /// Maps qBittorrent's `connection_status` (`connected`, `firewalled`,
    /// `disconnected`). Anything else, including the empty value before the
    /// first sync, returns nil so the pill hides instead of claiming an
    /// outage it has not observed.
    public static func presentation(
        for connectionStatus: String,
        vpnMode: VpnModeOption
    ) -> Presentation? {
        switch connectionStatus.lowercased() {
        case "connected":
            return Presentation(
                label: "Incoming OK",
                symbol: "checkmark.circle.fill",
                tint: .green,
                help: "qBittorrent has received incoming peer connections via Proton’s forwarded port."
            )
        case "firewalled":
            if vpnMode == .portForwarding {
                return Presentation(
                    label: "Firewalled",
                    symbol: "exclamationmark.triangle.fill",
                    tint: .orange,
                    help: "No incoming peer connection observed yet. Active torrents usually flip this to Incoming OK once peers connect; verify NAT-PMP if it persists."
                )
            }
            return Presentation(
                label: "Outgoing Only",
                symbol: "shield",
                tint: .secondary,
                help: "Expected in \(vpnMode.shortTitle) mode where Proton port forwarding is off."
            )
        case "disconnected":
            return Presentation(
                label: "Disconnected",
                symbol: "bolt.slash.fill",
                tint: .red,
                help: "qBittorrent is not currently listening on the VPN tunnel."
            )
        default:
            return nil
        }
    }

    public var body: some View {
        if let info = Self.presentation(for: connectionStatus, vpnMode: vpnMode) {
            HStack(spacing: 4) {
                Image(systemName: info.symbol)
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(info.tint)
                    .accessibilityHidden(true)
                Text(info.label)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(.primary)
            }
            .lineLimit(1)
            .fixedSize()
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(
                Capsule(style: .continuous)
                    .fill(info.tint.opacity(0.14))
            )
            .help(info.help)
            .accessibilityElement(children: .combine)
        }
    }
}
