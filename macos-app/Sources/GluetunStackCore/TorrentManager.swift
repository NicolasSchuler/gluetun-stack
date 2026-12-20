import AppKit
import Foundation
import UniformTypeIdentifiers
import UserNotifications

@MainActor
public final class TorrentManager: ObservableObject {
    @Published public var torrents: [TorrentItem] = []
    @Published public var transferInfo: GlobalTransferInfo = GlobalTransferInfo()
    @Published public var authState: TorrentAuthState = .unknown
    @Published public var queuedTorrents: [QueuedTorrentItem] = []
    @Published public var pendingAddDraft: IncomingTorrentSource?
    @Published public var inspectingTorrentHash: String?
    @Published public var removeConfirmationTarget: TorrentItem?
    @Published public var clipboardMagnet: IncomingTorrentSource?
    @Published public var noticeMessage: String?
    @Published public var errorMessage: String?
    @Published public var isLoading: Bool = false
    @Published public var defaultHandlerStatus: DefaultHandlerStatus = DefaultHandlerStatus()
    @Published public var isSigningIn: Bool = false

    @Published public var skipAddConfirmation: Bool {
        didSet {
            defaults.set(skipAddConfirmation, forKey: Self.skipAddConfirmationKey)
        }
    }
    @Published public var showSpeedInMenuBar: Bool {
        didSet {
            defaults.set(showSpeedInMenuBar, forKey: Self.showSpeedInMenuBarKey)
            reschedulePolling()
        }
    }
    @Published public var notifyOnDownloadComplete: Bool {
        didSet {
            defaults.set(notifyOnDownloadComplete, forKey: Self.notifyOnCompleteKey)
            reschedulePolling()
        }
    }

    public var onRequestStartVPN: (() -> Void)?
    public var onOpenDashboard: (() -> Void)?

    private let stateDir: URL
    private let defaults: UserDefaults
    private let client: QbtWebAPIClient?
    private let previewMode: Bool
    private let activePollIntervalNanoseconds: UInt64
    private let backgroundPollIntervalNanoseconds: UInt64

    private var stackState: StackState = .stopped
    private var stackProfile: StackProfile = .full
    private var hostDownloadsPath: String?
    private var isDashboardVisible: Bool = false
    private var isMenuBarOpen: Bool = false
    private var autoAuthAttemptedForCurrentRun: Bool = false
    private var pollTask: Task<Void, Never>?
    private var lastPasteboardChangeCount: Int = -1
    private var seenIncompleteHashes: Set<String> = []
    private var flushInProgress: Bool = false

    private static let skipAddConfirmationKey = "torrentSkipAddConfirmation"
    private static let showSpeedInMenuBarKey = "torrentShowSpeedInMenuBar"
    private static let notifyOnCompleteKey = "torrentNotifyOnDownloadComplete"

    public init(
        stateDir: URL,
        client: QbtWebAPIClient? = nil,
        defaults: UserDefaults = .standard,
        previewMode: Bool = false,
        activePollIntervalNanoseconds: UInt64 = 2_000_000_000,
        backgroundPollIntervalNanoseconds: UInt64 = 5_000_000_000
    ) {
        self.stateDir = stateDir
        self.defaults = defaults
        self.previewMode = previewMode
        self.activePollIntervalNanoseconds = activePollIntervalNanoseconds
        self.backgroundPollIntervalNanoseconds = backgroundPollIntervalNanoseconds
        if let client {
            self.client = client
        } else {
            self.client = try? QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:8080")!)
        }
        self.skipAddConfirmation = defaults.bool(forKey: Self.skipAddConfirmationKey)
        self.showSpeedInMenuBar = defaults.bool(forKey: Self.showSpeedInMenuBarKey)
        self.notifyOnDownloadComplete = defaults.bool(forKey: Self.notifyOnCompleteKey)
        if !previewMode {
            refreshDefaultHandlerStatus()
        }
    }

    // MARK: - Computed Properties

    public var activeCount: Int {
        torrents.filter { $0.state.isActive }.count
    }

    public var completedCount: Int {
        torrents.filter(\.isCompleted).count
    }

    public func filteredTorrents(filter: TorrentFilter) -> [TorrentItem] {
        switch filter {
        case .active:
            return torrents.filter { $0.state.isActive }
        case .all:
            return torrents
        case .completed:
            return torrents.filter(\.isCompleted)
        }
    }

    public var menuBarSpeedLabel: String? {
        guard showSpeedInMenuBar,
              stackState == .running,
              stackProfile == .full,
              authState == .authenticated,
              transferInfo.dlInfoSpeed > 0 else {
            return nil
        }
        return TorrentFormatters.formatMenuBarSpeed(transferInfo.dlInfoSpeed)
    }

    public var inspectingTorrent: TorrentItem? {
        guard let hash = inspectingTorrentHash else { return nil }
        return torrents.first(where: { $0.hash == hash })
    }

    public var hasIncompleteDownloads: Bool {
        torrents.contains(where: { !$0.isCompleted && !$0.state.isPaused })
    }

    public var isVPNReadyForTorrents: Bool {
        stackState == .running && stackProfile == .full
    }

    public var downloadsPath: String? {
        hostDownloadsPath
    }

    // MARK: - Stack Lifecycle Sync

    public func handleStackStatusChange(_ status: StackStatus) {
        let previousState = stackState
        let previousProfile = stackProfile
        stackState = status.state
        stackProfile = status.profile
        hostDownloadsPath = status.config.downloadsPath

        guard !previewMode else { return }

        if status.state == .leak {
            stopPollingAndClearSession()
            if !queuedTorrents.isEmpty {
                queuedTorrents.removeAll()
                errorMessage = "VPN leak detected — queued torrents were cleared and never added."
            }
            return
        }

        guard status.state == .running && status.profile == .full else {
            if previousState == .running || previousProfile != status.profile {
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
        if stackState == .running && stackProfile == .full && !previewMode {
            Task { @MainActor [weak self] in
                await self?.attemptAutomaticLoginOnce()
            }
        }
    }

    public func setDashboardVisible(_ visible: Bool) {
        isDashboardVisible = visible
        if visible {
            checkClipboardForMagnet()
        }
        reschedulePolling()
    }

    public func setMenuBarOpen(_ open: Bool) {
        isMenuBarOpen = open
        if open {
            checkClipboardForMagnet()
        }
        reschedulePolling()
    }

    private func stopPollingAndClearSession() {
        pollTask?.cancel()
        pollTask = nil
        torrents = []
        transferInfo = GlobalTransferInfo()
        authState = .unknown
        seenIncompleteHashes.removeAll()
        if let client {
            Task { await client.invalidateSession() }
        }
    }

    // MARK: - Auth (Single-Attempt Anti-Ban)

    public func attemptAutomaticLoginOnce() async {
        guard !previewMode,
              stackState == .running,
              stackProfile == .full,
              let client else {
            return
        }
        guard !autoAuthAttemptedForCurrentRun else { return }
        autoAuthAttemptedForCurrentRun = true

        let storedPassword: String?
        do {
            storedPassword = try QbtSecretStore.readPassword(stateDir: stateDir)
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
            guard stackState == .running && stackProfile == .full else {
                await client.invalidateSession()
                return
            }
            authState = .authenticated
            errorMessage = nil
            await refreshNow()
            if stackState == .running && stackProfile == .full && !queuedTorrents.isEmpty {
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
        guard !previewMode, !password.isEmpty else { return false }
        guard stackState == .running, stackProfile == .full, let client else {
            errorMessage = "Start the VPN in Full profile before signing in to qBittorrent."
            return false
        }
        isSigningIn = true
        errorMessage = nil
        defer { isSigningIn = false }

        do {
            try await client.login(username: "admin", password: password)
            try QbtSecretStore.writePassword(password, stateDir: stateDir)
            guard stackState == .running && stackProfile == .full else {
                await client.invalidateSession()
                return false
            }
            authState = .authenticated
            autoAuthAttemptedForCurrentRun = true
            await refreshNow()
            if stackState == .running && stackProfile == .full && !queuedTorrents.isEmpty {
                await flushQueuedTorrents()
            }
            reschedulePolling()
            return true
        } catch {
            authState = .needsPassword(reason: error.localizedDescription)
            return false
        }
    }

    // MARK: - Polling

    public func shouldPollInBackground() -> Bool {
        showSpeedInMenuBar || (notifyOnDownloadComplete && hasIncompleteDownloads)
    }

    private func reschedulePolling() {
        pollTask?.cancel()
        pollTask = nil

        guard !previewMode,
              stackState == .running,
              stackProfile == .full,
              authState == .authenticated else {
            return
        }

        let interval: UInt64
        if isDashboardVisible || isMenuBarOpen {
            interval = activePollIntervalNanoseconds
        } else if shouldPollInBackground() {
            interval = backgroundPollIntervalNanoseconds
        } else {
            return
        }

        pollTask = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: interval)
                guard !Task.isCancelled, let self else { break }
                await self.refreshNow()
                if !(self.isDashboardVisible || self.isMenuBarOpen) && !self.shouldPollInBackground() {
                    break
                }
            }
        }
    }

    public func refreshNow() async {
        guard !previewMode,
              stackState == .running,
              stackProfile == .full,
              authState == .authenticated,
              let client else {
            return
        }

        do {
            let (info, items) = try await client.fetchSnapshot()
            guard stackState == .running, stackProfile == .full, authState == .authenticated else {
                return
            }
            handleCompletionTransitions(for: items)
            transferInfo = info
            torrents = items
        } catch QbtAPIError.authenticationRequired {
            authState = .needsPassword(reason: "Session expired. Sign in again to reconnect.")
            torrents = []
            transferInfo = GlobalTransferInfo()
            reschedulePolling()
        } catch {
            // Keep existing rows visible during transient single-poll glitches.
        }
    }

    private func handleCompletionTransitions(for items: [TorrentItem]) {
        for item in items {
            if item.progress < 1.0 && !item.state.isCompleted {
                seenIncompleteHashes.insert(item.hash)
            } else if seenIncompleteHashes.remove(item.hash) != nil {
                if notifyOnDownloadComplete {
                    postDownloadCompleteNotification(for: item)
                }
            }
        }
    }

    private func postDownloadCompleteNotification(for item: TorrentItem) {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        let content = UNMutableNotificationContent()
        content.title = "Download Complete"
        content.body = item.name
        content.sound = .default
        let req = UNNotificationRequest(
            identifier: "gluetun-dl-\(item.hash)",
            content: content,
            trigger: nil
        )
        UNUserNotificationCenter.current().add(req)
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
        do {
            let source = try TorrentInputParser.parseTorrentFile(at: url)
            presentOrAddIncoming(source)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func presentOrAddIncoming(_ source: IncomingTorrentSource) {
        if stackProfile == .vpnOnly {
            errorMessage = "Torrents are disabled in VPN-only profile. Switch to Full profile in Settings → General to add torrents."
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

    public func submitOrQueue(
        source: IncomingTorrentSource,
        options: AddTorrentOptions,
        startVpnIfNeeded: Bool
    ) async {
        if stackProfile == .vpnOnly {
            errorMessage = "Torrents are disabled in VPN-only profile."
            return
        }
        if case let .failure(err) = TorrentInputParser.validateSubfolder(options.subfolder) {
            errorMessage = err.localizedDescription
            return
        }

        if stackState == .running && authState == .authenticated, let client {
            isLoading = true
            errorMessage = nil
            defer { isLoading = false }
            do {
                try await client.addTorrent(source: source, options: options)
                noticeMessage = "Added \(source.displayName)."
                await refreshNow()
            } catch {
                errorMessage = error.localizedDescription
            }
            return
        }

        queuedTorrents.append(QueuedTorrentItem(source: source, options: options))
        noticeMessage = "Queued \(source.displayName) until the VPN is verified."
        if startVpnIfNeeded && !stackState.isActiveOrTransitioning {
            onRequestStartVPN?()
        }
    }

    public func flushQueuedTorrents() async {
        guard !flushInProgress,
              stackState == .running,
              stackProfile == .full,
              authState == .authenticated,
              !queuedTorrents.isEmpty,
              let client else {
            return
        }
        flushInProgress = true
        defer { flushInProgress = false }

        var addedNames: [String] = []
        let snapshot = queuedTorrents

        for item in snapshot {
            guard stackState == .running,
                  stackProfile == .full,
                  authState == .authenticated else {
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
            if stackState == .running && stackProfile == .full && authState == .authenticated {
                await refreshNow()
            }
        }
    }

    public func removeQueuedTorrent(id: UUID) {
        queuedTorrents.removeAll(where: { $0.id == id })
    }

    public func clearQueuedTorrents() {
        queuedTorrents.removeAll()
    }

    public func checkClipboardForMagnet() {
        guard !previewMode else { return }
        let pb = NSPasteboard.general
        guard pb.changeCount != lastPasteboardChangeCount else { return }
        lastPasteboardChangeCount = pb.changeCount
        guard let str = pb.string(forType: .string) else {
            clipboardMagnet = nil
            return
        }
        clipboardMagnet = TorrentInputParser.parseMagnetURI(str)
    }

    public func clearClipboardMagnet() {
        clipboardMagnet = nil
    }

    public func pasteMagnetFromClipboard() {
        guard let str = NSPasteboard.general.string(forType: .string) else {
            errorMessage = "Clipboard does not contain a magnet link."
            return
        }
        handleIncomingMagnetString(str)
    }

    // MARK: - Torrent Actions

    public func pause(hash: String) async {
        guard let client, authState == .authenticated else { return }
        do {
            try await client.pause(hashes: [hash])
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    public func resume(hash: String) async {
        guard let client, authState == .authenticated else { return }
        do {
            try await client.resume(hashes: [hash])
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    public func pauseAll() async {
        guard let client, authState == .authenticated else { return }
        do {
            try await client.pause(hashes: ["all"])
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    public func resumeAll() async {
        guard let client, authState == .authenticated else { return }
        do {
            try await client.resume(hashes: ["all"])
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    public func remove(item: TorrentItem, deleteFiles: Bool) async {
        guard let client, authState == .authenticated else { return }
        do {
            try await client.delete(hashes: [item.hash], deleteFiles: deleteFiles)
            if inspectingTorrentHash == item.hash {
                inspectingTorrentHash = nil
            }
            if removeConfirmationTarget?.hash == item.hash {
                removeConfirmationTarget = nil
            }
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    public func revealInFinder(item: TorrentItem) {
        guard let url = DownloadPathMapper.resolveHostURL(
            containerContentPath: item.contentPath,
            containerSavePath: item.savePath,
            hostDownloadsPath: hostDownloadsPath
        ) else {
            errorMessage = "Downloads folder is not available on disk."
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }

    public func fetchFiles(hash: String) async -> [TorrentFileItem] {
        guard let client, authState == .authenticated else { return [] }
        do {
            return try await client.fetchFiles(hash: hash)
        } catch {
            errorMessage = error.localizedDescription
            return []
        }
    }

    public func setFilePriority(hash: String, fileIds: [Int], priority: Int) async -> Bool {
        guard let client, authState == .authenticated else { return false }
        do {
            try await client.setFilePriority(hash: hash, fileIds: fileIds, priority: priority)
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    public func setSpeedLimits(hash: String, downloadKiBps: Int, uploadKiBps: Int) async -> Bool {
        guard let client, authState == .authenticated else { return false }
        do {
            let maxKiB = Int.max / 1_024
            try await client.setDownloadLimit(
                hash: hash,
                bytesPerSecond: min(max(downloadKiBps, 0), maxKiB) * 1_024
            )
            try await client.setUploadLimit(
                hash: hash,
                bytesPerSecond: min(max(uploadKiBps, 0), maxKiB) * 1_024
            )
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    public func toggleSequentialDownload(hash: String) async -> Bool {
        guard let client, authState == .authenticated else { return false }
        do {
            try await client.toggleSequentialDownload(hash: hash)
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    public func toggleFirstLastPiecePrio(hash: String) async -> Bool {
        guard let client, authState == .authenticated else { return false }
        do {
            try await client.toggleFirstLastPiecePrio(hash: hash)
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    // MARK: - Default Handler Registration

    public func refreshDefaultHandlerStatus() {
        let bundleURL = Bundle.main.bundleURL.standardizedFileURL
        let isApp = bundleURL.pathExtension == "app"
        let ws = NSWorkspace.shared

        var magnetMatch = false
        if isApp,
           let magnetURL = URL(string: "magnet:?xt=urn:btih:0000000000000000000000000000000000000000"),
           let appURL = ws.urlForApplication(toOpen: magnetURL) {
            magnetMatch = appURL.standardizedFileURL == bundleURL
        }

        var torrentMatch = false
        if isApp,
           let uti = UTType("org.bittorrent.torrent"),
           let appURL = ws.urlForApplication(toOpen: uti) {
            torrentMatch = appURL.standardizedFileURL == bundleURL
        }

        defaultHandlerStatus = DefaultHandlerStatus(
            magnetIsDefault: magnetMatch,
            torrentFileIsDefault: torrentMatch,
            isAppBundle: isApp
        )
    }

    public func setAsDefaultTorrentHandler() async {
        let bundleURL = Bundle.main.bundleURL.standardizedFileURL
        guard bundleURL.pathExtension == "app" else {
            errorMessage = "Default handler registration requires running Gluetun Stack.app."
            return
        }
        let ws = NSWorkspace.shared
        do {
            try await ws.setDefaultApplication(at: bundleURL, toOpenURLsWithScheme: "magnet")
            if let uti = UTType("org.bittorrent.torrent") {
                try await ws.setDefaultApplication(at: bundleURL, toOpen: uti)
            }
            refreshDefaultHandlerStatus()
            noticeMessage = "Gluetun Stack is now set as the default handler for magnet links and .torrent files."
        } catch {
            errorMessage = "Could not set default handler: \(error.localizedDescription)"
            refreshDefaultHandlerStatus()
        }
    }
}
