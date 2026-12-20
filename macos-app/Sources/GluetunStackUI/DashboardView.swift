import AppKit
import GluetunStackCore
import Observation
import SwiftUI
import UniformTypeIdentifiers

@MainActor
@Observable
public final class DashboardViewModel {
    public var showActivityLog: Bool
    public var isInspectorPresented: Bool = false
    public var showCountryPopover: Bool = false
    public var countryPopoverSearch: String = ""
    public var copiedProxyBadge: String?
    public var copiedExitIP: Bool = false
    public var lastExportedDiagnosticsURL: URL?
    @ObservationIgnored var copyExitIPTask: Task<Void, Never>?
    public var torrentFilter: TorrentFilter = .active
    public var isDropTargeted: Bool = false

    public init(showActivityLog: Bool = false, isInspectorPresented: Bool = false) {
        self.showActivityLog = showActivityLog
        self.isInspectorPresented = isInspectorPresented
    }
}

public struct DashboardView: View {
    var controller: AppController
    @Bindable var torrents: TorrentManager
    var powerGuard: PowerGuardManager
    var diskGuard: DiskGuardManager
    @Bindable var viewModel: DashboardViewModel
    public var sharedSettingsModel: SettingsViewModel?

    @Environment(\.openSettings) private var openSettings
    @FocusState private var isSearchFocused: Bool

    public init(
        controller: AppController,
        initiallyShowLog: Bool = false,
        settingsModel: SettingsViewModel? = nil
    ) {
        self.controller = controller
        self.torrents = controller.torrents
        self.powerGuard = controller.powerGuard
        self.diskGuard = controller.diskGuard
        self.viewModel = DashboardViewModel(showActivityLog: initiallyShowLog)
        self.sharedSettingsModel = settingsModel
    }

    public init(
        controller: AppController,
        viewModel: DashboardViewModel,
        settingsModel: SettingsViewModel? = nil
    ) {
        self.controller = controller
        self.torrents = controller.torrents
        self.powerGuard = controller.powerGuard
        self.diskGuard = controller.diskGuard
        self.viewModel = viewModel
        self.sharedSettingsModel = settingsModel
    }

    public var body: some View {
        let appearance = StatusAppearance.forStatus(
            controller.status, busy: controller.busyOperation
        )

        VStack(spacing: 0) {
            // Top status bar
            HStack(spacing: 14) {
                StatusIconBadge(
                    symbol: appearance.symbolName,
                    tint: appearance.tint,
                    size: 44
                )

                VStack(alignment: .leading, spacing: 3) {
                    Text(appearance.title)
                        .font(.title3.weight(.semibold))
                        .foregroundStyle(.primary)
                    let flagPrefix = controller.status.state == .running
                        ? (controller.countryFlagPrefix(for: controller.status.vpn.country).map { "\($0) " } ?? "")
                        : ""
                    Text("\(flagPrefix)\(appearance.subtitle)")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }

                Spacer(minLength: 12)

                primaryControl
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 15)
            .background(Color(nsColor: .controlBackgroundColor))

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if controller.operationProgress.isVisible {
                        OperationStepperCardView(
                            tracker: controller.operationProgress,
                            isRunning: controller.busyOperation != nil,
                            onShowLog: { viewModel.showActivityLog = true },
                            onDismiss: controller.busyOperation == nil
                                ? { controller.operationProgress.reset() }
                                : nil
                        )
                    }
                    bannersSection
                    detailsSection
                    if controller.status.profile == .full {
                        transfersSection
                    }
                    if viewModel.showActivityLog {
                        activityLogSection
                    }
                }
                .padding(20)
            }
            .overlay {
                if viewModel.isDropTargeted {
                    FrostedDropOverlayView(
                        stackProfile: controller.status.profile,
                        vpnReadyAndAuthed: torrents.isVPNReadyForTorrents && torrents.authState == .authenticated,
                        compact: false
                    )
                }
            }
            .onDrop(
                of: [.fileURL, .url, .plainText],
                isTargeted: $viewModel.isDropTargeted
            ) { providers in
                handleTorrentDropProviders(providers, into: torrents)
            }

            Divider()

            // Bottom utility bar
            HStack(spacing: 10) {
                Button {
                    Task { await controller.checkConnection() }
                } label: {
                    Label("Verify Now", systemImage: "checkmark.seal")
                }
                .keyboardShortcut("r", modifiers: .command)
                .disabled(controller.busyOperation != nil || !controller.status.state.isActiveOrTransitioning)

                Button {
                    Task { _ = await controller.reconnectStack(detail: "Rotating exit IP…") }
                } label: {
                    Label("Rotate IP", systemImage: "arrow.triangle.2.circlepath")
                }
                .keyboardShortcut("r", modifiers: [.command, .shift])
                .disabled(!controller.canMutateStack || !controller.status.state.isActiveOrTransitioning)

                if controller.status.profile == .full {
                    Button {
                        controller.openWebUI()
                    } label: {
                        Label("Open qBittorrent", systemImage: "safari")
                    }
                    .keyboardShortcut("o", modifiers: [.command, .shift])
                    .disabled(controller.status.state != .running)
                }

                if controller.status.proxy.enabled {
                    Button {
                        Task {
                            if await controller.copyProxyURL() {
                                viewModel.copiedProxyBadge = "Proxy URL copied"
                            }
                        }
                    } label: {
                        Label(
                            viewModel.copiedProxyBadge ?? "Copy Proxy URL",
                            systemImage: "doc.on.doc"
                        )
                    }
                    .disabled(!controller.status.proxy.credentialsConfigured)
                }

                Spacer()

                if controller.status.profile == .full && controller.status.state == .running {
                    Button {
                        viewModel.isInspectorPresented.toggle()
                    } label: {
                        Label("Inspector", systemImage: "sidebar.right")
                    }
                    .keyboardShortcut("i", modifiers: .command)
                    .help("Toggle Torrent Inspector (⌘I)")
                }

                Button {
                    viewModel.showActivityLog.toggle()
                } label: {
                    Label(
                        viewModel.showActivityLog ? "Hide Log" : "Activity Log",
                        systemImage: "terminal"
                    )
                }
                .keyboardShortcut("l", modifiers: .command)

                Button {
                    openNativeSettings(tab: nil)
                } label: {
                    Label("Settings", systemImage: "gearshape")
                }
            }
            .controlSize(.regular)
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            .background(Color(nsColor: .windowBackgroundColor))
        }
        .frame(minWidth: 700, minHeight: 540)
        .inspector(isPresented: $viewModel.isInspectorPresented) {
            TorrentInspectorContentView(
                torrents: torrents,
                trackerMode: controller.status.trackerMode,
                showCountryFlags: controller.showCountryFlags,
                onClose: { viewModel.isInspectorPresented = false }
            )
            .inspectorColumnWidth(min: 300, ideal: 340, max: 460)
        }
        .onAppear {
            torrents.setDashboardVisible(true)
            let vm = viewModel
            torrents.onOpenInspector = { [weak vm] in
                vm?.isInspectorPresented = true
            }
        }
        .onDisappear {
            torrents.setDashboardVisible(false)
        }
        .background(
            WindowVisibilityObserverView { isVisible in
                torrents.setDashboardVisible(isVisible)
            }
            .frame(width: 0, height: 0)
        )
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            torrents.checkClipboardForMagnet()
        }
        .onChange(of: controller.lastErrorMessage) { _, err in
            if err != nil {
                viewModel.showActivityLog = true
            }
        }
        .onChange(of: controller.status.state) { _, newState in
            if newState != .running {
                viewModel.isInspectorPresented = false
            }
        }
        .sheet(
            isPresented: Binding(
                get: { torrents.pendingAddDraft != nil },
                set: { if !$0 { torrents.pendingAddDraft = nil } }
            )
        ) {
            if let draft = torrents.pendingAddDraft {
                AddTorrentSheetView(
                    source: draft,
                    vpnIsReady: torrents.isVPNReadyForTorrents,
                    trackerMode: controller.status.trackerMode,
                    onCancel: { torrents.pendingAddDraft = nil },
                    onSubmit: { options, startVpnIfNeeded in
                        torrents.pendingAddDraft = nil
                        Task {
                            await torrents.submitOrQueue(
                                source: draft,
                                options: options,
                                startVpnIfNeeded: startVpnIfNeeded
                            )
                        }
                    }
                )
            }
        }
        .sheet(
            isPresented: Binding(
                get: { !torrents.removeConfirmationTargets.isEmpty },
                set: { if !$0 { torrents.removeConfirmationTargets = [] } }
            )
        ) {
            if !torrents.removeConfirmationTargets.isEmpty {
                let targets = torrents.removeConfirmationTargets
                RemoveTorrentConfirmationSheet(
                    items: targets,
                    onCancel: { torrents.removeConfirmationTargets = [] },
                    onConfirm: { deleteFiles in
                        Task { await torrents.remove(items: targets, deleteFiles: deleteFiles) }
                    }
                )
            }
        }
    }

    private func openNativeSettings(tab: SettingsTab?) {
        if let model = sharedSettingsModel {
            model.syncFromController(controller, force: true)
            if let tab {
                model.selectedTab = tab
            }
        }
        openSettings()
        DispatchQueue.main.async {
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    @ViewBuilder
    private var primaryControl: some View {
        if let busy = controller.busyOperation {
            let isCancellable: Bool = {
                if busy == .starting { return true }
                if case .reconnecting = busy { return true }
                return false
            }()
            HStack(spacing: 8) {
                ProgressView()
                    .controlSize(.small)
                if isCancellable {
                    Button {
                        controller.cancelActiveOperation()
                    } label: {
                        Label("Cancel", systemImage: "xmark")
                    }
                    .controlSize(.regular)
                }
            }
        } else if controller.status.state.isActiveOrTransitioning {
            Button {
                Task { await controller.stopStack() }
            } label: {
                Label("Stop VPN", systemImage: "stop.fill")
            }
            .buttonStyle(.borderedProminent)
            .tint(.red)
            .disabled(!controller.canMutateStack)
        } else {
            Button {
                Task { await controller.startStack() }
            } label: {
                Label("Start VPN", systemImage: "play.fill")
            }
            .buttonStyle(.borderedProminent)
            .disabled(!controller.canMutateStack || diskGuard.isDriveDetachedWhileStopped)
        }
    }

    @ViewBuilder
    private var bannersSection: some View {
        if let alert = controller.unacknowledgedAlert {
            NoticeBanner(
                symbol: alert.severity == "leak" ? "xmark.shield.fill" : "exclamationmark.triangle.fill",
                tint: alert.severity == "leak" ? .red : .orange,
                title: alert.severity == "leak" ? "Leak Protection Triggered" : "Safety Monitor Alert",
                message: "\(alert.message) · \(formatAlertTimestamp(alert.timestamp))",
                actionTitle: "Acknowledge",
                onAction: { controller.acknowledgeAlert() }
            )
        }

        switch diskGuard.alertState {
        case let .driveDetachedWhileStopped(volumeName):
            NoticeBanner(
                symbol: "externaldrive.badge.xmark",
                tint: .red,
                title: "External Downloads Drive Disconnected (\(volumeName))",
                message: "Reconnect \(volumeName) before starting the VPN so qBittorrent can mount your downloads folder.",
                actionTitle: "Re-check Drive",
                onAction: { diskGuard.recheckNow() }
            )
        case let .driveDetachedWhileRunning(volumeName, reconnectedNeedsRestart):
            NoticeBanner(
                symbol: "externaldrive.badge.xmark",
                tint: .red,
                title: reconnectedNeedsRestart
                    ? "Drive Reconnected (\(volumeName)) — Restart VPN Required"
                    : "External Downloads Drive Disconnected (\(volumeName))",
                message: reconnectedNeedsRestart
                    ? "\(volumeName) is mounted again, but the container's bind mount is stale. Restart VPN to reattach /downloads cleanly, then Recheck affected torrents."
                    : "Active downloads were paused to prevent writes to a detached mount. Reconnect \(volumeName) and restart the VPN to reattach /downloads.",
                actionTitle: reconnectedNeedsRestart ? "Restart VPN" : "Re-check Drive",
                onAction: {
                    if reconnectedNeedsRestart {
                        Task { await controller.restartStack() }
                    } else {
                        diskGuard.recheckNow()
                    }
                }
            )
        case let .lowDiskPaused(freeBytes, pausedCount):
            NoticeBanner(
                symbol: "internaldrive.trianglebadge.exclamationmark",
                tint: .red,
                title: "Low Disk Space — \(pausedCount) Download\(pausedCount == 1 ? "" : "s") Paused",
                message: "Free space is \(TorrentFormatters.formatBytes(freeBytes)) (pause threshold \(diskGuard.pauseThresholdGiB) GiB). Free space and click Resume when ready.",
                actionTitle: pausedCount > 0 ? "Resume Paused" : nil,
                onAction: pausedCount > 0 ? {
                    Task { await controller.resumeDiskGuardPausedDownloads() }
                } : nil
            )
        case let .lowDiskWarning(freeBytes):
            NoticeBanner(
                symbol: "internaldrive.trianglebadge.exclamationmark",
                tint: .orange,
                title: "Low Disk Space Warning",
                message: "Only \(TorrentFormatters.formatBytes(freeBytes)) free on the downloads volume (warning threshold \(diskGuard.warnThresholdGiB) GiB)."
            )
        case .healthy:
            EmptyView()
        }

        if let remaining = powerGuard.autoStopState.remainingCountdownSeconds {
            NoticeBanner(
                symbol: "timer",
                tint: .orange,
                title: "Downloads Finished — Stopping VPN in \(remaining)s",
                message: "Allowing final tracker announces before verified VPN teardown.",
                actionTitle: "Cancel",
                onAction: { powerGuard.cancelAutoStop() }
            )
        }

        if powerGuard.sleepBlockedByBatteryGuard {
            let pct = powerGuard.batterySnapshot.percentage.map { "\($0)%" } ?? "low"
            NoticeBanner(
                symbol: "battery.25",
                tint: .orange,
                title: "Sleep Prevention Paused (Battery Guard)",
                message: "Mac battery is at \(pct) (threshold \(powerGuard.batteryGuardThresholdPercent)%). Idle sleep is allowed until plugged in or above threshold."
            )
        }

        if let err = controller.lastErrorMessage {
            NoticeBanner(
                symbol: "exclamationmark.circle.fill",
                tint: .red,
                title: "Last Action Failed",
                message: err,
                actionTitle: "Dismiss",
                onAction: { controller.lastErrorMessage = nil }
            )
        }

        if let torrentErr = torrents.errorMessage {
            NoticeBanner(
                symbol: "exclamationmark.circle.fill",
                tint: .red,
                title: "Torrent Action Failed",
                message: torrentErr,
                actionTitle: "Dismiss",
                onAction: { torrents.errorMessage = nil }
            )
        }

        if let notice = torrents.noticeMessage {
            NoticeBanner(
                symbol: "checkmark.circle.fill",
                tint: .green,
                title: "Transfers",
                message: notice,
                actionTitle: "Dismiss",
                onAction: { torrents.noticeMessage = nil }
            )
        }

        if !torrents.queuedTorrents.isEmpty && controller.status.state != .running {
            let needsWake = controller.status.runtime.available == false
                && controller.status.runtime.supportsAutoWake
            let count = torrents.queuedTorrents.count
            let startTitle = needsWake
                ? "Wake VM & Start VPN (\(count))"
                : "Start VPN & Add (\(count))"
            QueuedTorrentsBannerView(
                items: torrents.queuedTorrents,
                compact: false,
                startButtonTitle: startTitle,
                canStartVPN: controller.canMutateStack && !controller.status.state.isActiveOrTransitioning,
                onStartAndAdd: {
                    Task { await controller.startStack(autoStartVM: needsWake) }
                },
                onRemoveItem: { id in torrents.removeQueuedTorrent(id: id) },
                onClearAll: { torrents.clearQueuedTorrents() }
            )
        }

        if controller.status.configured.runtimeSaved
            && !controller.status.state.isActiveOrTransitioning
            && controller.status.runtime.available == false
            && controller.busyOperation == nil {
            let autoStartEnabled = (controller.configSnapshot?.value(for: "AUTO_START_VM") == "1")
                || (controller.status.config.autoStartVm == "1")
            if autoStartEnabled {
                NoticeBanner(
                    symbol: "power.circle",
                    tint: .accentColor,
                    title: "\(controller.status.runtime.displayName) Is Stopped",
                    message: "Click Start VPN to wake it automatically and verify the tunnel."
                )
            } else if controller.status.runtime.supportsAutoWake {
                NoticeBanner(
                    symbol: "power.circle",
                    tint: .orange,
                    title: "\(controller.status.runtime.displayName) Is Stopped",
                    message: "Start your container VM first, or wake it automatically for this start (you can also enable Auto-Start VM in Settings → Runtime).",
                    actionTitle: "Wake VM & Start VPN",
                    onAction: {
                        Task { await controller.startStack(autoStartVM: true) }
                    }
                )
            } else {
                NoticeBanner(
                    symbol: "power.circle",
                    tint: .orange,
                    title: "\(controller.status.runtime.displayName) Is Stopped",
                    message: "Start your container runtime before clicking Start VPN."
                )
            }
        }

        if controller.status.lifecycleLock.active && controller.busyOperation == nil {
            NoticeBanner(
                symbol: "lock.fill",
                tint: .accentColor,
                title: "Another Operation Is Active",
                message: "A Terminal command currently holds the stack lifecycle lock. Controls unlock automatically when it finishes."
            )
        }

        if controller.status.hasVersionSkew {
            NoticeBanner(
                symbol: "arrow.triangle.2.circlepath",
                tint: .orange,
                title: "Monitor Running Earlier Version",
                message: "The active monitor was started by version \(controller.status.monitorCodeVersion ?? "unknown") (installed: \(controller.status.codeVersion)). Stop and restart the VPN to align."
            )
        }

        if controller.pendingRestartToApply && controller.status.state.isActiveOrTransitioning {
            NoticeBanner(
                symbol: "arrow.triangle.2.circlepath",
                tint: .accentColor,
                title: "Settings Saved — Restart VPN to Apply",
                message: "Your updated mode, countries, timezone, or monitor settings will apply on the next verified start.",
                actionTitle: "Restart VPN",
                onAction: {
                    Task { await controller.restartStack() }
                }
            )
        }

        if let update = controller.availableUpdate {
            NoticeBanner(
                symbol: "arrow.down.circle.fill",
                tint: .accentColor,
                title: "Gluetun Stack \(update.version) Is Available",
                message: "Before replacing the app, stop the VPN and quit Gluetun Stack first.",
                actionTitle: "View Release",
                onAction: { NSWorkspace.shared.open(update.releaseURL) }
            )
        }
    }

    // MARK: - Compact 2-Column VPN & Stack Details

    private var detailsSection: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text("VPN & Stack Details")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                Spacer(minLength: 8)
                if controller.status.profile == .full && controller.status.trackerMode == .privateTrackers {
                    HStack(spacing: 4) {
                        Image(systemName: "lock.fill")
                            .font(.system(size: 9, weight: .semibold))
                        Text("Private Trackers")
                            .font(.caption2.weight(.semibold))
                    }
                    .foregroundStyle(Color.indigo)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(
                        Capsule(style: .continuous)
                            .fill(Color.indigo.opacity(0.14))
                    )
                    .accessibilityLabel("Private Trackers mode active")
                }
            }
            .padding(.horizontal, 14)
            .padding(.top, 10)
            .padding(.bottom, 6)

            Divider()

            HStack(spacing: 0) {
                vpnExitDetailCell
                Divider()
                portAndModeDetailCell
            }
            Divider()
            HStack(spacing: 0) {
                compactDetailCell(
                    symbol: "shield.lefthalf.filled",
                    label: "Monitor",
                    value: monitorSummary,
                    monospacedDigits: controller.status.monitor.pid != nil
                )
                Divider()
                compactDetailCell(
                    symbol: "shippingbox",
                    label: "Runtime",
                    value: controller.status.runtime.displayName,
                    monospacedDigits: false
                )
            }

            if controller.status.profile == .full {
                Divider()
                HStack(spacing: 0) {
                    compactDetailCell(
                        symbol: "safari",
                        label: "Web UI",
                        value: "\(controller.status.webui.url) · \(controller.status.webui.username)",
                        monospacedDigits: true
                    )
                    Divider()
                    compactDetailCell(
                        symbol: "folder",
                        label: "Downloads",
                        value: controller.status.config.downloadsPath ?? "Not configured",
                        monospacedDigits: false
                    )
                }
            } else {
                Divider()
                compactDetailCell(
                    symbol: "switch.2",
                    label: "Stack Profile",
                    value: "VPN Only (qBittorrent disabled)",
                    monospacedDigits: false
                )
            }

            if controller.status.proxy.enabled {
                Divider()
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Image(systemName: "network")
                            .font(.system(size: 12))
                            .foregroundStyle(.secondary)
                            .frame(width: 15, alignment: .center)
                        Text("Shared VPN Proxy")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        let proxySummary = controller.status.proxy.socks5Enabled
                            ? "\(controller.status.proxy.urlRedacted) · \(controller.status.proxy.socks5UrlRedacted)"
                            : "\(controller.status.proxy.urlRedacted) · \(controller.status.proxy.reachable ? "Reachable" : "Authenticated")"
                        Text(proxySummary)
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.primary)
                            .textSelection(.enabled)
                            .lineLimit(1)
                            .truncationMode(.middle)
                        Spacer(minLength: 6)
                        if controller.status.proxy.socks5Enabled {
                            Button("Copy SOCKS5h") {
                                Task {
                                    if await controller.copySocks5ProxyURL() {
                                        viewModel.copiedProxyBadge = "SOCKS5h URL copied"
                                    }
                                }
                            }
                            .buttonStyle(.link)
                            .font(.caption)
                            .disabled(!controller.status.proxy.credentialsConfigured)
                        }
                        Button("Copy Env") {
                            Task {
                                if await controller.copyProxyShellExport() {
                                    viewModel.copiedProxyBadge = "Shell export copied"
                                }
                            }
                        }
                        .buttonStyle(.link)
                        .font(.caption)
                        .disabled(!controller.status.proxy.credentialsConfigured)
                    }
                    if let telemetry = controller.status.proxy.telemetry {
                        HStack(spacing: 8) {
                            Spacer().frame(width: 15)
                            Text(
                                "\(telemetry.activeConnections) active · "
                                    + "↑ \(TorrentFormatters.formatBytes(telemetry.bytesSent)) "
                                    + "↓ \(TorrentFormatters.formatBytes(telemetry.bytesReceived)) · "
                                    + "\(telemetry.ssrfBlocked) blocked"
                            )
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                        }
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 7)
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

    private var vpnExitDetailCell: some View {
        let flag = controller.countryFlagPrefix(for: controller.status.vpn.country)
        return HStack(alignment: .center, spacing: 8) {
            Image(systemName: "globe")
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .frame(width: 15, alignment: .center)
                .accessibilityHidden(true)
            Text("VPN Exit")
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 58, alignment: .leading)
            Button {
                viewModel.showCountryPopover.toggle()
                if viewModel.showCountryPopover {
                    Task {
                        async let c1: Void = controller.refreshConfig()
                        async let c2: Void = controller.loadCountries(forMode: nil)
                        _ = await (c1, c2)
                    }
                }
            } label: {
                HStack(spacing: 4) {
                    if let flag {
                        Text(flag).font(.caption)
                    }
                    Text(vpnExitSummary)
                        .font(controller.status.vpn.exitIp != nil ? .caption.monospacedDigit() : .caption)
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                    Image(systemName: "chevron.down")
                        .font(.system(size: 8, weight: .semibold))
                        .foregroundStyle(.secondary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!controller.canMutateStack)
            .help("Click to switch VPN exit country")
            .popover(isPresented: $viewModel.showCountryPopover, arrowEdge: .bottom) {
                QuickCountryPickerView(
                    controller: controller,
                    searchText: $viewModel.countryPopoverSearch,
                    maxListHeight: 280,
                    onSelectDone: { viewModel.showCountryPopover = false },
                    onOpenVPNSettings: {
                        viewModel.showCountryPopover = false
                        openNativeSettings(tab: .vpn)
                    }
                )
                .frame(width: 310)
                .padding(8)
            }
            Spacer(minLength: 4)
            if controller.status.vpn.exitIp != nil {
                Button {
                    if controller.copyExitIP() {
                        viewModel.copyExitIPTask?.cancel()
                        viewModel.copiedExitIP = true
                        viewModel.copyExitIPTask = Task { @MainActor in
                            try? await Task.sleep(nanoseconds: 2_000_000_000)
                            guard !Task.isCancelled else { return }
                            viewModel.copiedExitIP = false
                        }
                    }
                } label: {
                    if viewModel.copiedExitIP {
                        HStack(spacing: 3) {
                            Image(systemName: "checkmark")
                            Text("Copied")
                        }
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.green)
                    } else {
                        Image(systemName: "doc.on.doc")
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                    }
                }
                .buttonStyle(.plain)
                .help("Copy Exit IP")
                .accessibilityLabel("Copy Exit IP")
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var portAndModeDetailCell: some View {
        HStack(alignment: .center, spacing: 8) {
            Image(systemName: "arrow.left.arrow.right")
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .frame(width: 15, alignment: .center)
                .accessibilityHidden(true)
            Text("Port")
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 44, alignment: .leading)
            Menu {
                ForEach(VpnModeOption.allCases) { option in
                    let isCurrent = controller.effectiveVpnMode == option
                    let isDisabled = (controller.status.profile == .vpnOnly && option == .portForwarding)
                    Button {
                        Task { await controller.quickSelectMode(option) }
                    } label: {
                        HStack {
                            if isCurrent { Image(systemName: "checkmark") }
                            Text(
                                isDisabled
                                    ? "\(option.menuBarShortTitle) (Full profile only)"
                                    : option.displayTitle
                            )
                        }
                    }
                    .disabled(isDisabled)
                }
            } label: {
                Text(forwardedPortSummary)
                    .font(controller.status.vpn.forwardedPort != nil ? .caption.monospacedDigit() : .caption)
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .disabled(!controller.canMutateStack)
            .help("Click to switch VPN mode")

            Spacer(minLength: 4)

            if controller.status.profile == .full
                && controller.status.state == .running
                && torrents.authState == .authenticated {
                ConnectionReachabilityPill(
                    connectionStatus: torrents.transferInfo.connectionStatus,
                    vpnMode: controller.effectiveVpnMode
                )
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func compactDetailCell(
        symbol: String,
        label: String,
        value: String,
        monospacedDigits: Bool
    ) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: symbol)
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .frame(width: 15, alignment: .center)
                .accessibilityHidden(true)
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 58, alignment: .leading)
            Text(value)
                .font(monospacedDigits ? .caption.monospacedDigit() : .caption)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .lineLimit(1)
                .truncationMode(.middle)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Transfers HUD Card

    private var transfersSection: some View {
        let filtered = torrents.filteredTorrents(filter: viewModel.torrentFilter)
        let isAuthed = controller.status.state == .running && torrents.authState == .authenticated
        let selectedItems = torrents.selectedTorrents

        return VStack(alignment: .leading, spacing: 0) {
            // Header: title, interactive Turtle Mode, sleep pill, auto-stop, live speed + 5m sparkline
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Text("Transfers")
                        .font(.callout.weight(.semibold))

                    if isAuthed {
                        Button {
                            Task { _ = try? await torrents.toggleTurtleMode() }
                        } label: {
                            Label(
                                torrents.isTurtleModeEnabled ? "Turtle On" : "Turtle",
                                systemImage: "tortoise.fill"
                            )
                            .font(.caption2.weight(.semibold))
                        }
                        .buttonStyle(.bordered)
                        .tint(torrents.isTurtleModeEnabled ? .orange : .secondary)
                        .controlSize(.mini)
                        .help("Toggle Turtle Mode / Alternative Speed Limits (⇧⌘T)")
                    }

                    if powerGuard.isPreventingSleep {
                        Label("Keeping Mac Awake", systemImage: "bolt.shield.fill")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(Color.secondary.opacity(0.12))
                            )
                    }

                    Spacer()

                    if isAuthed {
                        HStack(spacing: 12) {
                            Toggle(
                                isOn: Binding(
                                    get: { powerGuard.isAutoStopActive },
                                    set: { _ = powerGuard.setAutoStopWhenDone($0) }
                                )
                            ) {
                                Text("Stop VPN when done")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            .toggleStyle(.checkbox)
                            .controlSize(.small)
                            .disabled(!powerGuard.isAutoStopActive && !powerGuard.canArmAutoStop)
                            .help(
                                powerGuard.canArmAutoStop || powerGuard.isAutoStopActive
                                    ? "Automatically stop the VPN after active downloads finish (15s grace window)."
                                    : "Start a download first to arm automatic VPN stop."
                            )

                            Text("↓ \(TorrentFormatters.formatSpeed(torrents.transferInfo.dlInfoSpeed))")
                                .foregroundStyle(torrents.isTurtleModeEnabled ? Color.orange : Color.accentColor)
                            Text("↑ \(TorrentFormatters.formatSpeed(torrents.transferInfo.upInfoSpeed))")
                                .foregroundStyle(Color.green)
                        }
                        .font(.caption.monospacedDigit().weight(.medium))
                    }
                }

                if isAuthed {
                    SpeedSparklineView(
                        history: torrents.speedHistory,
                        downloadCapBytesPerSec: torrents.transferInfo.dlRateLimit,
                        uploadCapBytesPerSec: torrents.transferInfo.upRateLimit,
                        isTurtleMode: torrents.isTurtleModeEnabled
                    )
                }

                // Filter segmented control + Search + Sort + Add + Context-aware Pause/Resume All + Overflow
                HStack(spacing: 8) {
                    Picker("", selection: $viewModel.torrentFilter) {
                        Text("Active (\(torrents.activeCount))").tag(TorrentFilter.active)
                        Text("All (\(torrents.torrents.count))").tag(TorrentFilter.all)
                        Text("Completed (\(torrents.completedCount))").tag(TorrentFilter.completed)
                        Text("Issues (\(torrents.issuesCount))").tag(TorrentFilter.issues)
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .controlSize(.small)
                    .frame(maxWidth: 340)

                    Spacer(minLength: 4)

                    Menu {
                        Button("Open .torrent File…") { openTorrentFilePicker() }
                        Button("Paste Magnet Link") { torrents.pasteMagnetFromClipboard() }
                    } label: {
                        Label("Add…", systemImage: "plus")
                    }
                    .menuStyle(.borderedButton)
                    .controlSize(.small)
                    .fixedSize()

                    if torrents.clipboardMagnet != nil {
                        Button {
                            if let clip = torrents.clipboardMagnet {
                                torrents.pendingAddDraft = clip
                            }
                        } label: {
                            Label("Paste Magnet", systemImage: "doc.on.clipboard")
                        }
                        .buttonStyle(.bordered)
                        .tint(.accentColor)
                        .controlSize(.small)
                    }

                    // Context-aware single Pause All / Resume All + Overflow menu
                    Button {
                        Task {
                            if torrents.hasAnyUnpausedTorrent {
                                await torrents.pauseAll()
                            } else {
                                await torrents.resumeAll()
                            }
                        }
                    } label: {
                        Label(
                            torrents.hasAnyUnpausedTorrent ? "Pause All" : "Resume All",
                            systemImage: torrents.hasAnyUnpausedTorrent ? "pause.fill" : "play.fill"
                        )
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!isAuthed || torrents.torrents.isEmpty)

                    Menu {
                        Button("Pause All Torrents") { Task { await torrents.pauseAll() } }
                        Button("Resume All Torrents") { Task { await torrents.resumeAll() } }
                        Divider()
                        Button("Force Reannounce All") { Task { _ = await torrents.reannounce(hashes: ["all"]) } }
                        Button("Select All Visible (⌘A)") { torrents.selectAll(visibleOrder: filtered) }
                            .disabled(filtered.isEmpty)
                        Divider()
                        Button("Bandwidth & Seeding Settings…") { openNativeSettings(tab: .transfers) }
                    } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .frame(width: 24)
                    .disabled(!isAuthed)
                    .help("More Transfer Actions")
                }

                // Search bar + Sort picker row
                if isAuthed {
                    HStack(spacing: 8) {
                        HStack(spacing: 6) {
                            Image(systemName: "magnifyingglass")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            TextField("Search transfers (⌘F)…", text: $torrents.searchQuery)
                                .textFieldStyle(.plain)
                                .font(.caption)
                                .focused($isSearchFocused)
                            if !torrents.searchQuery.isEmpty {
                                Button {
                                    torrents.searchQuery = ""
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(Color(nsColor: .textBackgroundColor))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                        )

                        Menu {
                            ForEach(TorrentSortOption.allCases) { opt in
                                Button {
                                    torrents.chooseSortOption(opt)
                                } label: {
                                    HStack {
                                        if torrents.sortOption == opt {
                                            Image(systemName: torrents.sortAscending ? "chevron.up" : "chevron.down")
                                        }
                                        Text(opt.title)
                                    }
                                }
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "arrow.up.arrow.down")
                                    .font(.caption2)
                                Text("Sort: \(torrents.sortOption.title)")
                                    .font(.caption)
                                Image(systemName: torrents.sortAscending ? "chevron.up" : "chevron.down")
                                    .font(.system(size: 8, weight: .semibold))
                            }
                        }
                        .menuStyle(.borderedButton)
                        .controlSize(.small)
                        .fixedSize()
                    }
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)

            // Inline Multi-Select Bulk Action Bar
            if isAuthed && selectedItems.count > 1 {
                Divider()
                HStack(spacing: 8) {
                    Text("\(selectedItems.count) selected")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Color.accentColor)

                    Button {
                        Task { await torrents.pause(hashes: selectedItems.map(\.hash)) }
                    } label: {
                        Label("Pause", systemImage: "pause.fill")
                    }
                    .controlSize(.mini)

                    Button {
                        Task { await torrents.resume(hashes: selectedItems.map(\.hash)) }
                    } label: {
                        Label("Resume", systemImage: "play.fill")
                    }
                    .controlSize(.mini)

                    Button {
                        Task { _ = await torrents.reannounce(hashes: selectedItems.map(\.hash)) }
                    } label: {
                        Label("Reannounce", systemImage: "antenna.radiowaves.left.and.right")
                    }
                    .controlSize(.mini)

                    Button {
                        Task { _ = await torrents.recheck(hashes: selectedItems.map(\.hash)) }
                    } label: {
                        Label("Recheck", systemImage: "checkmark.arrow.trianglehead.counterclockwise")
                    }
                    .controlSize(.mini)

                    Button {
                        viewModel.isInspectorPresented = true
                    } label: {
                        Label("Inspect", systemImage: "sidebar.right")
                    }
                    .controlSize(.mini)

                    Button(role: .destructive) {
                        torrents.removeConfirmationTargets = selectedItems
                    } label: {
                        Label("Remove…", systemImage: "trash")
                    }
                    .controlSize(.mini)

                    Spacer()

                    Button("Clear") {
                        torrents.clearSelection()
                    }
                    .buttonStyle(.link)
                    .font(.caption)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .background(Color.accentColor.opacity(0.08))
            }

            Divider()

            // Hidden keyboard shortcut handlers (focus-safe)
            hiddenShortcutControls(filtered: filtered, isAuthed: isAuthed)

            if controller.status.state != .running {
                HStack(spacing: 8) {
                    Image(systemName: "shield.slash")
                        .foregroundStyle(.secondary)
                    Text("Start the VPN to view and manage live transfers. Any .torrent or magnet added now will queue safely.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .padding(14)
            } else if case let .needsPassword(reason) = torrents.authState {
                TorrentConnectCardView(
                    reason: reason,
                    isSigningIn: torrents.isSigningIn,
                    compact: false,
                    onSignIn: { password in
                        Task { _ = await torrents.signInAndSave(password: password) }
                    }
                )
                .padding(12)
            } else if filtered.isEmpty {
                VStack(spacing: 4) {
                    Text(
                        !torrents.searchQuery.isEmpty
                            ? "No transfers match '\(torrents.searchQuery)'"
                            : (torrents.torrents.isEmpty
                                ? "No torrents yet"
                                : "No torrents in \(viewModel.torrentFilter.title)")
                    )
                    .font(.callout.weight(.medium))
                    .foregroundStyle(.secondary)
                    Text("Use + Add…, open a file (⌘O), paste a magnet link (⌘V), or drop a .torrent anywhere.")
                        .font(.caption)
                        .foregroundStyle(.tertiary)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 22)
            } else {
                LazyVStack(spacing: 0) {
                    ForEach(Array(filtered.enumerated()), id: \.element.id) { idx, item in
                        if idx > 0 { Divider().padding(.leading, 14) }
                        let rowSelected = torrents.selectedTorrentHashes.contains(item.hash)
                        let contextTargets: [TorrentItem] = rowSelected && selectedItems.count > 1
                            ? selectedItems
                            : [item]
                        let contextHashes = contextTargets.map(\.hash)

                        TorrentRowView(
                            item: item,
                            compact: false,
                            isSelected: rowSelected,
                            revealActionsOnHover: true,
                            onSelect: { modifier in
                                isSearchFocused = false
                                torrents.selectTorrent(
                                    hash: item.hash,
                                    modifier: modifier,
                                    visibleOrder: filtered
                                )
                            },
                            onDoubleClick: {
                                isSearchFocused = false
                                torrents.selectTorrent(hash: item.hash, modifier: .single, visibleOrder: filtered)
                                if item.isCompleted {
                                    torrents.playTorrent(item: item)
                                } else {
                                    viewModel.isInspectorPresented = true
                                }
                            },
                            onTogglePause: {
                                Task {
                                    if item.state.isPaused {
                                        await torrents.resume(hash: item.hash)
                                    } else {
                                        await torrents.pause(hash: item.hash)
                                    }
                                }
                            },
                            onReveal: { torrents.revealInFinder(item: item) },
                            onInspect: {
                                torrents.selectTorrent(hash: item.hash, modifier: .single, visibleOrder: filtered)
                                viewModel.isInspectorPresented = true
                            },
                            onRemove: { torrents.removeConfirmationTargets = [item] },
                            contextActions: TorrentRowContextActions(
                                targetCount: contextTargets.count,
                                queueingEnabled: torrents.transferInfo.queueing,
                                onTogglePause: {
                                    Task {
                                        if contextTargets.count > 1 {
                                            if contextTargets.contains(where: { !$0.state.isPaused }) {
                                                await torrents.pause(hashes: contextHashes)
                                            } else {
                                                await torrents.resume(hashes: contextHashes)
                                            }
                                        } else if item.state.isPaused {
                                            await torrents.resume(hash: item.hash)
                                        } else {
                                            await torrents.pause(hash: item.hash)
                                        }
                                    }
                                },
                                onForceStart: { enabled in
                                    Task { _ = await torrents.setForceStart(hashes: contextHashes, enabled: enabled) }
                                },
                                onReveal: { torrents.revealInFinder(item: item) },
                                onPlay: { torrents.playTorrent(item: item) },
                                onInspect: {
                                    if !rowSelected {
                                        torrents.selectTorrent(hash: item.hash, modifier: .single, visibleOrder: filtered)
                                    }
                                    viewModel.isInspectorPresented = true
                                },
                                onReannounce: {
                                    Task { _ = await torrents.reannounce(hashes: contextHashes) }
                                },
                                onRecheck: {
                                    Task { _ = await torrents.recheck(hashes: contextHashes) }
                                },
                                onQueuePriority: { action in
                                    Task { _ = await torrents.setQueuePriority(hashes: contextHashes, action: action) }
                                },
                                onCopyMagnet: {
                                    _ = torrents.copyMagnetLink(item: item)
                                },
                                onExportTorrent: {
                                    TorrentExportCoordinator.exportTorrentWithSavePanel(
                                        item: item, torrents: torrents
                                    )
                                },
                                onRemove: {
                                    torrents.removeConfirmationTargets = contextTargets
                                }
                            )
                        )
                        .equatable()
                    }
                }
            }

            Divider()

            // Compact Transfers Health & Totals Footer Strip
            HStack(spacing: 10) {
                if isAuthed {
                    if let freeBytes = diskGuard.effectiveFreeBytes ?? torrents.transferInfo.freeSpaceOnDisk {
                        Label(
                            "\(TorrentFormatters.formatBytes(freeBytes)) free",
                            systemImage: "internaldrive"
                        )
                        .foregroundStyle(diskGuard.isLowDiskWarningOrPaused ? Color.orange : Color.secondary)
                    }

                    Text("·").foregroundStyle(.quaternary)

                    if controller.status.trackerMode == .privateTrackers {
                        Text("DHT Off (Private)")
                            .foregroundStyle(.secondary)
                    } else {
                        Text("DHT: \(torrents.transferInfo.dhtNodes)")
                            .foregroundStyle(.secondary)
                    }

                    Text("·").foregroundStyle(.quaternary)

                    Text(
                        "Session ↓ \(TorrentFormatters.formatBytes(torrents.transferInfo.dlInfoData)) ↑ \(TorrentFormatters.formatBytes(torrents.transferInfo.upInfoData))"
                    )
                    .foregroundStyle(.secondary)

                    Spacer(minLength: 4)

                    if torrents.transferInfo.alltimeDl > 0 || torrents.transferInfo.alltimeUl > 0 {
                        Text(
                            "All-time ↓ \(TorrentFormatters.formatBytes(torrents.transferInfo.alltimeDl)) ↑ \(TorrentFormatters.formatBytes(torrents.transferInfo.alltimeUl)) · R \(torrents.transferInfo.globalRatio)"
                        )
                        .foregroundStyle(.tertiary)
                    }
                } else {
                    Spacer()
                    Text("Drop .torrent files or magnet links anywhere to add safely via VPN")
                        .foregroundStyle(.secondary)
                    Spacer()
                }
            }
            .font(.caption2.monospacedDigit())
            .lineLimit(1)
            .padding(.horizontal, 14)
            .padding(.vertical, 6)
        }
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
        .onKeyPress(.upArrow) {
            guard !isSearchFocused else { return .ignored }
            let extend = NSEvent.modifierFlags.contains(.shift)
            torrents.moveSelection(delta: -1, extend: extend, visibleOrder: filtered)
            return .handled
        }
        .onKeyPress(.downArrow) {
            guard !isSearchFocused else { return .ignored }
            let extend = NSEvent.modifierFlags.contains(.shift)
            torrents.moveSelection(delta: 1, extend: extend, visibleOrder: filtered)
            return .handled
        }
        .onKeyPress(.space) {
            guard !isSearchFocused, isAuthed, !torrents.selectedTorrentHashes.isEmpty else {
                return .ignored
            }
            Task { await torrents.togglePauseForSelection() }
            return .handled
        }
        .onKeyPress(.escape) {
            if isSearchFocused {
                torrents.searchQuery = ""
                isSearchFocused = false
                return .handled
            }
            if !torrents.selectedTorrentHashes.isEmpty {
                torrents.clearSelection()
                return .handled
            }
            return .ignored
        }
    }

    @ViewBuilder
    private func hiddenShortcutControls(filtered: [TorrentItem], isAuthed: Bool) -> some View {
        ZStack {
            Button("") {
                isSearchFocused = true
            }
            .keyboardShortcut("f", modifiers: .command)

            Button("") {
                openTorrentFilePicker()
            }
            .keyboardShortcut("o", modifiers: .command)

            if !isSearchFocused {
                Button("") {
                    torrents.pasteMagnetFromClipboard()
                }
                .keyboardShortcut("v", modifiers: .command)

                Button("") {
                    torrents.selectAll(visibleOrder: filtered)
                }
                .keyboardShortcut("a", modifiers: .command)
                .disabled(!isAuthed || filtered.isEmpty)

                Button("") {
                    let targets = torrents.selectedTorrents
                    if !targets.isEmpty {
                        torrents.removeConfirmationTargets = targets
                    }
                }
                .keyboardShortcut(.delete, modifiers: .command)
                .disabled(!isAuthed || torrents.selectedTorrentHashes.isEmpty)
            }
        }
        .frame(width: 0, height: 0)
        .opacity(0)
        .accessibilityHidden(true)
    }

    private func openTorrentFilePicker() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        if let torrentType = UTType("org.bittorrent.torrent") {
            panel.allowedContentTypes = [torrentType]
        }
        if panel.runModal() == .OK {
            torrents.handleIncomingURLs(panel.urls)
        }
    }

    private var vpnExitSummary: String {
        let loc = controller.status.vpn.locationLabel
        let ip = controller.status.vpn.exitIp
        switch (loc, ip) {
        case let (l?, i?): return "\(i) · \(l)"
        case let (l?, nil): return l
        case let (nil, i?): return i
        case (nil, nil): return "Not connected"
        }
    }

    private var forwardedPortSummary: String {
        let rawMode = controller.status.vpn.mode ?? controller.status.config.vpnMode
        let modeLabel = rawMode.map {
            VpnModeOption(rawValue: $0)?.shortTitle ?? $0
        }
        if let port = controller.status.vpn.forwardedPort {
            if let modeLabel {
                return "\(port) · \(modeLabel)"
            }
            return "\(port)"
        }
        if let modeLabel {
            return "Off · \(modeLabel)"
        }
        return "Off"
    }

    private var monitorSummary: String {
        if controller.status.monitor.running {
            let pid = controller.status.monitor.pid.map { "PID \($0)" } ?? "active"
            let readiness = controller.status.monitor.ready ? "Ready" : "Initial check"
            return "Watching (\(pid) · \(readiness))"
        }
        return "Not running"
    }

    private var activityLogSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 12) {
                Label("Activity Output", systemImage: "terminal")
                    .font(.callout.weight(.semibold))
                Spacer()
                if let exportedURL = viewModel.lastExportedDiagnosticsURL {
                    HStack(spacing: 4) {
                        Text("Saved")
                            .font(.caption)
                            .foregroundStyle(.green)
                        Button("Reveal") {
                            NSWorkspace.shared.activateFileViewerSelecting([exportedURL])
                        }
                        .buttonStyle(.link)
                        .font(.caption)
                    }
                }
                Button {
                    DiagnosticsExportHelper.presentSavePanel(controller: controller) { url in
                        viewModel.lastExportedDiagnosticsURL = url
                    }
                } label: {
                    Label("Export Diagnostics…", systemImage: "square.and.arrow.up")
                }
                .buttonStyle(.link)
                .font(.callout)
                .disabled(controller.busyOperation != nil)
                Button {
                    controller.openMonitorLog()
                } label: {
                    Label("Open Monitor Log", systemImage: "doc.text")
                }
                .buttonStyle(.link)
                .font(.callout)
            }

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 3) {
                        if controller.liveLogLines.isEmpty {
                            Text("No output from this session yet. Click Open Monitor Log to view historical checks.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        } else {
                            ForEach(Array(controller.liveLogLines.enumerated()), id: \.offset) { idx, line in
                                Text(line)
                                    .font(.system(.caption, design: .monospaced))
                                    .foregroundStyle(.primary)
                                    .textSelection(.enabled)
                                    .id(idx)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                }
                .onAppear {
                    if let last = controller.liveLogLines.indices.last {
                        proxy.scrollTo(last, anchor: .bottom)
                    }
                }
                .onChange(of: controller.liveLogLines.count) { _, count in
                    if count > 0 {
                        proxy.scrollTo(count - 1, anchor: .bottom)
                    }
                }
            }
            .frame(height: 120)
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
