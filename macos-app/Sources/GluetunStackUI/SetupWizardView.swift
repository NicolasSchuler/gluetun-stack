import AppKit
import GluetunStackCore
import Observation
import SwiftUI

@MainActor
@Observable
public final class SetupWizardViewModel {
    public var step: Int
    public var selectedRuntimeId: String = ""
    public var downloadsPath: String
    public var wgConfPath: String = ""
    public var wgPreflight: WireGuardPreflightReport?
    public var vpnMode: VpnModeOption = .portForwarding
    public var trackerMode: TrackerMode = .publicTrackers
    public var qbtPassword: String = ""
    public var qbtPasswordConfirm: String = ""

    public init(initialStep: Int = 1) {
        self.step = initialStep
        self.downloadsPath = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Torrents").path
    }
}

public struct SetupWizardView: View {
    var controller: AppController
    @Bindable var model: SetupWizardViewModel

    private let totalSteps = 5

    public init(controller: AppController, initialStep: Int = 1) {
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
                StatusIconBadge(
                    symbol: stepSymbol,
                    tint: .accentColor,
                    size: 38
                )
                VStack(alignment: .leading, spacing: 2) {
                    Text("Set Up Gluetun Stack")
                        .font(.title3.weight(.semibold))
                    Text("Step \(model.step) of \(totalSteps) — \(stepTitle)")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 12)
                ProgressView(value: Double(model.step), total: Double(totalSteps))
                    .frame(width: 110)
            }
            .padding(.horizontal, 22)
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
                            message: err
                        )
                    }

                    switch model.step {
                    case 1: runtimeStep
                    case 2: downloadsStep
                    case 3: wireguardStep
                    case 4: modeAndPasswordStep
                    default: verifyStep
                    }
                }
                .padding(22)
            }

            Divider()

            HStack {
                if controller.showSetupWizardOverride && controller.status.configured.isReadyForDashboard {
                    Button("Cancel") {
                        controller.showSetupWizardOverride = false
                    }
                    .disabled(controller.busyOperation != nil)
                }
                if model.step > 1 {
                    Button("Back") { model.step -= 1 }
                        .disabled(controller.busyOperation != nil)
                }
                Spacer()
                if model.step < totalSteps {
                    Button("Continue") { model.step += 1 }
                        .buttonStyle(.borderedProminent)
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
                    .disabled(controller.busyOperation != nil || selectedRuntime == nil)
                }
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 14)
        }
        .frame(minWidth: 580, minHeight: 440)
        .onAppear {
            if model.selectedRuntimeId.isEmpty, let first = selectedRuntime {
                model.selectedRuntimeId = first.id
            }
        }
    }

    private var stepTitle: String {
        switch model.step {
        case 1: return "Container Runtime & Pre-flight"
        case 2: return "Downloads Folder"
        case 3: return "Proton WireGuard Key"
        case 4: return "VPN Mode & qBittorrent Login"
        default: return "Preflight Verification"
        }
    }

    private var stepSymbol: String {
        switch model.step {
        case 1: return "shippingbox"
        case 2: return "folder"
        case 3: return "key.fill"
        case 4: return "network.badge.shield.half.filled"
        default: return "checkmark.shield"
        }
    }

    private var canAdvanceFromCurrentStep: Bool {
        switch model.step {
        case 1: return selectedRuntime?.running == true
        case 2: return model.downloadsPath.hasPrefix("/")
        case 3: return !model.wgConfPath.isEmpty
        case 4: return model.qbtPassword == model.qbtPasswordConfirm
        default: return true
        }
    }

    private var runtimeStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Gluetun Stack runs Proton WireGuard and qBittorrent inside a Linux container VM on your Mac while monitoring for leaks from macOS.")
                .font(.callout)
                .foregroundStyle(.secondary)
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
                                            Text(rt.running ? "Running" : "Stopped")
                                                .font(.caption2.weight(.semibold))
                                                .foregroundStyle(rt.running ? .green : .orange)
                                                .padding(.horizontal, 6)
                                                .padding(.vertical, 1.5)
                                                .background(
                                                    Capsule(style: .continuous)
                                                        .fill((rt.running ? Color.green : Color.orange).opacity(0.14))
                                                )
                                        }
                                        Text("\(rt.engine): \(rt.name)")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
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

            HStack {
                Button {
                    Task { await controller.detectRuntimes() }
                } label: {
                    Label("Re-check Runtimes", systemImage: "arrow.clockwise")
                }
                Spacer()
            }

            NoticeBanner(
                symbol: "info.circle",
                tint: .secondary,
                title: "Before You Start",
                message: "Disconnect other Mac VPN apps during setup, keep port 127.0.0.1:8080 free, and use public torrents only (automatic public tracker sync is enabled)."
            )
        }
    }

    private var downloadsStep: some View {
        let isAbsolute = model.downloadsPath.hasPrefix("/")
        return VStack(alignment: .leading, spacing: 14) {
            Text("Choose where qBittorrent saves completed downloads. Keep this folder inside your Mac home directory so your Linux VM can mount it.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            VStack(alignment: .leading, spacing: 10) {
                Label("Downloads Folder", systemImage: "folder")
                    .font(.callout.weight(.semibold))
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
                    .foregroundStyle(isAbsolute ? .green : .orange)
                    Text(
                        isAbsolute
                            ? "Mounted inside qBittorrent as /downloads."
                            : "Enter an absolute path starting with /."
                    )
                    .foregroundStyle(isAbsolute ? Color.secondary : Color.orange)
                }
                .font(.caption)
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
                title: "Separate State Directory",
                message: "Configuration, secrets, and logs are stored separately in \(controller.environment.stateDir.path) so downloads never mix with credentials."
            )
        }
    }

    private var wireguardStep: some View {
        let hasFile = !model.wgConfPath.isEmpty
        return VStack(alignment: .leading, spacing: 14) {
            Text("Download a GNU/Linux WireGuard configuration from your Proton VPN account. If you use the recommended Port Forwarding mode, enable NAT-PMP (Port Forwarding) before downloading.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            VStack(alignment: .leading, spacing: 10) {
                Label("Proton WireGuard Configuration", systemImage: "doc.text")
                    .font(.callout.weight(.semibold))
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
                        Text("Selected: \(URL(fileURLWithPath: model.wgConfPath).lastPathComponent)")
                            .foregroundStyle(.secondary)
                    }
                    .font(.caption)
                }
                if let preflight = model.wgPreflight {
                    HStack(spacing: 8) {
                        if let nat = preflight.metadata.natPmp {
                            Label(
                                nat ? "NAT-PMP: On" : "NAT-PMP: Off",
                                systemImage: nat ? "checkmark.shield" : "exclamationmark.triangle"
                            )
                            .font(.caption)
                            .foregroundStyle(nat ? Color.green : Color.orange)
                        }
                        if let mod = preflight.metadata.moderateNat {
                            Text("Moderate NAT: \(mod ? "On" : "Off")")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        if let ns = preflight.metadata.netshield {
                            Text("NetShield: \(ns)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    ForEach(preflight.warnings) { warn in
                        NoticeBanner(
                            symbol: warn.severity == "warn"
                                ? "exclamationmark.triangle.fill"
                                : "info.circle.fill",
                            tint: warn.severity == "warn" ? .orange : .secondary,
                            title: warn.severity == "warn"
                                ? "Proton .conf Preflight Warning"
                                : "Proton .conf Note",
                            message: warn.message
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
                tint: .accentColor,
                title: "Private Key Handling",
                message: "Only the 44-character WireGuard PrivateKey is extracted into a mode-600 secret file and never logged. Delete the downloaded .conf from Downloads after your first successful start."
            )
        }
    }

    private var modeAndPasswordStep: some View {
        let passwordsMatch = !model.qbtPassword.isEmpty && model.qbtPassword == model.qbtPasswordConfirm
        let passwordsMismatch = !model.qbtPassword.isEmpty && model.qbtPassword != model.qbtPasswordConfirm

        return VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 8) {
                Text("VPN Mode")
                    .font(.callout.weight(.semibold))
                VpnModePickerList(selection: $model.vpnMode)
                Text("Starts with 13 privacy-ranked Proton countries. The full per-mode country catalog unlocks in Settings after your first connection.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Divider()

            VStack(alignment: .leading, spacing: 6) {
                Text("Tracker Mode")
                    .font(.callout.weight(.semibold))
                Picker("Tracker Mode", selection: $model.trackerMode) {
                    ForEach(TrackerMode.allCases) { mode in
                        Text(mode.title).tag(mode)
                    }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                Text(
                    model.trackerMode == .privateTrackers
                        ? "Disables tracker sync, DHT, PeX & Anonymous Mode; allows encrypted or plaintext peers (0 or 1)."
                        : "Auto-syncs public trackers; enables DHT, PeX & Anonymous Mode with required peer encryption (1)."
                )
                .font(.caption)
                .foregroundStyle(.secondary)
            }

            Divider()

            VStack(alignment: .leading, spacing: 8) {
                Label("qBittorrent Web UI Password (Username: admin)", systemImage: "lock")
                    .font(.callout.weight(.semibold))
                Text("Set your password now so you never need to look up a temporary password in container logs.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                SecureField("New password (recommended)", text: $model.qbtPassword)
                    .textFieldStyle(.roundedBorder)
                SecureField("Confirm password", text: $model.qbtPasswordConfirm)
                    .textFieldStyle(.roundedBorder)
                if passwordsMismatch {
                    HStack(spacing: 5) {
                        Image(systemName: "exclamationmark.circle.fill")
                        Text("Passwords do not match.")
                    }
                    .font(.caption)
                    .foregroundStyle(.red)
                } else if passwordsMatch {
                    HStack(spacing: 5) {
                        Image(systemName: "checkmark.circle.fill")
                        Text("Passwords match.")
                    }
                    .font(.caption)
                    .foregroundStyle(.green)
                }
            }
        }
    }

    private var verifyStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Review your configuration and run the static preflight check (no containers start yet).")
                .font(.callout)
                .foregroundStyle(.secondary)

            VStack(alignment: .leading, spacing: 0) {
                summaryLine("shippingbox", "Runtime", selectedRuntime?.label ?? "Not selected")
                Divider().padding(.leading, 38)
                summaryLine("folder", "Downloads", model.downloadsPath)
                Divider().padding(.leading, 38)
                summaryLine("key.fill", "WireGuard file", model.wgConfPath.isEmpty ? "Not selected" : model.wgConfPath)
                Divider().padding(.leading, 38)
                summaryLine("network.badge.shield.half.filled", "VPN mode", model.vpnMode.displayTitle)
                Divider().padding(.leading, 38)
                summaryLine("lock.shield", "Tracker mode", model.trackerMode.title)
                Divider().padding(.leading, 38)
                summaryLine(
                    "lock",
                    "qBittorrent login",
                    model.qbtPassword.isEmpty
                        ? "Temporary password (manual)"
                        : "Username: admin (custom password)"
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

            if !controller.liveLogLines.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Label("Preflight Output", systemImage: "terminal")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    ScrollView {
                        VStack(alignment: .leading, spacing: 3) {
                            ForEach(Array(controller.liveLogLines.enumerated()), id: \.offset) { _, line in
                                Text(line)
                                    .font(.system(.caption, design: .monospaced))
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(10)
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

    private func summaryLine(_ symbol: String, _ key: String, _ val: String) -> some View {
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
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
    }

    private func runFinalSetup() async {
        guard let runtime = selectedRuntime else { return }
        _ = await controller.runSetup(
            runtime: runtime,
            downloadsPath: model.downloadsPath,
            wgConfPath: model.wgConfPath,
            vpnMode: model.vpnMode,
            trackerMode: model.trackerMode,
            qbtPassword: model.qbtPassword,
            force: controller.status.configured.env || controller.status.configured.wireguardKey
        )
    }
}
