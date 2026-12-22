import GluetunStackCore
import SwiftUI

/// Rarely changed stack settings: container time zone, leak-check endpoints,
/// startup, safety-monitor timing and GeoIP. Edits stay local until the
/// pane's single Save; diagnostics and GeoIP refresh are immediate actions.
struct SettingsAdvancedTab: View {
    @Bindable var controller: AppController
    @Bindable var model: SettingsViewModel
    @State private var showResetConfirmation = false
    @Environment(\.openWindow) private var openWindow

    private var stackIsRunning: Bool {
        controller.status.mayHaveRunningContainers
    }

    var body: some View {
        let draft = AdvancedPaneDraft(controller: controller, model: model)
        let geoip = controller.configSnapshot?.geoip

        return VStack(spacing: 0) {
            Form {
                timeZoneSection

                Section("Leak Checks") {
                    LabeledContent {
                        let command = StackCommand.testKillSwitch(controller) {
                            openWindow(id: KillSwitchTestView.windowID)
                        }
                        Button(command.title, action: command.perform)
                            .disabled(!command.isEnabled)
                            .help(command.isEnabled ? "Opens the test" : "Start the VPN first")
                    } label: {
                        SettingLabel(
                            "Kill Switch",
                            detail: "Lets an independent container try to get past the VPN tunnel."
                        )
                    }
                    LabeledContent("VPN IP Check URL") {
                        urlField($model.ipCheckUrl, prompt: "https://api.ipify.org")
                    }
                    LabeledContent("Mac & VM IP Check URL") {
                        urlField($model.hostIpCheckUrl, prompt: "Same as the VPN URL")
                    }
                    secondsRow("Listener Recheck Delay", binding: $model.listenRecheckSeconds, defaultSeconds: 2)
                    Toggle(isOn: $model.showHostIPsInManualChecks) {
                        SettingLabel(
                            "Show Full IP Addresses When You Verify",
                            detail: "Only for checks you start with Verify Connection. Background checks always hide your Mac’s and the VM’s IPs and record only the VPN exit IP."
                        )
                    }
                }

                Section("Startup Checks") {
                    LabeledContent {
                        HStack(spacing: 6) {
                            numberField($model.qbtUnforwardedPort, prompt: "6881")
                            unitText("")
                        }
                    } label: {
                        SettingLabel("qBittorrent Listening Port", detail: "Used when port forwarding is off.")
                    }
                    secondsRow("Startup Timeout", binding: $model.startupTimeoutSeconds, defaultSeconds: 180)
                }

                Section {
                    secondsRow("Local Status Poll", binding: $model.monitorTickSeconds, defaultSeconds: 20)
                    secondsRow("Minimum Time Between Live Checks", binding: $model.monitorMinCheckIntervalSeconds, defaultSeconds: 60)
                    secondsRow("Recovery Time Before Shutdown", binding: $model.monitorUnhealthyGraceSeconds, defaultSeconds: 180)
                    secondsRow("Scheduled Live Check Every", binding: $model.monitorBackstopSeconds, defaultSeconds: 86_400)
                    secondsRow("Random Delay for Scheduled Check", binding: $model.monitorBackstopJitterSeconds, defaultSeconds: 1_800)
                    LabeledContent("Alert After Inconclusive Checks") {
                        HStack(spacing: 6) {
                            numberField($model.monitorMaxConsecutiveUnknown, prompt: "4")
                            unitText("in a row (default 4)")
                        }
                    }

                    DisclosureGroup("Alert Command", isExpanded: $model.showAlertCommandSection) {
                        VStack(alignment: .leading, spacing: 6) {
                            TextField(
                                "",
                                text: $model.monitorAlertCommand,
                                prompt: Text(verbatim: "Optional shell command")
                            )
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.leading)
                            .font(.callout.monospaced())
                            Text("Runs on your Mac whenever the monitor records an alert or a leak shutdown. Leave it empty to rely on notifications and the monitor log.")
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                        }
                        .padding(.top, 4)
                    }
                } header: {
                    Text("Safety Monitor")
                } footer: {
                    SettingsFooter {
                        Text("A degraded or not-ready stack gets the recovery time before shutdown. Inconclusive results only raise an alert; on their own they never stop the stack. Set the scheduled check to 0 to turn it off.")
                    }
                }

                Section("GeoIP Database") {
                    LabeledContent {
                        Button {
                            Task {
                                if await controller.refreshGeoIP() {
                                    model.advancedFeedback = SettingsFeedback("GeoIP database refreshed.")
                                }
                            }
                        } label: {
                            Label("Refresh Now", systemImage: "arrow.clockwise")
                        }
                        .disabled(controller.busyOperation != nil)
                    } label: {
                        SettingLabel(
                            Self.geoipStatusTitle(geoip),
                            detail: "The offline DB-IP City Lite database names exit countries and cities without a network lookup."
                        )
                    }
                    LabeledContent("Refresh When Older Than") {
                        HStack(spacing: 6) {
                            numberField($model.geoipMaxAgeDays, prompt: "35")
                            unitText("days (default 35)")
                        }
                    }
                }

                diagnosticsSection
            }
            .formStyle(.grouped)

            SettingsSaveBar(
                feedback: model.advancedFeedback ?? draft.pendingFeedback(stackIsRunning: stackIsRunning),
                isDirty: draft.isDirty,
                canSave: controller.canMutateStack,
                onRevert: {
                    model.syncAdvancedFromController(controller)
                    model.advancedFeedback = nil
                },
                onSave: { save(draft) }
            ) {
                Button("Reset to Defaults…") {
                    showResetConfirmation = true
                }
                .disabled(!controller.canMutateStack)
            }
        }
        .onChange(of: draft.isDirty) { _, dirty in
            if dirty {
                model.advancedFeedback = nil
            }
        }
        .confirmationDialog(
            "Reset Advanced Settings to Defaults?",
            isPresented: $showResetConfirmation,
            titleVisibility: .visible
        ) {
            Button("Reset") {
                Task {
                    if await controller.resetConfig(StackConfigKey.advancedResetKeys) {
                        model.syncAdvancedFromController(controller)
                        model.advancedFeedback = SettingsFeedback("Leak check, startup, monitor and GeoIP settings reset to defaults.")
                    }
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Leak checks, startup, safety monitor and GeoIP settings return to their defaults. The time zone stays as it is.")
        }
    }

    // MARK: - Sections

    private var timeZoneSection: some View {
        let localTz = controller.configSnapshot?.localTz ?? TimeZone.current.identifier
        let current = model.timezone.trimmingCharacters(in: .whitespaces)

        return Section {
            LabeledContent("Container Time Zone") {
                Menu {
                    Button("Use This Mac’s Time Zone (\(localTz))") {
                        model.timezone = localTz
                    }
                    Divider()
                    ForEach(TimeZoneCatalog.regions(), id: \.name) { region in
                        Menu(region.name) {
                            ForEach(region.identifiers, id: \.self) { identifier in
                                Button(TimeZoneCatalog.placeName(for: identifier)) {
                                    model.timezone = identifier
                                }
                            }
                        }
                    }
                } label: {
                    Text(current.isEmpty ? localTz : current)
                }
                .fixedSize()
                .disabled(!controller.canMutateStack)
            }
        } header: {
            Text("Time Zone")
        } footer: {
            SettingsFooter {
                Text("Used by the containers, including qBittorrent’s Turtle Mode schedule. This Mac uses \(localTz).")
            }
        }
    }

    private var diagnosticsSection: some View {
        Section {
            Toggle(isOn: $model.diagnosticsIncludeCheck) {
                SettingLabel(
                    "Include a Live Connection Check",
                    detail: "While the VPN runs, adds a redacted connection check. Your Mac’s and the VM’s IPs stay hidden."
                )
            }
            HStack(spacing: 10) {
                if controller.busyOperation == .exportingDiagnostics {
                    ProgressView()
                        .controlSize(.small)
                    Text("Collecting…")
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
                } else if let message = model.diagnosticsMessage {
                    SettingsFeedbackLabel(message)
                }
                Spacer()
                Button {
                    model.diagnosticsMessage = nil
                    Task {
                        if await controller.copyDiagnosticsToClipboard(
                            includeCheck: model.diagnosticsIncludeCheck
                        ) {
                            model.diagnosticsMessage = "Redacted report copied."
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
                        model.diagnosticsMessage = "Redacted report saved."
                    }
                } label: {
                    Label("Export Report…", systemImage: "square.and.arrow.up")
                }
                .disabled(controller.busyOperation != nil)
            }
        } header: {
            Text("Troubleshooting")
        } footer: {
            SettingsFooter {
                Text("Secrets, passwords, cookies, tokens, custom check URLs, private paths and public IPs are removed automatically.")
            }
        }
    }

    // MARK: - Fields

    private func urlField(_ text: Binding<String>, prompt: String) -> some View {
        TextField("", text: text, prompt: Text(verbatim: prompt))
            .labelsHidden()
            .textFieldStyle(.roundedBorder)
            .multilineTextAlignment(.leading)
            .frame(width: 265)
    }

    private func numberField(_ text: Binding<String>, prompt: String) -> some View {
        TextField("", text: text, prompt: Text(verbatim: prompt))
            .labelsHidden()
            .textFieldStyle(.roundedBorder)
            .multilineTextAlignment(.trailing)
            .monospacedDigit()
            .frame(width: 84)
    }

    /// Seconds stay the unit the backend stores; the row restates long values
    /// in hours or minutes ("86400" reads "24 hours").
    private func secondsRow(_ label: String, binding: Binding<String>, defaultSeconds: Int) -> some View {
        let seconds = Int(binding.wrappedValue.trimmingCharacters(in: .whitespaces)) ?? 0
        let restated = seconds >= 60 ? DurationText.humanized(seconds: seconds) : nil
        let defaultText = DurationText.humanized(seconds: defaultSeconds) ?? "\(defaultSeconds) seconds"

        return LabeledContent(label) {
            HStack(spacing: 6) {
                numberField(binding, prompt: String(defaultSeconds))
                unitText(restated.map { "seconds (\($0))" } ?? "seconds")
            }
        }
        .help("Default: \(defaultSeconds) seconds (\(defaultText)).")
    }

    /// The unit after a number field. A shared minimum width keeps the fields
    /// in one column, however long each unit reads.
    private func unitText(_ text: String) -> some View {
        Text(text)
            .foregroundStyle(Color.supportingText)
            .monospacedDigit()
            .frame(minWidth: 140, alignment: .leading)
    }

    // MARK: - Commit

    private func save(_ draft: AdvancedPaneDraft) {
        let update = draft.configUpdate()
        let capturedShowHostIPs = model.showHostIPsInManualChecks
        let capturedAlertCommand = draft.newMonitorAlertCommand
        model.advancedFeedback = nil
        Task {
            if update.isEmpty && capturedAlertCommand == nil {
                if draft.showHostIPsChanged {
                    controller.showHostIPsInManualChecks = capturedShowHostIPs
                }
                model.advancedFeedback = SettingsFeedback("Advanced settings saved.")
                return
            }
            var requiresRestart = false
            if !update.isEmpty {
                guard let res = await controller.updateConfig(update) else { return }
                requiresRestart = res.requiresRestart
            }
            if let alertCmd = capturedAlertCommand {
                guard await controller.saveMonitorAlertCommand(alertCmd) else { return }
                requiresRestart = true
            }
            if draft.showHostIPsChanged {
                controller.showHostIPsInManualChecks = capturedShowHostIPs
            }
            model.syncAdvancedFromController(controller)
            model.advancedFeedback = (requiresRestart && stackIsRunning)
                ? SettingsFeedback("Saved. Restart the VPN to apply.", kind: .info)
                : SettingsFeedback("Advanced settings saved.")
        }
    }

    static func geoipStatusTitle(_ geoip: GeoIPStatus?) -> String {
        guard let geoip, geoip.exists else { return "Not Downloaded Yet" }
        let age = geoip.ageDays.map { "\($0) \($0 == 1 ? "day" : "days") old" } ?? "installed"
        return geoip.fresh ? "Up to Date (\(age))" : "Refresh Recommended (\(age))"
    }
}

/// The Advanced pane's unsaved edits compared with the saved configuration.
struct AdvancedPaneDraft {
    /// Each field with the default the view model falls back to when syncing,
    /// so an untouched field never counts as a change.
    @MainActor
    static let fields: [(key: StackConfigKey, value: KeyPath<SettingsViewModel, String>, fallback: String)] = [
        (.ipCheckUrl, \.ipCheckUrl, "https://api.ipify.org"),
        (.hostIpCheckUrl, \.hostIpCheckUrl, ""),
        (.listenRecheckSeconds, \.listenRecheckSeconds, "2"),
        (.qbtUnforwardedPort, \.qbtUnforwardedPort, "6881"),
        (.startupTimeoutSeconds, \.startupTimeoutSeconds, "180"),
        (.geoipDbMaxAgeDays, \.geoipMaxAgeDays, "35"),
        (.monitorTickSeconds, \.monitorTickSeconds, "20"),
        (.monitorMinCheckIntervalSeconds, \.monitorMinCheckIntervalSeconds, "60"),
        (.monitorUnhealthyGraceSeconds, \.monitorUnhealthyGraceSeconds, "180"),
        (.monitorBackstopSeconds, \.monitorBackstopSeconds, "86400"),
        (.monitorBackstopJitterSeconds, \.monitorBackstopJitterSeconds, "1800"),
        (.monitorMaxConsecutiveUnknown, \.monitorMaxConsecutiveUnknown, "4"),
    ]

    let changedValues: [(StackConfigKey, String)]
    let monitorAlertCommand: String
    let monitorAlertCommandChanged: Bool
    let timezone: String
    let timezoneChanged: Bool
    let showHostIPsChanged: Bool

    /// Non-empty `MONITOR_ALERT_COMMAND` travels on stdin so embedded tokens never enter `argv`.
    var newMonitorAlertCommand: String? {
        monitorAlertCommandChanged && !monitorAlertCommand.isEmpty ? monitorAlertCommand : nil
    }

    @MainActor
    init(controller: AppController, model: SettingsViewModel) {
        let snap = controller.configSnapshot
        var changed: [(StackConfigKey, String)] = []
        for field in Self.fields {
            let edited = model[keyPath: field.value].trimmingCharacters(in: .whitespaces)
            let saved = snap?.value(for: field.key, fallback: field.fallback) ?? field.fallback
            if edited != saved {
                changed.append((field.key, edited))
            }
        }
        changedValues = changed

        let editedAlert = model.monitorAlertCommand.trimmingCharacters(in: .whitespaces)
        let savedAlert = snap?.value(for: .monitorAlertCommand, fallback: "") ?? ""
        monitorAlertCommand = editedAlert
        monitorAlertCommandChanged = editedAlert != savedAlert

        // Same fallbacks as SettingsViewModel's sync: an unset TZ shows this
        // Mac's zone, which must not count as an edit.
        let savedTz = snap.map { $0.value(for: .timezone, fallback: $0.localTz) }
            ?? controller.status.config.tz
            ?? TimeZone.current.identifier
        timezone = model.timezone.trimmingCharacters(in: .whitespaces)
        timezoneChanged = !timezone.isEmpty && timezone != savedTz
        showHostIPsChanged = model.showHostIPsInManualChecks != controller.showHostIPsInManualChecks
    }

    var isDirty: Bool {
        !changedValues.isEmpty || monitorAlertCommandChanged || timezoneChanged || showHostIPsChanged
    }

    func pendingFeedback(stackIsRunning: Bool) -> SettingsFeedback? {
        guard isDirty, stackIsRunning,
              !changedValues.isEmpty || monitorAlertCommandChanged || timezoneChanged else { return nil }
        return SettingsFeedback("Saved changes apply after a VPN restart.", kind: .info)
    }

    func configUpdate() -> StackConfigUpdate {
        var update = StackConfigUpdate(changedValues)
        if monitorAlertCommandChanged && monitorAlertCommand.isEmpty {
            update.set(.monitorAlertCommand, "")
        }
        if timezoneChanged {
            update.set(.timezone, timezone)
        }
        return update
    }
}
