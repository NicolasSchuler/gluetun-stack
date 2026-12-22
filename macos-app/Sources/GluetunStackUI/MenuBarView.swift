import GluetunStackCore
import Observation
import SwiftUI

@MainActor
@Observable
private final class MenuBarViewModel {
    var isDropTargeted: Bool = false
    var isCountryDrawerOpen: Bool
    var countrySearch: String = ""
    var copiedNotice: String?
    @ObservationIgnored var copiedNoticeTask: Task<Void, Never>?

    init(isCountryDrawerOpen: Bool = false) {
        self.isCountryDrawerOpen = isCountryDrawerOpen
    }

    func flashCopied(_ text: String) {
        copiedNoticeTask?.cancel()
        copiedNotice = text
        copiedNoticeTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            guard !Task.isCancelled else { return }
            self?.copiedNotice = nil
        }
    }
}

/// The menu bar popover answers two questions at a glance: am I protected,
/// and where do I exit? It holds the status, one main button, and the exit
/// country switcher. Everything else sits in the ⋯ menu or the Dashboard.
public struct MenuBarView: View {
    var controller: AppController
    var torrents: TorrentManager
    var powerGuard: PowerGuardManager
    var diskGuard: DiskGuardManager
    public var onOpenDashboard: () -> Void
    public var onOpenVPNSettings: (() -> Void)?
    public var onOpenHistory: (() -> Void)?
    public var onTestKillSwitch: (() -> Void)?
    public var onOpenSettings: (() -> Void)?
    public var onQuit: () -> Void

    @State private var viewModel: MenuBarViewModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    public init(
        controller: AppController,
        initiallyOpenCountryDrawer: Bool = false,
        onOpenDashboard: @escaping () -> Void,
        onOpenHistory: (() -> Void)? = nil,
        onTestKillSwitch: (() -> Void)? = nil,
        onOpenVPNSettings: (() -> Void)? = nil,
        onOpenSettings: (() -> Void)? = nil,
        onQuit: @escaping () -> Void
    ) {
        self.controller = controller
        self.torrents = controller.torrents
        self.powerGuard = controller.powerGuard
        self.diskGuard = controller.diskGuard
        self.onOpenDashboard = onOpenDashboard
        self.onOpenHistory = onOpenHistory
        self.onTestKillSwitch = onTestKillSwitch
        self.onOpenVPNSettings = onOpenVPNSettings
        self.onOpenSettings = onOpenSettings
        self.onQuit = onQuit
        self._viewModel = State(
            initialValue: MenuBarViewModel(isCountryDrawerOpen: initiallyOpenCountryDrawer)
        )
    }

    public var body: some View {
        let appearance = StatusAppearance.current(for: controller)

        VStack(alignment: .leading, spacing: 12) {
            statusHeader(appearance)

            alertsSection

            if controller.status.configured.isReadyForDashboard {
                exitLocationControls
            }

            primaryAction

            if !torrents.queuedTorrents.isEmpty && controller.status.state != .running {
                QueuedTorrentsBannerView(
                    items: torrents.queuedTorrents,
                    compact: true,
                    onRemoveItem: { id in torrents.removeQueuedTorrent(id: id) },
                    onClearAll: { torrents.clearQueuedTorrents() }
                )
            }

            if controller.status.profile == .full && controller.status.state == .running {
                transfersSummaryRow
            }

            if controller.status.profile == .full, !controller.requiresEmergencyStop, let clip = torrents.clipboardMagnet {
                clipboardMagnetRow(clip)
            }

            Divider()

            footer
        }
        .padding(14)
        .frame(width: 336)
        .background {
            Color(nsColor: .windowBackgroundColor)
                .ignoresSafeArea()
        }
        .animation(reduceMotion ? nil : Motion.stateChange, value: viewModel.isCountryDrawerOpen)
        .animation(reduceMotion ? nil : Motion.stateChange, value: controller.quickSwitchNotice)
        .animation(reduceMotion ? nil : Motion.feedback, value: viewModel.copiedNotice)
        .overlay {
            if viewModel.isDropTargeted {
                FrostedDropOverlayView(
                    stackProfile: controller.status.profile,
                    vpnReadyAndAuthed: torrents.isVPNReadyForTorrents && torrents.authState == .authenticated,
                    isLeakStopUnconfirmed: controller.requiresEmergencyStop,
                    compact: true
                )
                .transition(.opacity)
            }
        }
        .animation(Motion.feedback, value: viewModel.isDropTargeted)
        .onDrop(
            of: [.fileURL, .url, .plainText],
            isTargeted: $viewModel.isDropTargeted
        ) { providers in
            guard !controller.requiresEmergencyStop else { return false }
            return handleTorrentDropProviders(providers, into: torrents)
        }
        .onAppear {
            if torrents.onOpenDashboard == nil {
                torrents.onOpenDashboard = onOpenDashboard
            }
            torrents.setMenuBarOpen(true)
            if controller.countryCatalog == nil {
                Task {
                    async let c1: Void = controller.refreshConfig()
                    async let c2: Void = controller.loadCountries(forMode: nil)
                    _ = await (c1, c2)
                }
            }
        }
        .onDisappear {
            torrents.setMenuBarOpen(false)
            viewModel.isCountryDrawerOpen = false
            viewModel.countrySearch = ""
            viewModel.copiedNoticeTask?.cancel()
            viewModel.copiedNoticeTask = nil
            viewModel.copiedNotice = nil
        }
        .background(
            WindowVisibilityObserverView { isVisible in
                torrents.setMenuBarOpen(isVisible)
            }
            .frame(width: 0, height: 0)
        )
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didBecomeKeyNotification)) { _ in
            torrents.checkClipboardForMagnet()
        }
    }

    // MARK: - Status

    private func statusHeader(_ appearance: StatusAppearance) -> some View {
        let isRunning = appearance.menuBarIcon == .connected
        let vpn = controller.status.vpn
        return HStack(alignment: .top, spacing: 10) {
            StatusIconBadge(
                icon: appearance.menuBarIcon,
                tint: appearance.tint,
                size: 34
            )
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(appearance.title)
                        .font(.callout.weight(.semibold))
                    if controller.status.profile == .full && controller.status.trackerMode == .privateTrackers {
                        PrivateTrackersPill()
                    }
                }
                if isRunning {
                    let flag = controller.countryFlagPrefix(for: vpn.country).map { "\($0) " } ?? ""
                    Text("\(flag)\(vpn.locationLabel ?? "Proton VPN")")
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
                    let detail = [vpn.exitIp, vpn.forwardedPort.map { "Port \($0)" }]
                        .compactMap { $0 }
                        .joined(separator: " · ")
                    if !detail.isEmpty {
                        Text(detail)
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(Color.supportingText)
                            .textSelection(.enabled)
                    }
                } else {
                    Text(appearance.menuBarPrimaryLine)
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let secondary = appearance.menuBarSecondaryLine {
                    Label {
                        Text(secondary)
                            .foregroundStyle(Color.supportingText)
                    } icon: {
                        Image(systemName: "lock.shield.fill")
                            .foregroundStyle(appearance.tint)
                    }
                    .font(.subheadline)
                }
            }
            .accessibilityElement(children: .combine)
            .help(StatusAppearance.scopeExplanation(for: controller.status.profile))
            Spacer(minLength: 0)
        }
    }

    @ViewBuilder
    private var alertsSection: some View {
        if let info = StatusLoadAlertPresentation(
            freshness: controller.statusFreshness,
            reason: controller.statusLoadError
        ) {
            NoticeBanner(
                symbol: "exclamationmark.triangle.fill",
                tint: .orange,
                title: info.title,
                message: info.message,
                actions: [
                    NoticeAction(
                        controller.isRetryingStatusRead ? "Checking…" : "Retry",
                        isProminent: true,
                        isDisabled: controller.isRetryingStatusRead
                    ) {
                        Task { await controller.retryStatusRead() }
                    },
                ]
            )
        }

        if let alert = controller.unacknowledgedAlert {
            let info = SafetyAlertPresentation(alert: alert)
            NoticeBanner(
                symbol: info.symbolName,
                tint: info.tint,
                title: info.title,
                message: info.message,
                actionTitle: "Review…",
                onAction: onOpenDashboard
            )
            .help(alert.message)
        }

        if controller.status.state == .runningUnmonitored && controller.busyOperation == nil {
            NoticeBanner(
                symbol: "eye.slash.fill",
                tint: .orange,
                title: "Safety Monitor Isn’t Watching",
                message: "A leak wouldn’t stop the stack automatically until the monitor runs again.",
                actions: [
                    NoticeAction(
                        "Restart Monitor",
                        isProminent: true,
                        isDisabled: !controller.canMutateStack
                    ) {
                        Task { await controller.startStack() }
                    },
                ]
            )
        }

        if let notice = controller.quickSwitchNotice {
            NoticeBanner(
                symbol: "info.circle.fill",
                tint: StatusPalette.inProgress,
                title: "Quick Switch",
                message: notice,
                actionTitle: "Dismiss",
                onAction: { controller.quickSwitchNotice = nil }
            )
        }

        if let remaining = powerGuard.autoStopState.remainingCountdownSeconds {
            NoticeBanner(
                symbol: "timer",
                tint: .orange,
                title: "Stopping VPN in \(remaining)s",
                message: "Downloads finished. Cancel to keep the VPN running.",
                actionTitle: "Cancel",
                onAction: { powerGuard.cancelAutoStop() }
            )
        }

        MeteredNetworkNotice(controller: controller)

        if case let .driveDetachedWhileRunning(vol, needsRestart) = diskGuard.alertState {
            NoticeBanner(
                symbol: "externaldrive.badge.xmark",
                tint: .red,
                title: needsRestart ? "\(vol) Reconnected" : "\(vol) Disconnected",
                message: needsRestart
                    ? "Restart VPN to reattach /downloads cleanly."
                    : "Active downloads paused. Reconnect drive and restart VPN."
            )
        }

        if let err = controller.lastErrorMessage {
            let info = ActionErrorPresentation(rawMessage: err)
            NoticeBanner(
                symbol: info.symbolName,
                tint: info.tint,
                title: info.title,
                message: info.message,
                footnote: controller.lastErrorHint,
                actionTitle: "Dismiss",
                onAction: { controller.lastErrorMessage = nil }
            )
        }
    }

    // MARK: - Exit Location

    @ViewBuilder
    private var exitLocationControls: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Button {
                    let opening = !viewModel.isCountryDrawerOpen
                    viewModel.isCountryDrawerOpen = opening
                    if opening {
                        Task {
                            async let c1: Void = controller.refreshConfig()
                            async let c2: Void = controller.loadCountries(forMode: nil)
                            _ = await (c1, c2)
                        }
                    }
                } label: {
                    let selected = controller.effectiveSelectedCountries
                    let singleFlag = selected.count == 1 ? controller.countryFlagPrefix(for: selected[0]) : nil
                    HStack(spacing: 5) {
                        if let singleFlag {
                            Text(singleFlag)
                                .font(.subheadline)
                        } else {
                            Image(systemName: "globe")
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                        }
                        Text(controller.currentCountrySummaryLabel)
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                            .truncationMode(.tail)
                        Spacer(minLength: 2)
                        Image(systemName: viewModel.isCountryDrawerOpen ? "chevron.up" : "chevron.down")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(viewModel.isCountryDrawerOpen ? Color.accentColor : .secondary)
                    }
                    .padding(.horizontal, 8)
                    .frame(maxWidth: .infinity, minHeight: 28, maxHeight: 28)
                    .contentShape(Rectangle())
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(
                                viewModel.isCountryDrawerOpen
                                    ? Color.accentColor.opacity(0.10)
                                    : Color(nsColor: .controlBackgroundColor)
                            )
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .strokeBorder(
                                viewModel.isCountryDrawerOpen
                                    ? Color.accentColor
                                    : Color(nsColor: .separatorColor),
                                lineWidth: viewModel.isCountryDrawerOpen ? 1.25 : 1
                            )
                    )
                }
                .buttonStyle(.plain)
                .disabled(!controller.canMutateStack)
                .help(
                    controller.effectiveSelectedCountries.isEmpty
                        ? "Choose VPN exit countries"
                        : "Exit countries: \(controller.effectiveSelectedCountries.joined(separator: ", ")). Click to switch."
                )
                .accessibilityLabel("Exit countries: \(controller.currentCountrySummaryLabel)")

                Menu {
                    ForEach(VpnModeOption.allCases) { option in
                        let isCurrent = controller.effectiveVpnMode == option
                        let isDisabled = (controller.status.profile == .vpnOnly && option == .portForwarding)
                        Button {
                            viewModel.isCountryDrawerOpen = false
                            Task { await controller.quickSelectMode(option) }
                        } label: {
                            HStack {
                                if isCurrent {
                                    Image(systemName: "checkmark")
                                }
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
                    HStack(spacing: 5) {
                        Image(systemName: controller.effectiveVpnMode.symbolName)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        Text(controller.effectiveVpnMode.menuBarShortTitle)
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                        Spacer(minLength: 2)
                        Image(systemName: "chevron.down")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(.secondary)
                    }
                    .padding(.horizontal, 8)
                    .frame(minWidth: 124, minHeight: 28, maxHeight: 28)
                    .contentShape(Rectangle())
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(Color(nsColor: .controlBackgroundColor))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                    )
                }
                .menuStyle(.button)
                .buttonStyle(.plain)
                .menuIndicator(.hidden)
                .fixedSize()
                .disabled(!controller.canMutateStack)
                .help("VPN mode: \(controller.effectiveVpnMode.displayTitle). Click to switch.")
            }

            if viewModel.isCountryDrawerOpen {
                QuickCountryPickerView(
                    controller: controller,
                    searchText: $viewModel.countrySearch,
                    maxListHeight: 244,
                    onSelectDone: { viewModel.isCountryDrawerOpen = false },
                    onOpenVPNSettings: onOpenVPNSettings ?? onOpenDashboard
                )
                .transition(reduceMotion ? .opacity : .move(edge: .top).combined(with: .opacity))
            }
        }
    }

    // MARK: - Primary Action

    @ViewBuilder
    private var primaryAction: some View {
        if let busy = controller.busyOperation {
            let detail = controller.operationProgress.statusDetail
            HStack(spacing: 8) {
                ProgressView()
                    .controlSize(.small)
                VStack(alignment: .leading, spacing: 1) {
                    Text(detail.isEmpty ? busy.label : detail)
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
                        .lineLimit(2)
                    if isReconnecting(busy) && torrents.activeCount > 0 {
                        Text("Active transfers paused until verified")
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                    }
                }
                Spacer(minLength: 0)
                if busy == .starting || isReconnecting(busy) {
                    Button("Cancel") {
                        controller.cancelActiveOperation()
                    }
                    .controlSize(.small)
                }
            }
            .padding(.vertical, 4)
        } else if !controller.statusFreshness.hasStatus {
            // Offering Start or Stop would guess at the state; the banner has Retry.
            EmptyView()
        } else if controller.status.isLeakStopUnconfirmed {
            let stop = StackCommand.stopEverythingNow(controller)
            Button(action: stop.perform) {
                Label(stop.title, systemImage: "stop.fill")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .tint(.red)
            .controlSize(.large)
            .disabled(!stop.isEnabled)
            .help("Stop every container at once and verify that nothing is left running")
        } else if controller.status.state.isActiveOrTransitioning {
            Button {
                Task { await controller.stopStack() }
            } label: {
                Label("Stop VPN", systemImage: "stop.fill")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .controlSize(.large)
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
            let disabled = !controller.canMutateStack
                || !controller.status.configured.isReadyForDashboard
                || diskGuard.isDriveDetachedWhileStopped
            let startHelp: String = {
                if diskGuard.isDriveDetachedWhileStopped {
                    return "Reconnect your external downloads drive before starting."
                }
                if !controller.status.configured.isReadyForDashboard {
                    return "Finish initial setup in the Dashboard first."
                }
                if !controller.canMutateStack {
                    return "Another stack operation is currently active."
                }
                return "Start the VPN and verify the kill switch"
            }()
            if controller.unacknowledgedAlert != nil {
                Button {
                    Task { await controller.startStack(autoStartVM: plan.wakesVM) }
                } label: {
                    Label(plan.title, systemImage: "play.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .controlSize(.large)
                .disabled(disabled)
                .help("Review the safety alert above before starting again.")
            } else {
                Button {
                    Task { await controller.startStack(autoStartVM: plan.wakesVM) }
                } label: {
                    Label(plan.title, systemImage: "play.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(disabled)
                .help(startHelp)
            }
        }
    }

    private func isReconnecting(_ op: BusyOperation) -> Bool {
        if case .reconnecting = op { return true }
        return false
    }

    // MARK: - Transfers Summary

    /// One line that answers "is anything moving?" and opens the Dashboard,
    /// where the full transfer list and its controls live.
    private var transfersSummaryRow: some View {
        Button(action: onOpenDashboard) {
            HStack(spacing: 8) {
                Image(systemName: "arrow.up.arrow.down.circle")
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
                switch torrents.authState {
                case .authenticated:
                    // Fast speeds take more room; the count then shortens
                    // instead of wrapping onto a second line.
                    ViewThatFits(in: .horizontal) {
                        Text(Self.activeTransfersText(torrents.activeCount))
                        Text(Self.activeTransfersText(torrents.activeCount, short: true))
                    }
                    .lineLimit(1)
                    .foregroundStyle(.primary)
                    Spacer(minLength: 4)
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
                case .needsPassword:
                    Text("Sign in to qBittorrent to see transfers")
                        .foregroundStyle(.primary)
                    Spacer(minLength: 4)
                default:
                    Text("Transfers")
                        .foregroundStyle(.primary)
                    Spacer(minLength: 4)
                }
                Image(systemName: "chevron.right")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
            }
            .font(.subheadline)
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(Color(nsColor: .controlBackgroundColor))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Open the Dashboard to manage transfers")
    }

    static func activeTransfersText(_ count: Int, short: Bool = false) -> String {
        switch (count, short) {
        case (0, false): return "No active transfers"
        case (0, true): return "None active"
        case (1, false): return "1 active transfer"
        case (_, false): return "\(count) active transfers"
        case (_, true): return "\(count) active"
        }
    }

    private func speedLabel(
        _ bytesPerSecond: Int64,
        symbol: String,
        tint: Color,
        name: String
    ) -> some View {
        HStack(spacing: 2) {
            Image(systemName: symbol)
                .font(.caption2.weight(.bold))
                .foregroundStyle(tint)
            Text(TorrentFormatters.formatSpeed(bytesPerSecond))
                .foregroundStyle(.primary)
        }
        .font(.subheadline.monospacedDigit())
        .fixedSize()
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(name) \(TorrentFormatters.formatSpeed(bytesPerSecond))")
    }

    private func clipboardMagnetRow(_ clip: IncomingTorrentSource) -> some View {
        HStack(spacing: 6) {
            Button {
                torrents.addClipboardMagnet()
            } label: {
                HStack(spacing: 7) {
                    Image(systemName: "doc.on.clipboard")
                        .foregroundStyle(Color.accentColor)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Add Magnet from Clipboard")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.primary)
                        Text(clip.displayName)
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("Add “\(clip.displayName)” from clipboard")

            Button {
                torrents.clearClipboardMagnet()
            } label: {
                Image(systemName: "xmark.circle.fill")
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
                    .frame(width: 22, height: 22)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .help("Dismiss clipboard magnet")
            .accessibilityLabel("Dismiss clipboard magnet")
        }
        .padding(.leading, 10)
        .padding(.trailing, 4)
        .padding(.vertical, 6)
        .background(
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .fill(Color.accentColor.opacity(0.08))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .strokeBorder(Color.accentColor.opacity(0.28), lineWidth: 1)
        )
    }

    // MARK: - Footer

    private var footer: some View {
        HStack(spacing: 8) {
            Button(action: onOpenDashboard) {
                Label("Open Dashboard", systemImage: "macwindow")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)

            if let copied = viewModel.copiedNotice {
                Label {
                    Text(copied).foregroundStyle(Color.supportingText)
                } icon: {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                }
                .font(.subheadline)
                .lineLimit(1)
                .transition(.opacity)
            }

            Spacer(minLength: 4)

            moreActionsMenu
        }
    }

    private var moreActionsMenu: some View {
        let state = controller.status.state
        let isAuthed = state == .running && torrents.authState == .authenticated
        return Menu {
            Button("Verify Connection") {
                Task { await controller.checkConnection() }
            }
            .disabled(controller.busyOperation != nil || !state.isActiveOrTransitioning)

            if let onTestKillSwitch {
                let command = StackCommand.testKillSwitch(controller, openWindow: onTestKillSwitch)
                Button(command.title, action: command.perform)
                    .disabled(!command.isEnabled)
            }

            Button("Rotate Exit IP") {
                viewModel.isCountryDrawerOpen = false
                Task { _ = await controller.reconnectStack(detail: "Rotating exit IP…") }
            }
            .disabled(!controller.canMutateStack || !state.isActiveOrTransitioning)

            Divider()

            Button("Copy Exit IP") {
                if controller.copyExitIP() {
                    viewModel.flashCopied("Exit IP copied")
                }
            }
            .disabled(controller.status.vpn.exitIp == nil)

            if controller.status.proxy.enabled {
                Button("Copy Proxy URL") {
                    Task {
                        if await controller.copyProxyURL() {
                            viewModel.flashCopied("Proxy URL copied")
                        }
                    }
                }
                .disabled(state != .running || !controller.status.proxy.credentialsConfigured)
            }

            if controller.status.profile == .full {
                Divider()
                if isAuthed {
                    Toggle(
                        "Turtle Mode",
                        isOn: Binding(
                            get: { torrents.isTurtleModeEnabled },
                            set: { _ in Task { _ = try? await torrents.toggleTurtleMode() } }
                        )
                    )
                    Toggle(
                        "Stop VPN When Done",
                        isOn: Binding(
                            get: { powerGuard.isAutoStopActive },
                            set: { _ = powerGuard.setAutoStopWhenDone($0) }
                        )
                    )
                    .disabled(!powerGuard.isAutoStopActive && !powerGuard.canArmAutoStop)
                }
                Button("Open qBittorrent Web UI") {
                    controller.openWebUI()
                }
                .disabled(state != .running)
            }

            Divider()

            if let onOpenHistory {
                Button("Show History…", action: onOpenHistory)
            }
            if let onOpenSettings {
                Button("Settings…", action: onOpenSettings)
            }
            Button("Quit Gluetun Stack", action: onQuit)
        } label: {
            Image(systemName: "ellipsis.circle")
                .font(.system(size: 15))
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("More Actions")
        .accessibilityLabel("More Actions")
    }
}
