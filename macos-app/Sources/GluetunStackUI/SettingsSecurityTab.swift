import AppKit
import GluetunStackCore
import SwiftUI

struct SettingsSecurityTab: View {
    var controller: AppController
    @Bindable var model: SettingsViewModel

    private var stackIsRunning: Bool {
        controller.status.state.isActiveOrTransitioning
    }

    var body: some View {
        Form {
            Section("Proton WireGuard Private Key") {
                HStack {
                    Image(
                        systemName: controller.status.configured.wireguardKey
                            ? "checkmark.circle.fill"
                            : "exclamationmark.triangle.fill"
                    )
                    .foregroundStyle(
                        controller.status.configured.wireguardKey ? Color.green : Color.orange
                    )
                    VStack(alignment: .leading, spacing: 2) {
                        Text(
                            controller.status.configured.wireguardKey
                                ? "Private Key Installed"
                                : "Private Key Missing"
                        )
                        .font(.callout.weight(.medium))
                        Text("Stored privately in your state directory; never logged or committed.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("Replace from .conf…") {
                        let panel = NSOpenPanel()
                        panel.canChooseFiles = true
                        panel.canChooseDirectories = false
                        panel.allowsMultipleSelection = false
                        if panel.runModal() == .OK, let url = panel.url {
                            Task {
                                model.lastWgPreflight = await controller.inspectWireguardConf(
                                    confPath: url.path,
                                    vpnMode: controller.status.config.vpnMode
                                )
                                if await controller.replaceWireguardKey(confPath: url.path) {
                                    model.keySavedMessage = "WireGuard key replaced. Delete the downloaded .conf after verifying startup."
                                }
                            }
                        }
                    }
                    .disabled(stackIsRunning || !controller.canMutateStack)
                }

                if let preflight = model.lastWgPreflight {
                    ForEach(preflight.warnings) { warn in
                        Text("\(warn.severity == "warn" ? "Warning" : "Note"): \(warn.message)")
                            .font(.caption)
                            .foregroundStyle(warn.severity == "warn" ? Color.orange : Color.secondary)
                    }
                }

                if let msg = model.keySavedMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                }
            }

            Section("qBittorrent Web UI Password (Username: admin)") {
                Text("Updates both qBittorrent's PBKDF2 config hash and the local mode-600 Transfer HUD password secret.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                LabeledContent("New password") {
                    SecureField("", text: $model.newPassword, prompt: Text("Enter new password"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 265)
                        .disabled(stackIsRunning || !controller.canMutateStack)
                }
                LabeledContent("Confirm password") {
                    SecureField("", text: $model.confirmPassword, prompt: Text("Re-enter password"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 265)
                        .disabled(stackIsRunning || !controller.canMutateStack)
                }
                HStack {
                    if let msg = model.passwordSavedMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.green)
                    } else if !model.newPassword.isEmpty && model.newPassword != model.confirmPassword {
                        Text("Passwords do not match.")
                            .font(.caption)
                            .foregroundStyle(.red)
                    }
                    Spacer()
                    Button("Update Password") {
                        Task {
                            if await controller.updateQbtPassword(model.newPassword) {
                                model.newPassword = ""
                                model.confirmPassword = ""
                                model.passwordSavedMessage = "Password saved for user admin."
                            }
                        }
                    }
                    .disabled(
                        stackIsRunning
                            || !controller.canMutateStack
                            || model.newPassword.isEmpty
                            || model.newPassword != model.confirmPassword
                    )
                }
            }

            Section("Shared VPN Proxy Credentials") {
                HStack {
                    Image(
                        systemName: controller.status.proxy.credentialsConfigured
                            ? "checkmark.circle.fill"
                            : "circle.dashed"
                    )
                    .foregroundStyle(
                        controller.status.proxy.credentialsConfigured ? Color.green : Color.secondary
                    )
                    VStack(alignment: .leading, spacing: 2) {
                        Text(
                            controller.status.proxy.credentialsConfigured
                                ? "Proxy Credentials Installed"
                                : "Proxy Credentials Not Generated Yet"
                        )
                        .font(.callout.weight(.medium))
                        Text("Separate mode-600 client and upstream secrets under secrets/; rotated credentials take effect on next start.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("Rotate Credentials") {
                        Task {
                            if await controller.rotateProxyCredentials() {
                                model.proxyRotateMessage = "Rotated shared VPN proxy credentials."
                            }
                        }
                    }
                    .disabled(stackIsRunning || !controller.canMutateStack)
                }
                if let msg = model.proxyRotateMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                }
            }

            Section("Enforced Protections") {
                DisclosureGroup(
                    "Hardened defaults locked for leak protection",
                    isExpanded: $model.showEnforcedProtections
                ) {
                    VStack(alignment: .leading, spacing: 5) {
                        protectionRow("Kill switch & firewall", "Enabled inside Gluetun; outbound DNS and non-VPN egress blocked")
                        protectionRow("Namespace isolation", "qBittorrent shares Gluetun's netns; vpn-proxy stays outside Gluetun's netns")
                        protectionRow("Loopback bindings", "Web UI on 127.0.0.1:8080; optional proxy guard on 127.0.0.1:<port> with auth & SSRF blocks")
                        protectionRow("Control server", "Namespace loopback only; deny-all policy (401 on all routes)")
                        protectionRow("DNS & IPv6", "DNS-over-TLS with rebinding protection; IPv6 disabled; restart: \"no\"")
                        protectionRow(
                            "Tracker mode (\(controller.status.trackerMode.shortTitle))",
                            controller.status.trackerMode.enforcedSummary
                        )
                    }
                    .padding(.vertical, 4)
                }
            }
        }
        .formStyle(.grouped)
    }

    private func protectionRow(_ title: String, _ detail: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "checkmark.shield.fill")
                .font(.caption)
                .foregroundStyle(.green)
                .accessibilityHidden(true)
            Text(title)
                .font(.caption.weight(.medium))
                .frame(width: 140, alignment: .leading)
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer(minLength: 0)
        }
    }
}
