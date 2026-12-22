import AppKit
import GluetunStackCore
import SwiftUI

struct SettingsSecurityTab: View {
    var controller: AppController
    @Bindable var model: SettingsViewModel

    private var stackIsRunning: Bool {
        controller.status.mayHaveRunningContainers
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
                        Text("Saved in the data folder, readable only by your user account and never logged.")
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                    }
                    Spacer()
                    Button("Replace from .conf…") {
                        let panel = NSOpenPanel()
                        panel.canChooseFiles = true
                        panel.canChooseDirectories = false
                        panel.allowsMultipleSelection = false
                        if panel.runModal() == .OK, let url = panel.url {
                            model.keySavedMessage = nil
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

                if controller.status.wireguardKeyNeedsRenewal, let age = controller.status.wireguardKeyAgeDays {
                    SettingsFeedbackLabel(
                        "This key is \(age) days old, and Proton configurations last a year. Extend yours at account.protonvpn.com, or replace it here.",
                        kind: .warning
                    )
                }

                if let preflight = model.lastWgPreflight {
                    ForEach(preflight.warnings) { warn in
                        SettingsFeedbackLabel(
                            WireGuardWarningText.message(for: warn, whereToChangeMode: "in the VPN pane"),
                            kind: warn.severity == "warn" ? .warning : .info
                        )
                    }
                }

                if let msg = model.keySavedMessage {
                    SettingsFeedbackLabel(msg)
                }
            }

            Section {
                LabeledContent("Username") {
                    Text(verbatim: "admin")
                        .textSelection(.enabled)
                }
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
                        SettingsFeedbackLabel(msg)
                    } else if !model.newPassword.isEmpty && model.newPassword != model.confirmPassword {
                        SettingsFeedbackLabel("Passwords don’t match.", kind: .failure)
                    }
                    Spacer()
                    Button("Change Password") {
                        model.passwordSavedMessage = nil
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
            } header: {
                Text("qBittorrent Web UI Password")
            } footer: {
                SettingsFooter {
                    Text("Changes qBittorrent’s password, stored as a salted hash, and the copy this app uses to show your transfers, kept in a file only your user account can read.")
                        .help("qBittorrent keeps a PBKDF2 hash; the app’s copy is a mode-600 secret file.")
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
                        Text("Two separate passwords, one for apps on this Mac and one between the proxy and the VPN, each in a file only your user account can read. New credentials apply on the next start.")
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                    }
                    Spacer()
                    Button("Rotate Credentials") {
                        model.proxyRotateMessage = nil
                        Task {
                            if await controller.rotateProxyCredentials() {
                                model.proxyRotateMessage = "Rotated shared VPN proxy credentials."
                            }
                        }
                    }
                    .disabled(stackIsRunning || !controller.canMutateStack)
                }
                if let msg = model.proxyRotateMessage {
                    SettingsFeedbackLabel(msg)
                }
            }

            Section("Enforced Protections") {
                DisclosureGroup(
                    "Hardened defaults locked for leak protection",
                    isExpanded: $model.showEnforcedProtections
                ) {
                    VStack(alignment: .leading, spacing: 5) {
                        protectionRow("Kill switch & firewall", "Inside Gluetun, traffic that doesn’t use the VPN, including plain DNS, is blocked.")
                        protectionRow("Network isolation", "qBittorrent reaches the network only through the VPN container. The shared proxy stays outside that container’s network.")
                        protectionRow("This Mac only", "The Web UI (127.0.0.1:8080) and the optional proxy accept connections only from this Mac. The proxy needs a password and refuses requests to private networks.")
                        protectionRow("Gluetun control server", "Reachable only inside the VPN container, and it refuses every request.")
                        protectionRow("DNS, IPv6 & restarts", "Encrypted DNS with rebinding protection. IPv6 is off. Containers never restart on their own.")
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
                .font(.subheadline)
                .foregroundStyle(.green)
                .accessibilityHidden(true)
            Text(title)
                .font(.subheadline.weight(.medium))
                .frame(width: 140, alignment: .leading)
            Text(detail)
                .font(.subheadline)
                .foregroundStyle(Color.supportingText)
            Spacer(minLength: 0)
        }
    }
}
