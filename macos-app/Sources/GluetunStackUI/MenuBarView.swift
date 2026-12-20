import GluetunStackCore
import SwiftUI

@MainActor
private final class MenuBarViewModel: ObservableObject {
    @Published var isDropTargeted: Bool = false
    @Published var inlineRemoveTarget: TorrentItem?
    @Published var inlineDeleteFiles: Bool = false
    @Published var isCountryDrawerOpen: Bool
    @Published var countrySearch: String = ""
    @Published var copiedExitIP: Bool = false
    @Published var copiedProxy: Bool = false
    @Published var hoveredDrawerRowID: String?
    var copyExitIPTask: Task<Void, Never>?
    var copyProxyTask: Task<Void, Never>?

    init(isCountryDrawerOpen: Bool = false) {
        self.isCountryDrawerOpen = isCountryDrawerOpen
    }
}

public struct MenuBarView: View {
    @ObservedObject var controller: AppController
    @ObservedObject var torrents: TorrentManager
    public var onOpenDashboard: () -> Void
    public var onOpenVPNSettings: (() -> Void)?
    public var onQuit: () -> Void

    @StateObject private var viewModel: MenuBarViewModel

    public init(
        controller: AppController,
        initiallyOpenCountryDrawer: Bool = false,
        onOpenDashboard: @escaping () -> Void,
        onOpenVPNSettings: (() -> Void)? = nil,
        onQuit: @escaping () -> Void
    ) {
        self.controller = controller
        self.torrents = controller.torrents
        self.onOpenDashboard = onOpenDashboard
        self.onOpenVPNSettings = onOpenVPNSettings
        self.onQuit = onQuit
        self._viewModel = StateObject(
            wrappedValue: MenuBarViewModel(isCountryDrawerOpen: initiallyOpenCountryDrawer)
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
                    Text(appearance.menuBarPrimaryLine)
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
                    .disabled(!controller.canMutateStack || !controller.status.configured.isReadyForDashboard)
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
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color.accentColor, lineWidth: viewModel.isDropTargeted ? 2 : 0)
                .padding(2)
        )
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
                    await controller.refreshConfig()
                    await controller.loadCountries(forMode: nil)
                }
            }
        }
        .onDisappear {
            torrents.setMenuBarOpen(false)
            viewModel.inlineRemoveTarget = nil
            viewModel.inlineDeleteFiles = false
            viewModel.isCountryDrawerOpen = false
            viewModel.countrySearch = ""
            viewModel.hoveredDrawerRowID = nil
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
                                Text("Proxy")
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
                            await controller.refreshConfig()
                            await controller.loadCountries(forMode: nil)
                        }
                    }
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "globe")
                            .font(.caption)
                            .foregroundStyle(viewModel.isCountryDrawerOpen ? Color.accentColor : .secondary)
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
                inlineCountryDrawer
            }
        }
    }

    @ViewBuilder
    private var inlineCountryDrawer: some View {
        let catalog = controller.countryCatalog
        let allEntries = catalog?.countries ?? []
        let query = viewModel.countrySearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filteredEntries = query.isEmpty
            ? allEntries
            : allEntries.filter {
                $0.name.lowercased().contains(query)
                    || ($0.privacyTier?.lowercased().contains(query) ?? false)
            }
        let offeredNames = Set(allEntries.map(\.name))
        let favoriteEntries = controller.favoriteCountries.compactMap { name -> CountryEntry? in
            if let found = filteredEntries.first(where: { $0.name == name }) {
                return found
            }
            if !allEntries.isEmpty || (!query.isEmpty && !name.lowercased().contains(query)) {
                return nil
            }
            return CountryEntry(name: name)
        }
        let favoriteSet = Set(controller.favoriteCountries)
        let recentEntries = controller.recentCountries
            .filter { !favoriteSet.contains($0) }
            .compactMap { name -> CountryEntry? in
                if let found = filteredEntries.first(where: { $0.name == name }) {
                    return found
                }
                if !allEntries.isEmpty || (!query.isEmpty && !name.lowercased().contains(query)) {
                    return nil
                }
                return CountryEntry(name: name)
            }
        let excludedNames = favoriteSet.union(recentEntries.map(\.name))
        let otherEntries = filteredEntries.filter { !excludedNames.contains($0.name) }
        let selectedList = controller.effectiveSelectedCountries
        let selectedSet = Set(selectedList)
        let defaults = catalog?.defaults ?? []
        let isDefaultsActive = !defaults.isEmpty && selectedSet == Set(defaults)
        let isSavedPoolActive = controller.hasDistinctSavedPool && selectedSet == Set(controller.savedCountryPool)

        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField("Filter countries…", text: $viewModel.countrySearch)
                    .textFieldStyle(.plain)
                    .font(.caption)
                if !viewModel.countrySearch.isEmpty {
                    Button {
                        viewModel.countrySearch = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background(Color(nsColor: .textBackgroundColor))

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    if query.isEmpty && (!defaults.isEmpty || controller.hasDistinctSavedPool) {
                        drawerSectionHeader("PRESETS")
                        if !defaults.isEmpty {
                            drawerPresetRow(
                                symbol: "globe",
                                title: "Privacy Defaults (\(defaults.count))",
                                isSelected: isDefaultsActive
                            ) {
                                viewModel.isCountryDrawerOpen = false
                                viewModel.countrySearch = ""
                                Task {
                                    await controller.quickSelectCountries(
                                        defaults,
                                        label: "Privacy Defaults"
                                    )
                                }
                            }
                        }
                        if controller.hasDistinctSavedPool {
                            let pool = offeredNames.isEmpty
                                ? controller.savedCountryPool
                                : controller.savedCountryPool.filter { offeredNames.contains($0) }
                            if pool.count > 1 {
                                drawerPresetRow(
                                    symbol: "line.3.horizontal",
                                    title: "Saved Pool (\(pool.count))",
                                    isSelected: isSavedPoolActive
                                ) {
                                    viewModel.isCountryDrawerOpen = false
                                    viewModel.countrySearch = ""
                                    Task {
                                        await controller.quickSelectCountries(
                                            pool,
                                            label: "Saved Pool"
                                        )
                                    }
                                }
                            }
                        }
                    }

                    if !favoriteEntries.isEmpty {
                        drawerSectionHeader("FAVORITES")
                        ForEach(favoriteEntries) { entry in
                            drawerCountryRow(entry, isPinned: selectedList == [entry.name])
                        }
                    }

                    if !recentEntries.isEmpty {
                        drawerSectionHeader("RECENT")
                        ForEach(recentEntries) { entry in
                            drawerCountryRow(entry, isPinned: selectedList == [entry.name])
                        }
                    }

                    if !otherEntries.isEmpty {
                        drawerSectionHeader("ALL COMPATIBLE")
                        ForEach(otherEntries) { entry in
                            drawerCountryRow(entry, isPinned: selectedList == [entry.name])
                        }
                    } else if catalog?.catalogAvailable == false && favoriteEntries.isEmpty && recentEntries.isEmpty {
                        Text("Start VPN once to load full Proton server list.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 8)
                    } else if favoriteEntries.isEmpty && recentEntries.isEmpty && !query.isEmpty {
                        Text("No matching countries")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 8)
                    }
                }
                .padding(.vertical, 5)
            }
            .frame(maxHeight: 244)

            Divider()

            HStack {
                Button("Customize Pool in Settings…") {
                    viewModel.isCountryDrawerOpen = false
                    viewModel.countrySearch = ""
                    (onOpenVPNSettings ?? onOpenDashboard)()
                }
                .buttonStyle(.plain)
                .font(.caption.weight(.medium))
                .foregroundStyle(Color.accentColor)
                Spacer()
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
        }
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
    }

    private func drawerSectionHeader(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 10)
            .padding(.top, 6)
            .padding(.bottom, 2)
    }

    private func drawerPresetRow(
        symbol: String,
        title: String,
        isSelected: Bool,
        action: @escaping () -> Void
    ) -> some View {
        let rowID = "preset:\(title)"
        let isHovered = viewModel.hoveredDrawerRowID == rowID
        return Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: symbol)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .frame(width: 14)
                Text(title)
                    .font(.caption.weight(isSelected ? .semibold : .regular))
                    .foregroundStyle(.primary)
                Spacer(minLength: 4)
                if isSelected {
                    Image(systemName: "checkmark")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(Color.accentColor)
                }
            }
            .contentShape(Rectangle())
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .background(
                RoundedRectangle(cornerRadius: 5, style: .continuous)
                    .fill(isHovered ? Color.primary.opacity(0.06) : Color.clear)
                    .padding(.horizontal, 4)
            )
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            if hovering {
                viewModel.hoveredDrawerRowID = rowID
            } else if viewModel.hoveredDrawerRowID == rowID {
                viewModel.hoveredDrawerRowID = nil
            }
        }
    }

    private func drawerCountryRow(_ entry: CountryEntry, isPinned: Bool) -> some View {
        let isFav = controller.isFavoriteCountry(entry.name)
        let rowID = "country:\(entry.name)"
        let isHovered = viewModel.hoveredDrawerRowID == rowID
        return HStack(spacing: 6) {
            Button {
                controller.toggleFavoriteCountry(entry.name)
            } label: {
                Image(systemName: isFav ? "star.fill" : "star")
                    .font(.system(size: 11))
                    .foregroundStyle(isFav ? Color.yellow : .secondary)
                    .frame(width: 16, height: 18)
            }
            .buttonStyle(.plain)
            .help(isFav ? "Remove from Favorites" : "Pin to Favorites")

            Button {
                viewModel.isCountryDrawerOpen = false
                viewModel.countrySearch = ""
                Task {
                    await controller.quickSelectCountries([entry.name], label: entry.name)
                }
            } label: {
                HStack(spacing: 5) {
                    Text(entry.name)
                        .font(.caption.weight(isPinned ? .semibold : .regular))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                        .truncationMode(.tail)

                    Spacer(minLength: 2)

                    if isPinned {
                        Image(systemName: "checkmark")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(Color.accentColor)
                    }

                    if entry.isMixedRouting {
                        Text("Mixed")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(.orange)
                            .padding(.horizontal, 4)
                            .padding(.vertical, 1)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(Color.orange.opacity(0.14))
                            )
                    }

                    if let tier = entry.privacyTier {
                        let tierColor = privacyTierColor(tier)
                        Text(tier.uppercased())
                            .font(.system(size: 9, weight: .semibold).monospacedDigit())
                            .foregroundStyle(tierColor)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(tierColor.opacity(0.14))
                            )
                    }

                    if let count = entry.serverCount {
                        Text("\(count)")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(width: 24, alignment: .trailing)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help(
                controller.status.state.isActiveOrTransitioning
                    ? "Switch to \(entry.name) and reconnect"
                    : "Select \(entry.name) for next start"
            )
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 3.5)
        .background(
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(isHovered ? Color.primary.opacity(0.06) : Color.clear)
                .padding(.horizontal, 4)
        )
        .onHover { hovering in
            if hovering {
                viewModel.hoveredDrawerRowID = rowID
            } else if viewModel.hoveredDrawerRowID == rowID {
                viewModel.hoveredDrawerRowID = nil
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
                                .foregroundStyle(Color.accentColor)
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
                    VStack(spacing: 0) {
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
                                    torrents.inspectingTorrentHash = item.hash
                                    onOpenDashboard()
                                },
                                onRemove: {
                                    viewModel.inlineDeleteFiles = false
                                    viewModel.inlineRemoveTarget = item
                                }
                            )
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
            }
        }
    }
}
