import AppKit
import GluetunStackCore
import Observation
import SwiftUI

/// The setup steps in order, one decision each. The number is what the header and the
/// texts that point to a step show.
public enum SetupWizardStep: Int, CaseIterable, Sendable {
    case runtime = 1
    case downloads
    case wireguardKey
    case connection
    case webUI
    case review

    public var title: String {
        switch self {
        case .runtime: return "Container Runtime"
        case .downloads: return "Downloads Folder"
        case .wireguardKey: return "Proton WireGuard Key"
        case .connection: return "How Should the VPN Connect?"
        case .webUI: return "Protect the qBittorrent Web UI"
        case .review: return "Review & Verify"
        }
    }

    var previous: SetupWizardStep? { SetupWizardStep(rawValue: rawValue - 1) }
    var next: SetupWizardStep? { SetupWizardStep(rawValue: rawValue + 1) }
}

@MainActor
@Observable
public final class SetupWizardViewModel {
    public var step: SetupWizardStep
    public var selectedRuntimeId: String = ""
    public var downloadsPath: String
    public var wgConfPath: String = ""
    public var wgPreflight: WireGuardPreflightReport?
    public var vpnMode: VpnModeOption = .portForwarding
    public var trackerMode: TrackerMode = .publicTrackers
    public var qbtPassword: String = ""
    public var qbtPasswordConfirm: String = ""

    public init(initialStep: SetupWizardStep = .runtime) {
        self.step = initialStep
        self.downloadsPath = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Torrents").path
    }
}

public struct SetupWizardView: View {
    var controller: AppController
    @Bindable var model: SetupWizardViewModel

    public init(controller: AppController, initialStep: SetupWizardStep = .runtime) {
        self.controller = controller
        self.model = SetupWizardViewModel(initialStep: initialStep)
    }

    public init(controller: AppController, model: SetupWizardViewModel) {
        self.controller = controller
        self.model = model
    }

    private var selectedRuntime: DetectedRuntime? {
        controller.detectedRuntimes.first(where: { $0.id == model.selectedRuntimeId })
            ?? controller.detectedRuntimes.first(where: { $0.running })
            ?? controller.detectedRuntimes.first
    }

    public var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                AppIconView(size: 44)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Set Up Gluetun Stack")
                        .font(.title3.weight(.semibold))
                    Text("Step \(model.step.rawValue) of \(SetupWizardStep.allCases.count) — \(model.step.title)")
                        .font(.callout)
                        .foregroundStyle(Color.supportingText)
                }
                Spacer(minLength: 12)
                ProgressView(value: Double(model.step.rawValue), total: Double(SetupWizardStep.allCases.count))
                    .frame(width: 110)
            }
            .wizardColumn()
            .padding(.vertical, 16)
            .background(Color(nsColor: .controlBackgroundColor))

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let err = controller.lastErrorMessage {
                        NoticeBanner(
                            symbol: "exclamationmark.circle.fill",
                            tint: .red,
                            title: "Setup Check Failed",
                            message: CLIMessageText.sentence(from: err)
                        )
                    }

                    switch model.step {
                    case .runtime: runtimeStep
                    case .downloads: downloadsStep
                    case .wireguardKey: wireguardStep
                    case .connection: connectionStep
                    case .webUI: webUIStep
                    case .review: verifyStep
                    }
                }
                .wizardColumn()
                .padding(.vertical, 22)
            }
            // A fresh scroll view per step, so a step reached with Continue,
            // Back or Edit opens at its top instead of the previous offset.
            .id(model.step)

            Divider()

            HStack {
                if controller.showSetupWizardOverride && controller.status.configured.isReadyForDashboard {
                    Button("Cancel") {
                        controller.showSetupWizardOverride = false
                    }
                    .keyboardShortcut(.cancelAction)
                    .disabled(controller.busyOperation != nil)
                }
                if let previous = model.step.previous {
                    Button("Back") { model.step = previous }
                        .keyboardShortcut("[", modifiers: .command)
                        .help("Back (⌘[)")
                        .disabled(controller.busyOperation != nil)
                }
                Spacer()
                if let next = model.step.next {
                    Button("Continue") { model.step = next }
                        .buttonStyle(.borderedProminent)
                        .keyboardShortcut(.defaultAction)
                        .disabled(!canAdvanceFromCurrentStep)
                } else {
                    Button {
                        Task { await runFinalSetup() }
                    } label: {
                        if controller.busyOperation == .initializing {
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.small)
                                Text("Verifying…")
                            }
                        } else {
                            Label("Verify & Finish Setup", systemImage: "checkmark.shield")
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
                    .disabled(controller.busyOperation != nil || selectedRuntime == nil)
                }
            }
            .wizardColumn()
            .padding(.vertical, 14)
        }
        .frame(minWidth: 580, minHeight: 440)
        .onAppear {
            if model.selectedRuntimeId.isEmpty, let first = selectedRuntime {
                model.selectedRuntimeId = first.id
            }
        }
        .task { await controller.detectRuntimes() }
    }

    private var canAdvanceFromCurrentStep: Bool {
        switch model.step {
        case .runtime: return selectedRuntime?.running == true
        case .downloads: return model.downloadsPath.hasPrefix("/")
        case .wireguardKey: return !model.wgConfPath.isEmpty
        case .webUI: return model.qbtPassword == model.qbtPasswordConfirm
        case .connection, .review: return true
        }
    }

    private func sectionTitle(_ title: String) -> some View {
        Text(title)
            .font(.headline)
            .accessibilityAddTraits(.isHeader)
    }

    private var runtimeStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Gluetun Stack runs Proton WireGuard and qBittorrent inside a Linux container VM on your Mac while monitoring for leaks from macOS. \(StatusAppearance.scopeExplanation(for: .full))")
                .font(.callout)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)

            if controller.detectedRuntimes.isEmpty {
                NoticeBanner(
                    symbol: "shippingbox",
                    tint: .orange,
                    title: "No Container Runtime Found",
                    message: "Install and open Docker Desktop (recommended for Mac), or start Colima or Rootless Podman, then click Re-check.",
                    actionTitle: "Get Docker Desktop",
                    onAction: { controller.openDockerDesktop() }
                )
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(controller.detectedRuntimes.enumerated()), id: \.element.id) { idx, rt in
                        let isSelected = selectedRuntime?.id == rt.id
                        HStack(spacing: 10) {
                            Button {
                                model.selectedRuntimeId = rt.id
                            } label: {
                                HStack(spacing: 10) {
                                    Image(systemName: isSelected ? "largecircle.fill.circle" : "circle")
                                        .font(.system(size: 14))
                                        .foregroundStyle(isSelected ? Color.accentColor : .secondary)
                                    VStack(alignment: .leading, spacing: 2) {
                                        HStack(spacing: 6) {
                                            Text(rt.label)
                                                .font(.callout.weight(.medium))
                                                .foregroundStyle(.primary)
                                            runtimeStateBadge(running: rt.running)
                                        }
                                        Text("\(rt.engine): \(rt.name)")
                                            .font(.subheadline)
                                            .foregroundStyle(Color.supportingText)
                                    }
                                    Spacer()
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityAddTraits(isSelected ? [.isSelected] : [])

                            if !rt.running && rt.name == "desktop-linux" {
                                Button("Open Docker Desktop") {
                                    controller.openDockerDesktop()
                                }
                                .controlSize(.small)
                            }
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .background(isSelected ? Color.accentColor.opacity(0.06) : Color.clear)

                        if idx < controller.detectedRuntimes.count - 1 {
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

            HStack(spacing: 10) {
                Button {
                    Task { await controller.detectRuntimes(force: true) }
                } label: {
                    Label("Re-check Runtimes", systemImage: "arrow.clockwise")
                }
                // Continue stays disabled until the runtime runs; this says why.
                if let runtime = selectedRuntime, !runtime.running {
                    Label {
                        Text(Self.stoppedRuntimeHint(for: runtime))
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                    } icon: {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .foregroundStyle(.orange)
                    }
                    .font(.callout)
                }
                Spacer(minLength: 0)
            }

            NoticeBanner(
                symbol: "info.circle",
                tint: .secondary,
                title: "Before You Start",
                message: "Disconnect other Mac VPN apps during setup and keep port 8080 free for the qBittorrent Web UI. By default, Gluetun Stack adds public trackers to new torrents. If you use private trackers, say so in step \(SetupWizardStep.webUI.rawValue)."
            )
        }
    }

    /// How to start a stopped runtime, with the exact command where one is needed.
    static func stoppedRuntimeHint(for runtime: DetectedRuntime) -> LocalizedStringKey {
        let command: String
        if runtime.engine == "podman" {
            command = "podman machine start"
        } else if runtime.name == "colima" {
            command = "colima start"
        } else if runtime.name.hasPrefix("colima-") {
            command = "colima start \(runtime.name.dropFirst("colima-".count))"
        } else {
            return "\(runtime.label) isn’t running. Open it, then click Re-check Runtimes."
        }
        return "\(runtime.label) isn’t running. Run `\(command)` in Terminal, then click Re-check Runtimes."
    }

    /// Green and orange stay on the symbol and the capsule fill; the word
    /// itself stays primary, because coloured text this small fails contrast.
    private func runtimeStateBadge(running: Bool) -> some View {
        let tint: Color = running ? .green : .orange
        return HStack(spacing: 3) {
            Image(systemName: running ? "checkmark.circle.fill" : "stop.circle.fill")
                .foregroundStyle(tint)
                .accessibilityHidden(true)
            Text(running ? "Running" : "Stopped")
                .foregroundStyle(.primary)
        }
        .font(.caption2.weight(.semibold))
        .padding(.horizontal, 6)
        .padding(.vertical, 1.5)
        .background(
            Capsule(style: .continuous)
                .fill(tint.opacity(0.14))
        )
    }

    private var downloadsStep: some View {
        let isAbsolute = model.downloadsPath.hasPrefix("/")
        let dataFolder = (controller.environment.stateDir.path as NSString).abbreviatingWithTildeInPath
        return VStack(alignment: .leading, spacing: 14) {
            Text("Choose where qBittorrent saves your downloads. Keep this folder inside your Mac home folder so the Linux VM can access it.")
                .font(.callout)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)

            VStack(alignment: .leading, spacing: 10) {
                sectionTitle("Downloads Folder")
                HStack(spacing: 10) {
                    TextField("Downloads folder path", text: $model.downloadsPath)
                        .textFieldStyle(.roundedBorder)
                    Button("Choose Folder…") {
                        let panel = NSOpenPanel()
                        panel.canChooseFiles = false
                        panel.canChooseDirectories = true
                        panel.canCreateDirectories = true
                        panel.allowsMultipleSelection = false
                        if panel.runModal() == .OK, let url = panel.url {
                            model.downloadsPath = url.path
                        }
                    }
                }
                HStack(spacing: 6) {
                    Image(
                        systemName: isAbsolute
                            ? "checkmark.circle.fill"
                            : "exclamationmark.triangle.fill"
                    )
                    .foregroundStyle(isAbsolute ? Color.green : Color.orange)
                    .accessibilityHidden(true)
                    Text(
                        isAbsolute
                            ? "qBittorrent sees this folder as /downloads."
                            : "Enter a full path that starts with /."
                    )
                    .foregroundStyle(isAbsolute ? Color.supportingText : Color.primary)
                }
                .font(.subheadline)
            }
            .padding(14)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color(nsColor: .controlBackgroundColor))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
            )

            NoticeBanner(
                symbol: "internaldrive",
                tint: .secondary,
                title: "Separate Data Folder",
                message: "Configuration, secrets, and logs are stored separately in \(dataFolder) so downloads never mix with credentials."
            )
        }
    }

    private var wireguardStep: some View {
        let hasFile = !model.wgConfPath.isEmpty
        let keyPath = controller.environment.stateDir
            .appendingPathComponent("secrets/wireguard_private_key").path
        return VStack(alignment: .leading, spacing: 14) {
            Text("Download a GNU/Linux WireGuard configuration from your Proton VPN account. If you use the recommended Port Forwarding mode, enable NAT-PMP (Port Forwarding) before downloading.")
                .font(.callout)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)

            VStack(alignment: .leading, spacing: 10) {
                sectionTitle("Proton WireGuard Configuration")
                HStack(spacing: 10) {
                    TextField("Path to proton-wg.conf", text: $model.wgConfPath)
                        .textFieldStyle(.roundedBorder)
                    Button("Choose .conf File…") {
                        let panel = NSOpenPanel()
                        panel.canChooseFiles = true
                        panel.canChooseDirectories = false
                        panel.allowsMultipleSelection = false
                        if panel.runModal() == .OK, let url = panel.url {
                            model.wgConfPath = url.path
                            Task {
                                model.wgPreflight = await controller.inspectWireguardConf(
                                    confPath: url.path, vpnMode: model.vpnMode.rawValue
                                )
                            }
                        }
                    }
                }
                if hasFile {
                    HStack(spacing: 6) {
                        Image(systemName: "checkmark.circle.fill")
                            .foregroundStyle(.green)
                            .accessibilityHidden(true)
                        Text("Selected: \(URL(fileURLWithPath: model.wgConfPath).lastPathComponent)")
                            .foregroundStyle(Color.supportingText)
                    }
                    .font(.subheadline)
                }
                if let preflight = model.wgPreflight {
                    HStack(spacing: 8) {
                        if let nat = preflight.metadata.natPmp {
                            Label {
                                Text(nat ? "NAT-PMP: On" : "NAT-PMP: Off")
                            } icon: {
                                Image(systemName: nat ? "checkmark.shield.fill" : "exclamationmark.triangle.fill")
                                    .foregroundStyle(nat ? Color.green : Color.orange)
                            }
                            .foregroundStyle(Color.supportingText)
                        }
                        if let mod = preflight.metadata.moderateNat {
                            Text("Moderate NAT: \(mod ? "On" : "Off")")
                                .foregroundStyle(Color.supportingText)
                        }
                        if let ns = preflight.metadata.netshield {
                            Text("NetShield: \(ns)")
                                .foregroundStyle(Color.supportingText)
                        }
                    }
                    .font(.subheadline)
                    ForEach(preflight.warnings) { warn in
                        NoticeBanner(
                            symbol: warn.severity == "warn"
                                ? "exclamationmark.triangle.fill"
                                : "info.circle.fill",
                            tint: warn.severity == "warn" ? .orange : .secondary,
                            title: warn.severity == "warn"
                                ? "WireGuard Configuration Warning"
                                : "WireGuard Configuration Note",
                            message: wizardMessage(for: warn)
                        )
                    }
                }
            }
            .padding(14)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color(nsColor: .controlBackgroundColor))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
            )

            NoticeBanner(
                symbol: "key.fill",
                tint: StatusPalette.inProgress,
                title: "Private Key Handling",
                message: "Only the WireGuard private key is copied from this file. It is saved in a file readable only by your user account and never written to logs. Delete the downloaded .conf from Downloads after your first successful start."
            )
            .help("The 44-character PrivateKey value is saved to \(keyPath) with file mode 600.")
        }
    }

    private func wizardMessage(for warning: WireGuardPreflightWarning) -> String {
        WireGuardWarningText.message(for: warning, whereToChangeMode: "in step \(SetupWizardStep.connection.rawValue)")
    }

    private var connectionStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("The recommended mode suits most people. You can switch at any time in Settings → VPN.")
                .font(.callout)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)
            VpnModePickerList(selection: $model.vpnMode)
            Text("Starts with 13 privacy-ranked Proton countries. The full per-mode country catalog unlocks in Settings after your first connection.")
                .font(.subheadline)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var webUIStep: some View {
        let passwordsMatch = !model.qbtPassword.isEmpty && model.qbtPassword == model.qbtPasswordConfirm
        let passwordsMismatch = model.qbtPassword != model.qbtPasswordConfirm

        return VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 8) {
                sectionTitle("Web UI Password")
                Text("The username is admin. Set your password now so you never need to look up a temporary password in the container logs.")
                    .font(.callout)
                    .foregroundStyle(Color.supportingText)
                    .fixedSize(horizontal: false, vertical: true)
                SecureField("New password (recommended)", text: $model.qbtPassword)
                    .textFieldStyle(.roundedBorder)
                SecureField("Confirm password", text: $model.qbtPasswordConfirm)
                    .textFieldStyle(.roundedBorder)
                if passwordsMismatch {
                    HStack(spacing: 5) {
                        Image(systemName: "exclamationmark.circle.fill")
                            .foregroundStyle(.red)
                            .accessibilityHidden(true)
                        Text("Passwords do not match.")
                            .foregroundStyle(.primary)
                    }
                    .font(.subheadline)
                } else if passwordsMatch {
                    HStack(spacing: 5) {
                        Image(systemName: "checkmark.circle.fill")
                            .foregroundStyle(.green)
                            .accessibilityHidden(true)
                        Text("Passwords match.")
                            .foregroundStyle(Color.supportingText)
                    }
                    .font(.subheadline)
                }
            }

            Divider()

            VStack(alignment: .leading, spacing: 6) {
                Toggle(
                    "I use private trackers",
                    isOn: Binding(
                        get: { model.trackerMode == .privateTrackers },
                        set: { model.trackerMode = $0 ? .privateTrackers : .publicTrackers }
                    )
                )
                .font(.headline)
                Text(
                    model.trackerMode == .privateTrackers
                        ? "Turns off public tracker sync, DHT, PeX and Anonymous Mode, as private trackers require. Peers can connect with or without encryption."
                        : "Leave this off if you’re unsure. New torrents get public trackers, DHT and PeX, Anonymous Mode is on, and peers must use encryption."
                )
                .font(.callout)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)
                .help(model.trackerMode.enforcedSummary)
            }
        }
    }

    private var verifyStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Review your choices. Verify & Finish Setup saves them and checks your configuration without starting any containers.")
                .font(.callout)
                .foregroundStyle(Color.supportingText)
                .fixedSize(horizontal: false, vertical: true)

            VStack(alignment: .leading, spacing: 0) {
                summaryLine(
                    "shippingbox", "Runtime",
                    selectedRuntime?.label ?? "Not selected",
                    editStep: .runtime
                )
                Divider().padding(.leading, 38)
                summaryLine("folder", "Downloads", model.downloadsPath, editStep: .downloads)
                Divider().padding(.leading, 38)
                summaryLine(
                    "key.fill", "WireGuard file",
                    model.wgConfPath.isEmpty ? "Not selected" : model.wgConfPath,
                    editStep: .wireguardKey
                )
                Divider().padding(.leading, 38)
                summaryLine(
                    "network.badge.shield.half.filled", "VPN mode",
                    model.vpnMode.displayTitle,
                    editStep: .connection
                )
                Divider().padding(.leading, 38)
                summaryLine("lock.shield", "Tracker mode", model.trackerMode.title, editStep: .webUI)
                Divider().padding(.leading, 38)
                summaryLine(
                    "lock",
                    "qBittorrent login",
                    model.qbtPassword.isEmpty
                        ? "Username: admin (temporary password in the container logs)"
                        : "Username: admin (custom password)",
                    editStep: .webUI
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

            let entries = controller.liveLogEntries
            if !entries.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    sectionTitle("Verification Log")
                    ScrollViewReader { proxy in
                        ScrollView {
                            VStack(alignment: .leading, spacing: 3) {
                                ForEach(entries) { entry in
                                    Text(entry.text)
                                        .font(.system(.subheadline, design: .monospaced))
                                        .fixedSize(horizontal: false, vertical: true)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .id(entry.id)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(10)
                        }
                        .onAppear {
                            if let lastID = entries.last?.id {
                                proxy.scrollTo(lastID, anchor: .bottom)
                            }
                        }
                        .onChange(of: entries.last?.id) { _, lastID in
                            if let lastID {
                                proxy.scrollTo(lastID, anchor: .bottom)
                            }
                        }
                    }
                    .frame(height: 110)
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
    }

    /// One reviewed choice with an Edit link to the step that owns it. The
    /// view model keeps every step's values, so going back loses nothing.
    private func summaryLine(
        _ symbol: String,
        _ key: String,
        _ val: String,
        editStep: SetupWizardStep
    ) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: symbol)
                .font(.system(size: 13))
                .foregroundStyle(.secondary)
                .frame(width: 16, alignment: .center)
                .accessibilityHidden(true)
            Text(key)
                .font(.callout)
                .foregroundStyle(.secondary)
                .frame(width: 118, alignment: .leading)
            Text(val)
                .font(.callout)
                .lineLimit(1)
                .truncationMode(.middle)
            Spacer(minLength: 8)
            Button("Edit") { model.step = editStep }
                .buttonStyle(.link)
                .font(.callout)
                .disabled(controller.busyOperation != nil)
                .help("Go back to step \(editStep.rawValue), \(editStep.title)")
                .accessibilityLabel("Edit \(key)")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
    }

    private func runFinalSetup() async {
        guard let runtime = selectedRuntime else { return }
        let succeeded = await controller.runSetup(
            runtime: runtime,
            downloadsPath: model.downloadsPath,
            wgConfPath: model.wgConfPath,
            vpnMode: model.vpnMode,
            trackerMode: model.trackerMode,
            qbtPassword: model.qbtPassword,
            force: controller.status.configured.env || controller.status.configured.wireguardKey
        )
        if succeeded {
            model.qbtPassword = ""
            model.qbtPasswordConfirm = ""
        }
    }
}

private extension View {
    /// Caps content at the wizard's reading width and centres it, so the
    /// header, the step and the navigation bar share one column at any window
    /// size while their backgrounds still span the window.
    func wizardColumn() -> some View {
        frame(maxWidth: 600, alignment: .leading)
            .padding(.horizontal, 22)
            .frame(maxWidth: .infinity)
    }
}
