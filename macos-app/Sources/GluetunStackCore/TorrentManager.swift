import AppKit
import Foundation
import Observation
import UniformTypeIdentifiers

@MainActor
@Observable
public final class TorrentManager {
    public nonisolated static let downloadCompleteCategoryID = "GLUETUN_DOWNLOAD_COMPLETE"
    public nonisolated static let revealActionID = "GLUETUN_REVEAL_IN_FINDER"
    public nonisolated static let playActionID = "GLUETUN_PLAY_MEDIA"
    public nonisolated static let notificationHostPathKey = "hostPath"
    public nonisolated static let notificationHashKey = "torrentHash"

    public private(set) var torrents: [TorrentItem] = [] {
        didSet {
            torrentsRevision &+= 1
            summaryCounts = TransferSummaryCounts(torrents: torrents)
            filteredCache.removeAll(keepingCapacity: true)
        }
    }
    public private(set) var summaryCounts: TransferSummaryCounts = TransferSummaryCounts()
    public private(set) var transferInfo: GlobalTransferInfo = GlobalTransferInfo() {
        didSet {
            if isQueueingEnabled != transferInfo.queueing {
                isQueueingEnabled = transferInfo.queueing
            }
        }
    }
    /// Copied from `transferInfo`, which changes with every poll, so a view that needs
    /// only this isn't redrawn each time.
    public private(set) var isQueueingEnabled: Bool = GlobalTransferInfo().queueing
    /// Kept after a stop, so a torrent queued for the next start can still get a category.
    public private(set) var labels = TorrentLabels()
    public private(set) var labelFilter: TorrentLabelFilter?
    public private(set) var speedHistory: SpeedHistoryBuffer = SpeedHistoryBuffer()
    public private(set) var authState: TorrentAuthState = .unknown
    public private(set) var queuedTorrents: [QueuedTorrentItem] = []
    public private(set) var pendingAddDraft: IncomingTorrentSource?
    public internal(set) var selectedTorrentHashes: Set<String> = []
    public private(set) var primarySelectedHash: String?
    public var removeConfirmationTargets: [TorrentItem] = []
    public private(set) var clipboardMagnet: IncomingTorrentSource?
    public var noticeMessage: String? {
        didSet {
            scheduleNoticeAutoDismiss()
        }
    }
    public var errorMessage: String?
    public private(set) var isLoading: Bool = false
    public private(set) var defaultHandlerStatus: DefaultHandlerStatus = DefaultHandlerStatus()
    public private(set) var isSigningIn: Bool = false
    public private(set) var isTurtleModeEnabled: Bool = false
    public private(set) var isLeakStopUnconfirmed: Bool = false
    public private(set) var qbtPreferences: QbtPreferencesSnapshot?
    public private(set) var isLoadingPreferences: Bool = false
    public var searchQuery: String = "" {
        didSet {
            if searchQuery != oldValue {
                filteredCache.removeAll(keepingCapacity: true)
            }
        }
    }

    public var sortOption: TorrentSortOption {
        didSet {
            guard sortOption != oldValue else { return }
            defaults.set(sortOption.rawValue, forKey: Self.sortOptionKey)
            filteredCache.removeAll(keepingCapacity: true)
        }
    }
    public var sortAscending: Bool {
        didSet {
            guard sortAscending != oldValue else { return }
            defaults.set(sortAscending, forKey: Self.sortAscendingKey)
            filteredCache.removeAll(keepingCapacity: true)
        }
    }
    public var skipAddConfirmation: Bool {
        didSet {
            guard skipAddConfirmation != oldValue else { return }
            defaults.set(skipAddConfirmation, forKey: Self.skipAddConfirmationKey)
        }
    }
    public var showSpeedInMenuBar: Bool {
        didSet {
            guard showSpeedInMenuBar != oldValue else { return }
            defaults.set(showSpeedInMenuBar, forKey: Self.showSpeedInMenuBarKey)
            reschedulePolling()
        }
    }
    public var showDockProgressBar: Bool {
        didSet {
            guard showDockProgressBar != oldValue else { return }
            defaults.set(showDockProgressBar, forKey: Self.showDockProgressKey)
            onTransferStateChanged?()
            reschedulePolling()
        }
    }
    public var notifyOnDownloadComplete: Bool {
        didSet {
            guard notifyOnDownloadComplete != oldValue else { return }
            defaults.set(notifyOnDownloadComplete, forKey: Self.notifyOnCompleteKey)
            reschedulePolling()
        }
    }

    @ObservationIgnored public var onRequestStartVPN: (() -> Void)?
    @ObservationIgnored public var onOpenDashboard: (() -> Void)?
    @ObservationIgnored public var onOpenInspector: (() -> Void)?
    @ObservationIgnored public var onTransferStateChanged: (() -> Void)?
    @ObservationIgnored public var onTorrentCompleted: ((TorrentItem) -> Void)?
    @ObservationIgnored public var externalBackgroundPollingRequired: (() -> Bool)?
    /// True on battery or in Low Power Mode; background polls then run less often.
    @ObservationIgnored public var shouldSaveEnergy: (() -> Bool)?

    @ObservationIgnored internal let stateDir: URL
    @ObservationIgnored internal let defaults: UserDefaults
    @ObservationIgnored internal let services: PlatformServices
    @ObservationIgnored internal let injectedClient: QbtWebAPIClient?
    @ObservationIgnored internal var dynamicClient: QbtWebAPIClient?
    @ObservationIgnored internal var dynamicClientURL: URL?
    @ObservationIgnored private let activePollIntervalNanoseconds: UInt64
    @ObservationIgnored private let backgroundPollIntervalNanoseconds: UInt64
    @ObservationIgnored private let noticeAutoDismissNanoseconds: UInt64

    @ObservationIgnored internal var stackState: StackState = .stopped
    @ObservationIgnored internal var stackProfile: StackProfile = .full
    @ObservationIgnored internal var isMonitorVerified: Bool = false
    @ObservationIgnored internal var hostDownloadsPath: String?
    @ObservationIgnored private var isDashboardVisible: Bool = false
    @ObservationIgnored private var isMenuBarOpen: Bool = false
    @ObservationIgnored private var autoAuthAttemptedForCurrentRun: Bool = false
    @ObservationIgnored private var isRecoveringSession: Bool = false
    @ObservationIgnored private var pollTask: Task<Void, Never>?
    @ObservationIgnored private var noticeDismissTask: Task<Void, Never>?
    @ObservationIgnored private var currentPollInterval: UInt64?
    @ObservationIgnored private var lastPasteboardChangeCount: Int = -1
    @ObservationIgnored private var seenIncompleteHashes: Set<String> = []
    @ObservationIgnored private var flushInProgress: Bool = false
    @ObservationIgnored private var selectionAnchorHash: String?
    @ObservationIgnored private var torrentsRevision: UInt64 = 0
    @ObservationIgnored private var filteredCache: [TorrentFilter: [TorrentItem]] = [:]
    /// Position of each name in Finder order; see `ranksCoveringNames(of:)`.
    @ObservationIgnored private var nameRanks: [String: Int] = [:]

    private static let energySavingFactor: UInt64 = 3
    private static let skipAddConfirmationKey = "torrentSkipAddConfirmation"
    private static let showSpeedInMenuBarKey = "torrentShowSpeedInMenuBar"
    private static let showDockProgressKey = "torrentShowDockProgressBar"
    private static let notifyOnCompleteKey = "torrentNotifyOnDownloadComplete"
    private static let sortOptionKey = "torrentSortOption"
    private static let sortAscendingKey = "torrentSortAscending"

    public init(
        stateDir: URL,
        client: QbtWebAPIClient? = nil,
        defaults: UserDefaults = .standard,
        services: PlatformServices = .live,
        activePollIntervalNanoseconds: UInt64 = 2_000_000_000,
        backgroundPollIntervalNanoseconds: UInt64 = 5_000_000_000,
        noticeAutoDismissNanoseconds: UInt64 = 8_000_000_000
    ) {
        self.stateDir = stateDir
        self.defaults = defaults
        self.services = services
        self.injectedClient = client
        self.activePollIntervalNanoseconds = activePollIntervalNanoseconds
        self.backgroundPollIntervalNanoseconds = backgroundPollIntervalNanoseconds
        self.noticeAutoDismissNanoseconds = noticeAutoDismissNanoseconds
        if client == nil {
            let defaultURL = URL(string: "http://127.0.0.1:8080")!
            self.dynamicClient = try? QbtWebAPIClient(baseURL: defaultURL)
            self.dynamicClientURL = defaultURL
        }
        self.skipAddConfirmation = defaults.bool(forKey: Self.skipAddConfirmationKey)
        self.showSpeedInMenuBar = defaults.bool(forKey: Self.showSpeedInMenuBarKey)
        if defaults.object(forKey: Self.showDockProgressKey) == nil {
            self.showDockProgressBar = true
        } else {
            self.showDockProgressBar = defaults.bool(forKey: Self.showDockProgressKey)
        }
        self.notifyOnDownloadComplete = defaults.bool(forKey: Self.notifyOnCompleteKey)
        let resolvedSort: TorrentSortOption
        if let rawSort = defaults.string(forKey: Self.sortOptionKey),
           let parsedSort = TorrentSortOption(rawValue: rawSort) {
            resolvedSort = parsedSort
        } else {
            resolvedSort = .added
        }
        self.sortOption = resolvedSort
        if defaults.object(forKey: Self.sortAscendingKey) == nil {
            self.sortAscending = resolvedSort.defaultAscending
        } else {
            self.sortAscending = defaults.bool(forKey: Self.sortAscendingKey)
        }
        if services.isLiveEnvironment {
            refreshDefaultHandlerStatusAsync()
        }
    }

    deinit {
        pollTask?.cancel()
        noticeDismissTask?.cancel()
    }

    internal var activeClient: QbtWebAPIClient? {
        injectedClient ?? dynamicClient
    }

    /// Cleanly cancels active polling and releases the underlying `URLSession`.
    public func shutdown() {
        pollTask?.cancel()
        pollTask = nil
        noticeDismissTask?.cancel()
        noticeDismissTask = nil
        currentPollInterval = nil
        let clientToInvalidate = dynamicClient
        dynamicClient = nil
        dynamicClientURL = nil
        if let clientToInvalidate {
            Task { await clientToInvalidate.invalidate() }
        }
    }

    private func scheduleNoticeAutoDismiss() {
        noticeDismissTask?.cancel()
        noticeDismissTask = nil
        guard noticeMessage != nil, noticeAutoDismissNanoseconds > 0 else { return }
        let delay = noticeAutoDismissNanoseconds
        noticeDismissTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: delay)
            guard !Task.isCancelled else { return }
            self?.noticeDismissTask = nil
            self?.noticeMessage = nil
        }
    }

    /// Applies deterministic snapshot/preview state without loosening `private(set)` encapsulation.
    public func applyPreviewFixture(
        authState: TorrentAuthState = .authenticated,
        torrents: [TorrentItem] = [],
        transferInfo: GlobalTransferInfo = GlobalTransferInfo(),
        speedHistory: SpeedHistoryBuffer = SpeedHistoryBuffer(),
        qbtPreferences: QbtPreferencesSnapshot? = nil,
        queuedTorrents: [QueuedTorrentItem] = [],
        clipboardMagnet: IncomingTorrentSource? = nil,
        labels: TorrentLabels = TorrentLabels()
    ) {
        self.authState = authState
        self.labels = labels
        self.torrents = torrents
        self.transferInfo = transferInfo
        self.speedHistory = speedHistory
        self.qbtPreferences = qbtPreferences
        self.queuedTorrents = queuedTorrents
        self.clipboardMagnet = clipboardMagnet
        self.isTurtleModeEnabled = transferInfo.useAltSpeedLimits
    }

    // MARK: - Computed Properties (Single-Pass Cached)

    public var inspectingTorrentHash: String? {
        get { primarySelectedHash }
        set {
            if let hash = newValue?.lowercased() {
                selectedTorrentHashes = [hash]
                selectionAnchorHash = hash
                primarySelectedHash = hash
            } else {
                selectedTorrentHashes.removeAll()
                selectionAnchorHash = nil
                primarySelectedHash = nil
            }
        }
    }

    public var selectedTorrents: [TorrentItem] {
        guard !selectedTorrentHashes.isEmpty else { return [] }
        return torrents.filter { selectedTorrentHashes.contains($0.hash) }
    }

    public var activeCount: Int { summaryCounts.activeCount }
    public var activeDownloadingCount: Int { summaryCounts.activeDownloadingCount }
    public var activeDownloadingHashes: [String] { summaryCounts.activeDownloadingHashes }
    public var activeUploadingCount: Int { summaryCounts.activeUploadingCount }
    public var completedCount: Int { summaryCounts.completedCount }
    public var issuesCount: Int { summaryCounts.issuesCount }
    public var hasAnyUnpausedTorrent: Bool { summaryCounts.hasAnyUnpausedTorrent }
    public var hasIncompleteDownloads: Bool { summaryCounts.hasIncompleteDownloads }

    /// Weighted aggregate progress across active (incomplete, unpaused, non-error)
    /// downloads for the Dock progress bar, or `nil` when idle/stopped.
    public var aggregateDownloadProgress: Double? {
        guard isVPNReadyForTorrents, authState == .authenticated else {
            return nil
        }
        return summaryCounts.aggregateDownloadProgress
    }

    public func filteredTorrents(filter: TorrentFilter) -> [TorrentItem] {
        // Read before the cache, or a view that gets a cached list isn't told when it changes.
        let torrents = torrents
        let query = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let labelFilter = labelFilter
        _ = (sortOption, sortAscending)
        if let cached = filteredCache[filter] {
            return cached
        }
        var base: [TorrentItem]
        switch filter {
        case .active:
            base = torrents.filter { $0.state.isActive }
        case .all:
            base = torrents
        case .completed:
            base = torrents.filter(\.isCompleted)
        case .issues:
            base = torrents.filter(\.isIssue)
        }

        if let labelFilter {
            base = base.filter(labelFilter.matches)
        }

        let searched: [TorrentItem]
        if query.isEmpty {
            searched = base
        } else {
            searched = base.filter { item in
                item.name.lowercased().contains(query)
                    || item.hash.contains(query)
                    || item.state.displayLabel.lowercased().contains(query)
                    || (item.tracker?.lowercased().contains(query) ?? false)
                    || item.category.lowercased().contains(query)
                    || item.tags.lowercased().contains(query)
            }
        }

        let sorted = sortTorrents(searched)
        filteredCache[filter] = sorted
        return sorted
    }

    /// `localizedStandardCompare` dominates every sort because it also breaks ties, and
    /// polls re-sort every two seconds while names hardly change. Ranking the names once
    /// turns those comparisons into integer ones; a new name rebuilds the ranks.
    private func ranksCoveringNames(of list: [TorrentItem]) -> [String: Int] {
        if list.contains(where: { nameRanks[$0.name] == nil }) {
            var ranks: [String: Int] = [:]
            var rank = 0
            var previous: String?
            for name in Set(list.map(\.name)).sorted(by: { $0.localizedStandardCompare($1) == .orderedAscending }) {
                if let previous, previous.localizedStandardCompare(name) != .orderedSame {
                    rank += 1
                }
                ranks[name] = rank
                previous = name
            }
            nameRanks = ranks
        }
        return nameRanks
    }

    private func sortTorrents(_ list: [TorrentItem]) -> [TorrentItem] {
        let asc = sortAscending
        let option = sortOption
        let ranks = ranksCoveringNames(of: list)
        let ranked = list.map { (item: $0, nameRank: ranks[$0.name] ?? 0) }
        return ranked.sorted { left, right in
            let (lhs, rhs) = (left.item, right.item)
            let comparison: ComparisonResult
            switch option {
            case .added:
                comparison = compare(lhs.addedOn, rhs.addedOn)
            case .name:
                comparison = compare(left.nameRank, right.nameRank)
            case .progress:
                comparison = compare(lhs.progress, rhs.progress)
            case .dlSpeed:
                comparison = compare(lhs.dlspeed, rhs.dlspeed)
            case .upSpeed:
                comparison = compare(lhs.upspeed, rhs.upspeed)
            case .ratio:
                comparison = compare(lhs.ratio, rhs.ratio)
            case .size:
                comparison = compare(lhs.effectiveTotalBytes, rhs.effectiveTotalBytes)
            case .eta:
                let lEta = (lhs.eta <= 0 || lhs.eta >= 8_640_000) ? Int64.max : lhs.eta
                let rEta = (rhs.eta <= 0 || rhs.eta >= 8_640_000) ? Int64.max : rhs.eta
                comparison = compare(lEta, rEta)
            case .queuePosition:
                let lQ = lhs.priority <= 0 ? Int.max : lhs.priority
                let rQ = rhs.priority <= 0 ? Int.max : rhs.priority
                comparison = compare(lQ, rQ)
            }
            if comparison == .orderedSame {
                return left.nameRank < right.nameRank
            }
            return asc ? (comparison == .orderedAscending) : (comparison == .orderedDescending)
        }
        .map(\.item)
    }

    private func compare<T: Comparable>(_ lhs: T, _ rhs: T) -> ComparisonResult {
        if lhs < rhs { return .orderedAscending }
        if lhs > rhs { return .orderedDescending }
        return .orderedSame
    }

    /// Shows only transfers with this category or tag, or all of them again with `nil`.
    public func setLabelFilter(_ filter: TorrentLabelFilter?) {
        guard labelFilter != filter else { return }
        labelFilter = filter
        filteredCache.removeAll(keepingCapacity: true)
    }

    private func updateLabels(_ updated: TorrentLabels) {
        guard labels != updated else { return }
        labels = updated
        // A deleted category or tag would leave an empty list with no way to see why.
        if let labelFilter, !labelFilter.exists(in: updated) {
            setLabelFilter(nil)
        }
    }

    public func chooseSortOption(_ option: TorrentSortOption) {
        if sortOption == option {
            sortAscending.toggle()
        } else {
            sortOption = option
            sortAscending = option.defaultAscending
        }
    }

    public var menuBarSpeedLabel: String? {
        guard showSpeedInMenuBar,
              isVPNReadyForTorrents,
              authState == .authenticated,
              transferInfo.dlInfoSpeed > 0 else {
            return nil
        }
        return TorrentFormatters.formatMenuBarSpeed(transferInfo.dlInfoSpeed)
    }

    /// Strict fail-closed readiness gate matching Python's `_require_verified_qbt_running`:
    /// requires running state, full profile, AND a running, ready safety monitor.
    public var isVPNReadyForTorrents: Bool {
        stackState == .running && stackProfile == .full && isMonitorVerified
    }

    public var downloadsPath: String? {
        hostDownloadsPath
    }

    // MARK: - Multi-Select Operations

    /// What a row's action applies to: the whole selection if the row belongs to it,
    /// otherwise the row alone. Read this when the action runs. Rows skip redraws while
    /// their own data is unchanged, so a captured selection could be an earlier one.
    public func actionTargets(forRow hash: String) -> [TorrentItem] {
        if selectedTorrentHashes.count > 1, selectedTorrentHashes.contains(hash) {
            return selectedTorrents
        }
        return torrents.filter { $0.hash == hash }
    }

    public func selectTorrent(
        hash rawHash: String,
        modifier: SelectionModifier,
        visibleOrder: [TorrentItem]
    ) {
        let hash = rawHash.lowercased()
        switch modifier {
        case .single:
            selectedTorrentHashes = [hash]
            selectionAnchorHash = hash
            primarySelectedHash = hash
        case .toggle:
            if selectedTorrentHashes.contains(hash) {
                selectedTorrentHashes.remove(hash)
                if primarySelectedHash == hash {
                    primarySelectedHash = visibleOrder.first(where: { selectedTorrentHashes.contains($0.hash) })?.hash
                        ?? selectedTorrentHashes.first
                }
                if selectionAnchorHash == hash {
                    selectionAnchorHash = primarySelectedHash
                }
            } else {
                selectedTorrentHashes.insert(hash)
                selectionAnchorHash = hash
                primarySelectedHash = hash
            }
        case .range:
            let orderedHashes = visibleOrder.map(\.hash)
            guard let targetIdx = orderedHashes.firstIndex(of: hash) else {
                selectedTorrentHashes = [hash]
                selectionAnchorHash = hash
                primarySelectedHash = hash
                return
            }
            if let anchor = selectionAnchorHash,
               let anchorIdx = orderedHashes.firstIndex(of: anchor) {
                let lower = min(anchorIdx, targetIdx)
                let upper = max(anchorIdx, targetIdx)
                selectedTorrentHashes = Set(orderedHashes[lower...upper])
                primarySelectedHash = hash
            } else {
                selectedTorrentHashes = [hash]
                selectionAnchorHash = hash
                primarySelectedHash = hash
            }
        }
    }

    public func selectAll(visibleOrder: [TorrentItem]) {
        guard !visibleOrder.isEmpty else { return }
        selectedTorrentHashes = Set(visibleOrder.map(\.hash))
        if primarySelectedHash == nil || !selectedTorrentHashes.contains(primarySelectedHash ?? "") {
            primarySelectedHash = visibleOrder.first?.hash
        }
        if selectionAnchorHash == nil {
            selectionAnchorHash = primarySelectedHash
        }
    }

    public func moveSelection(delta: Int, extend: Bool, visibleOrder: [TorrentItem]) {
        guard !visibleOrder.isEmpty else { return }
        let orderedHashes = visibleOrder.map(\.hash)
        let currentIdx: Int
        if let primary = primarySelectedHash, let idx = orderedHashes.firstIndex(of: primary) {
            currentIdx = idx
        } else {
            currentIdx = delta > 0 ? -1 : orderedHashes.count
        }
        let nextIdx = min(max(currentIdx + delta, 0), orderedHashes.count - 1)
        let nextHash = orderedHashes[nextIdx]
        selectTorrent(
            hash: nextHash,
            modifier: extend ? .range : .single,
            visibleOrder: visibleOrder
        )
    }

    public func clearSelection() {
        if !selectedTorrentHashes.isEmpty {
            selectedTorrentHashes.removeAll()
        }
        selectionAnchorHash = nil
        if primarySelectedHash != nil {
            primarySelectedHash = nil
        }
    }

    public func openInspectorForTorrent(hash: String) {
        let lower = hash.lowercased()
        selectedTorrentHashes = [lower]
        selectionAnchorHash = lower
        primarySelectedHash = lower
        onOpenDashboard?()
        onOpenInspector?()
    }

    private func pruneSelection(against items: [TorrentItem]) {
        let valid = Set(items.map(\.hash))
        let pruned = selectedTorrentHashes.intersection(valid)
        if pruned != selectedTorrentHashes {
            selectedTorrentHashes = pruned
        }
        if let primary = primarySelectedHash, !valid.contains(primary) {
            primarySelectedHash = items.first(where: { selectedTorrentHashes.contains($0.hash) })?.hash
        }
        if let anchor = selectionAnchorHash, !valid.contains(anchor) {
            selectionAnchorHash = primarySelectedHash
        }
    }

    // MARK: - Stack Lifecycle Sync

    public func handleStackStatusChange(_ status: StackStatus) {
        let wasVerified = isVPNReadyForTorrents
        let previousProfile = stackProfile
        stackState = status.state
        stackProfile = status.profile
        isLeakStopUnconfirmed = status.isLeakStopUnconfirmed
        isMonitorVerified = status.monitor.running && status.monitor.ready
        hostDownloadsPath = status.config.downloadsPath

        // Reconfigure dynamic loopback client whenever validated Web UI URL changes.
        if injectedClient == nil, let validatedURL = status.webui.validatedLoopbackURL {
            if dynamicClientURL != validatedURL {
                let oldClient = dynamicClient
                dynamicClient = try? QbtWebAPIClient(baseURL: validatedURL)
                dynamicClientURL = validatedURL
                if let oldClient {
                    Task { await oldClient.invalidate() }
                }
            }
        }

        if status.state == .leak {
            pendingAddDraft = nil
        }

        guard services.isLiveEnvironment else { return }

        if status.state == .leak {
            stopPollingAndClearSession()
            if !queuedTorrents.isEmpty {
                queuedTorrents.removeAll()
                errorMessage = "VPN leak detected — queued torrents were cleared and never added."
            }
            return
        }

        guard status.isVerifiedForTorrents else {
            if wasVerified || previousProfile != status.profile {
                stopPollingAndClearSession()
            }
            autoAuthAttemptedForCurrentRun = false
            return
        }

        Task { @MainActor [weak self] in
            guard let self else { return }
            if self.authState != .authenticated && !self.autoAuthAttemptedForCurrentRun {
                await self.attemptAutomaticLoginOnce()
            }
            if self.authState == .authenticated && !self.queuedTorrents.isEmpty {
                await self.flushQueuedTorrents()
            }
            self.reschedulePolling()
        }
    }

    public func notifyPasswordUpdated() {
        autoAuthAttemptedForCurrentRun = false
        authState = .unknown
        errorMessage = nil
        if isVPNReadyForTorrents && services.isLiveEnvironment {
            Task { @MainActor [weak self] in
                await self?.attemptAutomaticLoginOnce()
            }
        }
    }

    public func setDashboardVisible(_ visible: Bool) {
        guard isDashboardVisible != visible else { return }
        isDashboardVisible = visible
        if visible {
            checkClipboardForMagnet()
        }
        reschedulePolling()
    }

    public func setMenuBarOpen(_ open: Bool) {
        guard isMenuBarOpen != open else { return }
        isMenuBarOpen = open
        if open {
            checkClipboardForMagnet()
        }
        reschedulePolling()
    }

    private func stopPollingAndClearSession() {
        pollTask?.cancel()
        pollTask = nil
        currentPollInterval = nil
        if !torrents.isEmpty { torrents = [] }
        if transferInfo != GlobalTransferInfo() { transferInfo = GlobalTransferInfo() }
        if !speedHistory.samples.isEmpty { speedHistory.clear() }
        if qbtPreferences != nil { qbtPreferences = nil }
        if authState != .unknown { authState = .unknown }
        if isTurtleModeEnabled { isTurtleModeEnabled = false }
        clearSelection()
        seenIncompleteHashes.removeAll()
        if let client = activeClient {
            Task { await client.invalidateSession() }
        }
        onTransferStateChanged?()
    }

    // MARK: - Auth (Single-Attempt Anti-Ban, Off-Main Secret I/O)

    public func attemptAutomaticLoginOnce() async {
        guard services.isLiveEnvironment,
              isVPNReadyForTorrents,
              let client = activeClient else {
            return
        }
        guard !autoAuthAttemptedForCurrentRun else { return }
        autoAuthAttemptedForCurrentRun = true

        let targetStateDir = stateDir
        let storedPassword: String?
        do {
            storedPassword = try await Task.detached(priority: .userInitiated) {
                try QbtSecretStore.readPassword(stateDir: targetStateDir)
            }.value
        } catch {
            authState = .needsPassword(reason: error.localizedDescription)
            return
        }

        guard let password = storedPassword, !password.isEmpty else {
            authState = .needsPassword(reason: nil)
            return
        }

        isSigningIn = true
        defer { isSigningIn = false }

        do {
            try await client.login(username: "admin", password: password)
            guard isVPNReadyForTorrents else {
                await client.invalidateSession()
                return
            }
            authState = .authenticated
            errorMessage = nil
            await refreshNow()
            if isVPNReadyForTorrents && !queuedTorrents.isEmpty {
                await flushQueuedTorrents()
            }
            reschedulePolling()
        } catch let err as QbtAPIError {
            authState = .needsPassword(reason: err.localizedDescription)
        } catch {
            authState = .needsPassword(reason: error.localizedDescription)
        }
    }

    public func signInAndSave(password: String) async -> Bool {
        guard services.isLiveEnvironment, !password.isEmpty else { return false }
        guard isVPNReadyForTorrents, let client = activeClient else {
            errorMessage = "Start the VPN in Full profile and wait for monitor verification before signing in to qBittorrent."
            return false
        }
        isSigningIn = true
        errorMessage = nil
        defer { isSigningIn = false }

        do {
            try await client.login(username: "admin", password: password)
            let targetStateDir = stateDir
            try await Task.detached(priority: .userInitiated) {
                try QbtSecretStore.writePassword(password, stateDir: targetStateDir)
            }.value
            guard isVPNReadyForTorrents else {
                await client.invalidateSession()
                return false
            }
            authState = .authenticated
            autoAuthAttemptedForCurrentRun = true
            await refreshNow()
            if isVPNReadyForTorrents && !queuedTorrents.isEmpty {
                await flushQueuedTorrents()
            }
            reschedulePolling()
            return true
        } catch {
            authState = .needsPassword(reason: error.localizedDescription)
            return false
        }
    }

    // MARK: - Polling (No-Op Guarded Incremental sync/maindata)

    public func shouldPollInBackground() -> Bool {
        showSpeedInMenuBar
            || (showDockProgressBar && hasIncompleteDownloads)
            || (notifyOnDownloadComplete && hasIncompleteDownloads)
            || (externalBackgroundPollingRequired?() ?? false)
    }

    public func updatePollingSchedule() {
        reschedulePolling()
    }

    private var isForeground: Bool { isDashboardVisible || isMenuBarOpen }

    /// `nil` while nothing needs the transfer list.
    internal var desiredPollInterval: UInt64? {
        if isForeground { return activePollIntervalNanoseconds }
        guard shouldPollInBackground() else { return nil }
        let isSavingEnergy = shouldSaveEnergy?() ?? false
        return backgroundPollIntervalNanoseconds * (isSavingEnergy ? Self.energySavingFactor : 1)
    }

    /// Used by regression tests to verify `reschedulePolling()` does not churn
    /// the polling task when the desired cadence has not changed.
    internal private(set) var pollScheduleRestartCount: Int = 0

    internal func reschedulePolling() {
        guard services.isLiveEnvironment,
              isVPNReadyForTorrents,
              authState == .authenticated else {
            if pollTask != nil {
                pollTask?.cancel()
                pollTask = nil
                currentPollInterval = nil
            }
            return
        }

        guard let interval = desiredPollInterval else {
            if pollTask != nil {
                pollTask?.cancel()
                pollTask = nil
                currentPollInterval = nil
            }
            return
        }

        // Prevent self-cancelling cascades when the active interval is unchanged.
        if let existing = pollTask, !existing.isCancelled, currentPollInterval == interval {
            return
        }

        pollTask?.cancel()
        currentPollInterval = interval
        pollScheduleRestartCount += 1

        // Nobody watches a background poll, so macOS may move it to coincide with other
        // wake-ups.
        let tolerance: Duration? = isForeground ? nil : .nanoseconds(Int64(interval / 4))
        pollTask = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .nanoseconds(Int64(interval)), tolerance: tolerance)
                guard !Task.isCancelled, let self else { break }
                await self.refreshNow()
                if self.desiredPollInterval == nil {
                    self.pollTask = nil
                    self.currentPollInterval = nil
                    break
                }
            }
        }
    }

    public func refreshNow() async {
        guard services.isLiveEnvironment,
              isVPNReadyForTorrents,
              authState == .authenticated,
              let client = activeClient else {
            return
        }

        do {
            try await syncTransfers(with: client)
        } catch QbtAPIError.authenticationRequired {
            await recoverExpiredSession(with: client)
        } catch {
            // Keep existing rows visible during transient single-poll glitches.
        }
    }

    private func syncTransfers(with client: QbtWebAPIClient) async throws {
        let (info, items) = try await client.syncMaindata()
        let currentLabels = await client.labels
        guard isVPNReadyForTorrents, authState == .authenticated else {
            return
        }
        updateLabels(currentLabels)
        handleCompletionTransitions(for: items)
        if transferInfo != info {
            transferInfo = info
        }
        if torrents != items {
            torrents = items
        }
        if isTurtleModeEnabled != info.useAltSpeedLimits {
            isTurtleModeEnabled = info.useAltSpeedLimits
        }
        if info.dlInfoSpeed > 0 || info.upInfoSpeed > 0 || !speedHistory.samples.isEmpty {
            speedHistory.append(
                downloadBytesPerSec: info.dlInfoSpeed,
                uploadBytesPerSec: info.upInfoSpeed
            )
        }
        pruneSelection(against: items)
        onTransferStateChanged?()
        reschedulePolling()
    }

    /// qBittorrent ends sessions on its own timer and whenever it restarts. Signs in
    /// again with the saved password and keeps the rows on screen; asks for a password
    /// only when none is stored or qBittorrent refuses it. A refusal stops polling, so
    /// one expiry costs at most one failed login and can't trip the login ban.
    private func recoverExpiredSession(with client: QbtWebAPIClient) async {
        guard !isRecoveringSession else { return }
        isRecoveringSession = true
        defer { isRecoveringSession = false }

        let targetStateDir = stateDir
        let storedPassword = await Task.detached(priority: .userInitiated) {
            try? QbtSecretStore.readPassword(stateDir: targetStateDir)
        }.value
        guard isVPNReadyForTorrents, authState == .authenticated else { return }

        guard let storedPassword, !storedPassword.isEmpty else {
            requirePassword(reason: "Session expired. Sign in again to reconnect.")
            return
        }
        do {
            try await client.login(username: "admin", password: storedPassword)
            guard isVPNReadyForTorrents, authState == .authenticated else {
                await client.invalidateSession()
                return
            }
            try await syncTransfers(with: client)
        } catch let error as QbtAPIError {
            switch error {
            case .authenticationRequired, .invalidCredentials, .ipBanned:
                requirePassword(reason: "Session expired. \(error.localizedDescription)")
            default:
                // qBittorrent didn't judge the password; the next poll tries again.
                break
            }
        } catch {
            // Same: a transport problem says nothing about the password.
        }
    }

    private func requirePassword(reason: String) {
        authState = .needsPassword(reason: reason)
        if !torrents.isEmpty { torrents = [] }
        if transferInfo != GlobalTransferInfo() { transferInfo = GlobalTransferInfo() }
        speedHistory.clear()
        qbtPreferences = nil
        isTurtleModeEnabled = false
        clearSelection()
        onTransferStateChanged?()
        reschedulePolling()
    }

    private func handleCompletionTransitions(for items: [TorrentItem]) {
        let liveHashes = Set(items.map(\.hash))
        if !seenIncompleteHashes.isEmpty {
            seenIncompleteHashes.formIntersection(liveHashes)
        }
        for item in items {
            if item.progress < 1.0 && !item.state.isCompleted {
                seenIncompleteHashes.insert(item.hash)
            } else if seenIncompleteHashes.remove(item.hash) != nil {
                if notifyOnDownloadComplete {
                    postDownloadCompleteNotification(for: item)
                }
                onTorrentCompleted?(item)
            }
        }
    }

    private func postDownloadCompleteNotification(for item: TorrentItem) {
        var info: [String: String] = [Self.notificationHashKey: item.hash]
        let downloadsRoot = hostDownloadsPath
        let contentPath = item.contentPath
        let savePath = item.savePath
        let itemHash = item.hash
        let itemName = item.name
        let notifications = services.notifications
        Task.detached(priority: .utility) {
            if let resolved = DownloadPathMapper.resolveHostURL(
                containerContentPath: contentPath,
                containerSavePath: savePath,
                hostDownloadsPath: downloadsRoot
            ) {
                info[TorrentManager.notificationHostPathKey] = resolved.path
            }
            notifications.postNotification(
                identifier: "gluetun-dl-\(itemHash)",
                title: "Download Complete",
                body: itemName,
                isTimeSensitive: false,
                categoryIdentifier: TorrentManager.downloadCompleteCategoryID,
                userInfo: info
            )
        }
    }

    // MARK: - qBittorrent Live Preferences

    public func loadQbtPreferences() async {
        guard services.isLiveEnvironment,
              isVPNReadyForTorrents,
              authState == .authenticated,
              let client = activeClient else {
            return
        }
        isLoadingPreferences = true
        defer { isLoadingPreferences = false }
        do {
            let prefs = try await client.fetchPreferences()
            if qbtPreferences != prefs {
                qbtPreferences = prefs
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    @discardableResult
    public func applyQbtPreferencesPatch(_ patch: QbtPreferencesPatch) async -> Bool {
        guard services.isLiveEnvironment,
              isVPNReadyForTorrents,
              authState == .authenticated,
              let client = activeClient else {
            errorMessage = "Start the VPN in Full profile and sign in to qBittorrent first."
            return false
        }
        errorMessage = nil
        do {
            try await client.applyPreferencesPatch(patch)
            if let prefs = try? await client.fetchPreferences(), qbtPreferences != prefs {
                qbtPreferences = prefs
            }
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    // MARK: - Incoming Torrents, Clipboard & Fail-Closed Queue

    public func handleIncomingURLs(_ urls: [URL]) {
        errorMessage = nil
        for url in urls {
            if url.scheme?.lowercased() == "magnet" {
                handleIncomingMagnetString(url.absoluteString)
            } else if url.isFileURL {
                handleIncomingTorrentFile(url)
            }
        }
    }

    public func handleIncomingMagnetString(_ raw: String) {
        guard let source = TorrentInputParser.parseMagnetURI(raw) else {
            errorMessage = TorrentInputError.invalidMagnet.localizedDescription
            return
        }
        presentOrAddIncoming(source)
    }

    public func handleIncomingTorrentFile(_ url: URL) {
        Task { @MainActor [weak self] in
            do {
                let source = try await Task.detached(priority: .userInitiated) {
                    try TorrentInputParser.parseTorrentFile(at: url)
                }.value
                self?.presentOrAddIncoming(source)
            } catch {
                self?.errorMessage = error.localizedDescription
            }
        }
    }

    /// Marks an uncontained kill-switch failure detected outside `status.json`
    /// so torrent polling and adding stop immediately.
    public func setUncontainedLeak(_ active: Bool) {
        isLeakStopUnconfirmed = active
        if active {
            pendingAddDraft = nil
            stopPollingAndClearSession()
            if !queuedTorrents.isEmpty {
                queuedTorrents.removeAll()
                errorMessage = "VPN leak detected — queued torrents were cleared and never added."
            }
        }
    }

    private func presentOrAddIncoming(_ source: IncomingTorrentSource) {
        if stackProfile == .vpnOnly {
            errorMessage = "Torrents are disabled in VPN-only profile. Switch to Full profile in Settings → VPN to add torrents."
            return
        }
        if isLeakStopUnconfirmed {
            errorMessage = "Adding torrents is disabled until the leaked stack is confirmed stopped."
            return
        }
        errorMessage = nil
        if skipAddConfirmation {
            Task { @MainActor [weak self] in
                await self?.submitOrQueue(source: source, options: AddTorrentOptions(), startVpnIfNeeded: false)
            }
        } else {
            pendingAddDraft = source
            onOpenDashboard?()
        }
    }

    public func dismissPendingAddDraft() {
        pendingAddDraft = nil
    }

    public func submitOrQueue(
        source: IncomingTorrentSource,
        options: AddTorrentOptions,
        startVpnIfNeeded: Bool
    ) async {
        if stackProfile == .vpnOnly {
            errorMessage = "Torrents are disabled in VPN-only profile."
            return
        }
        if isLeakStopUnconfirmed {
            errorMessage = "Adding torrents is disabled until the leaked stack is confirmed stopped."
            return
        }
        if case let .failure(err) = TorrentInputParser.validateSubfolder(options.subfolder) {
            errorMessage = err.localizedDescription
            return
        }

        if isVPNReadyForTorrents && authState == .authenticated, let client = activeClient {
            isLoading = true
            errorMessage = nil
            defer { isLoading = false }
            do {
                try await client.addTorrent(source: source, options: options)
                if clipboardMagnet == source {
                    clearClipboardMagnet()
                }
                noticeMessage = "Added \(source.displayName)."
                await refreshNow()
            } catch {
                errorMessage = error.localizedDescription
            }
            return
        }

        queuedTorrents.append(QueuedTorrentItem(source: source, options: options))
        if clipboardMagnet == source {
            clearClipboardMagnet()
        }
        noticeMessage = "Queued \(source.displayName) until the VPN is verified."
        onTransferStateChanged?()
        if startVpnIfNeeded && !stackState.isActiveOrTransitioning {
            onRequestStartVPN?()
        }
    }

    public func flushQueuedTorrents() async {
        guard !flushInProgress,
              isVPNReadyForTorrents,
              authState == .authenticated,
              !queuedTorrents.isEmpty,
              let client = activeClient else {
            return
        }
        flushInProgress = true
        defer { flushInProgress = false }

        var addedNames: [String] = []
        let snapshot = queuedTorrents

        for item in snapshot {
            guard isVPNReadyForTorrents, authState == .authenticated else {
                if stackState == .leak {
                    queuedTorrents.removeAll()
                }
                break
            }
            guard queuedTorrents.contains(where: { $0.id == item.id }) else {
                continue
            }
            do {
                try await client.addTorrent(source: item.source, options: item.options)
                queuedTorrents.removeAll(where: { $0.id == item.id })
                addedNames.append(item.source.displayName)
            } catch {
                if stackState == .leak {
                    queuedTorrents.removeAll()
                    break
                }
                errorMessage = "Could not add \(item.source.displayName): \(error.localizedDescription)"
            }
        }
        if !addedNames.isEmpty {
            noticeMessage = addedNames.count == 1
                ? "Added queued torrent: \(addedNames[0])."
                : "Added \(addedNames.count) queued torrents."
            if isVPNReadyForTorrents && authState == .authenticated {
                await refreshNow()
            }
        }
    }

    public func removeQueuedTorrent(id: UUID) {
        queuedTorrents.removeAll(where: { $0.id == id })
        onTransferStateChanged?()
    }

    public func clearQueuedTorrents() {
        queuedTorrents.removeAll()
        onTransferStateChanged?()
    }

    public func checkClipboardForMagnet() {
        guard services.isLiveEnvironment else { return }
        let changeCount = services.clipboard.changeCount()
        guard changeCount != lastPasteboardChangeCount else { return }
        lastPasteboardChangeCount = changeCount
        guard let str = services.clipboard.readString() else {
            if clipboardMagnet != nil { clipboardMagnet = nil }
            return
        }
        let parsed = TorrentInputParser.parseMagnetURI(str)
        if clipboardMagnet != parsed {
            clipboardMagnet = parsed
        }
    }

    public func clearClipboardMagnet() {
        clipboardMagnet = nil
    }

    /// Synchronizes pasteboard tracking after the app itself writes a magnet link
    /// so we do not immediately prompt the user to re-add a torrent they just copied.
    internal func recordSelfClipboardWrite() {
        lastPasteboardChangeCount = services.clipboard.changeCount()
        clipboardMagnet = nil
    }

    /// Routes the detected clipboard magnet through the standard incoming flow so
    /// `skipAddConfirmation` and `.vpnOnly` checks are always honored.
    public func addClipboardMagnet() {
        guard let clip = clipboardMagnet else {
            pasteMagnetFromClipboard()
            return
        }
        presentOrAddIncoming(clip)
    }

    public func pasteMagnetFromClipboard() {
        guard let str = services.clipboard.readString() else {
            errorMessage = "Clipboard does not contain a magnet link."
            return
        }
        handleIncomingMagnetString(str)
    }

    // MARK: - Default Handler Registration

    private func refreshDefaultHandlerStatusAsync() {
        let bundleURL = Bundle.main.bundleURL.standardizedFileURL
        let isApp = bundleURL.pathExtension == "app"
        Task.detached(priority: .utility) { [weak self] in
            var magnetMatch = false
            var torrentMatch = false
            if isApp {
                let ws = NSWorkspace.shared
                if let magnetURL = URL(string: "magnet:?xt=urn:btih:0000000000000000000000000000000000000000"),
                   let appURL = ws.urlForApplication(toOpen: magnetURL) {
                    magnetMatch = appURL.standardizedFileURL == bundleURL
                }
                if let uti = UTType("org.bittorrent.torrent"),
                   let appURL = ws.urlForApplication(toOpen: uti) {
                    torrentMatch = appURL.standardizedFileURL == bundleURL
                }
            }
            let status = DefaultHandlerStatus(
                magnetIsDefault: magnetMatch,
                torrentFileIsDefault: torrentMatch,
                isAppBundle: isApp
            )
            await MainActor.run { [weak self] in
                guard let self, self.defaultHandlerStatus != status else { return }
                self.defaultHandlerStatus = status
            }
        }
    }

    public func setAsDefaultTorrentHandler() async {
        let bundleURL = Bundle.main.bundleURL.standardizedFileURL
        guard bundleURL.pathExtension == "app" else {
            errorMessage = "Default handler registration is available when running Gluetun Stack.app."
            return
        }
        let ws = NSWorkspace.shared
        do {
            try await ws.setDefaultApplication(at: bundleURL, toOpenURLsWithScheme: "magnet")
            if let uti = UTType("org.bittorrent.torrent") {
                try await ws.setDefaultApplication(at: bundleURL, toOpen: uti)
            }
            refreshDefaultHandlerStatusAsync()
            noticeMessage = "Gluetun Stack is now your default handler for magnet links and .torrent files."
        } catch {
            errorMessage = "Could not set default handler: \(error.localizedDescription)"
        }
    }
}
