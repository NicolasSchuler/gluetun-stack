import GluetunStackCore
import Observation
import SwiftUI

@MainActor
@Observable
private final class MenuBarViewModel {
    var isDropTargeted: Bool = false
    var inlineRemoveTarget: TorrentItem?
    var inlineDeleteFiles: Bool = false
    var isCountryDrawerOpen: Bool
    var countrySearch: String = ""
    var copiedExitIP: Bool = false
    var copiedProxy: Bool = false
    @ObservationIgnored var copyExitIPTask: Task<Void, Never>?
    @ObservationIgnored var copyProxyTask: Task<Void, Never>?

    init(isCountryDrawerOpen: Bool = false) {
        self.isCountryDrawerOpen = isCountryDrawerOpen
    }
}

public struct MenuBarView: View {
    var controller: AppController
    var torrents: TorrentManager
    var powerGuard: PowerGuardManager
    var diskGuard: DiskGuardManager
    public var onOpenDashboard: () -> Void
    public var onOpenVPNSettings: (() -> Void)?
    public var onQuit: () -> Void

    @State private var viewModel: MenuBarViewModel

    public init(
        controller: AppController,
        initiallyOpenCountryDrawer: Bool = false,
        onOpenDashboard: @escaping () -> Void,
        onOpenVPNSettings: (() -> Void)? = nil,
        onQuit: @escaping () -> Void
    ) {
        self.controller = controller
        self.torrents = controller.torrents
        self.powerGuard = controller.powerGuard
        self.diskGuard = controller.diskGuard
        self.onOpenDashboard = onOpenDashboard
        self.onOpenVPNSettings = onOpenVPNSettings
        self.onQuit = onQuit
        self._viewModel = State(
            initialValue: MenuBarViewModel(isCountryDrawerOpen: initiallyOpenCountryDrawer)
        )
    }

    public var body: some View {
        let appearance = StatusAppearance.forStatus(
            controller.status, busy: controller.busyOperation
        )

        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                StatusIconBadge(
                    symbol: appearance.symbolName,
                    tint: appearance.tint,
                    size: 34
                )
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(appearance.title)
                            .font(.callout.weight(.semibold))
                        if controller.status.profile == .full && controller.status.trackerMode == .privateTrackers {
                            HStack(spacing: 3) {
                                Image(systemName: "lock.fill")
                                    .font(.system(size: 8, weight: .semibold))
                                Text("Private Trackers")
                                    .font(.caption2.weight(.semibold))
                            }
                            .foregroundStyle(Color.indigo)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1.5)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(Color.indigo.opacity(0.14))
                            )
                        }
                    }
                    let flagPrefix = controller.countryFlagPrefix(for: controller.status.vpn.country).map { "\($0) " } ?? ""
                    Text(controller.status.state == .running ? "\(flagPrefix)\(appearance.menuBarPrimaryLine)" : appearance.menuBarPrimaryLine)
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                    if let secondary = appearance.menuBarSecondaryLine {
                        Text(secondary)
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(appearance.tint)
                    }
                }
                Spacer(minLength: 0)
            }

            if let alert = controller.unacknowledgedAlert {
                NoticeBanner(
                    symbol: alert.severity == "leak" ? "xmark.shield.fill" : "exclamationmark.triangle.fill",
                    tint: alert.severity == "leak" ? .red : .orange,
                    title: alert.severity == "leak" ? "Leak Alert" : "Monitor Alert",
                    message: alert.message
                )
            }

            if let notice = controller.quickSwitchNotice {
                NoticeBanner(
                    symbol: "info.circle.fill",
                    tint: .accentColor,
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
                NoticeBanner(
                    symbol: "exclamationmark.circle.fill",
                    tint: .red,
                    title: "Action Failed",
                    message: err,
                    actionTitle: "Dismiss",
                    onAction: { controller.lastErrorMessage = nil }
                )
            }

            Divider()

            if controller.status.configured.isReadyForDashboard {
                quickVPNControlsSection
            }

            VStack(spacing: 6) {
                if let busy = controller.busyOperation {
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 8) {
                            ProgressView()
                                .controlSize(.small)
                            Text(busy.label)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                            Spacer(minLength: 0)
                            if busy == .starting || isReconnectingBusy(busy) {
                                Button("Cancel") {
                                    controller.cancelActiveOperation()
                                }
                                .controlSize(.small)
                            }
                        }
                        if isReconnectingBusy(busy) && torrents.activeCount > 0 {
                            Text("Active transfers paused until verified")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                    }
                    .padding(.vertical, 4)
                } else if controller.status.state.isActiveOrTransitioning {
                    Button {
                        Task { await controller.stopStack() }
                    } label: {
                        Label("Stop VPN", systemImage: "stop.fill")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.red)
                    .disabled(!controller.canMutateStack)
                } else {
                    Button {
                        Task { await controller.startStack() }
                    } label: {
                        Label("Start VPN", systemImage: "play.fill")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(
                        !controller.canMutateStack
                            || !controller.status.configured.isReadyForDashboard
                            || diskGuard.isDriveDetachedWhileStopped
                    )
                }

                HStack(spacing: 6) {
                    Button {
                        Task { await controller.checkConnection() }
                    } label: {
                        Label("Verify Now", systemImage: "checkmark.seal")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(controller.busyOperation != nil || !controller.status.state.isActiveOrTransitioning)

                    if controller.status.profile == .full {
                        Button {
                            controller.openWebUI()
                        } label: {
                            Label("Open qBittorrent", systemImage: "safari")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(controller.status.state != .running)
                    }
                }
            }

            if !torrents.queuedTorrents.isEmpty && controller.status.state != .running {
                let needsWake = controller.status.runtime.available == false
                    && controller.status.runtime.supportsAutoWake
                let count = torrents.queuedTorrents.count
                QueuedTorrentsBannerView(
                    items: torrents.queuedTorrents,
                    compact: true,
                    startButtonTitle: needsWake
                        ? "Wake VM & Add (\(count))"
                        : "Start VPN & Add (\(count))",
                    canStartVPN: controller.canMutateStack && !controller.status.state.isActiveOrTransitioning,
                    onStartAndAdd: {
                        Task { await controller.startStack(autoStartVM: needsWake) }
                    },
                    onRemoveItem: { id in torrents.removeQueuedTorrent(id: id) },
                    onClearAll: { torrents.clearQueuedTorrents() }
                )
            }

            if controller.status.profile == .full && controller.status.state == .running {
                Divider()
                menuBarTransfersSection
            }

            Divider()

            HStack {
                Button(action: onOpenDashboard) {
                    Label("Open Dashboard…", systemImage: "macwindow")
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.accentColor)
                Spacer()
                Button(action: onQuit) {
                    Label("Quit", systemImage: "power")
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
            }
            .font(.callout)
        }
        .padding(14)
        .frame(width: 336)
        .overlay {
            if viewModel.isDropTargeted {
                FrostedDropOverlayView(
                    stackProfile: controller.status.profile,
                    vpnReadyAndAuthed: torrents.isVPNReadyForTorrents && torrents.authState == .authenticated,
                    compact: true
                )
            }
        }
        .onDrop(
            of: [.fileURL, .url, .plainText],
            isTargeted: $viewModel.isDropTargeted
        ) { providers in
            handleTorrentDropProviders(providers, into: torrents)
        }
        .onAppear {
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
            viewModel.inlineRemoveTarget = nil
            viewModel.inlineDeleteFiles = false
            viewModel.isCountryDrawerOpen = false
            viewModel.countrySearch = ""
            viewModel.copyExitIPTask?.cancel()
            viewModel.copyExitIPTask = nil
            viewModel.copyProxyTask?.cancel()
            viewModel.copyProxyTask = nil
        }
    }

    private func isReconnectingBusy(_ op: BusyOperation) -> Bool {
        if case .reconnecting = op { return true }
        return false
    }

    @ViewBuilder
    private var quickVPNControlsSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            if controller.status.state.isActiveOrTransitioning || controller.status.vpn.exitIp != nil {
                HStack(spacing: 5) {
                    Text(controller.status.vpn.exitIp ?? "No exit IP")
                        .font(.system(.caption, design: .monospaced).weight(.medium))
                        .foregroundStyle(controller.status.vpn.exitIp != nil ? .primary : .secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .textSelection(.enabled)

                    Spacer(minLength: 4)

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
                        ZStack {
                            Text("Copy")
                                .opacity(viewModel.copiedExitIP ? 0 : 1)
                            if viewModel.copiedExitIP {
                                Image(systemName: "checkmark")
                                    .foregroundStyle(.green)
                            }
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .help("Copy Exit IP")
                    .disabled(controller.status.vpn.exitIp == nil)

                    if controller.status.proxy.enabled {
                        Button {
                            Task {
                                if await controller.copyProxyURL() {
                                    viewModel.copyProxyTask?.cancel()
                                    viewModel.copiedProxy = true
                                    viewModel.copyProxyTask = Task { @MainActor in
                                        try? await Task.sleep(nanoseconds: 2_000_000_000)
                                        guard !Task.isCancelled else { return }
                                        viewModel.copiedProxy = false
                                    }
                                }
                            }
                        } label: {
                            ZStack {
                                let activeCount = controller.status.proxy.telemetry?.activeConnections ?? 0
                                Text(activeCount > 0 ? "Proxy (\(activeCount))" : "Proxy")
                                    .opacity(viewModel.copiedProxy ? 0 : 1)
                                if viewModel.copiedProxy {
                                    Image(systemName: "checkmark")
                                        .foregroundStyle(.green)
                                }
                            }
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .help("Copy Shared VPN Proxy URL")
                        .disabled(controller.status.state != .running || !controller.status.proxy.credentialsConfigured)
                    }

                    Button {
                        viewModel.isCountryDrawerOpen = false
                        Task { _ = await controller.reconnectStack(detail: "Rotating exit IP…") }
                    } label: {
                        Label("Rotate", systemImage: "arrow.triangle.2.circlepath")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .help("Rotate Exit IP (stop & verified restart)")
                    .disabled(!controller.canMutateStack || !controller.status.state.isActiveOrTransitioning)
                }
            }

            HStack(spacing: 6) {
                Button {
                    let opening = !viewModel.isCountryDrawerOpen
                    withAnimation(.easeInOut(duration: 0.14)) {
                        viewModel.isCountryDrawerOpen = opening
                    }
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
                                .font(.caption)
                        } else {
                            Image(systemName: "globe")
                                .font(.caption)
                                .foregroundStyle(viewModel.isCountryDrawerOpen ? Color.accentColor : .secondary)
                        }
                        Text(controller.currentCountrySummaryLabel)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                            .truncationMode(.tail)
                        Spacer(minLength: 2)
                        Image(systemName: viewModel.isCountryDrawerOpen ? "chevron.up" : "chevron.down")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(viewModel.isCountryDrawerOpen ? Color.accentColor : .secondary)
                    }
                    .padding(.horizontal, 8)
                    .frame(maxWidth: .infinity, minHeight: 26, maxHeight: 26)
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
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Text(controller.effectiveVpnMode.menuBarShortTitle)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                        Spacer(minLength: 2)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(.secondary)
                    }
                    .padding(.horizontal, 8)
                    .frame(width: 124, height: 26)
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
            }

            if viewModel.isCountryDrawerOpen {
                QuickCountryPickerView(
                    controller: controller,
                    searchText: $viewModel.countrySearch,
                    maxListHeight: 244,
                    onSelectDone: { viewModel.isCountryDrawerOpen = false },
                    onOpenVPNSettings: onOpenVPNSettings ?? onOpenDashboard
                )
            }
        }
    }

    @ViewBuilder
    private var menuBarTransfersSection: some View {
        VStack(alignment: .leading, spacing: 7) {
            Button {
                if viewModel.isCountryDrawerOpen {
                    withAnimation(.easeInOut(duration: 0.14)) {
                        viewModel.isCountryDrawerOpen = false
                    }
                }
            } label: {
                HStack(spacing: 5) {
                    if viewModel.isCountryDrawerOpen {
                        Image(systemName: "chevron.right")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(.secondary)
                    }
                    Text("Transfers · \(torrents.activeCount) active")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.primary)
                    Spacer()
                    if torrents.authState == .authenticated {
                        HStack(spacing: 8) {
                            Text("↓ \(TorrentFormatters.formatSpeed(torrents.transferInfo.dlInfoSpeed))")
                                .foregroundStyle(torrents.isTurtleModeEnabled ? Color.orange : Color.accentColor)
                            Text("↑ \(TorrentFormatters.formatSpeed(torrents.transferInfo.upInfoSpeed))")
                                .foregroundStyle(Color.green)
                        }
                        .font(.caption2.monospacedDigit().weight(.medium))
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if !viewModel.isCountryDrawerOpen {

                if let clip = torrents.clipboardMagnet {
                    Button {
                        torrents.pendingAddDraft = clip
                        onOpenDashboard()
                    } label: {
                        Label("Add Magnet from Clipboard", systemImage: "doc.on.clipboard")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .tint(.accentColor)
                    .controlSize(.small)
                }

                if let target = viewModel.inlineRemoveTarget {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Remove '\(target.name)'?")
                            .font(.caption.weight(.semibold))
                            .lineLimit(1)
                            .truncationMode(.middle)
                        Toggle("Also delete files from disk", isOn: $viewModel.inlineDeleteFiles)
                            .font(.caption2)
                            .toggleStyle(.checkbox)
                        HStack {
                            Spacer()
                            Button("Cancel") {
                                viewModel.inlineRemoveTarget = nil
                                viewModel.inlineDeleteFiles = false
                            }
                            .controlSize(.mini)
                            Button("Remove", role: .destructive) {
                                let del = viewModel.inlineDeleteFiles
                                viewModel.inlineRemoveTarget = nil
                                viewModel.inlineDeleteFiles = false
                                Task { await torrents.remove(item: target, deleteFiles: del) }
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(.red)
                            .controlSize(.mini)
                        }
                    }
                    .padding(8)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(Color.red.opacity(0.08))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .strokeBorder(Color.red.opacity(0.3), lineWidth: 1)
                    )
                }

                if case let .needsPassword(reason) = torrents.authState {
                    TorrentConnectCardView(
                        reason: reason,
                        isSigningIn: torrents.isSigningIn,
                        compact: true,
                        onSignIn: { password in
                            Task { _ = await torrents.signInAndSave(password: password) }
                        }
                    )
                } else if torrents.torrents.isEmpty {
                    Text("No active transfers. Drop a .torrent file here or open Dashboard to add.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .padding(.vertical, 6)
                } else {
                    ScrollView {
                        LazyVStack(spacing: 0) {
                            ForEach(Array(torrents.torrents.enumerated()), id: \.element.id) { idx, item in
                                if idx > 0 { Divider().padding(.leading, 10) }
                                TorrentRowView(
                                    item: item,
                                    compact: true,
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
                                        torrents.openInspectorForTorrent(hash: item.hash)
                                        onOpenDashboard()
                                    },
                                    onRemove: {
                                        viewModel.inlineDeleteFiles = false
                                        viewModel.inlineRemoveTarget = item
                                    }
                                )
                                .equatable()
                            }
                        }
                    }
                    .frame(maxHeight: 205)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(Color(nsColor: .controlBackgroundColor))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                    )
                }

                if torrents.authState == .authenticated {
                    HStack(spacing: 6) {
                        Button {
                            Task { _ = try? await torrents.toggleTurtleMode() }
                        } label: {
                            Label(
                                torrents.isTurtleModeEnabled ? "Turtle On" : "Turtle",
                                systemImage: "tortoise.fill"
                            )
                            .font(.system(size: 10, weight: .semibold))
                        }
                        .buttonStyle(.bordered)
                        .tint(torrents.isTurtleModeEnabled ? .orange : .secondary)
                        .controlSize(.mini)
                        .help("Toggle Turtle Mode / Alternative Speed Limits (⇧⌘T)")

                        ConnectionReachabilityPill(
                            connectionStatus: torrents.transferInfo.connectionStatus,
                            vpnMode: controller.effectiveVpnMode
                        )

                        Spacer(minLength: 4)

                        if let freeBytes = diskGuard.effectiveFreeBytes ?? torrents.transferInfo.freeSpaceOnDisk {
                            Text("\(TorrentFormatters.formatBytes(freeBytes)) free")
                                .font(.system(size: 10).monospacedDigit())
                                .foregroundStyle(diskGuard.isLowDiskWarningOrPaused ? Color.orange : Color.secondary)
                        }
                    }

                    HStack(spacing: 6) {
                        Toggle(
                            isOn: Binding(
                                get: { powerGuard.isAutoStopActive },
                                set: { _ = powerGuard.setAutoStopWhenDone($0) }
                            )
                        ) {
                            Text("Stop VPN when done")
                                .font(.caption2)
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

                        Spacer(minLength: 4)

                        if powerGuard.isPreventingSleep {
                            Label("Awake", systemImage: "bolt.shield.fill")
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(.secondary)
                                .help("Preventing idle Mac sleep while transfers are active")
                        } else if powerGuard.sleepBlockedByBatteryGuard {
                            Label("Low Battery", systemImage: "battery.25")
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(.orange)
                                .help("Battery Guard paused idle-sleep prevention")
                        }
                    }
                }
            }
        }
    }
}
