import AppKit
import GluetunStackCore
import SwiftUI

/// The Transfers card. Speeds, counts, rows and totals change at different moments, so
/// each part is a view of its own that reads only what it shows. A poll that moves the
/// speeds then leaves the rows alone, and the card itself redraws only when the
/// selection or the connection to qBittorrent changes.
struct DashboardTransfersSection: View {
    var controller: AppController
    var torrents: TorrentManager
    var powerGuard: PowerGuardManager
    var diskGuard: DiskGuardManager
    @Bindable var viewModel: DashboardViewModel
    let hidesSparkline: Bool
    let openSettings: (SettingsTab?) -> Void

    @FocusState private var isSearchFocused: Bool
    @FocusState private var isListFocused: Bool

    private var isAuthed: Bool {
        controller.status.state == .running && torrents.authState == .authenticated
    }

    /// Read when a key or menu action runs, never while drawing.
    private var visibleOrder: [TorrentItem] {
        torrents.filteredTorrents(filter: viewModel.torrentFilter)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 8) {
                TransfersTitleRow(torrents: torrents, powerGuard: powerGuard, isAuthed: isAuthed)

                // The sparkline, filter counts, bulk controls and search appear only
                // with a live list; while the tunnel is down they would describe
                // torrents nobody can see, so Add… moves into the title row.
                if isAuthed {
                    if !hidesSparkline {
                        TransfersSparkline(torrents: torrents)
                    }
                    TransfersFilterRow(torrents: torrents, viewModel: viewModel, openSettings: openSettings)
                    TransfersSearchRow(torrents: torrents, isSearchFocused: $isSearchFocused)
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)

            if isAuthed && torrents.selectedTorrentHashes.count > 1 {
                Divider()
                TransfersSelectionBar(torrents: torrents, viewModel: viewModel)
                    .transition(.opacity)
            }

            Divider()

            hiddenShortcutControls

            if controller.status.state != .running {
                let message = TransfersUnavailableMessage.forState(
                    controller.status.state,
                    busy: controller.busyOperation,
                    isLeakStopUnconfirmed: controller.status.isLeakStopUnconfirmed
                )
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: message.symbolName)
                        .foregroundStyle(.secondary)
                        .accessibilityHidden(true)
                    Text(message.text)
                        .font(.callout)
                        .foregroundStyle(Color.supportingText)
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
            } else {
                TransfersList(torrents: torrents, viewModel: viewModel, isListFocused: $isListFocused)
            }

            Divider()

            TransfersFooter(
                torrents: torrents,
                diskGuard: diskGuard,
                trackerMode: controller.status.trackerMode,
                isAuthed: isAuthed,
                isLeakStopUnconfirmed: controller.status.isLeakStopUnconfirmed
            )
        }
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
        .animation(Motion.stateChange, value: torrents.selectedTorrentHashes.count > 1)
        .onKeyPress(.upArrow) {
            guard !isSearchFocused else { return .ignored }
            let extend = NSEvent.modifierFlags.contains(.shift)
            torrents.moveSelection(delta: -1, extend: extend, visibleOrder: visibleOrder)
            return .handled
        }
        .onKeyPress(.downArrow) {
            guard !isSearchFocused else { return .ignored }
            let extend = NSEvent.modifierFlags.contains(.shift)
            torrents.moveSelection(delta: 1, extend: extend, visibleOrder: visibleOrder)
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
    private var hiddenShortcutControls: some View {
        ZStack {
            Button("") {
                isSearchFocused = true
            }
            .keyboardShortcut("f", modifiers: .command)

            Button("") {
                TextInputFocus.perform(
                    {
                        if !torrents.isLeakStopUnconfirmed {
                            torrents.pasteMagnetFromClipboard()
                        }
                    },
                    orForward: #selector(NSText.paste(_:))
                )
            }
            .keyboardShortcut("v", modifiers: .command)

            Button("") {
                TextInputFocus.perform(
                    {
                        if isAuthed {
                            isListFocused = true
                            torrents.selectAll(visibleOrder: visibleOrder)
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
}

// MARK: - Title & Speeds

private struct TransfersTitleRow: View {
    var torrents: TorrentManager
    var powerGuard: PowerGuardManager
    let isAuthed: Bool

    var body: some View {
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
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(Color.supportingText)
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
                AddTorrentControls(torrents: torrents)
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
                            .foregroundStyle(Color.supportingText)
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
    }

    private func speedLabel(
        _ bytesPerSecond: Int64,
        symbol: String,
        tint: Color,
        name: String
    ) -> some View {
        HStack(spacing: 3) {
            Image(systemName: symbol)
                .font(.subheadline.weight(.bold))
                .foregroundStyle(tint)
            Text(TorrentFormatters.formatSpeed(bytesPerSecond))
                .foregroundStyle(.primary)
        }
        .font(.callout.monospacedDigit())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(name) \(TorrentFormatters.formatSpeed(bytesPerSecond))")
    }
}

private struct TransfersSparkline: View {
    var torrents: TorrentManager

    var body: some View {
        SpeedSparklineView(
            history: torrents.speedHistory,
            downloadCapBytesPerSec: torrents.transferInfo.dlRateLimit,
            uploadCapBytesPerSec: torrents.transferInfo.upRateLimit,
            isTurtleMode: torrents.isTurtleModeEnabled
        )
    }
}

/// Add… plus a one-click Paste Magnet when the clipboard holds one. The
/// title row hosts it while the list is offline, so adding (which queues
/// until the tunnel is verified) never sits alone on its own row.
private struct AddTorrentControls: View {
    var torrents: TorrentManager

    var body: some View {
        Menu {
            Button("Open .torrent File…") { TorrentFilePicker.present(into: torrents) }
            Button("Paste Magnet Link") { torrents.pasteMagnetFromClipboard() }
        } label: {
            Label("Add…", systemImage: "plus")
        }
        .menuStyle(.borderedButton)
        .controlSize(.small)
        .fixedSize()
        .disabled(torrents.isLeakStopUnconfirmed)
        .help(
            torrents.isLeakStopUnconfirmed
                ? "Adding torrents is off until everything is stopped."
                : "Add a torrent file (⌘O) or a magnet link (⌘V)"
        )

        if !torrents.isLeakStopUnconfirmed, let clip = torrents.clipboardMagnet {
            Button {
                torrents.addClipboardMagnet()
            } label: {
                Label("Paste Magnet", systemImage: "doc.on.clipboard")
            }
            .buttonStyle(.bordered)
            .tint(.accentColor)
            .controlSize(.small)
            .help("Add “\(clip.displayName)” from clipboard")
        }
    }
}

// MARK: - Filter & Search

private struct TransfersFilterRow: View {
    var torrents: TorrentManager
    @Bindable var viewModel: DashboardViewModel
    let openSettings: (SettingsTab?) -> Void

    var body: some View {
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

            AddTorrentControls(torrents: torrents)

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
                Button("Reannounce All") { Task { _ = await torrents.reannounce(hashes: ["all"]) } }
                Button("Select All Visible (⌘A)") { torrents.selectAll(visibleOrder: torrents.filteredTorrents(filter: viewModel.torrentFilter)) }
                Divider()
                Button("Speed & Seeding Settings…") { openSettings(.transfers) }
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
}

private struct TransfersSearchRow: View {
    @Bindable var torrents: TorrentManager
    var isSearchFocused: FocusState<Bool>.Binding

    var body: some View {
        HStack(spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
                TextField("Search transfers", text: $torrents.searchQuery)
                    .textFieldStyle(.plain)
                    .font(.callout)
                    .focused(isSearchFocused)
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

            TransfersLabelFilterMenu(torrents: torrents)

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
                // The arrow is the direction; the menu's own
                // indicator is the only chevron.
                Label(
                    "Sort: \(torrents.sortOption.title)",
                    systemImage: torrents.sortAscending ? "arrow.up" : "arrow.down"
                )
                .font(.callout)
            }
            .menuStyle(.borderedButton)
            .controlSize(.small)
            .fixedSize()
            .help("Change the sort order. Choose the current order again to reverse it.")
            .accessibilityValue(torrents.sortAscending ? "Ascending" : "Descending")
        }
    }
}

// MARK: - Selection

/// Actions for two or more selected torrents.
private struct TransfersSelectionBar: View {
    var torrents: TorrentManager
    var viewModel: DashboardViewModel

    var body: some View {
        HStack(spacing: 8) {
            Text("\(torrents.selectedTorrentHashes.count) selected")
                .font(.callout.weight(.semibold))
                .foregroundStyle(.primary)
                .fixedSize()

            // Narrow windows drop the titles together rather than
            // truncating each one; tooltips and VoiceOver keep them.
            ViewThatFits(in: .horizontal) {
                batchActions.labelStyle(.titleAndIcon).fixedSize()
                batchActions.labelStyle(.iconOnly).fixedSize()
            }

            Spacer(minLength: 4)

            Button("Clear Selection") {
                torrents.clearSelection()
            }
            .buttonStyle(.link)
            .font(.subheadline)
            .fixedSize()
        }
        .controlSize(.small)
        .padding(.horizontal, 14)
        .padding(.vertical, 6)
        .background(Color.accentColor.opacity(0.08))
    }

    private var batchActions: some View {
        let hashes = Array(torrents.selectedTorrentHashes)
        return HStack(spacing: 8) {
            Button {
                Task { await torrents.pause(hashes: hashes) }
            } label: {
                Label("Pause", systemImage: "pause.fill")
            }
            .help("Pause selected torrents")

            Button {
                Task { await torrents.resume(hashes: hashes) }
            } label: {
                Label("Resume", systemImage: "play.fill")
            }
            .help("Resume selected torrents")

            Button {
                Task { _ = await torrents.reannounce(hashes: hashes) }
            } label: {
                Label("Reannounce", systemImage: "antenna.radiowaves.left.and.right")
            }
            .help("Reannounce: ask trackers for fresh peers now")

            Button {
                Task { _ = await torrents.recheck(hashes: hashes) }
            } label: {
                Label("Recheck", systemImage: "checkmark.arrow.trianglehead.counterclockwise")
            }
            .help("Recheck: verify the downloaded data")

            Button {
                viewModel.isInspectorPresented = true
            } label: {
                Label("Inspect", systemImage: "sidebar.right")
            }
            .help("Open bulk limits and actions in the Inspector (⌘I)")

            Button(role: .destructive) {
                torrents.removeConfirmationTargets = torrents.selectedTorrents
            } label: {
                Label("Remove…", systemImage: "trash")
            }
            .help("Remove selected torrents (⌘⌫)")
        }
    }
}

// MARK: - Rows

private struct TransfersList: View {
    var torrents: TorrentManager
    var viewModel: DashboardViewModel
    var isListFocused: FocusState<Bool>.Binding

    private var emptyTitle: String {
        if !torrents.searchQuery.isEmpty {
            return "No transfers match “\(torrents.searchQuery)”"
        }
        if torrents.torrents.isEmpty {
            return "No torrents yet"
        }
        guard let label = torrents.labelFilter else {
            return "No torrents in \(viewModel.torrentFilter.title)"
        }
        return viewModel.torrentFilter == .all
            ? "No torrents in “\(label.title)”"
            : "No torrents in \(viewModel.torrentFilter.title) for “\(label.title)”"
    }

    var body: some View {
        let filtered = torrents.filteredTorrents(filter: viewModel.torrentFilter)

        if filtered.isEmpty {
            VStack(spacing: 4) {
                Text(emptyTitle)
                .font(.callout.weight(.medium))
                .foregroundStyle(Color.supportingText)
                Text("Choose Add…, open a .torrent file (⌘O), paste a magnet link (⌘V), or drop a .torrent anywhere in this window.")
                    .font(.subheadline)
                    .foregroundStyle(Color.supportingText)
                    .multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 22)
            .padding(.horizontal, 14)
        } else {
            LazyVStack(spacing: 0) {
                ForEach(Array(filtered.enumerated()), id: \.element.id) { idx, item in
                    let rowSelected = torrents.selectedTorrentHashes.contains(item.hash)
                    // The row skips redraws while its own data is unchanged, so
                    // its closures look up the selection and order when they run.
                    let targetHashes = { torrents.actionTargets(forRow: item.hash).map(\.hash) }
                    let visibleOrder = { torrents.filteredTorrents(filter: viewModel.torrentFilter) }

                    TorrentRowView(
                        item: item,
                        isSelected: rowSelected,
                        isSelectionEmphasized: isListFocused.wrappedValue,
                        revealActionsOnHover: true,
                        onSelect: { modifier in
                            isListFocused.wrappedValue = true
                            torrents.selectTorrent(
                                hash: item.hash,
                                modifier: modifier,
                                visibleOrder: visibleOrder()
                            )
                        },
                        onDoubleClick: {
                            isListFocused.wrappedValue = true
                            torrents.selectTorrent(hash: item.hash, modifier: .single, visibleOrder: visibleOrder())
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
                            torrents.selectTorrent(hash: item.hash, modifier: .single, visibleOrder: visibleOrder())
                            viewModel.isInspectorPresented = true
                        },
                        onRemove: { torrents.removeConfirmationTargets = [item] },
                        contextActions: TorrentRowContextActions(
                            targetCount: rowSelected ? max(torrents.selectedTorrentHashes.count, 1) : 1,
                            queueingEnabled: torrents.isQueueingEnabled,
                            labels: torrents.labels,
                            onTogglePause: {
                                let targets = torrents.actionTargets(forRow: item.hash)
                                let hashes = targets.map(\.hash)
                                Task {
                                    if targets.contains(where: { !$0.state.isPaused }) {
                                        await torrents.pause(hashes: hashes)
                                    } else {
                                        await torrents.resume(hashes: hashes)
                                    }
                                }
                            },
                            onForceStart: { enabled in
                                Task { _ = await torrents.setForceStart(hashes: targetHashes(), enabled: enabled) }
                            },
                            onReveal: { torrents.revealInFinder(item: item) },
                            onPlay: { torrents.playTorrent(item: item) },
                            onInspect: {
                                if !torrents.selectedTorrentHashes.contains(item.hash) {
                                    torrents.selectTorrent(hash: item.hash, modifier: .single, visibleOrder: visibleOrder())
                                }
                                viewModel.isInspectorPresented = true
                            },
                            onReannounce: {
                                Task { _ = await torrents.reannounce(hashes: targetHashes()) }
                            },
                            onRecheck: {
                                Task { _ = await torrents.recheck(hashes: targetHashes()) }
                            },
                            onQueuePriority: { action in
                                Task { _ = await torrents.setQueuePriority(hashes: targetHashes(), action: action) }
                            },
                            onSetCategory: { name in
                                Task { _ = await torrents.setCategory(hashes: targetHashes(), name: name) }
                            },
                            onSetTag: { tag, enabled in
                                Task { _ = await torrents.setTag(tag, hashes: targetHashes(), enabled: enabled) }
                            },
                            onNewLabel: { kind in
                                viewModel.labelEditor = LabelEditorRequest(kind: kind, hashes: targetHashes())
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
                                torrents.removeConfirmationTargets = torrents.actionTargets(forRow: item.hash)
                            }
                        )
                    )
                    .equatable()
                    // Drawn over the row, so two selected rows form one block.
                    .overlay(alignment: .top) {
                        if idx > 0 { Divider().padding(.leading, 14) }
                    }
                }
            }
            // Focusable so ↑/↓, ⇧↑/⇧↓ and Space reach the key handlers
            // below; selection color, not a ring, shows the focus.
            .focusable()
            .focused(isListFocused)
            .focusEffectDisabled()
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Transfers")
        }
    }
}

// MARK: - Totals

/// Free space, DHT and session totals.
private struct TransfersFooter: View {
    var torrents: TorrentManager
    var diskGuard: DiskGuardManager
    let trackerMode: TrackerMode
    let isAuthed: Bool
    let isLeakStopUnconfirmed: Bool

    var body: some View {
        HStack(spacing: 10) {
            if isAuthed {
                if let freeBytes = diskGuard.effectiveFreeBytes ?? torrents.transferInfo.freeSpaceOnDisk {
                    Label {
                        Text("\(TorrentFormatters.formatBytes(freeBytes)) free")
                            .foregroundStyle(diskGuard.isLowDiskWarningOrPaused ? Color.primary : Color.supportingText)
                    } icon: {
                        Image(systemName: "internaldrive")
                            .foregroundStyle(diskGuard.isLowDiskWarningOrPaused ? Color.orange : Color.secondary)
                    }
                    .help("Free disk space on the downloads volume")

                    Text("·").foregroundStyle(.secondary)
                }

                if trackerMode == .privateTrackers {
                    Text("DHT off (private trackers)")
                        .foregroundStyle(Color.supportingText)
                        .help("DHT is disabled in Private Trackers mode.")
                } else {
                    Text("DHT \(torrents.transferInfo.dhtNodes) nodes")
                        .foregroundStyle(Color.supportingText)
                        .help("Connected Distributed Hash Table nodes for peer discovery.")
                }

                Text("·").foregroundStyle(.secondary)

                Text(
                    "Session ↓ \(TorrentFormatters.formatBytes(torrents.transferInfo.dlInfoData)) ↑ \(TorrentFormatters.formatBytes(torrents.transferInfo.upInfoData))"
                )
                .foregroundStyle(Color.supportingText)
                .help("Data downloaded and uploaded since qBittorrent started.")

                Spacer(minLength: 4)

                if torrents.transferInfo.alltimeDl > 0 || torrents.transferInfo.alltimeUl > 0 {
                    Text(
                        "All-time ↓ \(TorrentFormatters.formatBytes(torrents.transferInfo.alltimeDl)) ↑ \(TorrentFormatters.formatBytes(torrents.transferInfo.alltimeUl)) · Ratio \(torrents.transferInfo.globalRatioLabel)"
                    )
                    .foregroundStyle(Color.supportingText)
                    .help("Cumulative downloaded, uploaded, and share ratio across all sessions.")
                }
            } else {
                Spacer()
                Text(
                    isLeakStopUnconfirmed
                        ? "Adding torrents is off until everything is stopped."
                        : "Drop .torrent files or magnet links anywhere to add them safely through the VPN."
                )
                .foregroundStyle(Color.supportingText)
                Spacer()
            }
        }
        .font(.subheadline.monospacedDigit())
        .lineLimit(1)
        .padding(.horizontal, 14)
        .padding(.vertical, 6)
    }
}
