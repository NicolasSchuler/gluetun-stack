import Foundation

public extension TorrentManager {
    // MARK: - Single & Bulk Torrent Actions

    func pause(hash: String) async {
        await pause(hashes: [hash])
    }

    func pause(hashes: [String]) async {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return }
        do {
            try await client.pause(hashes: hashes)
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func resume(hash: String) async {
        await resume(hashes: [hash])
    }

    func resume(hashes: [String]) async {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return }
        do {
            try await client.resume(hashes: hashes)
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func togglePauseForSelection() async {
        let targets = selectedTorrents
        guard !targets.isEmpty else { return }
        let hasUnpaused = targets.contains(where: { !$0.state.isPaused })
        if hasUnpaused {
            await pause(hashes: targets.filter { !$0.state.isPaused }.map(\.hash))
        } else {
            await resume(hashes: targets.map(\.hash))
        }
    }

    func pauseAll() async {
        guard let client = activeClient, authState == .authenticated else { return }
        do {
            try await client.pause(hashes: ["all"])
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func resumeAll() async {
        guard let client = activeClient, authState == .authenticated else { return }
        do {
            try await client.resume(hashes: ["all"])
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func remove(item: TorrentItem, deleteFiles: Bool) async {
        await remove(items: [item], deleteFiles: deleteFiles)
    }

    func remove(items: [TorrentItem], deleteFiles: Bool) async {
        guard !items.isEmpty, let client = activeClient, authState == .authenticated else { return }
        let hashes = items.map(\.hash)
        let hashSet = Set(hashes)
        do {
            try await client.delete(hashes: hashes, deleteFiles: deleteFiles)
            selectedTorrentHashes.subtract(hashSet)
            if let primary = primarySelectedHash, hashSet.contains(primary) {
                inspectingTorrentHash = selectedTorrentHashes.first
            }
            removeConfirmationTargets.removeAll(where: { hashSet.contains($0.hash) })
            await refreshNow()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func revealInFinder(item: TorrentItem) {
        let contentPath = item.contentPath
        let savePath = item.savePath
        let downloadsRoot = hostDownloadsPath
        let workspace = services.workspace
        Task.detached(priority: .userInitiated) { [weak self] in
            let resolved = DownloadPathMapper.resolveHostURL(
                containerContentPath: contentPath,
                containerSavePath: savePath,
                hostDownloadsPath: downloadsRoot
            )
            await MainActor.run { [weak self] in
                guard let url = resolved else {
                    self?.errorMessage = "Downloads folder is not available on disk."
                    return
                }
                workspace.activateFileViewerSelecting([url])
            }
        }
    }

    /// Opens the primary playable media file via the macOS default app, falling back
    /// to Reveal in Finder for non-media or multi-file bundles. Disk scanning runs off
    /// `@MainActor` to prevent beachballs on external or network volumes.
    func playTorrent(item: TorrentItem) {
        let contentPath = item.contentPath
        let savePath = item.savePath
        let downloadsRoot = hostDownloadsPath
        let workspace = services.workspace
        Task.detached(priority: .userInitiated) { [weak self] in
            let resolved = DownloadPathMapper.resolvePrimaryMediaURL(
                containerContentPath: contentPath,
                containerSavePath: savePath,
                hostDownloadsPath: downloadsRoot
            )
            await MainActor.run { [weak self] in
                guard let resolved else {
                    self?.errorMessage = "Downloaded files are not available on disk."
                    return
                }
                if resolved.isPlayableMedia {
                    workspace.openURL(resolved.url)
                } else {
                    workspace.activateFileViewerSelecting([resolved.url])
                }
            }
        }
    }

    @discardableResult
    func copyMagnetLink(item: TorrentItem) -> Bool {
        guard let uri = item.magnetUri?.trimmingCharacters(in: .whitespacesAndNewlines),
              !uri.isEmpty else {
            errorMessage = "Magnet link is not available for \(item.name)."
            return false
        }
        services.clipboard.copyString(uri)
        if item.isPrivate == true {
            noticeMessage = "Copied magnet link (warning: private torrents may include your personal tracker passkey)."
        } else {
            noticeMessage = "Copied magnet link for \(item.name)."
        }
        return true
    }

    func fetchFiles(hash: String) async -> [TorrentFileItem] {
        guard let client = activeClient, authState == .authenticated else { return [] }
        do {
            return try await client.fetchFiles(hash: hash)
        } catch {
            errorMessage = error.localizedDescription
            return []
        }
    }

    func setFilePriority(hash: String, fileIds: [Int], priority: Int) async -> Bool {
        guard let client = activeClient, authState == .authenticated else { return false }
        do {
            try await client.setFilePriority(hash: hash, fileIds: fileIds, priority: priority)
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func setSpeedLimits(hash: String, downloadKiBps: Int, uploadKiBps: Int) async -> Bool {
        await setSpeedLimits(hashes: [hash], downloadKiBps: downloadKiBps, uploadKiBps: uploadKiBps)
    }

    func setSpeedLimits(hashes: [String], downloadKiBps: Int, uploadKiBps: Int) async -> Bool {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return false }
        do {
            let maxKiB = Int.max / 1_024
            try await client.setDownloadLimit(
                hashes: hashes,
                bytesPerSecond: min(max(downloadKiBps, 0), maxKiB) * 1_024
            )
            try await client.setUploadLimit(
                hashes: hashes,
                bytesPerSecond: min(max(uploadKiBps, 0), maxKiB) * 1_024
            )
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func toggleSequentialDownload(hash: String) async -> Bool {
        await toggleSequentialDownload(hashes: [hash])
    }

    func toggleSequentialDownload(hashes: [String]) async -> Bool {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return false }
        do {
            try await client.toggleSequentialDownload(hashes: hashes)
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func toggleFirstLastPiecePrio(hash: String) async -> Bool {
        await toggleFirstLastPiecePrio(hashes: [hash])
    }

    func toggleFirstLastPiecePrio(hashes: [String]) async -> Bool {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return false }
        do {
            try await client.toggleFirstLastPiecePrio(hashes: hashes)
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func setShareLimits(
        hashes: [String],
        ratioLimit: Double,
        seedingTimeLimit: Int,
        inactiveSeedingTimeLimit: Int,
        action: ShareLimitAction = .defaultAction,
        mode: ShareLimitsMode = .defaultMode
    ) async -> Bool {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return false }
        do {
            try await client.setShareLimits(
                hashes: hashes,
                ratioLimit: ratioLimit,
                seedingTimeLimit: seedingTimeLimit,
                inactiveSeedingTimeLimit: inactiveSeedingTimeLimit,
                action: action,
                mode: mode
            )
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func reannounce(hashes: [String]) async -> Bool {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return false }
        do {
            try await client.reannounce(hashes: hashes)
            noticeMessage = hashes == ["all"]
                ? "Requested tracker reannounce for all torrents."
                : "Requested tracker reannounce (\(hashes.count))."
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func recheck(hashes: [String]) async -> Bool {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return false }
        do {
            try await client.recheck(hashes: hashes)
            noticeMessage = "Started file verification recheck (\(hashes.count))."
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func setForceStart(hashes: [String], enabled: Bool) async -> Bool {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return false }
        do {
            try await client.setForceStart(hashes: hashes, enabled: enabled)
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func setQueuePriority(hashes: [String], action: QueuePriorityAction) async -> Bool {
        guard !hashes.isEmpty, let client = activeClient, authState == .authenticated else { return false }
        do {
            try await client.setQueuePriority(hashes: hashes, action: action)
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func fetchTrackers(hash: String) async -> [TorrentTrackerItem] {
        guard let client = activeClient, authState == .authenticated else { return [] }
        do {
            return try await client.fetchTrackers(hash: hash)
        } catch {
            errorMessage = error.localizedDescription
            return []
        }
    }

    func addTrackers(hash: String, rawURLs: String) async -> Bool {
        guard let client = activeClient, authState == .authenticated else { return false }
        let validated: [String]
        switch TorrentFormatters.validateTrackerURLs(rawURLs) {
        case let .success(urls):
            validated = urls
        case let .failure(err):
            errorMessage = err.localizedDescription
            return false
        }
        do {
            try await client.addTrackers(hash: hash, urls: validated)
            noticeMessage = "Added \(validated.count) tracker(s)."
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func syncTorrentPeers(hash: String, rid: Int) async -> TorrentPeersSyncResponse? {
        guard let client = activeClient, authState == .authenticated else { return nil }
        do {
            return try await client.syncTorrentPeers(hash: hash, rid: rid)
        } catch {
            return nil
        }
    }

    func exportTorrent(item: TorrentItem, to destinationURL: URL) async -> Bool {
        guard let client = activeClient, authState == .authenticated else { return false }
        do {
            let data = try await client.exportTorrent(hash: item.hash)
            try await Task.detached(priority: .userInitiated) {
                try data.write(to: destinationURL, options: [.atomic])
            }.value
            if item.isPrivate == true {
                noticeMessage = "Exported \(destinationURL.lastPathComponent) (note: private .torrent files contain your personal tracker passkey)."
            } else {
                noticeMessage = "Exported \(destinationURL.lastPathComponent)."
            }
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func toggleTurtleMode() async throws -> Bool {
        guard isVPNReadyForTorrents else {
            throw QbtAPIError.invalidInput("Start the VPN in Full profile before changing Turtle Mode.")
        }
        guard let client = activeClient, authState == .authenticated else {
            throw QbtAPIError.authenticationRequired
        }
        try await client.toggleSpeedLimitsMode()
        await refreshNow()
        return isTurtleModeEnabled
    }

    @discardableResult
    func setTurtleMode(enabled: Bool) async throws -> Bool {
        guard isVPNReadyForTorrents else {
            throw QbtAPIError.invalidInput("Start the VPN in Full profile before changing Turtle Mode.")
        }
        guard let client = activeClient, authState == .authenticated else {
            throw QbtAPIError.authenticationRequired
        }
        if isTurtleModeEnabled != enabled {
            try await client.toggleSpeedLimitsMode()
            await refreshNow()
        }
        return isTurtleModeEnabled
    }

    func activeTorrentHashes() -> [String] {
        torrents.filter { !$0.state.isPaused && !$0.state.isError }.map(\.hash)
    }

    func pauseHashes(_ hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        guard let client = activeClient, authState == .authenticated else {
            throw QbtAPIError.authenticationRequired
        }
        try await client.pause(hashes: hashes)
        await refreshNow()
    }

    func resumeHashes(_ hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        guard let client = activeClient, authState == .authenticated else {
            throw QbtAPIError.authenticationRequired
        }
        try await client.resume(hashes: hashes)
        await refreshNow()
    }
}
