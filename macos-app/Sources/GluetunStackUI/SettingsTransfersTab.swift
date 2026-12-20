import GluetunStackCore
import SwiftUI

struct SettingsTransfersTab: View {
    var controller: AppController
    @Bindable var torrents: TorrentManager
    @Bindable var diskGuard: DiskGuardManager
    @Bindable var model: SettingsViewModel

    private var qbtLiveReady: Bool {
        controller.status.isVerifiedForTorrents && torrents.authState == .authenticated
    }

    var body: some View {
        let effectiveTz = controller.configSnapshot?.value(
            for: .timezone,
            fallback: controller.status.config.tz ?? TimeZone.current.identifier
        ) ?? TimeZone.current.identifier
        let isPrivate = controller.status.trackerMode == .privateTrackers

        return Form {
            if !qbtLiveReady {
                Section {
                    NoticeBanner(
                        symbol: "info.circle",
                        tint: .accentColor,
                        title: controller.status.profile == .vpnOnly
                            ? "qBittorrent Disabled in VPN-Only Profile"
                            : "Start VPN to Edit Live qBittorrent Limits",
                        message: controller.status.profile == .vpnOnly
                            ? "Switch to Full profile in Settings → General to manage bandwidth, seeding governance, and queueing."
                            : "Bandwidth caps, speed schedules, seeding limits, and queueing are synced directly via qBittorrent's live Web API while running (never overwriting qBittorrent.conf offline). Host-side Torrent Handling and Disk Guardrails below can be configured anytime."
                    )
                }
            }

            bandwidthSection(effectiveTz: effectiveTz)
            seedingSection(isPrivate: isPrivate)
            queueingAndDiskSection
            torrentHandlingSection
        }
        .formStyle(.grouped)
    }

    private func bandwidthSection(effectiveTz: String) -> some View {
        Section("Global Bandwidth, Turtle Mode & Speed Scheduler") {
            HStack(spacing: 12) {
                Text("Normal Caps (0 = unlimited)")
                    .font(.callout.weight(.medium))
                Spacer()
                if qbtLiveReady {
                    Button {
                        Task { _ = try? await torrents.toggleTurtleMode() }
                    } label: {
                        Label(
                            torrents.isTurtleModeEnabled ? "Turtle Mode On (⇧⌘T)" : "Turtle Mode Off (⇧⌘T)",
                            systemImage: "tortoise.fill"
                        )
                    }
                    .buttonStyle(.bordered)
                    .tint(torrents.isTurtleModeEnabled ? .orange : .secondary)
                    .controlSize(.small)
                }
            }

            HStack(spacing: 16) {
                LabeledContent("Download") {
                    HStack(spacing: 4) {
                        TextField("0", text: $model.globalDlLimitKiB)
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .monospacedDigit()
                            .frame(width: 82)
                        Text("KiB/s").font(.caption).foregroundStyle(.secondary)
                    }
                }
                LabeledContent("Upload") {
                    HStack(spacing: 4) {
                        TextField("0", text: $model.globalUlLimitKiB)
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .monospacedDigit()
                            .frame(width: 82)
                        Text("KiB/s").font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            .disabled(!qbtLiveReady)

            HStack(spacing: 16) {
                LabeledContent("Turtle Down") {
                    HStack(spacing: 4) {
                        TextField("10", text: $model.altDlLimitKiB)
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .monospacedDigit()
                            .frame(width: 82)
                        Text("KiB/s").font(.caption).foregroundStyle(.secondary)
                    }
                }
                LabeledContent("Turtle Up") {
                    HStack(spacing: 4) {
                        TextField("10", text: $model.altUlLimitKiB)
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .monospacedDigit()
                            .frame(width: 82)
                        Text("KiB/s").font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            .disabled(!qbtLiveReady)

            let altDlVal = Int(model.altDlLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
            let altUlVal = Int(model.altUlLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
            if qbtLiveReady && altDlVal == 0 && altUlVal == 0 {
                Text("Note: Both Turtle Mode caps are 0 (unlimited), so enabling Turtle Mode will not throttle speeds until non-zero limits are set.")
                    .font(.caption)
                    .foregroundStyle(.orange)
            }

            Toggle("Schedule Alternative Speed Limits (Quiet Hours)", isOn: $model.schedulerEnabled)
                .disabled(!qbtLiveReady)

            if model.schedulerEnabled {
                HStack(spacing: 12) {
                    Text("From")
                        .font(.callout)
                    Picker("", selection: $model.scheduleFromHour) {
                        ForEach(0..<24, id: \.self) { h in Text(String(format: "%02d", h)).tag(h) }
                    }
                    .labelsHidden()
                    .frame(width: 58)
                    Text(":")
                    Picker("", selection: $model.scheduleFromMin) {
                        ForEach([0, 15, 30, 45], id: \.self) { m in Text(String(format: "%02d", m)).tag(m) }
                    }
                    .labelsHidden()
                    .frame(width: 58)

                    Text("To")
                        .font(.callout)
                    Picker("", selection: $model.scheduleToHour) {
                        ForEach(0..<24, id: \.self) { h in Text(String(format: "%02d", h)).tag(h) }
                    }
                    .labelsHidden()
                    .frame(width: 58)
                    Text(":")
                    Picker("", selection: $model.scheduleToMin) {
                        ForEach([0, 15, 30, 45], id: \.self) { m in Text(String(format: "%02d", m)).tag(m) }
                    }
                    .labelsHidden()
                    .frame(width: 58)
                }
                .disabled(!qbtLiveReady)

                Picker("Schedule Days", selection: $model.schedulerDays) {
                    ForEach(SchedulerDays.allCases) { day in
                        Text(day.title).tag(day)
                    }
                }
                .disabled(!qbtLiveReady)

                Text("Evaluated by qBittorrent using your configured stack timezone (\(effectiveTz)).")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            HStack {
                if let msg = model.bandwidthSavedMessage {
                    Text(msg).font(.caption).foregroundStyle(.green)
                }
                Spacer()
                Button("Save Bandwidth & Schedule") {
                    let dl = max(Int(model.globalDlLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0, 0)
                    let ul = max(Int(model.globalUlLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0, 0)
                    let altDl = max(Int(model.altDlLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0, 0)
                    let altUl = max(Int(model.altUlLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0, 0)
                    let maxKiB = Int.max / 1_024
                    var patch = QbtPreferencesPatch()
                    patch.dlLimitBytesPerSec = min(dl, maxKiB) * 1_024
                    patch.upLimitBytesPerSec = min(ul, maxKiB) * 1_024
                    patch.altDlLimitBytesPerSec = min(altDl, maxKiB) * 1_024
                    patch.altUpLimitBytesPerSec = min(altUl, maxKiB) * 1_024
                    patch.schedulerEnabled = model.schedulerEnabled
                    patch.scheduleFrom = (model.scheduleFromHour, model.scheduleFromMin)
                    patch.scheduleTo = (model.scheduleToHour, model.scheduleToMin)
                    patch.schedulerDays = model.schedulerDays
                    model.bandwidthSavedMessage = nil
                    Task {
                        if await torrents.applyQbtPreferencesPatch(patch) {
                            model.bandwidthSavedMessage = "Bandwidth and schedule saved."
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!qbtLiveReady)
            }
        }
    }

    private func seedingSection(isPrivate: Bool) -> some View {
        Section("Seeding Governance (Global Defaults)") {
            HStack {
                Toggle("Limit Share Ratio", isOn: $model.maxRatioEnabled)
                Spacer()
                if model.maxRatioEnabled {
                    TextField("", text: $model.maxRatioText, prompt: Text("2.0"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.trailing)
                        .monospacedDigit()
                        .frame(width: 80)
                }
            }
            .disabled(!qbtLiveReady)

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Toggle("Limit Seeding Time (minutes)", isOn: $model.maxSeedingTimeEnabled)
                    Spacer()
                    if model.maxSeedingTimeEnabled {
                        TextField("", text: $model.maxSeedingTimeMinutes, prompt: Text("10080"))
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .monospacedDigit()
                            .frame(width: 90)
                    }
                }
                if model.maxSeedingTimeEnabled {
                    HStack(spacing: 6) {
                        Text("Presets:").font(.caption).foregroundStyle(.secondary)
                        ForEach([("24h", "1440"), ("72h", "4320"), ("7d", "10080"), ("14d", "20160"), ("30d", "43200")], id: \.0) { label, mins in
                            Button(label) { model.maxSeedingTimeMinutes = mins }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                        }
                    }
                }
            }
            .disabled(!qbtLiveReady)

            HStack {
                Toggle("Limit Inactive Seeding Time (minutes)", isOn: $model.maxInactiveSeedingTimeEnabled)
                Spacer()
                if model.maxInactiveSeedingTimeEnabled {
                    TextField("", text: $model.maxInactiveSeedingTimeMinutes, prompt: Text("1440"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.trailing)
                        .monospacedDigit()
                        .frame(width: 90)
                }
            }
            .disabled(!qbtLiveReady)

            Picker("When Limits Are Reached", selection: $model.maxRatioAction) {
                ForEach(ShareLimitAction.globalCases) { act in
                    Text(act.title).tag(act)
                }
            }
            .disabled(!qbtLiveReady)

            Picker("Condition Match Mode (qBittorrent 5.2+)", selection: $model.globalShareLimitsMode) {
                ForEach(ShareLimitsMode.globalCases) { mode in
                    Text(mode.title).tag(mode)
                }
            }
            .disabled(!qbtLiveReady)

            let ratioVal = Double(model.maxRatioText.trimmingCharacters(in: .whitespaces)) ?? 2.0
            let seedMinsVal = Int(model.maxSeedingTimeMinutes.trimmingCharacters(in: .whitespaces)) ?? 10_080
            if isPrivate && (
                model.maxRatioAction.isDestructive
                    || (model.maxRatioEnabled && ratioVal < 1.0)
                    || (model.maxSeedingTimeEnabled && seedMinsVal < 1_440)
            ) {
                Label(
                    "Private Trackers mode active: stopping below 1.0 ratio or 24h seed time (or auto-deleting files) may violate private-tracker Hit-and-Run rules.",
                    systemImage: "exclamationmark.triangle.fill"
                )
                .font(.caption)
                .foregroundStyle(.orange)
            }

            HStack {
                if let msg = model.seedingSavedMessage {
                    Text(msg).font(.caption).foregroundStyle(.green)
                }
                Spacer()
                Button("Save Seeding Defaults") {
                    if model.maxRatioAction.isDestructive {
                        model.showDestructiveGlobalShareConfirm = true
                    } else {
                        saveGlobalSeedingDefaults()
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!qbtLiveReady)
            }
            .confirmationDialog(
                "Automatically Delete Files When Share Limits Are Reached?",
                isPresented: $model.showDestructiveGlobalShareConfirm,
                titleVisibility: .visible
            ) {
                Button("Save (Delete Files Automatically)", role: .destructive) {
                    saveGlobalSeedingDefaults()
                }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("Setting the global share-limit action to 'Remove Torrent & Delete Files' will permanently erase downloaded data from disk whenever a torrent reaches its ratio or seeding-time limit.")
            }
        }
    }

    private var queueingAndDiskSection: some View {
        Section("Queueing, Disk Preallocation & Guardrails") {
            Toggle("Enable Torrent Queueing", isOn: $model.queueingEnabled)
                .disabled(!qbtLiveReady)

            if model.queueingEnabled {
                HStack(spacing: 6) {
                    Text("Presets:").font(.caption).foregroundStyle(.secondary)
                    Button("Conservative (2/2/4)") {
                        model.maxActiveDownloads = "2"
                        model.maxActiveUploads = "2"
                        model.maxActiveTorrents = "4"
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    Button("Balanced (3/3/5)") {
                        model.maxActiveDownloads = "3"
                        model.maxActiveUploads = "3"
                        model.maxActiveTorrents = "5"
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    Button("High (8/5/12)") {
                        model.maxActiveDownloads = "8"
                        model.maxActiveUploads = "5"
                        model.maxActiveTorrents = "12"
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                }
                .disabled(!qbtLiveReady)

                HStack(spacing: 12) {
                    LabeledContent("Max DL") {
                        TextField("3", text: $model.maxActiveDownloads)
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .monospacedDigit()
                            .frame(width: 54)
                    }
                    LabeledContent("Max UL") {
                        TextField("3", text: $model.maxActiveUploads)
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .monospacedDigit()
                            .frame(width: 54)
                    }
                    LabeledContent("Max Total") {
                        TextField("5", text: $model.maxActiveTorrents)
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.trailing)
                            .monospacedDigit()
                            .frame(width: 54)
                    }
                }
                .disabled(!qbtLiveReady)
            }

            Toggle(isOn: $model.preallocateAll) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Pre-allocate Disk Space for All Files")
                    Text("Reserves full file sizes immediately to catch low-disk conditions early and minimize fragmentation.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .disabled(!qbtLiveReady)

            HStack {
                if let msg = model.queueingSavedMessage {
                    Text(msg).font(.caption).foregroundStyle(.green)
                }
                Spacer()
                Button("Save Queueing & Disk") {
                    var patch = QbtPreferencesPatch()
                    patch.queueingEnabled = model.queueingEnabled
                    patch.maxActiveDownloads = Int(model.maxActiveDownloads.trimmingCharacters(in: .whitespaces)) ?? 3
                    patch.maxActiveUploads = Int(model.maxActiveUploads.trimmingCharacters(in: .whitespaces)) ?? 3
                    patch.maxActiveTorrents = Int(model.maxActiveTorrents.trimmingCharacters(in: .whitespaces)) ?? 5
                    patch.preallocateAll = model.preallocateAll
                    model.queueingSavedMessage = nil
                    Task {
                        if await torrents.applyQbtPreferencesPatch(patch) {
                            model.queueingSavedMessage = "Queueing and disk preferences saved."
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!qbtLiveReady)
            }

            Divider()

            Toggle(isOn: $diskGuard.lowDiskSafetyPauseEnabled) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Low-Disk Safety Pause (Host Guardrail)")
                    Text("Automatically pauses active downloads if free space on the downloads volume drops below the threshold (seeding torrents remain active; resumes only when you choose).")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            if diskGuard.lowDiskSafetyPauseEnabled {
                HStack(spacing: 16) {
                    LabeledContent("Warn Below") {
                        Picker("", selection: $diskGuard.warnThresholdGiB) {
                            ForEach(DiskGuardManager.warnThresholdOptionsGiB, id: \.self) { gib in
                                Text("\(gib) GiB").tag(gib)
                            }
                        }
                        .labelsHidden()
                        .frame(width: 96)
                    }
                    LabeledContent("Pause Below") {
                        Picker("", selection: $diskGuard.pauseThresholdGiB) {
                            ForEach(DiskGuardManager.pauseThresholdOptionsGiB, id: \.self) { gib in
                                Text("\(gib) GiB").tag(gib)
                            }
                        }
                        .labelsHidden()
                        .frame(width: 96)
                    }
                }
            }

            HStack {
                let freeLabel = diskGuard.effectiveFreeBytes.map { TorrentFormatters.formatBytes($0) + " free" } ?? "Unknown"
                let volLabel = diskGuard.volumeSnapshot.volumeName.map { " (\($0))" } ?? ""
                Text("Downloads volume: \(diskGuard.volumeSnapshot.pathExists ? "Mounted\(volLabel) · \(freeLabel)" : "Disconnected")")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(diskGuard.volumeSnapshot.pathExists ? Color.secondary : Color.red)
                Spacer()
                Button("Re-check Drive") {
                    diskGuard.recheckNow()
                }
                .controlSize(.small)
            }
        }
    }

    private var torrentHandlingSection: some View {
        Section("Torrent Handling & Notifications") {
            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Default Torrent Handler")
                        .font(.callout)
                    Text(defaultHandlerSubtitle(torrents.defaultHandlerStatus))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button(torrents.defaultHandlerStatus.bothDefault ? "Default Active" : "Set as Default") {
                    Task { await torrents.setAsDefaultTorrentHandler() }
                }
                .disabled(
                    !torrents.defaultHandlerStatus.isAppBundle
                        || torrents.defaultHandlerStatus.bothDefault
                )
            }

            Toggle(isOn: $torrents.skipAddConfirmation) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Skip Add Torrent Confirmation Sheet")
                    Text("Adds magnet links and .torrent files immediately when the VPN is verified running.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Toggle(isOn: $torrents.showSpeedInMenuBar) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Show Live Download Speed in Menu Bar")
                    Text("Displays compact download speed beside the Tunnel Crab icon while actively downloading.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Toggle(isOn: $torrents.showDockProgressBar) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Show Aggregate Download Progress in Dock Icon")
                    Text("Renders a compact progress bar across the Dock icon while active downloads are running.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Toggle(isOn: $torrents.notifyOnDownloadComplete) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Notify When Download Completes")
                    Text("Posts macOS notifications with Reveal in Finder and Play actions.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private func defaultHandlerSubtitle(_ status: DefaultHandlerStatus) -> String {
        guard status.isAppBundle else {
            return "Available when running Gluetun Stack.app."
        }
        switch (status.magnetIsDefault, status.torrentFileIsDefault) {
        case (true, true):
            return "Default for magnet: links and .torrent files."
        case (true, false):
            return "Default for magnet: links (.torrent handled by another app)."
        case (false, true):
            return "Default for .torrent files (magnet: handled by another app)."
        case (false, false):
            return "Not yet default for magnet: links or .torrent files."
        }
    }

    private func saveGlobalSeedingDefaults() {
        var patch = QbtPreferencesPatch()
        patch.maxRatioEnabled = model.maxRatioEnabled
        patch.maxRatio = max(Double(model.maxRatioText.trimmingCharacters(in: .whitespaces)) ?? 2.0, 0)
        patch.maxSeedingTimeEnabled = model.maxSeedingTimeEnabled
        patch.maxSeedingTimeMinutes = max(Int(model.maxSeedingTimeMinutes.trimmingCharacters(in: .whitespaces)) ?? 10_080, 0)
        patch.maxInactiveSeedingTimeEnabled = model.maxInactiveSeedingTimeEnabled
        patch.maxInactiveSeedingTimeMinutes = max(Int(model.maxInactiveSeedingTimeMinutes.trimmingCharacters(in: .whitespaces)) ?? 1_440, 0)
        patch.maxRatioAction = model.maxRatioAction
        patch.shareLimitsMode = model.globalShareLimitsMode
        model.seedingSavedMessage = nil
        Task {
            if await torrents.applyQbtPreferencesPatch(patch) {
                model.seedingSavedMessage = "Global seeding governance defaults saved."
            }
        }
    }
}
