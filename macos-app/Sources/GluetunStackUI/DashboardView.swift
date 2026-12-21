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
    @ObservationIgnored var copyProxyTask: Task<Void, Never>?
    public var torrentFilter: TorrentFilter = .active
    public var isDropTargeted: Bool = false

    public init(showActivityLog: Bool = false, isInspectorPresented: Bool = false) {
        self.showActivityLog = showActivityLog
        self.isInspectorPresented = isInspectorPresented
    }

    /// Shows a short confirmation in the proxy row, cleared after 2 seconds.
    func flashProxyBadge(_ text: String) {
        copyProxyTask?.cancel()
        copiedProxyBadge = text
        copyProxyTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            guard !Task.isCancelled else { return }
            self?.copiedProxyBadge = nil
        }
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
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @FocusState private var isSearchFocused: Bool
    @FocusState private var isListFocused: Bool

    private static let activityLogAnchor = "activity-log"
    /// Label column width in the details card. Fits "Downloads" at 11 pt.
    private static let detailLabelWidth: CGFloat = 58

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
            statusHeader(appearance)

            Divider()

            ScrollViewReader { scrollProxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        if controller.operationProgress.isVisible {
                            OperationStepperCardView(
                                tracker: controller.operationProgress,
                                isRunning: controller.busyOperation != nil,
                                onShowLog: { setActivityLogVisible(true) },
                                onDismiss: controller.busyOperation == nil
                                    ? { controller.operationProgress.reset() }
                                    : nil
                            )
                            .transition(Motion.banner(reduceMotion: reduceMotion))
                        }
                        bannersSection
                        detailsSection
                        if controller.status.profile == .full {
                            transfersSection
                        } else {
                            vpnOnlySection
                        }
                        if viewModel.showActivityLog {
                            activityLogSection
                                .id(Self.activityLogAnchor)
                                .transition(.opacity)
                        }
                    }
                    .padding(20)
                    .animation(Motion.stateChange, value: bannerInputs)
                    .animation(Motion.stateChange, value: controller.operationProgress.isVisible)
                    .animation(Motion.stateChange, value: viewModel.showActivityLog)
                }
                .onChange(of: viewModel.showActivityLog) { _, shown in
                    guard shown else { return }
                    DispatchQueue.main.async {
                        withAnimation(reduceMotion ? nil : Motion.stateChange) {
                            scrollProxy.scrollTo(Self.activityLogAnchor, anchor: .bottom)
                        }
                    }
                }
            }
            .overlay {
                if viewModel.isDropTargeted {
                    FrostedDropOverlayView(
                        stackProfile: controller.status.profile,
                        vpnReadyAndAuthed: torrents.isVPNReadyForTorrents && torrents.authState == .authenticated,
                        compact: false
                    )
                    .transition(.opacity)
                }
            }
            .animation(Motion.feedback, value: viewModel.isDropTargeted)
            .onDrop(
                of: [.fileURL, .url, .plainText],
                isTargeted: $viewModel.isDropTargeted
            ) { providers in
                handleTorrentDropProviders(providers, into: torrents)
            }
        }
        .frame(minWidth: 700, minHeight: 540)
        .toolbar { dashboardToolbar }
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
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didBecomeKeyNotification)) { _ in
            torrents.checkClipboardForMagnet()
        }
        .onChange(of: controller.lastErrorMessage) { _, err in
            if err != nil {
                setActivityLogVisible(true)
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
                set: { if !$0 { torrents.dismissPendingAddDraft() } }
            )
        ) {
            if let draft = torrents.pendingAddDraft {
                AddTorrentSheetView(
                    source: draft,
                    vpnIsReady: torrents.isVPNReadyForTorrents,
                    trackerMode: controller.status.trackerMode,
                    hostDownloadsPath: torrents.downloadsPath ?? controller.status.config.downloadsPath,
                    onCancel: { torrents.dismissPendingAddDraft() },
                    onSubmit: { options, startVpnIfNeeded in
                        torrents.dismissPendingAddDraft()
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

    private func setActivityLogVisible(_ visible: Bool) {
        withAnimation(reduceMotion ? nil : Motion.stateChange) {
            viewModel.showActivityLog = visible
        }
    }

    // MARK: - Header

    private func statusHeader(_ appearance: StatusAppearance) -> some View {
        HStack(spacing: 14) {
            StatusIconBadge(
                icon: appearance.menuBarIcon,
                tint: appearance.tint,
                size: 44
            )

            VStack(alignment: .leading, spacing: 3) {
                Text(appearance.title)
                    .font(.title3.weight(.semibold))
                    .foregroundStyle(.primary)
                let flagPrefix = controller.status.state == .running && controller.busyOperation == nil
                    ? (controller.countryFlagPrefix(for: controller.status.vpn.country).map { "\($0) " } ?? "")
                    : ""
                Text("\(flagPrefix)\(appearance.subtitle)")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            .accessibilityElement(children: .combine)
            .contentTransition(.opacity)

            Spacer(minLength: 12)

            primaryControl
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 15)
        .background(Color(nsColor: .controlBackgroundColor))
        .animation(Motion.stateChange, value: appearance.title)
    }

    @ToolbarContentBuilder
    private var dashboardToolbar: some ToolbarContent {
        // Shortcuts live in the VPN & Transfers and View menus so each is
        // defined once; the tooltips name them for discovery.
        ToolbarItemGroup(placement: .primaryAction) {
            Button {
                Task { await controller.checkConnection() }
            } label: {
                Label("Verify Connection", systemImage: "checkmark.shield")
            }
            .help("Verify Connection (⌘R)")
            .disabled(controller.busyOperation != nil || !controller.status.state.isActiveOrTransitioning)

            Button {
                Task { _ = await controller.reconnectStack(detail: "Rotating exit IP…") }
            } label: {
                Label("Rotate Exit IP", systemImage: "arrow.triangle.2.circlepath")
            }
            .help("Rotate Exit IP (⇧⌘R)")
            .disabled(!controller.canMutateStack || !controller.status.state.isActiveOrTransitioning)

            if controller.status.profile == .full {
                Button {
                    controller.openWebUI()
                } label: {
                    Label("Open qBittorrent Web UI", systemImage: "safari")
                }
                .help("Open qBittorrent Web UI (⇧⌘O)")
                .disabled(controller.status.state != .running)
            }

            Button {
                setActivityLogVisible(!viewModel.showActivityLog)
            } label: {
                Label(
                    viewModel.showActivityLog ? "Hide Activity Log" : "Show Activity Log",
                    systemImage: "terminal"
                )
            }
            .help(viewModel.showActivityLog ? "Hide Activity Log (⌘L)" : "Show Activity Log (⌘L)")

            if controller.status.profile == .full {
                Button {
                    viewModel.isInspectorPresented.toggle()
                } label: {
                    Label(
                        viewModel.isInspectorPresented ? "Hide Torrent Inspector" : "Show Torrent Inspector",
                        systemImage: "sidebar.right"
                    )
                }
                .help("Torrent Inspector (⌘I)")
                .disabled(controller.status.state != .running)
            }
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
                    .accessibilityLabel(busy.label)
                if isCancellable {
                    Button {
                        controller.cancelActiveOperation()
                    } label: {
                        Label("Cancel", systemImage: "xmark")
                    }
                }
            }
        } else if controller.status.state.isActiveOrTransitioning {
            // Stopping is routine; red stays reserved for leaks and failures.
            Button {
                Task { await controller.stopStack() }
            } label: {
                Label("Stop VPN", systemImage: "stop.fill")
            }
            .buttonStyle(.bordered)
            .disabled(!controller.canMutateStack)
            .help(
                controller.canMutateStack
                    ? "Stop the VPN and verify teardown"
                    : "Another stack operation is currently active."
            )
        } else {
            let plan = VPNStartPlan(
                runtime: controller.status.runtime,
                queuedTorrentCount: torrents.queuedTorrents.count
            )
            let startDisabled = !controller.canMutateStack || diskGuard.isDriveDetachedWhileStopped
            let start = {
                Task { await controller.startStack(autoStartVM: plan.wakesVM) }
            }
            let startHelp: String = {
                if diskGuard.isDriveDetachedWhileStopped {
                    return "Reconnect your external downloads drive before starting."
                }
                if !controller.canMutateStack {
                    return "Another stack operation is currently active."
                }
                return "Start the VPN and verify the kill switch"
            }()
            // Until a safety alert is acknowledged, Start is an ordinary
            // button so the alert's actions lead, not a restart.
            if controller.unacknowledgedAlert != nil {
                Button(action: { _ = start() }) {
                    Label(plan.title, systemImage: "play.fill")
                }
                .buttonStyle(.bordered)
                .disabled(startDisabled)
                .help("Review the alert below before starting again.")
            } else {
                Button(action: { _ = start() }) {
                    Label(plan.title, systemImage: "play.fill")
                }
                .buttonStyle(.borderedProminent)
                .disabled(startDisabled)
                .help(startHelp)
            }
        }
    }

    // MARK: - Banners

    /// Inputs that add or remove a banner, so one implicit animation covers
    /// every banner change.
    private struct BannerInputs: Equatable {
        let alertID: Int?
        let state: StackState
        let busy: Bool
        let diskAlert: String
        let autoStopCountdown: Bool
        let batteryGuard: Bool
        let lastError: String?
        let torrentError: String?
        let notice: String?
        let queuedCount: Int
        let lockActive: Bool
        let versionSkew: Bool
        let pendingRestart: Bool
        let updateVersion: String?
    }

    private var bannerInputs: BannerInputs {
        BannerInputs(
            alertID: controller.unacknowledgedAlert?.id,
            state: controller.status.state,
            busy: controller.busyOperation != nil,
            diskAlert: String(describing: diskGuard.alertState),
            autoStopCountdown: powerGuard.autoStopState.remainingCountdownSeconds != nil,
            batteryGuard: powerGuard.sleepBlockedByBatteryGuard,
            lastError: controller.lastErrorMessage,
            torrentError: torrents.errorMessage,
            notice: torrents.noticeMessage,
            queuedCount: torrents.queuedTorrents.count,
            lockActive: controller.status.lifecycleLock.active,
            versionSkew: controller.status.hasVersionSkew,
            pendingRestart: controller.pendingRestartToApply,
            updateVersion: controller.availableUpdate?.version
        )
    }

    @ViewBuilder
    private var bannersSection: some View {
        let bannerTransition = Motion.banner(reduceMotion: reduceMotion)

        if let alert = controller.unacknowledgedAlert {
            let info = SafetyAlertPresentation(alert: alert)
            NoticeBanner(
                symbol: info.symbolName,
                tint: info.tint,
                title: info.title,
                message: info.message,
                footnote: "Recorded \(info.recordedAt)",
                actions: [
                    NoticeAction("Open Monitor Log") { controller.openMonitorLog() },
                    NoticeAction("Export Diagnostics…") {
                        DiagnosticsExportHelper.presentSavePanel(controller: controller) { url in
                            viewModel.lastExportedDiagnosticsURL = url
                        }
                    },
                    NoticeAction("Acknowledge", isProminent: true) { controller.acknowledgeAlert() },
                ]
            )
            .help(alert.message)
            .transition(bannerTransition)
        }

        if controller.status.state == .runningUnmonitored && controller.busyOperation == nil {
            NoticeBanner(
                symbol: "eye.slash.fill",
                tint: .orange,
                title: "Safety Monitor Isn't Watching",
                message: "The containers are up, but no host monitor is checking the tunnel, so a failed check won't stop the stack automatically. Rechecking starts a new monitor; qBittorrent stops briefly.",
                actions: [
                    NoticeAction(
                        "Recheck & Restart Monitor",
                        isProminent: true,
                        isDisabled: !controller.canMutateStack
                    ) {
                        Task { await controller.startStack() }
                    },
                ]
            )
            .transition(bannerTransition)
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
            .transition(bannerTransition)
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
            .transition(bannerTransition)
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
            .transition(bannerTransition)
        case let .lowDiskWarning(freeBytes):
            NoticeBanner(
                symbol: "internaldrive.trianglebadge.exclamationmark",
                tint: .orange,
                title: "Low Disk Space Warning",
                message: "Only \(TorrentFormatters.formatBytes(freeBytes)) free on the downloads volume (warning threshold \(diskGuard.warnThresholdGiB) GiB)."
            )
            .transition(bannerTransition)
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
            .transition(bannerTransition)
        }

        if powerGuard.sleepBlockedByBatteryGuard {
            let pct = powerGuard.batterySnapshot.percentage.map { "\($0)%" } ?? "low"
            NoticeBanner(
                symbol: "battery.25",
                tint: .orange,
                title: "Sleep Prevention Paused (Battery Guard)",
                message: "Mac battery is at \(pct) (threshold \(powerGuard.batteryGuardThresholdPercent)%). Idle sleep is allowed until plugged in or above threshold."
            )
            .transition(bannerTransition)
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
            .transition(bannerTransition)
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
            .transition(bannerTransition)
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
            .transition(bannerTransition)
        }

        if !torrents.queuedTorrents.isEmpty && controller.status.state != .running {
            QueuedTorrentsBannerView(
                items: torrents.queuedTorrents,
                compact: false,
                onRemoveItem: { id in torrents.removeQueuedTorrent(id: id) },
                onClearAll: { torrents.clearQueuedTorrents() }
            )
            .transition(bannerTransition)
        }

        if controller.status.configured.runtimeSaved
            && !controller.status.state.isActiveOrTransitioning
            && controller.status.runtime.available == false
            && controller.busyOperation == nil {
            let runtimeName = controller.status.runtime.displayName
            let autoStartEnabled = (controller.configSnapshot?.value(for: "AUTO_START_VM") == "1")
                || (controller.status.config.autoStartVm == "1")
            NoticeBanner(
                symbol: "power.circle",
                tint: controller.status.runtime.supportsAutoWake ? StatusPalette.inProgress : .orange,
                title: "\(runtimeName) Is Stopped",
                message: autoStartEnabled
                    ? "Starting the VPN wakes it automatically and verifies the tunnel."
                    : controller.status.runtime.supportsAutoWake
                        ? "Wake VM & Start wakes it for this start. To wake it on every start, turn on Start the Container VM When Needed in Settings → Runtime."
                        : "Start your container runtime, then choose Start VPN."
            )
            .transition(bannerTransition)
        }

        if controller.status.lifecycleLock.active && controller.busyOperation == nil {
            NoticeBanner(
                symbol: "lock.fill",
                tint: StatusPalette.inProgress,
                title: "Another Operation Is Active",
                message: "A Terminal command currently holds the stack lifecycle lock. Controls unlock automatically when it finishes."
            )
            .transition(bannerTransition)
        }

        if controller.status.hasVersionSkew {
            NoticeBanner(
                symbol: "arrow.triangle.2.circlepath",
                tint: .orange,
                title: "Monitor Running Earlier Version",
                message: "The active monitor was started by version \(controller.status.monitorCodeVersion ?? "unknown") (installed: \(controller.status.codeVersion)). Restart the VPN to align them.",
                actions: [
                    NoticeAction("Restart VPN", isDisabled: !controller.canMutateStack) {
                        Task { await controller.restartStack() }
                    },
                ]
            )
            .transition(bannerTransition)
        }

        if controller.pendingRestartToApply && controller.status.state.isActiveOrTransitioning {
            NoticeBanner(
                symbol: "arrow.triangle.2.circlepath",
                tint: StatusPalette.inProgress,
                title: "Settings Saved — Restart VPN to Apply",
                message: "Your updated mode, countries, timezone, or monitor settings will apply on the next verified start.",
                actionTitle: "Restart VPN",
                onAction: {
                    Task { await controller.restartStack() }
                }
            )
            .transition(bannerTransition)
        }

        // An update notice never competes with a safety alert.
        if let update = controller.availableUpdate,
           controller.unacknowledgedAlert == nil,
           controller.status.state != .leak {
            NoticeBanner(
                symbol: "arrow.down.circle.fill",
                tint: StatusPalette.inProgress,
                title: "Gluetun Stack \(update.version) Is Available",
                message: "Before replacing the app, stop the VPN and quit Gluetun Stack first.",
                actionTitle: "View Release",
                onAction: { NSWorkspace.shared.open(update.releaseURL) }
            )
            .transition(bannerTransition)
        }
    }

    // MARK: - VPN & Stack Details

    private var detailsSection: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text("VPN & Stack")
                    .font(.headline)
                Spacer(minLength: 8)
                if controller.status.profile == .full && controller.status.trackerMode == .privateTrackers {
                    PrivateTrackersPill()
                }
            }
            .padding(.horizontal, 14)
            .padding(.top, 10)
            .padding(.bottom, 8)

            Divider()

            HStack(spacing: 0) {
                vpnExitDetailCell
                Divider()
                portAndModeDetailCell
            }
            Divider()
            HStack(spacing: 0) {
                compactDetailCell(
                    symbol: "eye",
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
                        value: controller.status.config.downloadsPath.map {
                            ($0 as NSString).abbreviatingWithTildeInPath
                        } ?? "Not configured",
                        monospacedDigits: false
                    )
                }
            } else {
                Divider()
                compactDetailCell(
                    symbol: "switch.2",
                    label: "Profile",
                    value: "VPN Only (qBittorrent off)",
                    monospacedDigits: false
                )
            }

            if controller.status.proxy.enabled {
                Divider()
                proxyDetailRow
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

    private var proxyDetailRow: some View {
        let proxy = controller.status.proxy
        return VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                detailIcon("network")
                detailLabel("Proxy")
                let proxyDisplay = proxy.socks5Enabled
                    ? "\(proxy.urlRedacted) · \(proxy.socks5UrlRedacted)"
                    : "\(proxy.urlRedacted) · \(proxy.reachable ? "Reachable" : "Authenticated")"
                Text(proxyDisplay)
                .font(.callout.monospacedDigit())
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .lineLimit(1)
                .truncationMode(.middle)
                .help(proxyDisplay)
                Spacer(minLength: 0)
            }
            HStack(spacing: 12) {
                Button("Copy URL") {
                    Task {
                        if await controller.copyProxyURL() {
                            viewModel.flashProxyBadge("Proxy URL copied")
                        }
                    }
                }
                .help("Copy authenticated HTTP/HTTPS proxy URL")
                if proxy.socks5Enabled {
                    Button("Copy SOCKS5h URL") {
                        Task {
                            if await controller.copySocks5ProxyURL() {
                                viewModel.flashProxyBadge("SOCKS5h URL copied")
                            }
                        }
                    }
                    .help("Copy authenticated SOCKS5h proxy URL")
                }
                Button("Copy Shell Export") {
                    Task {
                        if await controller.copyProxyShellExport() {
                            viewModel.flashProxyBadge("Shell export copied")
                        }
                    }
                }
                .help("Copy HTTP_PROXY, HTTPS_PROXY, and ALL_PROXY shell exports")
                if let badge = viewModel.copiedProxyBadge {
                    Label {
                        Text(badge).foregroundStyle(.secondary)
                    } icon: {
                        Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                    }
                    .transition(.opacity)
                }
                Spacer(minLength: 0)
                if let telemetry = proxy.telemetry {
                    Text(
                        "\(telemetry.activeConnections) active · "
                            + "↑ \(TorrentFormatters.formatBytes(telemetry.bytesSent)) "
                            + "↓ \(TorrentFormatters.formatBytes(telemetry.bytesReceived)) · "
                            + "\(telemetry.ssrfBlocked) blocked"
                    )
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .help("Active proxy connections, bytes transferred, and blocked private-network/SSRF requests.")
                }
            }
            // Indent the actions under the value column: icon, gap, label, gap.
            .padding(.leading, 15 + 8 + Self.detailLabelWidth + 8)
            .buttonStyle(.link)
            .font(.subheadline)
            .disabled(!proxy.credentialsConfigured)
            .animation(Motion.feedback, value: viewModel.copiedProxyBadge)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
    }

    private func detailIcon(_ symbol: String) -> some View {
        Image(systemName: symbol)
            .font(.system(size: 12))
            .foregroundStyle(.secondary)
            .frame(width: 15, alignment: .center)
            .accessibilityHidden(true)
    }

    private func detailLabel(_ text: String) -> some View {
        Text(text)
            .font(.subheadline)
            .foregroundStyle(.secondary)
            .lineLimit(1)
            .frame(width: Self.detailLabelWidth, alignment: .leading)
    }

    private var vpnExitDetailCell: some View {
        let flag = controller.countryFlagPrefix(for: controller.status.vpn.country)
        return HStack(alignment: .center, spacing: 8) {
            detailIcon("globe")
            detailLabel("VPN Exit")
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
                        Text(flag).font(.callout)
                    }
                    // Narrow windows drop the IP first and keep the place.
                    ViewThatFits(in: .horizontal) {
                        Text(vpnExitSummary)
                        Text(controller.status.vpn.locationLabel ?? vpnExitSummary)
                    }
                    .font(.callout.monospacedDigit())
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    Image(systemName: "chevron.down")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!controller.canMutateStack)
            .help("\(vpnExitSummary). Click to switch the VPN exit country.")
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
                            Image(systemName: "checkmark.circle.fill")
                                .foregroundStyle(.green)
                            Text("Copied")
                                .foregroundStyle(.secondary)
                        }
                        .font(.subheadline.weight(.medium))
                    } else {
                        Image(systemName: "doc.on.doc")
                            .font(.system(size: 12))
                            .foregroundStyle(.secondary)
                            .frame(width: 22, height: 22)
                            .contentShape(Rectangle())
                    }
                }
                .buttonStyle(.plain)
                .help("Copy Exit IP")
                .accessibilityLabel("Copy Exit IP")
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var portAndModeDetailCell: some View {
        HStack(alignment: .center, spacing: 8) {
            detailIcon("arrow.left.arrow.right")
            detailLabel("Port")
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
                    .font(.callout.monospacedDigit())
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
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func compactDetailCell(
        symbol: String,
        label: String,
        value: String,
        monospacedDigits: Bool
    ) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            detailIcon(symbol)
            detailLabel(label)
            Text(value)
                .font(monospacedDigits ? .callout.monospacedDigit() : .callout)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .lineLimit(1)
                .truncationMode(.middle)
                .help(value)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - VPN-Only Profile

    private var vpnOnlySection: some View {
        let proxyEnabled = controller.status.proxy.enabled
        return VStack(alignment: .leading, spacing: 8) {
            Text("VPN-Only Profile")
                .font(.headline)
            Text(
                proxyEnabled
                    ? "qBittorrent is off in this profile. Apps you point at the shared VPN proxy above send their traffic through the tunnel."
                    : "qBittorrent is off in this profile, and so is the shared VPN proxy. Turn on the proxy to send other apps through the tunnel, or switch to the Full profile for torrents."
            )
            .font(.callout)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
            Button(proxyEnabled ? "VPN Settings…" : "Set Up Proxy or Profile…") {
                openNativeSettings(tab: .vpn)
            }
            .padding(.top, 2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
    }

    // MARK: - Transfers HUD Card

    private func speedLabel(
        _ bytesPerSecond: Int64,
        symbol: String,
        tint: Color,
        name: String
    ) -> some View {
        HStack(spacing: 3) {
            Image(systemName: symbol)
                .font(.caption.weight(.bold))
                .foregroundStyle(tint)
            Text(TorrentFormatters.formatSpeed(bytesPerSecond))
                .foregroundStyle(.primary)
        }
        .font(.callout.monospacedDigit())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(name) \(TorrentFormatters.formatSpeed(bytesPerSecond))")
    }

    /// Add… plus a one-click Paste Magnet when the clipboard holds one. The
    /// title row hosts it while the list is offline, so adding (which queues
    /// until the tunnel is verified) never sits alone on its own row.
    @ViewBuilder
    private var addTorrentControls: some View {
        Menu {
            Button("Open .torrent File…") { TorrentFilePicker.present(into: torrents) }
            Button("Paste Magnet Link") { torrents.pasteMagnetFromClipboard() }
        } label: {
            Label("Add…", systemImage: "plus")
        }
        .menuStyle(.borderedButton)
        .controlSize(.small)
        .fixedSize()
        .help("Add a torrent file (⌘O) or a magnet link (⌘V)")

        if let clip = torrents.clipboardMagnet {
            Button {
                torrents.addClipboardMagnet()
            } label: {
                Label("Paste Magnet", systemImage: "doc.on.clipboard")
            }
            .buttonStyle(.bordered)
            .tint(.accentColor)
            .controlSize(.small)
            .help("Add \"\(clip.displayName)\" from clipboard")
        }
    }

    private var transfersSection: some View {
        let filtered = torrents.filteredTorrents(filter: viewModel.torrentFilter)
        let isAuthed = controller.status.state == .running && torrents.authState == .authenticated
        let selectedItems = torrents.selectedTorrents

        return VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Text("Transfers")
                        .font(.headline)

                    if isAuthed {
                        Button {
                            Task { _ = try? await torrents.toggleTurtleMode() }
                        } label: {
                            Label(
                                torrents.isTurtleModeEnabled ? "Turtle Mode On" : "Turtle Mode",
                                systemImage: "tortoise.fill"
                            )
                        }
                        .buttonStyle(.bordered)
                        .tint(torrents.isTurtleModeEnabled ? .orange : nil)
                        .controlSize(.small)
                        .help("Turtle Mode applies the alternative speed limits (⇧⌘T)")
                    }

                    if powerGuard.isPreventingSleep {
                        Label("Keeping Mac Awake", systemImage: "bolt.shield.fill")
                            .font(.caption.weight(.medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(Color.secondary.opacity(0.12))
                            )
                            .help("Preventing idle Mac sleep while transfers are active. Configure in Settings → General.")
                    }

                    Spacer()

                    if !isAuthed {
                        addTorrentControls
                    }

                    if isAuthed {
                        HStack(spacing: 12) {
                            Toggle(
                                isOn: Binding(
                                    get: { powerGuard.isAutoStopActive },
                                    set: { _ = powerGuard.setAutoStopWhenDone($0) }
                                )
                            ) {
                                Text("Stop VPN when done")
                                    .font(.subheadline)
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

                            speedLabel(
                                torrents.transferInfo.dlInfoSpeed,
                                symbol: "arrow.down",
                                tint: torrents.isTurtleModeEnabled ? .orange : StatusPalette.download,
                                name: "Download"
                            )
                            speedLabel(
                                torrents.transferInfo.upInfoSpeed,
                                symbol: "arrow.up",
                                tint: StatusPalette.upload,
                                name: "Upload"
                            )
                        }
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

                // The filter counts, bulk controls and search appear only with a
                // live list; while the tunnel is down they would describe
                // torrents nobody can see, so Add… moves into the title row.
                if isAuthed {
                    HStack(spacing: 8) {
                        Picker("Filter", selection: $viewModel.torrentFilter) {
                            Text("Active (\(torrents.activeCount))").tag(TorrentFilter.active)
                            Text("All (\(torrents.torrents.count))").tag(TorrentFilter.all)
                            Text("Completed (\(torrents.completedCount))").tag(TorrentFilter.completed)
                            Text("Issues (\(torrents.issuesCount))").tag(TorrentFilter.issues)
                        }
                        .labelsHidden()
                        .pickerStyle(.segmented)
                        .controlSize(.small)
                        .frame(maxWidth: 360)

                        Spacer(minLength: 4)

                        addTorrentControls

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
                        .disabled(torrents.torrents.isEmpty)
                        .help(
                            torrents.torrents.isEmpty
                                ? "No torrents loaded"
                                : (torrents.hasAnyUnpausedTorrent
                                    ? "Pause every active torrent in qBittorrent"
                                    : "Resume every paused torrent in qBittorrent")
                        )

                        Menu {
                            Button("Pause All Torrents") { Task { await torrents.pauseAll() } }
                            Button("Resume All Torrents") { Task { await torrents.resumeAll() } }
                            Divider()
                            Button("Force Reannounce All") { Task { _ = await torrents.reannounce(hashes: ["all"]) } }
                            Button("Select All Visible (⌘A)") { torrents.selectAll(visibleOrder: filtered) }
                                .disabled(filtered.isEmpty)
                            Divider()
                            Button("Speed & Seeding Settings…") { openNativeSettings(tab: .transfers) }
                        } label: {
                            Image(systemName: "ellipsis.circle")
                        }
                        .menuStyle(.borderlessButton)
                        .menuIndicator(.hidden)
                        .frame(width: 26)
                        .help("More Transfer Actions")
                        .accessibilityLabel("More Transfer Actions")
                    }
                }

                if isAuthed {
                    HStack(spacing: 8) {
                        HStack(spacing: 6) {
                            Image(systemName: "magnifyingglass")
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                                .accessibilityHidden(true)
                            TextField("Search transfers", text: $torrents.searchQuery)
                                .textFieldStyle(.plain)
                                .font(.callout)
                                .focused($isSearchFocused)
                                .help("Search transfers (⌘F)")
                            if !torrents.searchQuery.isEmpty {
                                Button {
                                    torrents.searchQuery = ""
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.subheadline)
                                        .foregroundStyle(.secondary)
                                }
                                .buttonStyle(.plain)
                                .help("Clear Search")
                                .accessibilityLabel("Clear Search")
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
                                Text("Sort: \(torrents.sortOption.title)")
                                Image(systemName: torrents.sortAscending ? "chevron.up" : "chevron.down")
                                    .font(.caption2.weight(.semibold))
                            }
                            .font(.callout)
                        }
                        .menuStyle(.borderedButton)
                        .controlSize(.small)
                        .fixedSize()
                        .help("Change transfer sort order and direction")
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
                        .font(.callout.weight(.semibold))
                        .foregroundStyle(.primary)

                    Button {
                        Task { await torrents.pause(hashes: selectedItems.map(\.hash)) }
                    } label: {
                        Label("Pause", systemImage: "pause.fill")
                    }
                    .help("Pause selected torrents")

                    Button {
                        Task { await torrents.resume(hashes: selectedItems.map(\.hash)) }
                    } label: {
                        Label("Resume", systemImage: "play.fill")
                    }
                    .help("Resume selected torrents")

                    Button {
                        Task { _ = await torrents.reannounce(hashes: selectedItems.map(\.hash)) }
                    } label: {
                        Label("Reannounce", systemImage: "antenna.radiowaves.left.and.right")
                    }
                    .help("Ask trackers immediately for fresh peers")

                    Button {
                        Task { _ = await torrents.recheck(hashes: selectedItems.map(\.hash)) }
                    } label: {
                        Label("Recheck", systemImage: "checkmark.arrow.trianglehead.counterclockwise")
                    }
                    .help("Verify downloaded data against piece hashes")

                    Button {
                        viewModel.isInspectorPresented = true
                    } label: {
                        Label("Inspect", systemImage: "sidebar.right")
                    }
                    .help("Open bulk limits and actions in Inspector (⌘I)")

                    Button(role: .destructive) {
                        torrents.removeConfirmationTargets = selectedItems
                    } label: {
                        Label("Remove…", systemImage: "trash")
                    }
                    .help("Remove selected torrents (⌘⌫)")

                    Spacer()

                    Button("Clear Selection") {
                        torrents.clearSelection()
                    }
                    .buttonStyle(.link)
                    .font(.subheadline)
                }
                .controlSize(.small)
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .background(Color.accentColor.opacity(0.08))
                .transition(.opacity)
            }

            Divider()

            // Hidden keyboard shortcut handlers (focus-safe)
            hiddenShortcutControls(filtered: filtered, isAuthed: isAuthed)

            if controller.status.state != .running {
                let message = TransfersUnavailableMessage.forState(
                    controller.status.state,
                    busy: controller.busyOperation
                )
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: message.symbolName)
                        .foregroundStyle(.secondary)
                        .accessibilityHidden(true)
                    Text(message.text)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(14)
            } else if case let .needsPassword(reason) = torrents.authState {
                TorrentConnectCardView(
                    reason: reason,
                    isSigningIn: torrents.isSigningIn,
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
                    Text("Choose Add…, open a .torrent file (⌘O), paste a magnet link (⌘V), or drop a .torrent anywhere in this window.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 22)
                .padding(.horizontal, 14)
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
                            isSelected: rowSelected,
                            isSelectionEmphasized: isListFocused,
                            revealActionsOnHover: true,
                            onSelect: { modifier in
                                isListFocused = true
                                torrents.selectTorrent(
                                    hash: item.hash,
                                    modifier: modifier,
                                    visibleOrder: filtered
                                )
                            },
                            onDoubleClick: {
                                isListFocused = true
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
                // Focusable so ↑/↓, ⇧↑/⇧↓ and Space reach the key handlers
                // below; selection color, not a ring, shows the focus.
                .focusable()
                .focused($isListFocused)
                .focusEffectDisabled()
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Transfers")
            }

            Divider()

            // Compact Transfers Health & Totals Footer Strip
            HStack(spacing: 10) {
                if isAuthed {
                    if let freeBytes = diskGuard.effectiveFreeBytes ?? torrents.transferInfo.freeSpaceOnDisk {
                        Label {
                            Text("\(TorrentFormatters.formatBytes(freeBytes)) free")
                                .foregroundStyle(diskGuard.isLowDiskWarningOrPaused ? .primary : .secondary)
                        } icon: {
                            Image(systemName: "internaldrive")
                                .foregroundStyle(diskGuard.isLowDiskWarningOrPaused ? Color.orange : Color.secondary)
                        }
                        .help("Free disk space on the downloads volume")
                    }

                    Text("·").foregroundStyle(.secondary)

                    if controller.status.trackerMode == .privateTrackers {
                        Text("DHT off (private trackers)")
                            .foregroundStyle(.secondary)
                            .help("DHT is disabled in Private Trackers mode.")
                    } else {
                        Text("DHT \(torrents.transferInfo.dhtNodes) nodes")
                            .foregroundStyle(.secondary)
                            .help("Connected Distributed Hash Table nodes for peer discovery.")
                    }

                    Text("·").foregroundStyle(.secondary)

                    Text(
                        "Session ↓ \(TorrentFormatters.formatBytes(torrents.transferInfo.dlInfoData)) ↑ \(TorrentFormatters.formatBytes(torrents.transferInfo.upInfoData))"
                    )
                    .foregroundStyle(.secondary)
                    .help("Data downloaded and uploaded since qBittorrent started.")

                    Spacer(minLength: 4)

                    if torrents.transferInfo.alltimeDl > 0 || torrents.transferInfo.alltimeUl > 0 {
                        Text(
                            "All-time ↓ \(TorrentFormatters.formatBytes(torrents.transferInfo.alltimeDl)) ↑ \(TorrentFormatters.formatBytes(torrents.transferInfo.alltimeUl)) · Ratio \(torrents.transferInfo.globalRatio)"
                        )
                        .foregroundStyle(.secondary)
                        .help("Cumulative downloaded, uploaded, and share ratio across all sessions.")
                    }
                } else {
                    Spacer()
                    Text("Drop .torrent files or magnet links anywhere to add them safely through the VPN.")
                        .foregroundStyle(.secondary)
                    Spacer()
                }
            }
            .font(.caption.monospacedDigit())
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
        .animation(Motion.stateChange, value: selectedItems.count > 1)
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

    /// Window-level shortcuts that reuse text-editing keys. Each one hands
    /// the key to a focused text field (search, sign-in password) instead of
    /// acting on torrents, so ⌘V pastes into the field as expected.
    @ViewBuilder
    private func hiddenShortcutControls(filtered: [TorrentItem], isAuthed: Bool) -> some View {
        ZStack {
            Button("") {
                isSearchFocused = true
            }
            .keyboardShortcut("f", modifiers: .command)

            Button("") {
                TextInputFocus.perform(
                    { torrents.pasteMagnetFromClipboard() },
                    orForward: #selector(NSText.paste(_:))
                )
            }
            .keyboardShortcut("v", modifiers: .command)

            Button("") {
                TextInputFocus.perform(
                    {
                        if isAuthed && !filtered.isEmpty {
                            isListFocused = true
                            torrents.selectAll(visibleOrder: filtered)
                        }
                    },
                    orForward: #selector(NSText.selectAll(_:))
                )
            }
            .keyboardShortcut("a", modifiers: .command)

            Button("") {
                TextInputFocus.perform(
                    {
                        let targets = torrents.selectedTorrents
                        if isAuthed && !targets.isEmpty {
                            torrents.removeConfirmationTargets = targets
                        }
                    },
                    orForward: #selector(NSResponder.deleteToBeginningOfLine(_:))
                )
            }
            .keyboardShortcut(.delete, modifiers: .command)
        }
        .frame(width: 0, height: 0)
        .opacity(0)
        .accessibilityHidden(true)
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
            VpnModeOption(rawValue: $0)?.menuBarShortTitle ?? $0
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
            let readiness = controller.status.monitor.ready ? "ready" : "initial check"
            return "Watching (\(pid), \(readiness))"
        }
        return "Not running"
    }

    // MARK: - Activity Log

    private var activityLogSection: some View {
        let lines = controller.liveLogLines
        let firstFailure = lines.firstIndex { ActivityLogLineKind.classify($0) == .failure }

        return ScrollViewReader { proxy in
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 12) {
                    Text("Activity Log")
                        .font(.headline)
                    if let firstFailure {
                        Button("Jump to First Failure") {
                            withAnimation(reduceMotion ? nil : Motion.stateChange) {
                                proxy.scrollTo(firstFailure, anchor: .center)
                            }
                        }
                        .buttonStyle(.link)
                        .font(.subheadline)
                    }
                    Spacer()
                    if let exportedURL = viewModel.lastExportedDiagnosticsURL {
                        HStack(spacing: 4) {
                            Label {
                                Text("Saved").foregroundStyle(.secondary)
                            } icon: {
                                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                            }
                            Button("Reveal") {
                                NSWorkspace.shared.activateFileViewerSelecting([exportedURL])
                            }
                            .buttonStyle(.link)
                        }
                        .font(.subheadline)
                    }
                    Button {
                        DiagnosticsExportHelper.presentSavePanel(controller: controller) { url in
                            viewModel.lastExportedDiagnosticsURL = url
                        }
                    } label: {
                        Label("Export Diagnostics…", systemImage: "square.and.arrow.up")
                    }
                    .buttonStyle(.link)
                    .font(.subheadline)
                    .disabled(controller.busyOperation != nil)
                    Button {
                        controller.openMonitorLog()
                    } label: {
                        Label("Open Monitor Log", systemImage: "doc.text")
                    }
                    .buttonStyle(.link)
                    .font(.subheadline)
                }

                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 3) {
                        if lines.isEmpty {
                            Text("No output from this session yet. Open the monitor log to see earlier checks.")
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                        } else {
                            ForEach(Array(lines.enumerated()), id: \.offset) { idx, line in
                                ActivityLogLineView(line: line)
                                    .id(idx)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                }
                .frame(height: 150)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color(nsColor: .textBackgroundColor))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )
            }
            .onAppear {
                if let last = lines.indices.last {
                    proxy.scrollTo(last, anchor: .bottom)
                }
            }
            .onChange(of: controller.liveLogLines.count) { _, count in
                if count > 0 {
                    proxy.scrollTo(count - 1, anchor: .bottom)
                }
            }
        }
    }
}

/// One Activity Log line with its verdict marked: failures in bold with a red
/// stop sign, warnings with an orange triangle, passes with a green check.
private struct ActivityLogLineView: View {
    let line: String

    var body: some View {
        let kind = ActivityLogLineKind.classify(line)
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Group {
                switch kind {
                case .failure:
                    Image(systemName: "xmark.octagon.fill").foregroundStyle(.red)
                case .warning:
                    Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                case .pass:
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                case .plain:
                    Color.clear
                }
            }
            .font(.caption)
            .frame(width: 12)
            .accessibilityHidden(true)
            Text(line)
                .font(.system(.subheadline, design: .monospaced))
                .fontWeight(kind == .failure ? .semibold : .regular)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// The "Private Trackers" mode tag shown in the Dashboard and menu bar.
struct PrivateTrackersPill: View {
    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: "lock.fill")
                .font(.caption2.weight(.semibold))
                .foregroundStyle(Color.indigo)
            Text("Private Trackers")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.primary)
        }
        .padding(.horizontal, 7)
        .padding(.vertical, 2)
        .background(
            Capsule(style: .continuous)
                .fill(Color.indigo.opacity(0.14))
        )
        .fixedSize()
        .help("Private Trackers mode: DHT, PeX, and automatic public trackers are disabled.")
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Private Trackers mode active")
    }
}
