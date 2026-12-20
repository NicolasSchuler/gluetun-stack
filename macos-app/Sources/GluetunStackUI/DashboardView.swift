import AppKit
import GluetunStackCore
import SwiftUI
import UniformTypeIdentifiers

@MainActor
public final class DashboardViewModel: ObservableObject {
    @Published public var showActivityLog: Bool
    @Published public var showSettingsSheet: Bool = false
    @Published public var copiedProxyBadge: String?
    @Published public var copiedExitIP: Bool = false
    @Published public var lastExportedDiagnosticsURL: URL?
    var copyExitIPTask: Task<Void, Never>?
    @Published public var torrentFilter: TorrentFilter = .active
    @Published public var isDropTargeted: Bool = false
    public let settingsModel = SettingsViewModel()

    public init(showActivityLog: Bool = false) {
        self.showActivityLog = showActivityLog
    }
}

public struct DashboardView: View {
    @ObservedObject var controller: AppController
    @ObservedObject var torrents: TorrentManager
    @ObservedObject var viewModel: DashboardViewModel

    public init(controller: AppController, initiallyShowLog: Bool = false) {
        self.controller = controller
        self.torrents = controller.torrents
        self.viewModel = DashboardViewModel(showActivityLog: initiallyShowLog)
    }

    public init(controller: AppController, viewModel: DashboardViewModel) {
        self.controller = controller
        self.torrents = controller.torrents
        self.viewModel = viewModel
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
                    Text(appearance.subtitle)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }

                Spacer(minLength: 12)

                primaryControl
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 16)
            .background(Color(nsColor: .controlBackgroundColor))

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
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
                .disabled(!controller.canMutateStack || !controller.status.state.isActiveOrTransitioning)

                if controller.status.profile == .full {
                    Button {
                        controller.openWebUI()
                    } label: {
                        Label("Open qBittorrent", systemImage: "safari")
                    }
                    .keyboardShortcut("o", modifiers: .command)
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
                    viewModel.settingsModel.syncFromController(controller, force: true)
                    viewModel.showSettingsSheet = true
                } label: {
                    Label("Settings", systemImage: "gearshape")
                }
            }
            .controlSize(.regular)
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            .background(Color(nsColor: .windowBackgroundColor))
        }
        .frame(minWidth: 680, minHeight: 520)
        .onAppear {
            torrents.setDashboardVisible(true)
        }
        .onDisappear {
            torrents.setDashboardVisible(false)
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            torrents.checkClipboardForMagnet()
        }
        .onChange(of: controller.busyOperation) { _, op in
            if op != nil {
                viewModel.showActivityLog = true
            }
        }
        .sheet(isPresented: $viewModel.showSettingsSheet) {
            SettingsView(
                controller: controller,
                model: viewModel.settingsModel,
                onDismiss: { viewModel.showSettingsSheet = false }
            )
            .frame(width: 660, height: 610)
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
                get: { torrents.inspectingTorrent != nil },
                set: { if !$0 { torrents.inspectingTorrentHash = nil } }
            )
        ) {
            if let target = torrents.inspectingTorrent {
                TorrentDetailsSheetView(
                    item: target,
                    torrents: torrents,
                    onDismiss: { torrents.inspectingTorrentHash = nil }
                )
            }
        }
        .sheet(
            isPresented: Binding(
                get: { torrents.removeConfirmationTarget != nil },
                set: { if !$0 { torrents.removeConfirmationTarget = nil } }
            )
        ) {
            if let target = torrents.removeConfirmationTarget {
                RemoveTorrentConfirmationSheet(
                    item: target,
                    onCancel: { torrents.removeConfirmationTarget = nil },
                    onConfirm: { deleteFiles in
                        Task { await torrents.remove(item: target, deleteFiles: deleteFiles) }
                    }
                )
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
            .disabled(!controller.canMutateStack)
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
                compactDetailCell(
                    symbol: "arrow.left.arrow.right",
                    label: "Port",
                    value: forwardedPortSummary,
                    monospacedDigits: controller.status.vpn.forwardedPort != nil
                )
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
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "network")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                        .frame(width: 15, alignment: .center)
                    Text("Shared VPN Proxy")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Text("\(controller.status.proxy.urlRedacted) · \(controller.status.proxy.reachable ? "Reachable" : "Authenticated")")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.primary)
                        .textSelection(.enabled)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer(minLength: 6)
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
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "globe")
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .frame(width: 15, alignment: .center)
                .accessibilityHidden(true)
            Text("VPN Exit")
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 62, alignment: .leading)
            Text(vpnExitSummary)
                .font(controller.status.vpn.exitIp != nil ? .caption.monospacedDigit() : .caption)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .lineLimit(1)
                .truncationMode(.tail)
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
                .frame(width: 62, alignment: .leading)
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

        return VStack(alignment: .leading, spacing: 0) {
            // Header row 1: title + filter pills + aggregate speed
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Transfers")
                        .font(.callout.weight(.semibold))
                    Spacer()
                    if controller.status.state == .running && torrents.authState == .authenticated {
                        HStack(spacing: 12) {
                            Text("↓ \(TorrentFormatters.formatSpeed(torrents.transferInfo.dlInfoSpeed))")
                                .foregroundStyle(Color.accentColor)
                            Text("↑ \(TorrentFormatters.formatSpeed(torrents.transferInfo.upInfoSpeed))")
                                .foregroundStyle(Color.green)
                        }
                        .font(.caption.monospacedDigit().weight(.medium))
                    }
                }

                HStack(spacing: 8) {
                    Picker("", selection: $viewModel.torrentFilter) {
                        Text("Active (\(torrents.activeCount))").tag(TorrentFilter.active)
                        Text("All (\(torrents.torrents.count))").tag(TorrentFilter.all)
                        Text("Completed (\(torrents.completedCount))").tag(TorrentFilter.completed)
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .frame(maxWidth: 290)

                    Spacer(minLength: 8)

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

                    Button {
                        Task { await torrents.pauseAll() }
                    } label: {
                        Label("All", systemImage: "pause.fill")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(torrents.authState != .authenticated || torrents.torrents.isEmpty)
                    .help("Pause All Torrents")

                    Button {
                        Task { await torrents.resumeAll() }
                    } label: {
                        Label("All", systemImage: "play.fill")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(torrents.authState != .authenticated || torrents.torrents.isEmpty)
                    .help("Resume All Torrents")
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)

            Divider()

            // Hidden ⌘V paste shortcut handler
            Button("") {
                torrents.pasteMagnetFromClipboard()
            }
            .keyboardShortcut("v", modifiers: .command)
            .frame(width: 0, height: 0)
            .opacity(0)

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
                        torrents.torrents.isEmpty
                            ? "No torrents yet"
                            : "No torrents in \(viewModel.torrentFilter.title)"
                    )
                    .font(.callout.weight(.medium))
                    .foregroundStyle(.secondary)
                    Text("Use + Add…, paste a magnet link (⌘V), or drop a .torrent file here.")
                        .font(.caption)
                        .foregroundStyle(.tertiary)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 22)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(filtered.enumerated()), id: \.element.id) { idx, item in
                        if idx > 0 { Divider().padding(.leading, 14) }
                        TorrentRowView(
                            item: item,
                            compact: false,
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
                            onInspect: { torrents.inspectingTorrentHash = item.hash },
                            onRemove: { torrents.removeConfirmationTarget = item }
                        )
                    }
                }
            }

            Divider()

            HStack {
                Spacer()
                Text(
                    viewModel.isDropTargeted
                        ? "Release to add torrent safely via VPN"
                        : "Drop .torrent files or magnet links anywhere to add safely via VPN"
                )
                .font(.caption2)
                .foregroundStyle(viewModel.isDropTargeted ? Color.accentColor : Color.secondary)
                Spacer()
            }
            .padding(.vertical, 6)
        }
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(
                    viewModel.isDropTargeted ? Color.accentColor : Color(nsColor: .separatorColor),
                    lineWidth: viewModel.isDropTargeted ? 2 : 1
                )
        )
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
                    let panel = NSSavePanel()
                    panel.allowedContentTypes = [.plainText]
                    panel.nameFieldStringValue = SettingsView.defaultDiagnosticsFilename()
                    panel.canCreateDirectories = true
                    if panel.runModal() == .OK, let url = panel.url {
                        Task {
                            if await controller.exportDiagnostics(to: url) {
                                viewModel.lastExportedDiagnosticsURL = url
                            }
                        }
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
