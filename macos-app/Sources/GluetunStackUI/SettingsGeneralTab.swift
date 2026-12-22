import AppKit
import GluetunStackCore
import SwiftUI

/// App-level preferences. Every control here applies immediately; settings
/// that rewrite the stack configuration live in the VPN, Transfers and
/// Advanced panes behind their Save buttons.
struct SettingsGeneralTab: View {
    @Bindable var controller: AppController
    @Bindable var torrents: TorrentManager
    @Bindable var powerGuard: PowerGuardManager
    @Bindable var diskGuard: DiskGuardManager
    @Bindable var model: SettingsViewModel
    let onDismiss: (() -> Void)?

    private var stackIsRunning: Bool {
        controller.status.mayHaveRunningContainers
    }

    var body: some View {
        Form {
            startupSection
            menuBarSection
            powerSection
            diskSpaceSection
            meteredNetworkSection
            updatesSection
            dataSection
        }
        .formStyle(.grouped)
    }

    private var startupSection: some View {
        Section("Startup") {
            Toggle(
                isOn: Binding(
                    get: { controller.openAppAtLogin },
                    set: { controller.setOpenAppAtLogin($0) }
                )
            ) {
                SettingLabel(
                    "Open Gluetun Stack at Login",
                    detail: "Shows the menu bar icon at login, ready for one-click Start. The VPN never starts unverified."
                )
            }

            Toggle(
                isOn: Binding(
                    get: { controller.launchdStatus?.installed ?? false },
                    set: { newVal in Task { await controller.setLaunchdInstalled(newVal) } }
                )
            ) {
                SettingLabel(
                    "Reattach Safety Monitor After Login",
                    detail: "If the VPN stayed up across a logout, a login agent reconnects the host safety monitor to it."
                )
            }
            .help("Installs a launchd LaunchAgent with KeepAlive off.")
            .disabled(controller.busyOperation != nil)
        }
    }

    private var menuBarSection: some View {
        Section("Menu Bar & Dock") {
            VStack(alignment: .leading, spacing: 8) {
                LabeledContent("Icon Style") {
                    Picker("Icon Style", selection: $controller.menuBarIconStyle) {
                        ForEach(MenuBarIconStyle.allCases) { style in
                            Text(style.title).tag(style)
                        }
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .frame(width: 210)
                }
                Text(
                    controller.menuBarIconStyle == .monochrome
                        ? "Matches light, dark and tinted menu bars. Warnings and leaks always show in color."
                        : "Colors the icon by status: green connected, blue changing, amber warning, red leak."
                )
                .font(.subheadline)
                .foregroundStyle(Color.supportingText)

                HStack(spacing: 0) {
                    ForEach(MenuBarIcon.allCases, id: \.self) { icon in
                        let img = MenuBarIconLoader.image(
                            for: icon,
                            style: StatusAppearance.effectiveMenuBarStyle(
                                for: icon,
                                requested: controller.menuBarIconStyle
                            )
                        )
                        VStack(spacing: 4) {
                            Image(nsImage: img)
                                .renderingMode(img.isTemplate ? .template : .original)
                                .foregroundStyle(.primary)
                                .accessibilityHidden(true)
                            Text(icon.previewLabel)
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                        }
                        .frame(maxWidth: .infinity)
                    }
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color(nsColor: .windowBackgroundColor))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )
            }

            Toggle(isOn: $controller.showCountryFlags) {
                SettingLabel(
                    "Show Country Flags",
                    detail: "Beside exit locations, the country switcher and swarm peers."
                )
            }

            Toggle(isOn: $torrents.showSpeedInMenuBar) {
                SettingLabel(
                    "Show Download Speed in Menu Bar",
                    detail: "Appears beside the Tunnel Crab icon while downloading."
                )
            }

            Toggle(isOn: $torrents.showDockProgressBar) {
                SettingLabel(
                    "Show Download Progress on Dock Icon",
                    detail: "A progress bar across the Dock icon while downloads are active."
                )
            }
        }
    }

    private var powerSection: some View {
        Section("Power & Automation") {
            Toggle(isOn: $powerGuard.preventIdleSleepWhileDownloading) {
                SettingLabel(
                    "Keep Mac Awake While Downloading",
                    detail: "Prevents idle sleep so the VM’s network stays up; the display can still sleep. Ends when downloads finish or pause."
                )
            }

            Toggle(isOn: $powerGuard.preventIdleSleepWhileSeeding) {
                SettingLabel(
                    "Also While Uploading to Peers",
                    detail: "Idle seeding with no connected peers doesn’t keep the Mac awake."
                )
            }
            .disabled(!powerGuard.preventIdleSleepWhileDownloading)

            Toggle(isOn: $powerGuard.batteryGuardEnabled) {
                SettingLabel(
                    "Battery Guard",
                    detail: "Lets the Mac sleep again on battery at or below the threshold. Now: \(powerGuard.batterySnapshot.summaryLabel)."
                )
            }
            .disabled(!powerGuard.preventIdleSleepWhileDownloading)

            if powerGuard.preventIdleSleepWhileDownloading && powerGuard.batteryGuardEnabled {
                Picker("Allow Sleep Below", selection: $powerGuard.batteryGuardThresholdPercent) {
                    ForEach(PowerGuardManager.thresholdOptions, id: \.self) { pct in
                        Text("\(pct)%").tag(pct)
                    }
                }
            }

            LabeledContent {
                Button("Open Shortcuts") {
                    let shortcutsURL = URL(fileURLWithPath: "/System/Applications/Shortcuts.app")
                    NSWorkspace.shared.openApplication(at: shortcutsURL, configuration: .init())
                }
            } label: {
                SettingLabel(
                    "Shortcuts & Focus",
                    detail: "Start, stop, rotate the exit IP, switch country, control and add transfers from Shortcuts, or add a Focus filter in System Settings."
                )
            }
        }
    }

    private var meteredNetworkSection: some View {
        @Bindable var network = controller.meteredNetwork
        return Section {
            Picker("On a Metered Connection", selection: $network.action) {
                ForEach(MeteredNetworkAction.allCases) { action in
                    Text(action.title).tag(action)
                }
            }
        } header: {
            Text("Metered Connections")
        } footer: {
            SettingsFooter {
                Text("Happens once each time your Mac joins a personal hotspot or a network in Low Data Mode. Nothing resumes on its own: the Dashboard and the menu bar offer to undo it.")
            }
        }
    }

    private var diskSpaceSection: some View {
        Section("Low Disk Space") {
            Toggle(isOn: $diskGuard.lowDiskSafetyPauseEnabled) {
                SettingLabel(
                    "Pause Downloads When Disk Space Runs Low",
                    detail: "Seeding continues. Downloads resume only when you choose."
                )
            }

            if diskGuard.lowDiskSafetyPauseEnabled {
                Picker("Warn Below", selection: $diskGuard.warnThresholdGB) {
                    ForEach(DiskGuardManager.warnThresholdOptionsGB, id: \.self) { gigabytes in
                        Text("\(gigabytes) GB").tag(gigabytes)
                    }
                }
                Picker("Pause Below", selection: $diskGuard.pauseThresholdGB) {
                    ForEach(DiskGuardManager.pauseThresholdOptionsGB, id: \.self) { gigabytes in
                        Text("\(gigabytes) GB").tag(gigabytes)
                    }
                }
            }

            LabeledContent("Downloads Volume") {
                HStack(spacing: 8) {
                    if diskGuard.volumeSnapshot.pathExists {
                        let free = diskGuard.effectiveFreeBytes
                            .map { TorrentFormatters.formatBytes($0) + " free" } ?? "Free space unknown"
                        let name = diskGuard.volumeSnapshot.volumeName.map { "\($0) · " } ?? ""
                        Text("\(name)\(free)")
                            .monospacedDigit()
                            .foregroundStyle(Color.supportingText)
                    } else {
                        Label {
                            Text("Not connected")
                        } icon: {
                            Image(systemName: "externaldrive.badge.xmark")
                                .foregroundStyle(.red)
                        }
                    }
                    Button("Check Again") {
                        diskGuard.recheckNow()
                    }
                    .controlSize(.small)
                }
            }
        }
    }

    private var updatesSection: some View {
        Section("Updates") {
            Toggle(isOn: $controller.autoUpdateChecksEnabled) {
                SettingLabel(
                    "Check for Updates Automatically",
                    detail: "Asks GitHub Releases directly, outside the VPN. Never installs anything on its own."
                )
            }
            LabeledContent {
                Button(controller.isCheckingForUpdates ? "Checking…" : "Check Now") {
                    Task { await controller.checkForUpdates(userInitiated: true) }
                }
                .disabled(controller.isCheckingForUpdates)
            } label: {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Version \(controller.status.codeVersion)")
                    if let statusText = controller.updateCheckStatus {
                        if controller.availableUpdate != nil {
                            Label {
                                Text(statusText)
                            } icon: {
                                Image(systemName: "arrow.down.circle.fill")
                                    .foregroundStyle(StatusPalette.inProgress)
                            }
                            .font(.subheadline)
                        } else {
                            Text(statusText)
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                        }
                    }
                }
            }
        }
    }

    private var dataSection: some View {
        Section("Data & Setup") {
            LabeledContent("Data Folder") {
                Text((controller.environment.stateDir.path as NSString).abbreviatingWithTildeInPath)
                    .font(.callout.monospaced())
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                    .help(controller.environment.stateDir.path)
            }
            HStack {
                Button("Show Data Folder") { controller.openDataFolder() }
                Button("Open Monitor Log") { controller.openMonitorLog() }
                Spacer()
                Button("Run Setup Wizard…") {
                    controller.showSetupWizardOverride = true
                    onDismiss?()
                }
                .disabled(stackIsRunning)
                .help(stackIsRunning ? "Stop the VPN to run the Setup Wizard." : "Walk through runtime, folder, key and login setup again.")
            }
        }
    }
}
