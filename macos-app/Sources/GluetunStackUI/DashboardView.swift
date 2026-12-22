import AppKit
import GluetunStackCore
import Observation
import SwiftUI
import UniformTypeIdentifiers

@MainActor
@Observable
public final class DashboardViewModel {
    /// Changed through `setActivityLogVisible(_:)` and `revealActivityLog()`, which
    /// differ in whether the choice is remembered.
    public private(set) var showActivityLog: Bool
    /// In a short window the log is a one-line strip until this turns true.
    public var isLogExpandedInShortWindow: Bool = false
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
    /// The category or tag being created from a row's context menu.
    var labelEditor: LabelEditorRequest?
    /// "Later" on the key reminder holds until the app starts again.
    public var isKeyReminderHidden: Bool = false
    @ObservationIgnored private let defaults: UserDefaults?

    private static let showActivityLogKey = "dashboardShowActivityLog"

    /// With `defaults`, the log opens the way the user last left it; without, the
    /// choice stays in memory, as previews and tests need.
    public init(
        showActivityLog: Bool = true,
        isInspectorPresented: Bool = false,
        defaults: UserDefaults? = nil
    ) {
        self.defaults = defaults
        self.showActivityLog = defaults?.object(forKey: Self.showActivityLogKey) as? Bool ?? showActivityLog
        self.isInspectorPresented = isInspectorPresented
    }

    /// The user showed or hid the log; remembered across launches.
    public func setActivityLogVisible(_ visible: Bool) {
        showActivityLog = visible
        if !visible {
            isLogExpandedInShortWindow = false
        }
        defaults?.set(visible, forKey: Self.showActivityLogKey)
    }

    /// Opens the whole log after a failure without overriding the remembered choice.
    public func revealActivityLog() {
        showActivityLog = true
        isLogExpandedInShortWindow = true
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

/// The main window. Its body reads nothing that changes with every transfer poll;
/// the sections below it each read what they show and are redrawn on their own.
public struct DashboardView: View {
    var controller: AppController
    @Bindable var torrents: TorrentManager
    var powerGuard: PowerGuardManager
    var diskGuard: DiskGuardManager
    @Bindable var viewModel: DashboardViewModel
    public var sharedSettingsModel: SettingsViewModel?

    @Environment(\.openSettings) private var openSettings
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var isShortWindow = false

    /// Below this height the full Activity Log would push the transfers out of view.
    private static let fullLogMinHeight: CGFloat = 720

    public init(
        controller: AppController,
        initiallyShowLog: Bool = true,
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
        let appearance = StatusAppearance.current(for: controller)

        VStack(spacing: 0) {
            statusHeader(appearance)

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if controller.operationProgress.isVisible {
                        OperationStepperCardView(
                            tracker: controller.operationProgress,
                            isRunning: controller.busyOperation != nil,
                            onShowLog: { revealActivityLog() },
                            onDismiss: controller.busyOperation == nil
                                ? { controller.operationProgress.reset() }
                                : nil
                        )
                        .transition(Motion.banner(reduceMotion: reduceMotion))
                    }
                    DashboardBannersView(
                        controller: controller,
                        torrents: torrents,
                        powerGuard: powerGuard,
                        diskGuard: diskGuard,
                        viewModel: viewModel,
                        openSettings: openNativeSettings,
                        onRevealLog: revealActivityLog
                    )
                    // Before the first read the status holds placeholders, and
                    // showing them would claim a stopped, unconfigured stack.
                    if controller.statusFreshness.hasStatus {
                        DashboardDetailsSection(
                            controller: controller,
                            viewModel: viewModel,
                            openSettings: openNativeSettings
                        )
                        if controller.status.profile == .full {
                            DashboardTransfersSection(
                                controller: controller,
                                torrents: torrents,
                                powerGuard: powerGuard,
                                diskGuard: diskGuard,
                                viewModel: viewModel,
                                // Beside the log strip of a short window, the
                                // transfer rows need this height more.
                                hidesSparkline: isShortWindow && viewModel.showActivityLog,
                                openSettings: openNativeSettings
                            )
                        } else {
                            DashboardVpnOnlySection(controller: controller, openSettings: openNativeSettings)
                        }
                    }
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 14)
                .frame(maxWidth: .infinity, alignment: .topLeading)
                .animation(reduceMotion ? nil : Motion.stateChange, value: DashboardBannerInputs(controller: controller, viewModel: viewModel))
                .animation(reduceMotion ? nil : Motion.stateChange, value: controller.operationProgress.isVisible)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .overlay {
                if viewModel.isDropTargeted {
                    FrostedDropOverlayView(
                        stackProfile: controller.status.profile,
                        vpnReadyAndAuthed: torrents.isVPNReadyForTorrents && torrents.authState == .authenticated,
                        isLeakStopUnconfirmed: controller.requiresEmergencyStop,
                        compact: false
                    )
                    .transition(.opacity)
                }
            }
            .animation(reduceMotion ? nil : Motion.feedback, value: viewModel.isDropTargeted)
            .onDrop(
                of: [.fileURL, .url, .plainText],
                isTargeted: $viewModel.isDropTargeted
            ) { providers in
                guard !controller.requiresEmergencyStop else { return false }
                return handleTorrentDropProviders(providers, into: torrents)
            }

            if viewModel.showActivityLog {
                Divider()
                Group {
                    if isShortWindow && !viewModel.isLogExpandedInShortWindow {
                        ActivityLogStrip(controller: controller, viewModel: viewModel)
                            .padding(.vertical, 6)
                    } else {
                        ActivityLogSection(
                            controller: controller, viewModel: viewModel, isShortWindow: isShortWindow
                        )
                            .padding(.vertical, 8)
                    }
                }
                .padding(.horizontal, 20)
                .background(Color(nsColor: .windowBackgroundColor))
                .transition(.opacity)
            }
        }
        .animation(reduceMotion ? nil : Motion.stateChange, value: viewModel.showActivityLog)
        .frame(minWidth: 700, minHeight: 620)
        .onGeometryChange(for: Bool.self) { proxy in
            proxy.size.height < Self.fullLogMinHeight
        } action: { isShort in
            isShortWindow = isShort
        }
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
                revealActivityLog()
            }
        }
        .onChange(of: controller.status.state) { _, newState in
            if newState != .running {
                viewModel.isInspectorPresented = false
            }
        }
        .sheet(item: $viewModel.labelEditor) { request in
            LabelEditorSheet(torrents: torrents, request: request)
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
                    isLeakStopUnconfirmed: controller.status.isLeakStopUnconfirmed,
                    trackerMode: controller.status.trackerMode,
                    hostDownloadsPath: torrents.downloadsPath ?? controller.status.config.downloadsPath,
                    categories: torrents.labels.categories,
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

    private func revealActivityLog() {
        withAnimation(reduceMotion ? nil : Motion.stateChange) {
            viewModel.revealActivityLog()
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
                let flagPrefix = appearance.menuBarIcon == .connected
                    ? (controller.countryFlagPrefix(for: controller.status.vpn.country).map { "\($0) " } ?? "")
                    : ""
                Text("\(flagPrefix)\(appearance.subtitle)")
                    .font(.callout)
                    .foregroundStyle(Color.supportingText)
                    .lineLimit(2)
            }
            .accessibilityElement(children: .combine)
            .contentTransition(.opacity)
            .help(StatusAppearance.scopeExplanation(for: controller.status.profile))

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
                Label("Rotate Exit IP", systemImage: "shuffle")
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
                withAnimation(reduceMotion ? nil : Motion.stateChange) {
                    viewModel.setActivityLogVisible(!viewModel.showActivityLog)
                }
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
        } else if !controller.statusFreshness.hasStatus {
            // Start or Stop would be a guess; the banner offers Retry on failure.
            if controller.statusFreshness == .loading {
                ProgressView()
                    .controlSize(.small)
                    .accessibilityLabel("Checking stack status")
            }
        } else if controller.status.isLeakStopUnconfirmed {
            let stop = StackCommand.stopEverythingNow(controller)
            Button(action: stop.perform) {
                Label(stop.title, systemImage: "stop.fill")
            }
            .buttonStyle(.borderedProminent)
            .tint(.red)
            .disabled(!stop.isEnabled)
            .help("Stop every container at once and verify that nothing is left running")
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
}
