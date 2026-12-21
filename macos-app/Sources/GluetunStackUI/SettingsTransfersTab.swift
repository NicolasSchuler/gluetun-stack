import AppKit
import GluetunStackCore
import SwiftUI

/// Torrent settings: folders, adding, tracker mode, qBittorrent's live limits
/// and what happens when a download finishes. Edits stay local until the
/// pane's single Save. Switching tracker mode and testing hooks are actions
/// with their own confirmation or result.
struct SettingsTransfersTab: View {
    var controller: AppController
    @Bindable var torrents: TorrentManager
    @Bindable var model: SettingsViewModel

    private var stackIsRunning: Bool {
        controller.status.state.isActiveOrTransitioning
    }

    private var qbtLiveReady: Bool {
        controller.status.isVerifiedForTorrents && torrents.authState == .authenticated
    }

    private var foldersLocked: Bool {
        stackIsRunning && (controller.configSnapshot?.requiresStop(for: .downloadsPath)
            ?? StackConfigKey.downloadsPath.fallbackRequiresStop)
    }

    var body: some View {
        let draft = TransfersPaneDraft(controller: controller, torrents: torrents, model: model)

        return VStack(spacing: 0) {
            if controller.status.profile == .vpnOnly {
                NoticeBanner(
                    symbol: "info.circle.fill",
                    tint: StatusPalette.inProgress,
                    title: "qBittorrent Is Off in the VPN Only Profile",
                    message: "Switch to the Full profile in the VPN pane to download torrents.",
                    actionTitle: "Show VPN Settings",
                    onAction: { model.selectedTab = .vpn }
                )
                .padding(.horizontal, 20)
                .padding(.top, 12)
            }

            Form {
                foldersSection
                addingSection
                if !qbtLiveReady && controller.status.profile == .full {
                    Section {
                        SettingsFeedbackLabel(
                            "Start the VPN to edit speed, seeding and queueing limits. qBittorrent applies them live; its config file is never edited while it's stopped.",
                            kind: .info
                        )
                    }
                }
                speedSection
                seedingSection
                queueingSection
                completionSection
            }
            .formStyle(.grouped)

            SettingsSaveBar(
                feedback: model.transfersFeedback ?? draft.pendingFeedback(foldersLocked: foldersLocked),
                isDirty: draft.isDirty,
                canSave: draft.canSave(
                    canMutate: controller.canMutateStack,
                    foldersLocked: foldersLocked,
                    qbtLiveReady: qbtLiveReady
                ),
                onRevert: revert,
                onSave: { requestSave(draft) }
            )
        }
        .onChange(of: draft.isDirty) { _, dirty in
            if dirty {
                model.transfersFeedback = nil
            }
        }
        .confirmationDialog(
            "Automatically Delete Files When Share Limits Are Reached?",
            isPresented: $model.showDestructiveGlobalShareConfirm,
            titleVisibility: .visible
        ) {
            Button("Save and Delete Files Automatically", role: .destructive) {
                performSave(draft)
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("When a torrent reaches its ratio or seeding-time limit, qBittorrent will remove it and permanently erase its downloaded files.")
        }
        .sheet(isPresented: $model.showTrackerModeConfirmation) {
            trackerModeConfirmation
        }
    }

    // MARK: - Folders & Adding

    private var foldersSection: some View {
        let savedWatchPath = controller.configSnapshot?.value(for: .torrentWatchPath)
            ?? controller.status.config.torrentWatchPath ?? ""

        return Section {
            LabeledContent("Downloads") {
                folderField(text: $model.downloadsPath, prompt: "/Users/you/Torrents")
            }
            LabeledContent("Watch Folder") {
                folderField(text: $model.torrentWatchPath, prompt: "Optional")
            }
            if !savedWatchPath.isEmpty && !model.torrentWatchPath.isEmpty {
                HStack {
                    Spacer()
                    Button("Stop Watching a Folder") {
                        model.torrentWatchPath = ""
                    }
                    .buttonStyle(.link)
                    .disabled(foldersLocked || !controller.canMutateStack)
                }
            }
        } header: {
            Text("Folders")
        } footer: {
            SettingsFooter {
                Text("Keep folders inside your home folder so the container VM can reach them. qBittorrent adds .torrent files dropped into the watch folder, then deletes them.")
                if foldersLocked {
                    Label("Stop the VPN to change folders.", systemImage: "lock.fill")
                }
            }
        }
    }

    private static let standardFinderTags = [
        "Green", "Blue", "Purple", "Orange", "Red", "Yellow", "Gray",
    ]

    private func folderField(text: Binding<String>, prompt: String) -> some View {
        HStack(spacing: 6) {
            TextField("", text: text, prompt: Text(verbatim: prompt))
                .labelsHidden()
                .textFieldStyle(.roundedBorder)
                .multilineTextAlignment(.leading)
                .frame(width: 240)
            Button("Choose…") {
                let panel = NSOpenPanel()
                panel.canChooseFiles = false
                panel.canChooseDirectories = true
                panel.canCreateDirectories = true
                panel.allowsMultipleSelection = false
                if panel.runModal() == .OK, let url = panel.url {
                    text.wrappedValue = url.path
                }
            }
        }
        .disabled(foldersLocked || !controller.canMutateStack)
    }

    private var addingSection: some View {
        let savedTrackerMode = controller.status.trackerMode
        let otherMode: TrackerMode = savedTrackerMode == .privateTrackers ? .publicTrackers : .privateTrackers

        return Section("Adding Torrents") {
            LabeledContent {
                Button(torrents.defaultHandlerStatus.bothDefault ? "Default" : "Make Default") {
                    Task { await torrents.setAsDefaultTorrentHandler() }
                }
                .disabled(
                    !torrents.defaultHandlerStatus.isAppBundle
                        || torrents.defaultHandlerStatus.bothDefault
                )
                .help(
                    !torrents.defaultHandlerStatus.isAppBundle
                        ? "Install and run the bundled Gluetun Stack.app to register as default handler."
                        : (torrents.defaultHandlerStatus.bothDefault
                            ? "Gluetun Stack is already the default handler for magnet: links and .torrent files."
                            : "Register Gluetun Stack as the default app for magnet: links and .torrent files.")
                )
            } label: {
                SettingLabel(
                    "Default Torrent App",
                    detail: Self.defaultHandlerSubtitle(torrents.defaultHandlerStatus)
                )
            }

            Toggle(isOn: $model.skipAddConfirmation) {
                SettingLabel(
                    "Add Without Confirmation",
                    detail: "Adds magnet links and .torrent files right away while the VPN is verified."
                )
            }

            LabeledContent {
                Button(stackIsRunning ? "Switch to \(otherMode.shortTitle) & Reconnect…" : "Switch to \(otherMode.shortTitle)…") {
                    model.pendingTrackerModeSwitch = otherMode
                    model.showTrackerModeConfirmation = true
                }
                .disabled(!controller.canMutateStack || controller.status.profile == .vpnOnly)
            } label: {
                SettingLabel(
                    "Tracker Mode: \(savedTrackerMode.shortTitle)",
                    detail: savedTrackerMode == .privateTrackers
                        ? "For private trackers: DHT, PeX and automatic public trackers are off."
                        : "For public torrents: DHT, PeX and an automatically synced public tracker list are on."
                )
            }
            .help("Enforced: \(savedTrackerMode.enforcedSummary)")
        }
    }

    private var trackerModeConfirmation: some View {
        let target = model.pendingTrackerModeSwitch ?? .privateTrackers
        let loadedCount = controller.torrents.torrents.count

        return VStack(alignment: .leading, spacing: 14) {
            Text("Switch to \(target.title)?")
                .font(.headline)
            Text(Self.trackerSwitchSummary(to: target, stackIsRunning: stackIsRunning))
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            NoticeBanner(
                symbol: "exclamationmark.triangle.fill",
                tint: .orange,
                title: loadedCount > 0
                    ? "\(loadedCount) Torrent\(loadedCount == 1 ? "" : "s") Currently Loaded"
                    : "Existing Torrents",
                message: target == .privateTrackers
                    ? "Existing torrents keep their saved trackers; newly added torrents won't get public trackers."
                    : "Existing private torrents stay loaded while DHT, PeX and public tracker syncing turn back on."
            )

            HStack {
                Spacer()
                Button("Cancel") {
                    model.pendingTrackerModeSwitch = nil
                    model.showTrackerModeConfirmation = false
                }
                .keyboardShortcut(.cancelAction)
                Button(stackIsRunning ? "Switch & Reconnect" : "Switch") {
                    model.showTrackerModeConfirmation = false
                    model.pendingTrackerModeSwitch = nil
                    let wasRunning = stackIsRunning
                    Task {
                        if await controller.switchTrackerMode(to: target) {
                            model.syncTransfersFromController(controller)
                            model.transfersFeedback = SettingsFeedback(
                                wasRunning
                                    ? "Switched to \(target.title) and verified the VPN."
                                    : "Switched to \(target.title)."
                            )
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 440)
    }

    // MARK: - qBittorrent Limits

    private var speedSection: some View {
        let effectiveTz = controller.configSnapshot?.value(
            for: .timezone,
            fallback: controller.status.config.tz ?? TimeZone.current.identifier
        ) ?? TimeZone.current.identifier
        let altDown = Int(model.altDlLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
        let altUp = Int(model.altUlLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0

        return Section {
            LabeledContent("Download") { rateField($model.globalDlLimitKiB) }
            LabeledContent("Upload") { rateField($model.globalUlLimitKiB) }
            LabeledContent("Turtle Mode Download") { rateField($model.altDlLimitKiB) }
            LabeledContent("Turtle Mode Upload") { rateField($model.altUlLimitKiB) }

            if qbtLiveReady && altDown == 0 && altUp == 0 {
                SettingsFeedbackLabel(
                    "Both Turtle Mode limits are 0 (unlimited), so Turtle Mode won't slow anything down.",
                    kind: .warning
                )
            }

            Toggle("Turn On Turtle Mode on a Schedule", isOn: $model.schedulerEnabled)

            if model.schedulerEnabled {
                LabeledContent("From") {
                    timePicker(hour: $model.scheduleFromHour, minute: $model.scheduleFromMin)
                }
                LabeledContent("To") {
                    timePicker(hour: $model.scheduleToHour, minute: $model.scheduleToMin)
                }
                Picker("Days", selection: $model.schedulerDays) {
                    ForEach(SchedulerDays.allCases) { day in
                        Text(day.title).tag(day)
                    }
                }
            }
        } header: {
            Text("Speed Limits")
        } footer: {
            SettingsFooter {
                Text("In KiB/s; 0 means unlimited. Turn Turtle Mode on from the Dashboard or with ⇧⌘T. The schedule uses the stack's time zone (\(effectiveTz)).")
            }
        }
        .disabled(!qbtLiveReady)
    }

    private var seedingSection: some View {
        let isPrivate = controller.status.trackerMode == .privateTrackers
        let ratio = Double(model.maxRatioText.trimmingCharacters(in: .whitespaces)) ?? 2.0
        let seedMinutes = Int(model.maxSeedingTimeMinutes.trimmingCharacters(in: .whitespaces)) ?? 10_080

        return Section {
            Toggle("Stop at Share Ratio", isOn: $model.maxRatioEnabled)
            if model.maxRatioEnabled {
                LabeledContent("Ratio") {
                    TextField("", text: $model.maxRatioText, prompt: Text(verbatim: "2.0"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.trailing)
                        .monospacedDigit()
                        .frame(width: 80)
                }
            }

            Toggle("Limit Seeding Time", isOn: $model.maxSeedingTimeEnabled)
            if model.maxSeedingTimeEnabled {
                LabeledContent("Seed For") {
                    minutesField($model.maxSeedingTimeMinutes, prompt: "10080") {
                        Menu("Presets") {
                            ForEach(
                                [("1 Day", "1440"), ("3 Days", "4320"), ("7 Days", "10080"), ("14 Days", "20160"), ("30 Days", "43200")],
                                id: \.1
                            ) { label, minutes in
                                Button(label) { model.maxSeedingTimeMinutes = minutes }
                            }
                        }
                        .menuStyle(.borderlessButton)
                        .fixedSize()
                    }
                }
            }

            Toggle("Limit Inactive Seeding Time", isOn: $model.maxInactiveSeedingTimeEnabled)
            if model.maxInactiveSeedingTimeEnabled {
                LabeledContent("Stop After Inactive For") {
                    minutesField($model.maxInactiveSeedingTimeMinutes, prompt: "1440") { EmptyView() }
                }
            }

            Picker("When a Limit Is Reached", selection: $model.maxRatioAction) {
                ForEach(ShareLimitAction.globalCases) { act in
                    Text(act.title).tag(act)
                }
            }

            Picker("Stop When", selection: $model.globalShareLimitsMode) {
                ForEach(ShareLimitsMode.globalCases) { mode in
                    Text(mode.title).tag(mode)
                }
            }
            .help("Needs qBittorrent 5.2 or later.")

            if isPrivate && (
                model.maxRatioAction.isDestructive
                    || (model.maxRatioEnabled && ratio < 1.0)
                    || (model.maxSeedingTimeEnabled && seedMinutes < 1_440)
            ) {
                SettingsFeedbackLabel(
                    "Private Trackers mode: stopping below a 1.0 ratio or 1 day of seeding, or deleting files automatically, can break a tracker's hit-and-run rules.",
                    kind: .warning
                )
            }
        } header: {
            Text("Seeding Limits")
        }
        .disabled(!qbtLiveReady)
    }

    private var queueingSection: some View {
        Section("Queueing & Disk") {
            Toggle("Queue Torrents", isOn: $model.queueingEnabled)

            if model.queueingEnabled {
                LabeledContent("Active Downloads") { countField($model.maxActiveDownloads, prompt: "3") }
                LabeledContent("Active Uploads") { countField($model.maxActiveUploads, prompt: "3") }
                LabeledContent("Active Torrents") {
                    HStack(spacing: 8) {
                        countField($model.maxActiveTorrents, prompt: "5")
                        Menu("Presets") {
                            Button("Conservative (2 / 2 / 4)") { setQueueLimits("2", "2", "4") }
                            Button("Balanced (3 / 3 / 5)") { setQueueLimits("3", "3", "5") }
                            Button("High (8 / 5 / 12)") { setQueueLimits("8", "5", "12") }
                        }
                        .menuStyle(.borderlessButton)
                        .fixedSize()
                    }
                }
            }

            Toggle(isOn: $model.preallocateAll) {
                SettingLabel(
                    "Reserve Disk Space Up Front",
                    detail: "Allocates each file's full size when it's added, so a full disk shows up early and files fragment less."
                )
            }
        }
        .disabled(!qbtLiveReady)
    }

    private func setQueueLimits(_ downloads: String, _ uploads: String, _ total: String) {
        model.maxActiveDownloads = downloads
        model.maxActiveUploads = uploads
        model.maxActiveTorrents = total
    }

    // MARK: - On Completion

    private var completionSection: some View {
        let hooks = controller.status.completionHooks

        return Section {
            Toggle(isOn: $model.notifyOnDownloadComplete) {
                SettingLabel("Show a Notification", detail: "With Reveal in Finder and Play buttons.")
            }

            Picker("Finder Tag", selection: $model.completeFinderTag) {
                Text("None").tag("")
                ForEach(Self.standardFinderTags, id: \.self) { tag in
                    Text(tag).tag(tag)
                }
                if !model.completeFinderTag.isEmpty
                    && !Self.standardFinderTags.contains(model.completeFinderTag) {
                    Text(model.completeFinderTag).tag(model.completeFinderTag)
                }
            }

            Toggle(isOn: $model.completeWebhookEnabled) {
                SettingLabel(
                    "Send a Push Notification",
                    detail: "Posts the torrent's name, hash, category and size to a webhook. Never tracker URLs, peer IPs or local paths."
                )
            }

            if model.completeWebhookEnabled {
                Picker("Format", selection: $model.completeWebhookFormat) {
                    Text("Generic JSON").tag("generic")
                    Text("ntfy").tag("ntfy")
                    Text("Discord").tag("discord")
                    Text("Pushover").tag("pushover")
                }

                LabeledContent("Webhook URL") {
                    HStack(spacing: 6) {
                        SecureField(
                            "",
                            text: $model.completeWebhookUrlInput,
                            prompt: Text(hooks.webhookUrlConfigured ? "Saved. Type a new URL to replace it." : "https://ntfy.sh/your-topic")
                        )
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 240)
                        if hooks.webhookUrlConfigured {
                            Button("Remove") {
                                Task {
                                    if await controller.clearCompletionWebhookURL() {
                                        model.transfersFeedback = SettingsFeedback("Saved webhook URL removed.")
                                    }
                                }
                            }
                            .disabled(!controller.canMutateStack)
                        }
                    }
                }

                Toggle(isOn: $model.completeWebhookViaProxy) {
                    SettingLabel(
                        "Send Through the VPN",
                        detail: "Uses the shared proxy instead of your Mac's own connection. Needs the shared proxy turned on in the VPN pane."
                    )
                }
            }

            LabeledContent("Run Command") {
                TextField("", text: $model.completeCommand, prompt: Text(verbatim: "/Users/you/bin/on-complete.sh"))
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .multilineTextAlignment(.leading)
                    .frame(width: 280)
            }

            LabeledContent("Time Limit") {
                HStack(spacing: 6) {
                    TextField("", text: $model.completeTimeoutSeconds, prompt: Text(verbatim: "30"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.trailing)
                        .monospacedDigit()
                        .frame(width: 64)
                    Text("seconds")
                        .foregroundStyle(.secondary)
                }
            }

            HStack(spacing: 10) {
                Button("Test Saved Hooks") {
                    Task {
                        let res = await controller.testCompletionHooks()
                        model.hooksTestSucceeded = res.ok
                        model.hooksTestMessage = res.message
                    }
                }
                .disabled(!hooks.anyEnabled)
                .help(hooks.anyEnabled ? "Runs the saved hooks once with a sample torrent." : "Save a Finder tag, webhook or command first.")
                if let testMessage = model.hooksTestMessage {
                    SettingsFeedbackLabel(testMessage, kind: model.hooksTestSucceeded ? .success : .warning)
                }
            }
        } header: {
            Text("When a Download Finishes")
        } footer: {
            SettingsFooter {
                Text("Hooks run on your Mac, outside the containers. The webhook URL is stored in a file only your user account can read.")
            }
        }
    }

    // MARK: - Fields

    private func rateField(_ text: Binding<String>) -> some View {
        HStack(spacing: 6) {
            TextField("", text: text, prompt: Text("Unlimited"))
                .labelsHidden()
                .textFieldStyle(.roundedBorder)
                .multilineTextAlignment(.trailing)
                .monospacedDigit()
                .frame(width: 90)
            Text("KiB/s")
                .foregroundStyle(.secondary)
                .help("Kibibytes per second (1 KiB = 1,024 bytes). 0 means unlimited.")
        }
    }

    private func countField(_ text: Binding<String>, prompt: String) -> some View {
        TextField("", text: text, prompt: Text(verbatim: prompt))
            .labelsHidden()
            .textFieldStyle(.roundedBorder)
            .multilineTextAlignment(.trailing)
            .monospacedDigit()
            .frame(width: 56)
    }

    private func minutesField<Accessory: View>(
        _ text: Binding<String>,
        prompt: String,
        @ViewBuilder accessory: () -> Accessory
    ) -> some View {
        let minutes = Int(text.wrappedValue.trimmingCharacters(in: .whitespaces)) ?? 0
        return HStack(spacing: 6) {
            TextField("", text: text, prompt: Text(verbatim: prompt))
                .labelsHidden()
                .textFieldStyle(.roundedBorder)
                .multilineTextAlignment(.trailing)
                .monospacedDigit()
                .frame(width: 72)
            Text(DurationText.humanized(seconds: minutes * 60).map { "minutes (\($0))" } ?? "minutes")
                .foregroundStyle(.secondary)
                .monospacedDigit()
            accessory()
        }
    }

    private func timePicker(hour: Binding<Int>, minute: Binding<Int>) -> some View {
        HStack(spacing: 4) {
            Picker("Hour", selection: hour) {
                ForEach(0..<24, id: \.self) { h in Text(String(format: "%02d", h)).tag(h) }
            }
            .labelsHidden()
            .frame(width: 64)
            Text(":")
            Picker("Minute", selection: minute) {
                ForEach([0, 15, 30, 45], id: \.self) { m in Text(String(format: "%02d", m)).tag(m) }
            }
            .labelsHidden()
            .frame(width: 64)
        }
    }

    // MARK: - Commit

    private func revert() {
        model.syncTransfersFromController(controller)
        model.completeWebhookUrlInput = ""
        model.transfersFeedback = nil
    }

    private func requestSave(_ draft: TransfersPaneDraft) {
        if draft.seedingChanged && model.maxRatioAction.isDestructive {
            model.showDestructiveGlobalShareConfirm = true
        } else {
            performSave(draft)
        }
    }

    private func performSave(_ draft: TransfersPaneDraft) {
        model.transfersFeedback = nil
        // Capture edited values before any await so a background refresh cannot
        // reset model fields mid-save.
        let capturedQbtFields = model.qbtFields
        let capturedSkipAdd = model.skipAddConfirmation
        let capturedNotifyComplete = model.notifyOnDownloadComplete
        let patch = draft.qbtPatch(capturedQbtFields)

        Task {
            var problems: [String] = []
            var qbtFailed = false

            let update = draft.configUpdate()
            if !update.isEmpty, await controller.updateConfig(update) == nil {
                problems.append("folders or completion hooks")
            }
            if draft.clearsWatchFolder, problems.isEmpty,
               !(await controller.resetConfig([.torrentWatchPath])) {
                problems.append("watch folder")
            }
            if draft.webhookURLEntered, problems.isEmpty {
                if await controller.saveCompletionWebhookURL(draft.webhookURL) {
                    model.completeWebhookUrlInput = ""
                } else {
                    problems.append("webhook URL")
                }
            }

            if problems.isEmpty {
                torrents.skipAddConfirmation = capturedSkipAdd
                torrents.notifyOnDownloadComplete = capturedNotifyComplete

                if patch != QbtPreferencesPatch(), !(await torrents.applyQbtPreferencesPatch(patch)) {
                    qbtFailed = true
                    problems.append("qBittorrent limits")
                }
            }

            if problems.isEmpty {
                model.syncTransfersFromController(controller)
                model.transfersFeedback = SettingsFeedback("Transfer settings saved.")
            } else {
                let detail = qbtFailed ? (torrents.errorMessage.map { " \($0)" } ?? "") : ""
                model.transfersFeedback = SettingsFeedback(
                    "Couldn't save \(problems.joined(separator: " and ")).\(detail)",
                    kind: .failure
                )
            }
        }
    }

    // MARK: - Copy

    static func defaultHandlerSubtitle(_ status: DefaultHandlerStatus) -> String {
        guard status.isAppBundle else {
            return "Available when running Gluetun Stack.app."
        }
        switch (status.magnetIsDefault, status.torrentFileIsDefault) {
        case (true, true):
            return "Opens magnet links and .torrent files."
        case (true, false):
            return "Opens magnet links; another app opens .torrent files."
        case (false, true):
            return "Opens .torrent files; another app opens magnet links."
        case (false, false):
            return "Another app opens magnet links and .torrent files."
        }
    }

    static func trackerSwitchSummary(to target: TrackerMode, stackIsRunning: Bool) -> String {
        switch (target, stackIsRunning) {
        case (.privateTrackers, true):
            return "Stops the VPN, removes automatically added public trackers, turns off DHT, PeX and Anonymous Mode, allows unencrypted peers and stops public tracker syncing, then reconnects and verifies."
        case (.privateTrackers, false):
            return "Removes automatically added public trackers, turns off DHT, PeX and Anonymous Mode, allows unencrypted peers and stops public tracker syncing. Takes effect on the next start."
        case (.publicTrackers, true):
            return "Stops the VPN, turns public tracker syncing, DHT, PeX and Anonymous Mode back on and requires encrypted peers, then reconnects and verifies."
        case (.publicTrackers, false):
            return "Turns public tracker syncing, DHT, PeX and Anonymous Mode back on and requires encrypted peers. Takes effect on the next start."
        }
    }
}

/// The Transfers pane's unsaved edits compared with the saved configuration,
/// app preferences and qBittorrent's live preferences.
struct TransfersPaneDraft {
    let downloadsChanged: Bool
    let watchChanged: Bool
    let hooksChanged: Bool
    let webhookURLEntered: Bool
    let appPreferencesChanged: Bool
    let bandwidthChanged: Bool
    let seedingChanged: Bool
    let queueingChanged: Bool

    let downloadsPath: String
    let watchPath: String
    let webhookURL: String
    private let finderTag: String
    private let webhookEnabled: Bool
    private let webhookFormat: String
    private let webhookViaProxy: Bool
    private let command: String
    private let timeoutSeconds: String

    @MainActor
    init(controller: AppController, torrents: TorrentManager, model: SettingsViewModel) {
        let snap = controller.configSnapshot
        let config = controller.status.config
        func trimmed(_ value: String) -> String {
            value.trimmingCharacters(in: .whitespacesAndNewlines)
        }

        let savedDownloads = snap?.value(for: .downloadsPath) ?? config.downloadsPath ?? ""
        let savedWatch = snap?.value(for: .torrentWatchPath) ?? config.torrentWatchPath ?? ""
        downloadsPath = trimmed(model.downloadsPath)
        watchPath = trimmed(model.torrentWatchPath)
        downloadsChanged = !downloadsPath.isEmpty && downloadsPath != savedDownloads
        watchChanged = watchPath != savedWatch

        finderTag = model.completeFinderTag
        webhookEnabled = model.completeWebhookEnabled
        webhookFormat = model.completeWebhookFormat
        webhookViaProxy = model.completeWebhookViaProxy
        command = trimmed(model.completeCommand)
        timeoutSeconds = trimmed(model.completeTimeoutSeconds)
        let savedTag = snap?.value(for: .completeFinderTag) ?? controller.status.completionHooks.finderTag
        let savedEnabled = snap.map { $0.value(for: .completeWebhookEnabled, fallback: "0") == "1" }
            ?? controller.status.completionHooks.webhookEnabled
        let savedFormat = snap?.value(for: .completeWebhookFormat, fallback: "generic")
            ?? controller.status.completionHooks.webhookFormat
        let savedViaProxy = snap.map { $0.value(for: .completeWebhookViaProxy, fallback: "0") == "1" }
            ?? controller.status.completionHooks.webhookViaProxy
        let savedCommand = snap?.value(for: .completeCommand) ?? ""
        let savedTimeout = snap?.value(for: .completeTimeoutSeconds, fallback: "30")
            ?? String(controller.status.completionHooks.timeoutSeconds)
        hooksChanged = finderTag != savedTag
            || webhookEnabled != savedEnabled
            || webhookFormat != savedFormat
            || webhookViaProxy != savedViaProxy
            || command != savedCommand
            || (timeoutSeconds.isEmpty ? "30" : timeoutSeconds) != savedTimeout

        webhookURL = trimmed(model.completeWebhookUrlInput)
        webhookURLEntered = !webhookURL.isEmpty

        appPreferencesChanged = model.skipAddConfirmation != torrents.skipAddConfirmation
            || model.notifyOnDownloadComplete != torrents.notifyOnDownloadComplete

        if let prefs = torrents.qbtPreferences {
            let saved = QbtPreferenceFields(snapshot: prefs, fallbackShareMode: model.globalShareLimitsMode)
            let edited = model.qbtFields
            bandwidthChanged = edited.bandwidth != saved.bandwidth
            seedingChanged = edited.seeding != saved.seeding
            queueingChanged = edited.queueing != saved.queueing
        } else {
            bandwidthChanged = false
            seedingChanged = false
            queueingChanged = false
        }
    }

    var foldersChanged: Bool { downloadsChanged || watchChanged }
    var qbtChanged: Bool { bandwidthChanged || seedingChanged || queueingChanged }
    var clearsWatchFolder: Bool { watchChanged && watchPath.isEmpty }

    var isDirty: Bool {
        foldersChanged || hooksChanged || webhookURLEntered || appPreferencesChanged || qbtChanged
    }

    func canSave(canMutate: Bool, foldersLocked: Bool, qbtLiveReady: Bool) -> Bool {
        guard isDirty else { return false }
        if foldersChanged && (foldersLocked || !canMutate) { return false }
        if (hooksChanged || webhookURLEntered) && !canMutate { return false }
        if qbtChanged && !qbtLiveReady { return false }
        return true
    }

    func pendingFeedback(foldersLocked: Bool) -> SettingsFeedback? {
        guard isDirty else { return nil }
        if foldersChanged && foldersLocked {
            return SettingsFeedback("Stop the VPN to save folder changes.", kind: .warning)
        }
        return nil
    }

    /// Folder and hook keys that changed. Clearing the watch folder is a
    /// separate reset, because an empty value isn't a valid path.
    func configUpdate() -> StackConfigUpdate {
        var update = StackConfigUpdate()
        if downloadsChanged {
            update.set(.downloadsPath, downloadsPath)
        }
        if watchChanged && !watchPath.isEmpty {
            update.set(.torrentWatchPath, watchPath)
        }
        if hooksChanged {
            update.set(.completeFinderTag, finderTag.isEmpty ? "none" : finderTag)
            update.setOnOff(.completeWebhookEnabled, webhookEnabled)
            update.set(.completeWebhookFormat, webhookFormat)
            update.setOnOff(.completeWebhookViaProxy, webhookViaProxy)
            update.set(.completeCommand, command.isEmpty ? "none" : command)
            update.set(.completeTimeoutSeconds, timeoutSeconds.isEmpty ? "30" : timeoutSeconds)
        }
        return update
    }

    /// A patch carrying only the groups that changed.
    func qbtPatch(_ fields: QbtPreferenceFields) -> QbtPreferencesPatch {
        var patch = QbtPreferencesPatch()
        if bandwidthChanged {
            fields.bandwidth.apply(to: &patch)
        }
        if seedingChanged {
            fields.seeding.apply(to: &patch)
        }
        if queueingChanged {
            fields.queueing.apply(to: &patch)
        }
        return patch
    }
}

extension QbtPreferenceFields.Bandwidth {
    func apply(to patch: inout QbtPreferencesPatch) {
        func kibibytes(_ text: String) -> Int {
            let maxKiB = Int.max / 1_024
            return min(max(Int(text.trimmingCharacters(in: .whitespaces)) ?? 0, 0), maxKiB) * 1_024
        }
        patch.dlLimitBytesPerSec = kibibytes(globalDlLimitKiB)
        patch.upLimitBytesPerSec = kibibytes(globalUlLimitKiB)
        patch.altDlLimitBytesPerSec = kibibytes(altDlLimitKiB)
        patch.altUpLimitBytesPerSec = kibibytes(altUlLimitKiB)
        patch.schedulerEnabled = schedulerEnabled
        patch.scheduleFrom = (scheduleFromHour, scheduleFromMin)
        patch.scheduleTo = (scheduleToHour, scheduleToMin)
        patch.schedulerDays = schedulerDays
    }
}

extension QbtPreferenceFields.Seeding {
    func apply(to patch: inout QbtPreferencesPatch) {
        func number<T: LosslessStringConvertible>(_ text: String, default fallback: T) -> T {
            T(text.trimmingCharacters(in: .whitespaces)) ?? fallback
        }
        patch.maxRatioEnabled = maxRatioEnabled
        patch.maxRatio = max(number(maxRatioText, default: 2.0), 0)
        patch.maxSeedingTimeEnabled = maxSeedingTimeEnabled
        patch.maxSeedingTimeMinutes = max(number(maxSeedingTimeMinutes, default: 10_080), 0)
        patch.maxInactiveSeedingTimeEnabled = maxInactiveSeedingTimeEnabled
        patch.maxInactiveSeedingTimeMinutes = max(number(maxInactiveSeedingTimeMinutes, default: 1_440), 0)
        patch.maxRatioAction = maxRatioAction
        patch.shareLimitsMode = globalShareLimitsMode
    }
}

extension QbtPreferenceFields.Queueing {
    func apply(to patch: inout QbtPreferencesPatch) {
        patch.queueingEnabled = queueingEnabled
        patch.maxActiveDownloads = Int(maxActiveDownloads.trimmingCharacters(in: .whitespaces)) ?? 3
        patch.maxActiveUploads = Int(maxActiveUploads.trimmingCharacters(in: .whitespaces)) ?? 3
        patch.maxActiveTorrents = Int(maxActiveTorrents.trimmingCharacters(in: .whitespaces)) ?? 5
        patch.preallocateAll = preallocateAll
    }
}
