import GluetunStackCore
import SwiftUI

// MARK: - Feedback

/// The outcome a settings pane reports after an action.
public enum SettingsFeedbackKind: Equatable, Sendable {
    case success
    case warning
    case failure
    case info
}

public struct SettingsFeedback: Equatable, Sendable {
    public let text: String
    public let kind: SettingsFeedbackKind

    public init(_ text: String, kind: SettingsFeedbackKind = .success) {
        self.text = text
        self.kind = kind
    }
}

/// Save and action feedback. The colour sits on the icon and the text stays
/// primary or secondary: green and orange text measure about 2:1 contrast.
struct SettingsFeedbackLabel: View {
    let feedback: SettingsFeedback

    init(_ feedback: SettingsFeedback) {
        self.feedback = feedback
    }

    init(_ text: String, kind: SettingsFeedbackKind = .success) {
        self.feedback = SettingsFeedback(text, kind: kind)
    }

    var body: some View {
        Label {
            Text(feedback.text)
                .foregroundStyle(feedback.kind == .failure ? Color.primary : Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)
        } icon: {
            Image(systemName: symbol)
                .foregroundStyle(tint)
        }
        .font(.subheadline)
    }

    private var symbol: String {
        switch feedback.kind {
        case .success: return "checkmark.circle.fill"
        case .warning: return "exclamationmark.triangle.fill"
        case .failure: return "xmark.octagon.fill"
        case .info: return "info.circle.fill"
        }
    }

    private var tint: Color {
        switch feedback.kind {
        case .success: return .green
        case .warning: return .orange
        case .failure: return .red
        case .info: return StatusPalette.inProgress
        }
    }
}

/// A setting's title with an optional one-line explanation beneath it.
struct SettingLabel: View {
    let title: String
    let detail: String?

    init(_ title: String, detail: String? = nil) {
        self.title = title
        self.detail = detail
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
            if let detail {
                Text(detail)
                    .font(.subheadline)
                    .foregroundStyle(Color.supportingText)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

/// Explanatory text under a grouped Form section. macOS aligns section
/// footers to the trailing edge, where buttons such as "Advanced…" go, so
/// text footers pin themselves to the leading edge.
struct SettingsFooter<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            content
        }
        .font(.subheadline)
        .foregroundStyle(Color.supportingText)
        .multilineTextAlignment(.leading)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

// MARK: - Save Bar

/// The one commit point of a pane whose settings rewrite the stack
/// configuration. Edits stay local until Save, Revert restores the saved
/// values, and Save is the pane's only prominent button.
struct SettingsSaveBar<Leading: View>: View {
    let feedback: SettingsFeedback?
    let isDirty: Bool
    let canSave: Bool
    var saveHelp: String?
    let onRevert: () -> Void
    let onSave: () -> Void
    @ViewBuilder var leading: () -> Leading

    var body: some View {
        VStack(spacing: 0) {
            Divider()
            HStack(spacing: 10) {
                leading()
                if let feedback {
                    SettingsFeedbackLabel(feedback)
                        .lineLimit(2)
                }
                Spacer(minLength: 8)
                if isDirty {
                    Button("Revert", action: onRevert)
                }
                Button("Save", action: onSave)
                    .buttonStyle(.borderedProminent)
                    .disabled(!isDirty || !canSave)
                    .help(saveHelp ?? "Save changes in this pane")
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
        }
        .background(Color(nsColor: .windowBackgroundColor))
    }
}

extension SettingsSaveBar where Leading == EmptyView {
    init(
        feedback: SettingsFeedback?,
        isDirty: Bool,
        canSave: Bool,
        saveHelp: String? = nil,
        onRevert: @escaping () -> Void,
        onSave: @escaping () -> Void
    ) {
        self.feedback = feedback
        self.isDirty = isDirty
        self.canSave = canSave
        self.saveHelp = saveHelp
        self.onRevert = onRevert
        self.onSave = onSave
        self.leading = { EmptyView() }
    }
}

// MARK: - Plain-Language Helpers

/// IANA time zones grouped by region for a menu, so the container time zone
/// is picked rather than typed: a typo would only surface at the next start.
public enum TimeZoneCatalog {
    public struct Region: Equatable, Sendable {
        public let name: String
        public let identifiers: [String]
    }

    /// Identifiers without a region ("UTC", "GMT") are grouped last as "Other".
    public static func regions(
        from identifiers: [String] = TimeZone.knownTimeZoneIdentifiers
    ) -> [Region] {
        var grouped: [String: [String]] = [:]
        for identifier in identifiers {
            let parts = identifier.split(separator: "/", maxSplits: 1)
            let region = parts.count == 2 ? String(parts[0]) : "Other"
            grouped[region, default: []].append(identifier)
        }
        let names = grouped.keys.sorted { lhs, rhs in
            if lhs == "Other" { return false }
            if rhs == "Other" { return true }
            return lhs < rhs
        }
        return names.map { name in
            Region(name: name, identifiers: (grouped[name] ?? []).sorted())
        }
    }

    /// "America/Argentina/Buenos_Aires" reads as "Argentina / Buenos Aires".
    public static func placeName(for identifier: String) -> String {
        let parts = identifier.split(separator: "/")
        let place = parts.count > 1 ? Array(parts.dropFirst()) : parts
        return place
            .map { $0.replacingOccurrences(of: "_", with: " ") }
            .joined(separator: " / ")
    }
}

/// Durations entered in seconds, restated in larger units ("86400" is
/// "24 hours"). English only, like the rest of the app.
public enum DurationText {
    public static func humanized(seconds: Int) -> String? {
        guard seconds > 0 else { return nil }
        var parts: [(count: Int, unit: String)] = []
        var remaining = seconds
        if seconds >= 2 * 86_400 {
            parts.append((remaining / 86_400, "day"))
            remaining %= 86_400
        }
        if seconds >= 3_600 {
            parts.append((remaining / 3_600, "hour"))
            remaining %= 3_600
        }
        if seconds >= 60 {
            parts.append((remaining / 60, "minute"))
            remaining %= 60
        }
        parts.append((remaining, "second"))
        return parts
            .filter { $0.count > 0 }
            .prefix(2)
            .map { "\($0.count) \($0.unit)\($0.count == 1 ? "" : "s")" }
            .joined(separator: " ")
    }
}

/// `config set` warnings name `.env` keys; the two the panes can trigger are
/// restated in the app's own terms.
public enum ConfigWarningText {
    public static func humanized(_ warning: String) -> String {
        if warning.hasPrefix("switched VPN_MODE to port-forwarding-off") {
            return "VPN mode switched to Port Forwarding Off: the VPN Only profile doesn’t use port forwarding."
        }
        if warning.hasPrefix("enabled VPN_PROXY_ENABLED=1") {
            return "Shared HTTP proxy turned on: the SOCKS5h listener requires it."
        }
        guard let first = warning.first else { return warning }
        return first.uppercased() + warning.dropFirst()
    }
}

/// WireGuard `.conf` preflight warnings in plain words. The CLI phrases its
/// fix as the `VPN_MODE` setting; the app names the place that changes it.
public enum WireGuardWarningText {
    public static func message(
        for warning: WireGuardPreflightWarning,
        whereToChangeMode: String
    ) -> String {
        switch warning.code {
        case "nat_pmp_disabled":
            return "This file was made with NAT-PMP (Port Forwarding) off, so Port Forwarding mode would time out. Download a new configuration from Proton VPN with NAT-PMP on, or choose Port Forwarding Off \(whereToChangeMode)."
        case "nat_pmp_unknown":
            return "This file does not say whether NAT-PMP (Port Forwarding) is on, so it could not be checked for Port Forwarding mode in advance."
        case "moderate_nat_conflict":
            return "This file has Moderate NAT on, which Proton VPN does not support together with NAT-PMP port forwarding."
        default:
            return warning.message
        }
    }
}
