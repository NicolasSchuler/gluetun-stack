import GluetunStackCore
import SwiftUI

struct SettingsAdvancedTab: View {
    @Bindable var controller: AppController
    @Bindable var model: SettingsViewModel

    private var stackIsRunning: Bool {
        controller.status.state.isActiveOrTransitioning
    }

    var body: some View {
        let geoip = controller.configSnapshot?.geoip

        return VStack(spacing: 0) {
            Form {
                Section("IP & Leak Verification") {
                    LabeledContent("VPN IP Check URL") {
                        TextField(
                            "",
                            text: $model.ipCheckUrl,
                            prompt: Text(verbatim: "https://api.ipify.org")
                        )
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 265)
                    }
                    LabeledContent("Host IP Check URL") {
                        TextField(
                            "",
                            text: $model.hostIpCheckUrl,
                            prompt: Text(verbatim: "Same as VPN URL (optional)")
                        )
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 265)
                    }
                    numericRow("Listen Recheck Delay", binding: $model.listenRecheckSeconds, unit: "seconds (default 2)")
                    Toggle(isOn: $controller.showHostIPsInManualChecks) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Show Full IP Addresses in Manual Checks")
                            Text("Passes SHOW_IPS=1 only when you click Verify Now in this app. Background monitor checks hide host and VM IPs and record only the VPN exit IP.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }

                Section("Startup & Non-Forwarded Port") {
                    numericRow("Unforwarded Listen Port", binding: $model.qbtUnforwardedPort, unit: "Standard / Secure Core")
                    numericRow("Startup Timeout", binding: $model.startupTimeoutSeconds, unit: "seconds (default 180)")
                }

                Section("Safety Monitor Tuning") {
                    numericRow("Polling Tick", binding: $model.monitorTickSeconds, unit: "seconds (default 20)")
                    numericRow("Min Check Cooldown", binding: $model.monitorMinCheckIntervalSeconds, unit: "seconds (default 60)")
                    numericRow("Unhealthy Grace Period", binding: $model.monitorUnhealthyGraceSeconds, unit: "seconds (default 180)")
                    numericRow("Backstop Full Check", binding: $model.monitorBackstopSeconds, unit: "seconds (default 86400)")
                    numericRow("Backstop Jitter", binding: $model.monitorBackstopJitterSeconds, unit: "seconds (default 1800)")
                    numericRow("Max Consecutive Unknowns", binding: $model.monitorMaxConsecutiveUnknown, unit: "checks (default 4)")

                    DisclosureGroup(
                        "Alert Command Hook (Power Users)",
                        isExpanded: $model.showAlertCommandSection
                    ) {
                        VStack(alignment: .leading, spacing: 6) {
                            TextField(
                                "",
                                text: $model.monitorAlertCommand,
                                prompt: Text(verbatim: "Optional shell command on alert")
                            )
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.leading)
                            .font(.callout.monospaced())
                            Text("Runs on your Mac whenever the safety monitor records an alert or leak shutdown. Leave blank to use native notifications and monitor.log.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        .padding(.top, 4)
                    }
                }

                Section("GeoIP Database") {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(geoipStatusTitle(geoip))
                                .font(.callout.weight(.medium))
                            Text("Offline DB-IP City Lite database used to label exit countries and cities locally.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button {
                            Task {
                                if await controller.refreshGeoIP() {
                                    model.advancedSavedMessage = "GeoIP database refreshed."
                                }
                            }
                        } label: {
                            Label("Refresh Now", systemImage: "arrow.clockwise")
                        }
                        .disabled(controller.busyOperation != nil)
                    }
                    numericRow("Max Database Age", binding: $model.geoipMaxAgeDays, unit: "days (default 35)")
                }

                Section("Troubleshooting & Diagnostics") {
                    Toggle(isOn: $model.diagnosticsIncludeCheck) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Include Live Verification Check")
                            Text("When the VPN is running, appends a redacted check-connection.sh summary (always hides host and VM IPs).")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Secrets, passwords, cookies, tokens, custom echo URLs, private paths, and public IPs are redacted automatically.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        HStack(spacing: 10) {
                            if controller.busyOperation == .exportingDiagnostics {
                                ProgressView()
                                    .controlSize(.small)
                                Text("Collecting…")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button {
                                model.diagnosticsMessage = nil
                                Task {
                                    if await controller.copyDiagnosticsToClipboard(
                                        includeCheck: model.diagnosticsIncludeCheck
                                    ) {
                                        model.diagnosticsMessage = "Redacted diagnostics copied to clipboard."
                                    }
                                }
                            } label: {
                                Label("Copy Report", systemImage: "doc.on.doc")
                            }
                            .disabled(controller.busyOperation != nil)
                            Button {
                                model.diagnosticsMessage = nil
                                DiagnosticsExportHelper.presentSavePanel(
                                    controller: controller,
                                    includeCheck: model.diagnosticsIncludeCheck
                                ) { _ in
                                    model.diagnosticsMessage = "Saved redacted diagnostics."
                                }
                            } label: {
                                Label("Export Report…", systemImage: "square.and.arrow.up")
                            }
                            .disabled(controller.busyOperation != nil)
                        }
                    }
                    if let msg = model.diagnosticsMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.green)
                    }
                }
            }
            .formStyle(.grouped)

            Divider()

            HStack(spacing: 10) {
                Button {
                    Task {
                        if await controller.resetConfig(StackConfigKey.advancedResetKeys) {
                            model.syncFromController(controller, force: true)
                            model.advancedSavedMessage = "Advanced settings reset to defaults."
                        }
                    }
                } label: {
                    Label("Reset Advanced to Defaults", systemImage: "arrow.counterclockwise")
                }
                .disabled(!controller.canMutateStack)

                if let msg = model.advancedSavedMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                        .lineLimit(1)
                }

                Spacer()

                Button("Save Advanced") {
                    Task { await saveAdvancedSettings() }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!controller.canMutateStack)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            .background(Color(nsColor: .windowBackgroundColor))
        }
    }

    private func numericRow(_ label: String, binding: Binding<String>, unit: String) -> some View {
        LabeledContent(label) {
            HStack(spacing: 8) {
                TextField("", text: binding)
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .multilineTextAlignment(.trailing)
                    .monospacedDigit()
                    .frame(width: 84)
                Text(unit)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(width: 173, alignment: .leading)
            }
        }
    }

    private func geoipStatusTitle(_ geoip: GeoIPStatus?) -> String {
        guard let geoip, geoip.exists else { return "Not downloaded yet" }
        let age = geoip.ageDays.map { "\($0) \($0 == 1 ? "day" : "days") old" } ?? "installed"
        return geoip.fresh ? "Up to date (\(age))" : "Refresh recommended (\(age))"
    }

    private func saveAdvancedSettings() async {
        let pairs: [(StackConfigKey, String)] = [
            (.ipCheckUrl, model.ipCheckUrl),
            (.hostIpCheckUrl, model.hostIpCheckUrl),
            (.listenRecheckSeconds, model.listenRecheckSeconds),
            (.qbtUnforwardedPort, model.qbtUnforwardedPort),
            (.startupTimeoutSeconds, model.startupTimeoutSeconds),
            (.geoipDbMaxAgeDays, model.geoipMaxAgeDays),
            (.monitorTickSeconds, model.monitorTickSeconds),
            (.monitorMinCheckIntervalSeconds, model.monitorMinCheckIntervalSeconds),
            (.monitorUnhealthyGraceSeconds, model.monitorUnhealthyGraceSeconds),
            (.monitorBackstopSeconds, model.monitorBackstopSeconds),
            (.monitorBackstopJitterSeconds, model.monitorBackstopJitterSeconds),
            (.monitorMaxConsecutiveUnknown, model.monitorMaxConsecutiveUnknown),
            (.monitorAlertCommand, model.monitorAlertCommand),
        ]

        var update = StackConfigUpdate()
        for (key, rawVal) in pairs {
            let trimmed = rawVal.trimmingCharacters(in: .whitespaces)
            let current = controller.configSnapshot?.value(for: key) ?? ""
            if trimmed != current {
                update.set(key, trimmed)
            }
        }
        guard !update.isEmpty else {
            model.advancedSavedMessage = "No changes to save."
            return
        }
        if let res = await controller.updateConfig(update) {
            model.advancedSavedMessage = (res.requiresRestart && stackIsRunning)
                ? "Saved — restart VPN to apply."
                : "Advanced settings saved."
        }
    }
}
