import AppKit
import GluetunStackCore
import SwiftUI

@MainActor
public final class SetupWizardViewModel: ObservableObject {
    @Published public var step: Int
    @Published public var selectedRuntimeId: String = ""
    @Published public var downloadsPath: String
    @Published public var wgConfPath: String = ""
    @Published public var vpnMode: VpnModeOption = .portForwarding
    @Published public var qbtPassword: String = ""
    @Published public var qbtPasswordConfirm: String = ""

    public init(initialStep: Int = 1) {
        self.step = initialStep
        self.downloadsPath = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Torrents").path
    }
}

public struct SetupWizardView: View {
    @ObservedObject var controller: AppController
    @ObservedObject var model: SetupWizardViewModel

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
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Set Up Gluetun Stack")
                        .font(.title3.weight(.semibold))
                    Text("Step \(model.step) of \(totalSteps) — \(stepTitle)")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                ProgressView(value: Double(model.step), total: Double(totalSteps))
                    .frame(width: 120)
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
                            Text("Verify & Finish Setup")
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(controller.busyOperation != nil || selectedRuntime == nil)
                }
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 14)
        }
        .frame(minWidth: 560, minHeight: 440)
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
                        HStack(spacing: 10) {
                            Image(systemName: selectedRuntime?.id == rt.id ? "largecircle.fill.circle" : "circle")
                                .foregroundStyle(selectedRuntime?.id == rt.id ? Color.accentColor : .secondary)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(rt.label)
                                    .font(.callout.weight(.medium))
                                Text(rt.running ? "Running and ready (\(rt.engine): \(rt.name))" : "Installed, not running")
                                    .font(.caption)
                                    .foregroundStyle(rt.running ? .green : .orange)
                            }
                            Spacer()
                            if !rt.running && rt.name == "desktop-linux" {
                                Button("Open Docker Desktop") {
                                    controller.openDockerDesktop()
                                }
                                .controlSize(.small)
                            }
                        }
                        .contentShape(Rectangle())
                        .onTapGesture { model.selectedRuntimeId = rt.id }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)

                        if idx < controller.detectedRuntimes.count - 1 {
                            Divider().padding(.leading, 12)
                        }
                    }
                }
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Color(nsColor: .controlBackgroundColor))
                )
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
        VStack(alignment: .leading, spacing: 14) {
            Text("Choose where qBittorrent saves completed downloads. Keep this folder inside your Mac home directory so your Linux VM can mount it.")
                .font(.callout)
                .foregroundStyle(.secondary)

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

            Text("Data & configuration live separately in \(controller.environment.stateDir.path).")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private var wireguardStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Download a GNU/Linux WireGuard configuration from your Proton VPN account. If you use the recommended Port Forwarding mode, enable NAT-PMP (Port Forwarding) before downloading.")
                .font(.callout)
                .foregroundStyle(.secondary)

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
                    }
                }
            }

            NoticeBanner(
                symbol: "key.fill",
                tint: .accentColor,
                title: "Private Key Handling",
                message: "Only the 44-character WireGuard PrivateKey is extracted into a mode-600 secret file and never logged. Delete the downloaded .conf from Downloads after your first successful start."
            )
        }
    }

    private var modeAndPasswordStep: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 8) {
                Text("VPN Mode")
                    .font(.callout.weight(.semibold))
                ForEach(VpnModeOption.allCases) { option in
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: model.vpnMode == option ? "largecircle.fill.circle" : "circle")
                            .foregroundStyle(model.vpnMode == option ? Color.accentColor : .secondary)
                            .padding(.top, 2)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(option.title)
                                .font(.callout.weight(.medium))
                            Text(option.subtitle)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                    }
                    .contentShape(Rectangle())
                    .onTapGesture { model.vpnMode = option }
                    .padding(10)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color(nsColor: .controlBackgroundColor))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .strokeBorder(
                                model.vpnMode == option ? Color.accentColor.opacity(0.6) : Color(nsColor: .separatorColor),
                                lineWidth: 1
                            )
                    )
                }
                Text("Starts with 13 privacy-ranked Proton countries. The full per-mode country catalog unlocks in Settings after your first connection.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Divider()

            VStack(alignment: .leading, spacing: 8) {
                Text("qBittorrent Web UI Password (Username: admin)")
                    .font(.callout.weight(.semibold))
                Text("Set your password now so you never need to look up a temporary password in container logs.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                SecureField("New password (recommended)", text: $model.qbtPassword)
                    .textFieldStyle(.roundedBorder)
                SecureField("Confirm password", text: $model.qbtPasswordConfirm)
                    .textFieldStyle(.roundedBorder)
                if !model.qbtPassword.isEmpty && model.qbtPassword != model.qbtPasswordConfirm {
                    Text("Passwords do not match.")
                        .font(.caption)
                        .foregroundStyle(.red)
                }
            }
        }
    }

    private var verifyStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Review your configuration and run the static preflight check (no containers start yet).")
                .font(.callout)
                .foregroundStyle(.secondary)

            VStack(alignment: .leading, spacing: 8) {
                summaryLine("Runtime", selectedRuntime?.label ?? "Not selected")
                summaryLine("Downloads", model.downloadsPath)
                summaryLine("WireGuard file", model.wgConfPath)
                summaryLine("VPN mode", model.vpnMode.title)
                summaryLine("qBittorrent login", model.qbtPassword.isEmpty ? "Temporary password (manual)" : "Username: admin (custom password)")
            }
            .padding(12)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color(nsColor: .controlBackgroundColor))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
            )

            if !controller.liveLogLines.isEmpty {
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
            }
        }
    }

    private func summaryLine(_ key: String, _ val: String) -> some View {
        HStack {
            Text(key)
                .font(.callout)
                .foregroundStyle(.secondary)
                .frame(width: 120, alignment: .leading)
            Text(val)
                .font(.callout)
                .lineLimit(1)
                .truncationMode(.middle)
            Spacer()
        }
    }

    private func runFinalSetup() async {
        guard let runtime = selectedRuntime else { return }
        _ = await controller.runSetup(
            runtime: runtime,
            downloadsPath: model.downloadsPath,
            wgConfPath: model.wgConfPath,
            vpnMode: model.vpnMode,
            qbtPassword: model.qbtPassword,
            force: controller.status.configured.env || controller.status.configured.wireguardKey
        )
    }
}
