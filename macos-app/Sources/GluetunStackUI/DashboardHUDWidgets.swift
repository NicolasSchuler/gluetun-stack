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

    public var body: some View {
        let samples = history.samples
        let activeCap = max(downloadCapBytesPerSec, uploadCapBytesPerSec)
        let peak = max(max(history.maxRateBytesPerSec, activeCap), 64 * 1_024)

        ZStack(alignment: .topLeading) {
            Canvas { context, size in
                guard size.width > 4, size.height > 4 else { return }
                let width = size.width
                let height = size.height
                let topPad: CGFloat = 15
                let bottomPad: CGFloat = 2
                let usableH = max(height - topPad - bottomPad, 1)

                func yPos(for rate: Int64) -> CGFloat {
                    let ratio = min(max(Double(rate) / Double(peak), 0), 1)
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
                        with: .color((isTurtleMode ? Color.orange : Color.accentColor).opacity(0.55)),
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

                let dlTint: Color = isTurtleMode ? .orange : .accentColor
                context.fill(
                    dlArea,
                    with: .linearGradient(
                        Gradient(colors: [dlTint.opacity(0.24), dlTint.opacity(0.02)]),
                        startPoint: CGPoint(x: 0, y: 0),
                        endPoint: CGPoint(x: 0, y: height)
                    )
                )
                context.stroke(dlStroke, with: .color(dlTint), lineWidth: 1.4)

                // Upload stroke
                let ulStroke = buildLinePath(\.uploadBytesPerSec)
                context.stroke(ulStroke, with: .color(Color.green.opacity(0.85)), lineWidth: 1.2)
            }
            .frame(height: 44)

            HStack(spacing: 8) {
                if downloadCapBytesPerSec > 0 {
                    Text("Cap ↓ \(TorrentFormatters.formatSpeed(downloadCapBytesPerSec))")
                        .font(.system(size: 9, weight: .medium).monospacedDigit())
                        .foregroundStyle(isTurtleMode ? Color.orange : Color.secondary)
                }
                Text("5m peak \(TorrentFormatters.formatSpeed(peak))")
                    .font(.system(size: 9).monospacedDigit())
                    .foregroundStyle(.tertiary)
                Spacer()
            }
            .padding(.horizontal, 7)
            .padding(.top, 2)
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
        .accessibilityLabel("5-minute speed history sparkline")
    }
}

// MARK: - Inline 4-Step Operation Stepper

public struct OperationStepperCardView: View {
    public let tracker: OperationProgressTracker
    public let isRunning: Bool
    public let onShowLog: () -> Void
    public let onDismiss: (() -> Void)?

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
        let borderTint: Color = hasFailure ? .red : .accentColor

        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: hasFailure ? "exclamationmark.triangle.fill" : "shield.lefthalf.filled")
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(borderTint)
                Text(tracker.operation?.label ?? "Operation Progress")
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(.primary)
                Spacer()
                if isRunning, let started = tracker.startedAt {
                    TimelineView(.periodic(from: started, by: 1)) { ctx in
                        let secs = max(0, Int(ctx.date.timeIntervalSince(started)))
                        Text("\(secs)s")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                }
                if hasFailure {
                    Button("Show Log", action: onShowLog)
                        .buttonStyle(.link)
                        .font(.caption)
                    if let onDismiss {
                        Button("Dismiss", action: onDismiss)
                            .controlSize(.mini)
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
                            .font(.caption2.weight(step.state == .active || step.state == .failed ? .semibold : .regular))
                            .foregroundStyle(stepTextColor(for: step.state))
                            .lineLimit(1)
                    }
                    .fixedSize()
                }
            }

            if !tracker.statusDetail.isEmpty {
                Text(tracker.statusDetail)
                    .font(.caption)
                    .foregroundStyle(hasFailure ? .red : .secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let hint = tracker.failureHint, !hint.isEmpty {
                HStack(alignment: .top, spacing: 6) {
                    Image(systemName: "lightbulb.fill")
                        .font(.caption2)
                        .foregroundStyle(.orange)
                        .padding(.top, 1)
                    Text(hint)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(borderTint.opacity(0.08))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(borderTint.opacity(0.32), lineWidth: 1)
        )
    }

    @ViewBuilder
    private func stepGlyph(for state: OperationStepState, number: Int) -> some View {
        switch state {
        case .completed:
            Image(systemName: "checkmark.circle.fill")
                .font(.system(size: 13))
                .foregroundStyle(.green)
        case .active:
            ProgressView()
                .controlSize(.mini)
                .frame(width: 13, height: 13)
        case .failed:
            Image(systemName: "xmark.circle.fill")
                .font(.system(size: 13))
                .foregroundStyle(.red)
        case .pending:
            Text("\(number)")
                .font(.system(size: 9, weight: .semibold).monospacedDigit())
                .foregroundStyle(.secondary)
                .frame(width: 14, height: 14)
                .background(
                    Circle()
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )
        }
    }

    private func stepTextColor(for state: OperationStepState) -> Color {
        switch state {
        case .completed, .active: return .primary
        case .failed: return .red
        case .pending: return .secondary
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
    public let compact: Bool

    public init(
        stackProfile: StackProfile,
        vpnReadyAndAuthed: Bool,
        compact: Bool = false
    ) {
        self.stackProfile = stackProfile
        self.vpnReadyAndAuthed = vpnReadyAndAuthed
        self.compact = compact
    }

    private var tint: Color {
        if stackProfile == .vpnOnly { return .red }
        return vpnReadyAndAuthed ? .accentColor : .orange
    }

    private var symbol: String {
        if stackProfile == .vpnOnly { return "nosign" }
        return vpnReadyAndAuthed ? "arrow.down.doc.fill" : "lock.shield.fill"
    }

    private var title: String {
        if stackProfile == .vpnOnly {
            return "Torrents Disabled in VPN-Only Profile"
        }
        return vpnReadyAndAuthed
            ? "Drop to Add via Verified VPN"
            : "Drop to Queue Safely"
    }

    private var subtitle: String {
        if stackProfile == .vpnOnly {
            return "Switch to Full profile in Settings → General to accept torrents."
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
                Text(title)
                    .font(compact ? .callout.weight(.semibold) : .headline)
                    .foregroundStyle(.primary)
                    .multilineTextAlignment(.center)
                Text(subtitle)
                    .font(compact ? .caption2 : .caption)
                    .foregroundStyle(.secondary)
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
    public let connectionStatus: String
    public let vpnMode: VpnModeOption

    public init(connectionStatus: String, vpnMode: VpnModeOption) {
        self.connectionStatus = connectionStatus.lowercased()
        self.vpnMode = vpnMode
    }

    private var presentation: (label: String, symbol: String, tint: Color, help: String) {
        switch connectionStatus {
        case "connected":
            return (
                "Incoming OK",
                "checkmark.circle.fill",
                .green,
                "qBittorrent has received incoming peer connections via Proton's forwarded port."
            )
        case "firewalled":
            if vpnMode == .portForwarding {
                return (
                    "Firewalled",
                    "exclamationmark.triangle.fill",
                    .orange,
                    "No incoming peer connection observed yet. Active torrents usually flip this to Incoming OK once peers connect; verify NAT-PMP if it persists."
                )
            }
            return (
                "No Port Forward",
                "shield",
                .secondary,
                "Expected in \(vpnMode.shortTitle) mode where Proton port forwarding is off."
            )
        default:
            return (
                "Disconnected",
                "bolt.slash.fill",
                .red,
                "qBittorrent is not currently listening on the VPN tunnel."
            )
        }
    }

    public var body: some View {
        let info = presentation
        HStack(spacing: 3) {
            Image(systemName: info.symbol)
                .font(.system(size: 9, weight: .semibold))
            Text(info.label)
                .font(.system(size: 10, weight: .semibold))
        }
        .foregroundStyle(info.tint)
        .padding(.horizontal, 6)
        .padding(.vertical, 1.5)
        .background(
            Capsule(style: .continuous)
                .fill(info.tint.opacity(0.14))
        )
        .help(info.help)
    }
}
