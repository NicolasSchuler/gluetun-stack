import Foundation

/// Single-pass aggregate counters derived from `[TorrentItem]` once per sync
/// rather than rescanning the full list on every SwiftUI body evaluation.
public struct TransferSummaryCounts: Equatable, Sendable {
    public let activeCount: Int
    public let activeDownloadingCount: Int
    public let activeDownloadingHashes: [String]
    public let activeUploadingCount: Int
    public let completedCount: Int
    public let issuesCount: Int
    public let hasAnyUnpausedTorrent: Bool
    public let hasIncompleteDownloads: Bool
    public let aggregateDownloadProgress: Double?

    public init(torrents: [TorrentItem] = []) {
        var active = 0
        var activeDL = 0
        var activeDLHashes: [String] = []
        var activeUL = 0
        var completed = 0
        var issues = 0
        var anyUnpaused = false
        var anyIncomplete = false
        var dlTotalBytes: Int64 = 0
        var dlDoneBytes: Int64 = 0
        var dlProgressSum: Double = 0

        for item in torrents {
            if item.state.isActive { active += 1 }
            if item.isCompleted { completed += 1 }
            if item.isIssue { issues += 1 }
            if !item.state.isPaused { anyUnpaused = true }
            if !item.isCompleted && !item.state.isPaused {
                anyIncomplete = true
                if !item.state.isError {
                    activeDL += 1
                    activeDLHashes.append(item.hash)
                    dlTotalBytes += max(item.effectiveTotalBytes, 0)
                    dlDoneBytes += max(item.downloadedBytes, 0)
                    dlProgressSum += item.progress
                }
            }
            if item.state == .uploading || item.state == .forcedUP {
                activeUL += 1
            }
        }

        self.activeCount = active
        self.activeDownloadingCount = activeDL
        self.activeDownloadingHashes = activeDLHashes
        self.activeUploadingCount = activeUL
        self.completedCount = completed
        self.issuesCount = issues
        self.hasAnyUnpausedTorrent = anyUnpaused
        self.hasIncompleteDownloads = anyIncomplete
        if activeDL == 0 {
            self.aggregateDownloadProgress = nil
        } else if dlTotalBytes > 0 {
            self.aggregateDownloadProgress = min(max(Double(dlDoneBytes) / Double(dlTotalBytes), 0), 1)
        } else {
            self.aggregateDownloadProgress = min(max(dlProgressSum / Double(activeDL), 0), 1)
        }
    }
}

/// Pure, Sendable incremental state reducer for qBittorrent's `sync/maindata`.
/// Skips re-sorting when an incremental response contains no torrent additions,
/// updates, or removals.
public struct MaindataSyncReducer: Equatable, Sendable {
    public private(set) var rid: Int = 0
    public private(set) var serverState: GlobalTransferInfo = GlobalTransferInfo()
    public private(set) var torrentsByHash: [String: TorrentItem] = [:]
    public var labels: TorrentLabels { labelsReducer.labels }
    private var labelsReducer = TorrentLabelsReducer()
    private var cachedSortedTorrents: [TorrentItem] = []

    public init() {}

    public mutating func reset() {
        rid = 0
        serverState = GlobalTransferInfo()
        torrentsByHash = [:]
        labelsReducer = TorrentLabelsReducer()
        cachedSortedTorrents = []
    }

    public mutating func apply(_ response: MaindataSyncResponse) -> (GlobalTransferInfo, [TorrentItem]) {
        let isFull = response.fullUpdate == true || rid == 0
        if isFull {
            serverState = GlobalTransferInfo()
            torrentsByHash = [:]
            cachedSortedTorrents = []
        }
        rid = response.rid
        labelsReducer.apply(response, isFull: isFull)

        if let stateDelta = response.serverState {
            serverState = serverState.applying(stateDelta)
        }

        var torrentsMutated = isFull
        if let removed = response.torrentsRemoved, !removed.isEmpty {
            torrentsMutated = true
            for rawHash in removed {
                torrentsByHash.removeValue(forKey: rawHash.lowercased())
            }
        }

        if let updated = response.torrents, !updated.isEmpty {
            torrentsMutated = true
            for (rawHash, delta) in updated {
                let key = rawHash.lowercased()
                if let existing = torrentsByHash[key] {
                    torrentsByHash[key] = existing.applying(delta)
                } else {
                    torrentsByHash[key] = TorrentItem.fromDelta(hash: key, delta: delta)
                }
            }
        }

        if torrentsMutated {
            cachedSortedTorrents = torrentsByHash.values.sorted { lhs, rhs in
                if lhs.addedOn != rhs.addedOn {
                    return lhs.addedOn > rhs.addedOn
                }
                return lhs.name.localizedStandardCompare(rhs.name) == .orderedAscending
            }
        }
        return (serverState, cachedSortedTorrents)
    }
}

/// Incremental state reducer for qBittorrent's `sync/torrentPeers`, skipping
/// re-sorting when an incremental delta contains no peer mutations.
public struct TorrentPeersSyncReducer: Equatable, Sendable {
    public private(set) var rid: Int = 0
    public private(set) var peersById: [String: TorrentPeerItem] = [:]
    private var cachedSortedPeers: [TorrentPeerItem] = []

    public init() {}

    public mutating func reset() {
        rid = 0
        peersById = [:]
        cachedSortedPeers = []
    }

    public mutating func apply(_ response: TorrentPeersSyncResponse) -> [TorrentPeerItem] {
        let isFull = response.fullUpdate == true || rid == 0
        if isFull {
            peersById = [:]
            cachedSortedPeers = []
        }
        rid = response.rid

        var peersMutated = isFull
        if let removed = response.peersRemoved, !removed.isEmpty {
            peersMutated = true
            for key in removed {
                peersById.removeValue(forKey: key)
            }
        }
        if let updated = response.peers, !updated.isEmpty {
            peersMutated = true
            for (key, delta) in updated {
                if let existing = peersById[key] {
                    peersById[key] = existing.applying(delta)
                } else {
                    peersById[key] = TorrentPeerItem.fromDelta(id: key, delta: delta)
                }
            }
        }

        if peersMutated {
            cachedSortedPeers = peersById.values.sorted { lhs, rhs in
                let lRate = lhs.dlSpeed + lhs.upSpeed
                let rRate = rhs.dlSpeed + rhs.upSpeed
                if lRate != rRate {
                    return lRate > rRate
                }
                return lhs.id < rhs.id
            }
        }
        return cachedSortedPeers
    }
}
