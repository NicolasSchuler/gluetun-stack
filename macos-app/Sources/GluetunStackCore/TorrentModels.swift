import Foundation

public enum TorrentState: String, Codable, Equatable, Sendable {
    case downloading
    case uploading
    case stalledDL
    case stalledUP
    case metaDL
    case forcedDL
    case forcedUP
    case forcedMetaDL
    case queuedDL
    case queuedUP
    case checkingDL
    case checkingUP
    case checkingResumeData
    case allocating
    case moving
    case pausedDL
    case pausedUP
    case stoppedDL
    case stoppedUP
    case missingFiles
    case error
    case unknown

    public init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        let raw = (try? container.decode(String.self)) ?? "unknown"
        self = TorrentState(rawValue: raw) ?? .unknown
    }

    public var isPaused: Bool {
        switch self {
        case .pausedDL, .pausedUP, .stoppedDL, .stoppedUP:
            return true
        default:
            return false
        }
    }

    public var isCompleted: Bool {
        switch self {
        case .uploading, .stalledUP, .forcedUP, .queuedUP, .pausedUP, .stoppedUP:
            return true
        default:
            return false
        }
    }

    public var isActive: Bool {
        switch self {
        case .downloading, .uploading, .metaDL, .forcedDL, .forcedUP, .forcedMetaDL,
             .checkingDL, .checkingUP, .checkingResumeData, .allocating, .moving,
             .stalledDL, .queuedDL:
            return true
        default:
            return false
        }
    }

    public var isError: Bool {
        self == .error || self == .missingFiles
    }

    public var displayLabel: String {
        switch self {
        case .downloading, .forcedDL: return "Downloading"
        case .metaDL, .forcedMetaDL: return "Fetching metadata"
        case .stalledDL: return "Stalled"
        case .uploading, .forcedUP, .stalledUP: return "Seeding"
        case .queuedDL, .queuedUP: return "Queued"
        case .checkingDL, .checkingUP, .checkingResumeData: return "Checking"
        case .allocating: return "Allocating"
        case .moving: return "Moving"
        case .pausedDL, .pausedUP, .stoppedDL, .stoppedUP: return "Paused"
        case .missingFiles: return "Missing files"
        case .error: return "Error"
        case .unknown: return "Unknown"
        }
    }
}

public struct TorrentItem: Codable, Identifiable, Equatable, Sendable {
    public var id: String { hash }
    public let hash: String
    public let name: String
    public let size: Int64
    public let totalSize: Int64
    public let progress: Double
    public let dlspeed: Int64
    public let upspeed: Int64
    public let eta: Int64
    public let state: TorrentState
    public let ratio: Double
    public let savePath: String
    public let contentPath: String?
    public let dlLimit: Int64
    public let upLimit: Int64
    public let seqDl: Bool
    public let firstLastPiecePrio: Bool
    public let addedOn: Int64
    public let completionOn: Int64
    public let numSeeds: Int
    public let numComplete: Int
    public let numLeechs: Int
    public let numIncomplete: Int
    public let availability: Double
    public let magnetUri: String?
    public let priority: Int
    public let forceStart: Bool
    public let isPrivate: Bool?
    public let tracker: String?
    public let trackersCount: Int
    public let reannounce: Int64
    public let amountLeft: Int64
    public let error: String?
    public let seedingTime: Int64
    public let ratioLimit: Double
    public let seedingTimeLimit: Int
    public let inactiveSeedingTimeLimit: Int
    public let maxRatio: Double
    public let maxSeedingTime: Int
    public let maxInactiveSeedingTime: Int
    public let shareLimitAction: String?
    public let shareLimitsMode: String?
    /// The API's own spelling; empty without a category.
    public let category: String
    /// Comma-separated, as qBittorrent sends them. Use `tagList`.
    public let tags: String

    enum CodingKeys: String, CodingKey {
        case hash
        case name
        case size
        case totalSize = "total_size"
        case progress
        case dlspeed
        case upspeed
        case eta
        case state
        case ratio
        case savePath = "save_path"
        case contentPath = "content_path"
        case dlLimit = "dl_limit"
        case upLimit = "up_limit"
        case seqDl = "seq_dl"
        case firstLastPiecePrio = "f_l_piece_prio"
        case addedOn = "added_on"
        case completionOn = "completion_on"
        case numSeeds = "num_seeds"
        case numComplete = "num_complete"
        case numLeechs = "num_leechs"
        case numIncomplete = "num_incomplete"
        case availability
        case magnetUri = "magnet_uri"
        case priority
        case forceStart = "force_start"
        case isPrivate = "private"
        case tracker
        case trackersCount = "trackers_count"
        case reannounce
        case amountLeft = "amount_left"
        case error
        case seedingTime = "seeding_time"
        case ratioLimit = "ratio_limit"
        case seedingTimeLimit = "seeding_time_limit"
        case inactiveSeedingTimeLimit = "inactive_seeding_time_limit"
        case maxRatio = "max_ratio"
        case maxSeedingTime = "max_seeding_time"
        case maxInactiveSeedingTime = "max_inactive_seeding_time"
        case shareLimitAction = "share_limit_action"
        case shareLimitsMode = "share_limits_mode"
        case category
        case tags
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.hash = try c.decode(String.self, forKey: .hash).lowercased()
        self.name = try c.decodeIfPresent(String.self, forKey: .name)
            .map(TorrentInputParser.sanitizeDisplayName) ?? self.hash
        let rawSize = try c.decodeIfPresent(Int64.self, forKey: .size) ?? 0
        self.size = rawSize
        self.totalSize = try c.decodeIfPresent(Int64.self, forKey: .totalSize) ?? rawSize
        self.progress = min(max(try c.decodeIfPresent(Double.self, forKey: .progress) ?? 0, 0), 1)
        self.dlspeed = max(try c.decodeIfPresent(Int64.self, forKey: .dlspeed) ?? 0, 0)
        self.upspeed = max(try c.decodeIfPresent(Int64.self, forKey: .upspeed) ?? 0, 0)
        self.eta = try c.decodeIfPresent(Int64.self, forKey: .eta) ?? 8_640_000
        self.state = try c.decodeIfPresent(TorrentState.self, forKey: .state) ?? .unknown
        self.ratio = try c.decodeIfPresent(Double.self, forKey: .ratio) ?? 0
        self.savePath = try c.decodeIfPresent(String.self, forKey: .savePath) ?? "/downloads"
        self.contentPath = try c.decodeIfPresent(String.self, forKey: .contentPath)
        self.dlLimit = max(try c.decodeIfPresent(Int64.self, forKey: .dlLimit) ?? 0, 0)
        self.upLimit = max(try c.decodeIfPresent(Int64.self, forKey: .upLimit) ?? 0, 0)
        self.seqDl = try c.decodeIfPresent(Bool.self, forKey: .seqDl) ?? false
        self.firstLastPiecePrio = try c.decodeIfPresent(Bool.self, forKey: .firstLastPiecePrio) ?? false
        self.addedOn = try c.decodeIfPresent(Int64.self, forKey: .addedOn) ?? 0
        self.completionOn = try c.decodeIfPresent(Int64.self, forKey: .completionOn) ?? 0
        self.numSeeds = max(try c.decodeIfPresent(Int.self, forKey: .numSeeds) ?? 0, 0)
        self.numComplete = max(try c.decodeIfPresent(Int.self, forKey: .numComplete) ?? 0, 0)
        self.numLeechs = max(try c.decodeIfPresent(Int.self, forKey: .numLeechs) ?? 0, 0)
        self.numIncomplete = max(try c.decodeIfPresent(Int.self, forKey: .numIncomplete) ?? 0, 0)
        self.availability = try c.decodeIfPresent(Double.self, forKey: .availability) ?? -1
        self.magnetUri = try c.decodeIfPresent(String.self, forKey: .magnetUri)
        self.priority = try c.decodeIfPresent(Int.self, forKey: .priority) ?? 0
        self.forceStart = try c.decodeIfPresent(Bool.self, forKey: .forceStart) ?? false
        self.isPrivate = try c.decodeIfPresent(Bool.self, forKey: .isPrivate)
        self.tracker = try c.decodeIfPresent(String.self, forKey: .tracker)
        self.trackersCount = max(try c.decodeIfPresent(Int.self, forKey: .trackersCount) ?? 0, 0)
        self.reannounce = try c.decodeIfPresent(Int64.self, forKey: .reannounce) ?? 0
        self.amountLeft = max(try c.decodeIfPresent(Int64.self, forKey: .amountLeft) ?? 0, 0)
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
        self.seedingTime = max(try c.decodeIfPresent(Int64.self, forKey: .seedingTime) ?? 0, 0)
        self.ratioLimit = try c.decodeIfPresent(Double.self, forKey: .ratioLimit) ?? -2
        self.seedingTimeLimit = try c.decodeIfPresent(Int.self, forKey: .seedingTimeLimit) ?? -2
        self.inactiveSeedingTimeLimit = try c.decodeIfPresent(Int.self, forKey: .inactiveSeedingTimeLimit) ?? -2
        self.maxRatio = try c.decodeIfPresent(Double.self, forKey: .maxRatio) ?? -1
        self.maxSeedingTime = try c.decodeIfPresent(Int.self, forKey: .maxSeedingTime) ?? -1
        self.maxInactiveSeedingTime = try c.decodeIfPresent(Int.self, forKey: .maxInactiveSeedingTime) ?? -1
        self.shareLimitAction = try c.decodeIfPresent(String.self, forKey: .shareLimitAction)
        self.shareLimitsMode = try c.decodeIfPresent(String.self, forKey: .shareLimitsMode)
        self.category = try c.decodeIfPresent(String.self, forKey: .category) ?? ""
        self.tags = try c.decodeIfPresent(String.self, forKey: .tags) ?? ""
    }

    public init(
        hash: String,
        name: String,
        size: Int64,
        totalSize: Int64? = nil,
        progress: Double,
        dlspeed: Int64 = 0,
        upspeed: Int64 = 0,
        eta: Int64 = 8_640_000,
        state: TorrentState,
        ratio: Double = 0,
        savePath: String = "/downloads",
        contentPath: String? = nil,
        dlLimit: Int64 = 0,
        upLimit: Int64 = 0,
        seqDl: Bool = false,
        firstLastPiecePrio: Bool = false,
        addedOn: Int64 = 0,
        completionOn: Int64 = 0,
        numSeeds: Int = 0,
        numComplete: Int = 0,
        numLeechs: Int = 0,
        numIncomplete: Int = 0,
        availability: Double = -1,
        magnetUri: String? = nil,
        priority: Int = 0,
        forceStart: Bool = false,
        isPrivate: Bool? = nil,
        tracker: String? = nil,
        trackersCount: Int = 0,
        reannounce: Int64 = 0,
        amountLeft: Int64 = 0,
        error: String? = nil,
        seedingTime: Int64 = 0,
        ratioLimit: Double = -2,
        seedingTimeLimit: Int = -2,
        inactiveSeedingTimeLimit: Int = -2,
        maxRatio: Double = -1,
        maxSeedingTime: Int = -1,
        maxInactiveSeedingTime: Int = -1,
        shareLimitAction: String? = nil,
        shareLimitsMode: String? = nil,
        category: String = "",
        tags: String = ""
    ) {
        self.hash = hash.lowercased()
        self.name = name
        self.size = size
        self.totalSize = totalSize ?? size
        self.progress = min(max(progress, 0), 1)
        self.dlspeed = max(dlspeed, 0)
        self.upspeed = max(upspeed, 0)
        self.eta = eta
        self.state = state
        self.ratio = ratio
        self.savePath = savePath
        self.contentPath = contentPath
        self.dlLimit = max(dlLimit, 0)
        self.upLimit = max(upLimit, 0)
        self.seqDl = seqDl
        self.firstLastPiecePrio = firstLastPiecePrio
        self.addedOn = addedOn
        self.completionOn = completionOn
        self.numSeeds = max(numSeeds, 0)
        self.numComplete = max(numComplete, 0)
        self.numLeechs = max(numLeechs, 0)
        self.numIncomplete = max(numIncomplete, 0)
        self.availability = availability
        self.magnetUri = magnetUri
        self.priority = priority
        self.forceStart = forceStart
        self.isPrivate = isPrivate
        self.tracker = tracker
        self.trackersCount = max(trackersCount, 0)
        self.reannounce = reannounce
        self.amountLeft = max(amountLeft, 0)
        self.error = error
        self.seedingTime = max(seedingTime, 0)
        self.ratioLimit = ratioLimit
        self.seedingTimeLimit = seedingTimeLimit
        self.inactiveSeedingTimeLimit = inactiveSeedingTimeLimit
        self.maxRatio = maxRatio
        self.maxSeedingTime = maxSeedingTime
        self.maxInactiveSeedingTime = maxInactiveSeedingTime
        self.shareLimitAction = shareLimitAction
        self.shareLimitsMode = shareLimitsMode
        self.category = category
        self.tags = tags
    }

    public var tagList: [String] {
        tags.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }

    public var isCompleted: Bool {
        progress >= 1.0 || state.isCompleted
    }

    /// Reconciled with Python `cli/torrent.py`’s `issues` filter: error/missingFiles
    /// or stalledDL with zero connected and zero known swarm seeds.
    public var isIssue: Bool {
        if state == .error || state == .missingFiles {
            return true
        }
        if state == .stalledDL && numSeeds == 0 && numComplete == 0 {
            return true
        }
        return false
    }

    public var effectiveTotalBytes: Int64 {
        totalSize > 0 ? totalSize : size
    }

    public var downloadedBytes: Int64 {
        Int64(Double(effectiveTotalBytes) * progress)
    }

    public var effectiveShareLimitAction: ShareLimitAction {
        ShareLimitAction(apiString: shareLimitAction ?? "Default")
    }

    public var effectiveShareLimitsMode: ShareLimitsMode {
        ShareLimitsMode(apiString: shareLimitsMode ?? "Default")
    }

    public func applying(_ delta: TorrentDelta) -> TorrentItem {
        let newSize = delta.size ?? size
        let newTotalSize: Int64
        if let explicitTotal = delta.totalSize {
            newTotalSize = explicitTotal
        } else if totalSize > 0 {
            newTotalSize = totalSize
        } else {
            newTotalSize = newSize
        }
        return TorrentItem(
            hash: hash,
            name: delta.name ?? name,
            size: newSize,
            totalSize: newTotalSize,
            progress: delta.progress ?? progress,
            dlspeed: delta.dlspeed ?? dlspeed,
            upspeed: delta.upspeed ?? upspeed,
            eta: delta.eta ?? eta,
            state: delta.state ?? state,
            ratio: delta.ratio ?? ratio,
            savePath: delta.savePath ?? savePath,
            contentPath: delta.contentPath ?? contentPath,
            dlLimit: delta.dlLimit ?? dlLimit,
            upLimit: delta.upLimit ?? upLimit,
            seqDl: delta.seqDl ?? seqDl,
            firstLastPiecePrio: delta.firstLastPiecePrio ?? firstLastPiecePrio,
            addedOn: delta.addedOn ?? addedOn,
            completionOn: delta.completionOn ?? completionOn,
            numSeeds: delta.numSeeds ?? numSeeds,
            numComplete: delta.numComplete ?? numComplete,
            numLeechs: delta.numLeechs ?? numLeechs,
            numIncomplete: delta.numIncomplete ?? numIncomplete,
            availability: delta.availability ?? availability,
            magnetUri: delta.magnetUri ?? magnetUri,
            priority: delta.priority ?? priority,
            forceStart: delta.forceStart ?? forceStart,
            isPrivate: delta.isPrivate ?? isPrivate,
            tracker: delta.tracker ?? tracker,
            trackersCount: delta.trackersCount ?? trackersCount,
            reannounce: delta.reannounce ?? reannounce,
            amountLeft: delta.amountLeft ?? amountLeft,
            error: delta.error ?? error,
            seedingTime: delta.seedingTime ?? seedingTime,
            ratioLimit: delta.ratioLimit ?? ratioLimit,
            seedingTimeLimit: delta.seedingTimeLimit ?? seedingTimeLimit,
            inactiveSeedingTimeLimit: delta.inactiveSeedingTimeLimit ?? inactiveSeedingTimeLimit,
            maxRatio: delta.maxRatio ?? maxRatio,
            maxSeedingTime: delta.maxSeedingTime ?? maxSeedingTime,
            maxInactiveSeedingTime: delta.maxInactiveSeedingTime ?? maxInactiveSeedingTime,
            shareLimitAction: delta.shareLimitAction ?? shareLimitAction,
            shareLimitsMode: delta.shareLimitsMode ?? shareLimitsMode,
            category: delta.category ?? category,
            tags: delta.tags ?? tags
        )
    }

    public static func fromDelta(hash: String, delta: TorrentDelta) -> TorrentItem {
        let baseSize = delta.size ?? 0
        return TorrentItem(
            hash: hash,
            name: delta.name ?? hash.lowercased(),
            size: baseSize,
            totalSize: delta.totalSize ?? baseSize,
            progress: delta.progress ?? 0,
            dlspeed: delta.dlspeed ?? 0,
            upspeed: delta.upspeed ?? 0,
            eta: delta.eta ?? 8_640_000,
            state: delta.state ?? .unknown,
            ratio: delta.ratio ?? 0,
            savePath: delta.savePath ?? "/downloads",
            contentPath: delta.contentPath,
            dlLimit: delta.dlLimit ?? 0,
            upLimit: delta.upLimit ?? 0,
            seqDl: delta.seqDl ?? false,
            firstLastPiecePrio: delta.firstLastPiecePrio ?? false,
            addedOn: delta.addedOn ?? 0,
            completionOn: delta.completionOn ?? 0,
            numSeeds: delta.numSeeds ?? 0,
            numComplete: delta.numComplete ?? 0,
            numLeechs: delta.numLeechs ?? 0,
            numIncomplete: delta.numIncomplete ?? 0,
            availability: delta.availability ?? -1,
            magnetUri: delta.magnetUri,
            priority: delta.priority ?? 0,
            forceStart: delta.forceStart ?? false,
            isPrivate: delta.isPrivate,
            tracker: delta.tracker,
            trackersCount: delta.trackersCount ?? 0,
            reannounce: delta.reannounce ?? 0,
            amountLeft: delta.amountLeft ?? 0,
            error: delta.error,
            seedingTime: delta.seedingTime ?? 0,
            ratioLimit: delta.ratioLimit ?? -2,
            seedingTimeLimit: delta.seedingTimeLimit ?? -2,
            inactiveSeedingTimeLimit: delta.inactiveSeedingTimeLimit ?? -2,
            maxRatio: delta.maxRatio ?? -1,
            maxSeedingTime: delta.maxSeedingTime ?? -1,
            maxInactiveSeedingTime: delta.maxInactiveSeedingTime ?? -1,
            shareLimitAction: delta.shareLimitAction,
            shareLimitsMode: delta.shareLimitsMode,
            category: delta.category ?? "",
            tags: delta.tags ?? ""
        )
    }
}

public struct TorrentDelta: Codable, Equatable, Sendable {
    public let name: String?
    public let size: Int64?
    public let totalSize: Int64?
    public let progress: Double?
    public let dlspeed: Int64?
    public let upspeed: Int64?
    public let eta: Int64?
    public let state: TorrentState?
    public let ratio: Double?
    public let savePath: String?
    public let contentPath: String?
    public let dlLimit: Int64?
    public let upLimit: Int64?
    public let seqDl: Bool?
    public let firstLastPiecePrio: Bool?
    public let addedOn: Int64?
    public let completionOn: Int64?
    public let numSeeds: Int?
    public let numComplete: Int?
    public let numLeechs: Int?
    public let numIncomplete: Int?
    public let availability: Double?
    public let magnetUri: String?
    public let priority: Int?
    public let forceStart: Bool?
    public let isPrivate: Bool?
    public let tracker: String?
    public let trackersCount: Int?
    public let reannounce: Int64?
    public let amountLeft: Int64?
    public let error: String?
    public let seedingTime: Int64?
    public let ratioLimit: Double?
    public let seedingTimeLimit: Int?
    public let inactiveSeedingTimeLimit: Int?
    public let maxRatio: Double?
    public let maxSeedingTime: Int?
    public let maxInactiveSeedingTime: Int?
    public let shareLimitAction: String?
    public let shareLimitsMode: String?
    public let category: String?
    public let tags: String?

    enum CodingKeys: String, CodingKey {
        case name
        case size
        case totalSize = "total_size"
        case progress
        case dlspeed
        case upspeed
        case eta
        case state
        case ratio
        case savePath = "save_path"
        case contentPath = "content_path"
        case dlLimit = "dl_limit"
        case upLimit = "up_limit"
        case seqDl = "seq_dl"
        case firstLastPiecePrio = "f_l_piece_prio"
        case addedOn = "added_on"
        case completionOn = "completion_on"
        case numSeeds = "num_seeds"
        case numComplete = "num_complete"
        case numLeechs = "num_leechs"
        case numIncomplete = "num_incomplete"
        case availability
        case magnetUri = "magnet_uri"
        case priority
        case forceStart = "force_start"
        case isPrivate = "private"
        case tracker
        case trackersCount = "trackers_count"
        case reannounce
        case amountLeft = "amount_left"
        case error
        case seedingTime = "seeding_time"
        case ratioLimit = "ratio_limit"
        case seedingTimeLimit = "seeding_time_limit"
        case inactiveSeedingTimeLimit = "inactive_seeding_time_limit"
        case maxRatio = "max_ratio"
        case maxSeedingTime = "max_seeding_time"
        case maxInactiveSeedingTime = "max_inactive_seeding_time"
        case shareLimitAction = "share_limit_action"
        case shareLimitsMode = "share_limits_mode"
        case category
        case tags
    }
}

public struct TorrentFileItem: Codable, Identifiable, Equatable, Sendable {
    public var id: Int { index }
    public let index: Int
    public let name: String
    public let size: Int64
    public let progress: Double
    public let priority: Int

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.index = try c.decode(Int.self, forKey: .index)
        self.name = try c.decodeIfPresent(String.self, forKey: .name)
            .map(TorrentInputParser.sanitizeDisplayName) ?? "File \(index)"
        self.size = max(try c.decodeIfPresent(Int64.self, forKey: .size) ?? 0, 0)
        self.progress = min(max(try c.decodeIfPresent(Double.self, forKey: .progress) ?? 0, 0), 1)
        self.priority = try c.decodeIfPresent(Int.self, forKey: .priority) ?? 1
    }

    public init(index: Int, name: String, size: Int64, progress: Double, priority: Int = 1) {
        self.index = index
        self.name = name
        self.size = size
        self.progress = progress
        self.priority = priority
    }

    enum CodingKeys: String, CodingKey {
        case index
        case name
        case size
        case progress
        case priority
    }

    public var isSelected: Bool {
        priority > 0
    }
}

public struct GlobalTransferInfo: Codable, Equatable, Sendable {
    public let dlInfoSpeed: Int64
    public let upInfoSpeed: Int64
    public let dlInfoData: Int64
    public let upInfoData: Int64
    public let connectionStatus: String
    public let freeSpaceOnDisk: Int64?
    public let dhtNodes: Int64
    public let useAltSpeedLimits: Bool
    public let dlRateLimit: Int64
    public let upRateLimit: Int64
    public let alltimeDl: Int64
    public let alltimeUl: Int64
    public let globalRatio: String
    public let queueing: Bool
    public let totalPeerConnections: Int64

    enum CodingKeys: String, CodingKey {
        case dlInfoSpeed = "dl_info_speed"
        case upInfoSpeed = "up_info_speed"
        case dlInfoData = "dl_info_data"
        case upInfoData = "up_info_data"
        case connectionStatus = "connection_status"
        case freeSpaceOnDisk = "free_space_on_disk"
        case dhtNodes = "dht_nodes"
        case useAltSpeedLimits = "use_alt_speed_limits"
        case dlRateLimit = "dl_rate_limit"
        case upRateLimit = "up_rate_limit"
        case alltimeDl = "alltime_dl"
        case alltimeUl = "alltime_ul"
        case globalRatio = "global_ratio"
        case queueing
        case totalPeerConnections = "total_peer_connections"
    }

    /// qBittorrent sends the ratio as text ("1.42"), or "-" before any traffic.
    public var globalRatioLabel: String {
        Double(globalRatio).map { TorrentFormatters.formatRatio($0) } ?? globalRatio
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.dlInfoSpeed = max(try c.decodeIfPresent(Int64.self, forKey: .dlInfoSpeed) ?? 0, 0)
        self.upInfoSpeed = max(try c.decodeIfPresent(Int64.self, forKey: .upInfoSpeed) ?? 0, 0)
        self.dlInfoData = max(try c.decodeIfPresent(Int64.self, forKey: .dlInfoData) ?? 0, 0)
        self.upInfoData = max(try c.decodeIfPresent(Int64.self, forKey: .upInfoData) ?? 0, 0)
        self.connectionStatus = try c.decodeIfPresent(String.self, forKey: .connectionStatus) ?? "disconnected"
        let rawFree = try c.decodeIfPresent(Int64.self, forKey: .freeSpaceOnDisk)
        self.freeSpaceOnDisk = rawFree.flatMap { $0 >= 0 ? $0 : nil }
        self.dhtNodes = max(try c.decodeIfPresent(Int64.self, forKey: .dhtNodes) ?? 0, 0)
        self.useAltSpeedLimits = try c.decodeIfPresent(Bool.self, forKey: .useAltSpeedLimits) ?? false
        self.dlRateLimit = max(try c.decodeIfPresent(Int64.self, forKey: .dlRateLimit) ?? 0, 0)
        self.upRateLimit = max(try c.decodeIfPresent(Int64.self, forKey: .upRateLimit) ?? 0, 0)
        self.alltimeDl = max(try c.decodeIfPresent(Int64.self, forKey: .alltimeDl) ?? 0, 0)
        self.alltimeUl = max(try c.decodeIfPresent(Int64.self, forKey: .alltimeUl) ?? 0, 0)
        if let ratioStr = try? c.decodeIfPresent(String.self, forKey: .globalRatio) {
            self.globalRatio = ratioStr
        } else if let ratioNum = try? c.decodeIfPresent(Double.self, forKey: .globalRatio) {
            self.globalRatio = String(format: "%.2f", max(ratioNum, 0))
        } else {
            self.globalRatio = "-"
        }
        self.queueing = try c.decodeIfPresent(Bool.self, forKey: .queueing) ?? false
        self.totalPeerConnections = max(try c.decodeIfPresent(Int64.self, forKey: .totalPeerConnections) ?? 0, 0)
    }

    public init(
        dlInfoSpeed: Int64 = 0,
        upInfoSpeed: Int64 = 0,
        dlInfoData: Int64 = 0,
        upInfoData: Int64 = 0,
        connectionStatus: String = "disconnected",
        freeSpaceOnDisk: Int64? = nil,
        dhtNodes: Int64 = 0,
        useAltSpeedLimits: Bool = false,
        dlRateLimit: Int64 = 0,
        upRateLimit: Int64 = 0,
        alltimeDl: Int64 = 0,
        alltimeUl: Int64 = 0,
        globalRatio: String = "-",
        queueing: Bool = false,
        totalPeerConnections: Int64 = 0
    ) {
        self.dlInfoSpeed = max(dlInfoSpeed, 0)
        self.upInfoSpeed = max(upInfoSpeed, 0)
        self.dlInfoData = max(dlInfoData, 0)
        self.upInfoData = max(upInfoData, 0)
        self.connectionStatus = connectionStatus
        self.freeSpaceOnDisk = freeSpaceOnDisk.flatMap { $0 >= 0 ? $0 : nil }
        self.dhtNodes = max(dhtNodes, 0)
        self.useAltSpeedLimits = useAltSpeedLimits
        self.dlRateLimit = max(dlRateLimit, 0)
        self.upRateLimit = max(upRateLimit, 0)
        self.alltimeDl = max(alltimeDl, 0)
        self.alltimeUl = max(alltimeUl, 0)
        self.globalRatio = globalRatio
        self.queueing = queueing
        self.totalPeerConnections = max(totalPeerConnections, 0)
    }

    public func applying(_ delta: ServerStateDelta) -> GlobalTransferInfo {
        let updatedFree: Int64?
        if let rawFree = delta.freeSpaceOnDisk {
            updatedFree = rawFree >= 0 ? rawFree : nil
        } else {
            updatedFree = freeSpaceOnDisk
        }
        return GlobalTransferInfo(
            dlInfoSpeed: delta.dlInfoSpeed ?? dlInfoSpeed,
            upInfoSpeed: delta.upInfoSpeed ?? upInfoSpeed,
            dlInfoData: delta.dlInfoData ?? dlInfoData,
            upInfoData: delta.upInfoData ?? upInfoData,
            connectionStatus: delta.connectionStatus ?? connectionStatus,
            freeSpaceOnDisk: updatedFree,
            dhtNodes: delta.dhtNodes ?? dhtNodes,
            useAltSpeedLimits: delta.useAltSpeedLimits ?? useAltSpeedLimits,
            dlRateLimit: delta.dlRateLimit ?? dlRateLimit,
            upRateLimit: delta.upRateLimit ?? upRateLimit,
            alltimeDl: delta.alltimeDl ?? alltimeDl,
            alltimeUl: delta.alltimeUl ?? alltimeUl,
            globalRatio: delta.globalRatio ?? globalRatio,
            queueing: delta.queueing ?? queueing,
            totalPeerConnections: delta.totalPeerConnections ?? totalPeerConnections
        )
    }
}

public struct ServerStateDelta: Codable, Equatable, Sendable {
    public let dlInfoSpeed: Int64?
    public let upInfoSpeed: Int64?
    public let dlInfoData: Int64?
    public let upInfoData: Int64?
    public let connectionStatus: String?
    public let freeSpaceOnDisk: Int64?
    public let dhtNodes: Int64?
    public let useAltSpeedLimits: Bool?
    public let dlRateLimit: Int64?
    public let upRateLimit: Int64?
    public let alltimeDl: Int64?
    public let alltimeUl: Int64?
    public let globalRatio: String?
    public let queueing: Bool?
    public let totalPeerConnections: Int64?

    enum CodingKeys: String, CodingKey {
        case dlInfoSpeed = "dl_info_speed"
        case upInfoSpeed = "up_info_speed"
        case dlInfoData = "dl_info_data"
        case upInfoData = "up_info_data"
        case connectionStatus = "connection_status"
        case freeSpaceOnDisk = "free_space_on_disk"
        case dhtNodes = "dht_nodes"
        case useAltSpeedLimits = "use_alt_speed_limits"
        case dlRateLimit = "dl_rate_limit"
        case upRateLimit = "up_rate_limit"
        case alltimeDl = "alltime_dl"
        case alltimeUl = "alltime_ul"
        case globalRatio = "global_ratio"
        case queueing
        case totalPeerConnections = "total_peer_connections"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.dlInfoSpeed = try c.decodeIfPresent(Int64.self, forKey: .dlInfoSpeed)
        self.upInfoSpeed = try c.decodeIfPresent(Int64.self, forKey: .upInfoSpeed)
        self.dlInfoData = try c.decodeIfPresent(Int64.self, forKey: .dlInfoData)
        self.upInfoData = try c.decodeIfPresent(Int64.self, forKey: .upInfoData)
        self.connectionStatus = try c.decodeIfPresent(String.self, forKey: .connectionStatus)
        self.freeSpaceOnDisk = try c.decodeIfPresent(Int64.self, forKey: .freeSpaceOnDisk)
        self.dhtNodes = try c.decodeIfPresent(Int64.self, forKey: .dhtNodes)
        self.useAltSpeedLimits = try c.decodeIfPresent(Bool.self, forKey: .useAltSpeedLimits)
        self.dlRateLimit = try c.decodeIfPresent(Int64.self, forKey: .dlRateLimit)
        self.upRateLimit = try c.decodeIfPresent(Int64.self, forKey: .upRateLimit)
        self.alltimeDl = try c.decodeIfPresent(Int64.self, forKey: .alltimeDl)
        self.alltimeUl = try c.decodeIfPresent(Int64.self, forKey: .alltimeUl)
        if let str = try? c.decodeIfPresent(String.self, forKey: .globalRatio) {
            self.globalRatio = str
        } else if let num = try? c.decodeIfPresent(Double.self, forKey: .globalRatio) {
            self.globalRatio = String(format: "%.2f", max(num, 0))
        } else {
            self.globalRatio = nil
        }
        self.queueing = try c.decodeIfPresent(Bool.self, forKey: .queueing)
        self.totalPeerConnections = try c.decodeIfPresent(Int64.self, forKey: .totalPeerConnections)
    }
}

public struct MaindataSyncResponse: Codable, Equatable, Sendable {
    public let rid: Int
    public let fullUpdate: Bool?
    public let serverState: ServerStateDelta?
    public let torrents: [String: TorrentDelta]?
    public let torrentsRemoved: [String]?
    public let categories: [String: TorrentCategoryDelta]?
    public let categoriesRemoved: [String]?
    public let tags: [String]?
    public let tagsRemoved: [String]?

    enum CodingKeys: String, CodingKey {
        case rid
        case fullUpdate = "full_update"
        case serverState = "server_state"
        case torrents
        case torrentsRemoved = "torrents_removed"
        case categories
        case categoriesRemoved = "categories_removed"
        case tags
        case tagsRemoved = "tags_removed"
    }

    var changesLabels: Bool {
        categories != nil || categoriesRemoved != nil || tags != nil || tagsRemoved != nil
    }
}

// MARK: - Filters, Sorting & Multi-Select

public enum TorrentFilter: String, CaseIterable, Identifiable, Equatable, Sendable {
    case active
    case all
    case completed
    case issues

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .active: return "Active"
        case .all: return "All"
        case .completed: return "Completed"
        case .issues: return "Issues"
        }
    }
}

public enum TorrentSortOption: String, CaseIterable, Identifiable, Equatable, Sendable {
    case added
    case name
    case progress
    case dlSpeed
    case upSpeed
    case ratio
    case size
    case eta
    case queuePosition

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .added: return "Added"
        case .name: return "Name"
        case .progress: return "Progress"
        case .dlSpeed: return "Download Speed"
        case .upSpeed: return "Upload Speed"
        case .ratio: return "Ratio"
        case .size: return "Size"
        case .eta: return "ETA"
        case .queuePosition: return "Queue #"
        }
    }

    public var defaultAscending: Bool {
        switch self {
        case .name, .eta, .queuePosition:
            return true
        case .added, .progress, .dlSpeed, .upSpeed, .ratio, .size:
            return false
        }
    }
}

public enum SelectionModifier: Equatable, Sendable {
    case single
    case toggle
    case range
}

// MARK: - Bandwidth, Scheduler, Seeding Governance & Queueing

public enum ShareLimitAction: String, CaseIterable, Identifiable, Equatable, Sendable {
    case defaultAction = "Default"
    case stop = "Stop"
    case remove = "Remove"
    case enableSuperSeeding = "EnableSuperSeeding"
    case removeWithContent = "RemoveWithContent"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .defaultAction: return "Use Global Default"
        case .stop: return "Stop Torrent"
        case .remove: return "Remove Torrent (Keep Files)"
        case .enableSuperSeeding: return "Enable Super Seeding"
        case .removeWithContent: return "Remove Torrent & Delete Files"
        }
    }

    public var isDestructive: Bool {
        self == .removeWithContent
    }

    /// Global `max_ratio_act` integer mapping verified in qBittorrent `appcontroller.cpp`:
    /// 0 = Stop, 1 = Remove, 2 = EnableSuperSeeding, 3 = RemoveWithContent.
    public var maxRatioActInt: Int {
        switch self {
        case .defaultAction, .stop: return 0
        case .remove: return 1
        case .enableSuperSeeding: return 2
        case .removeWithContent: return 3
        }
    }

    public static func fromMaxRatioAct(_ value: Int) -> ShareLimitAction {
        switch value {
        case 1: return .remove
        case 2: return .enableSuperSeeding
        case 3: return .removeWithContent
        default: return .stop
        }
    }

    public init(apiString: String) {
        switch apiString.trimmingCharacters(in: .whitespacesAndNewlines) {
        case "Stop": self = .stop
        case "Remove": self = .remove
        case "EnableSuperSeeding": self = .enableSuperSeeding
        case "RemoveWithContent": self = .removeWithContent
        default: self = .defaultAction
        }
    }

    public static var globalCases: [ShareLimitAction] {
        [.stop, .remove, .enableSuperSeeding, .removeWithContent]
    }
}

public enum ShareLimitsMode: String, CaseIterable, Identifiable, Equatable, Sendable {
    case defaultMode = "Default"
    case matchAny = "MatchAny"
    case matchAll = "MatchAll"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .defaultMode: return "Use Global Default"
        case .matchAny: return "Any Limit Is Reached"
        case .matchAll: return "All Limits Are Reached"
        }
    }

    public init(apiString: String) {
        switch apiString.trimmingCharacters(in: .whitespacesAndNewlines) {
        case "MatchAny": self = .matchAny
        case "MatchAll": self = .matchAll
        default: self = .defaultMode
        }
    }

    public static var globalCases: [ShareLimitsMode] {
        [.matchAny, .matchAll]
    }
}

public enum SchedulerDays: Int, CaseIterable, Identifiable, Equatable, Sendable {
    case everyDay = 0
    case weekdays = 1
    case weekends = 2
    case monday = 3
    case tuesday = 4
    case wednesday = 5
    case thursday = 6
    case friday = 7
    case saturday = 8
    case sunday = 9

    public var id: Int { rawValue }

    public var title: String {
        switch self {
        case .everyDay: return "Every day"
        case .weekdays: return "Weekdays (Mon–Fri)"
        case .weekends: return "Weekends (Sat–Sun)"
        case .monday: return "Every Monday"
        case .tuesday: return "Every Tuesday"
        case .wednesday: return "Every Wednesday"
        case .thursday: return "Every Thursday"
        case .friday: return "Every Friday"
        case .saturday: return "Every Saturday"
        case .sunday: return "Every Sunday"
        }
    }
}

public enum QueuePriorityAction: String, CaseIterable, Equatable, Sendable {
    case top = "topPrio"
    case increase = "increasePrio"
    case decrease = "decreasePrio"
    case bottom = "bottomPrio"
}

public struct QbtPreferencesSnapshot: Codable, Equatable, Sendable {
    public let dlLimitBytesPerSec: Int
    public let upLimitBytesPerSec: Int
    public let altDlLimitBytesPerSec: Int
    public let altUpLimitBytesPerSec: Int
    public let schedulerEnabled: Bool
    public let scheduleFromHour: Int
    public let scheduleFromMin: Int
    public let scheduleToHour: Int
    public let scheduleToMin: Int
    public let schedulerDays: Int
    public let maxRatioEnabled: Bool
    public let maxRatio: Double
    public let maxSeedingTimeEnabled: Bool
    public let maxSeedingTime: Int
    public let maxInactiveSeedingTimeEnabled: Bool
    public let maxInactiveSeedingTime: Int
    public let maxRatioAct: Int
    public let shareLimitsMode: String?
    public let queueingEnabled: Bool
    public let maxActiveDownloads: Int
    public let maxActiveUploads: Int
    public let maxActiveTorrents: Int
    public let preallocateAll: Bool

    enum CodingKeys: String, CodingKey {
        case dlLimitBytesPerSec = "dl_limit"
        case upLimitBytesPerSec = "up_limit"
        case altDlLimitBytesPerSec = "alt_dl_limit"
        case altUpLimitBytesPerSec = "alt_up_limit"
        case schedulerEnabled = "scheduler_enabled"
        case scheduleFromHour = "schedule_from_hour"
        case scheduleFromMin = "schedule_from_min"
        case scheduleToHour = "schedule_to_hour"
        case scheduleToMin = "schedule_to_min"
        case schedulerDays = "scheduler_days"
        case maxRatioEnabled = "max_ratio_enabled"
        case maxRatio = "max_ratio"
        case maxSeedingTimeEnabled = "max_seeding_time_enabled"
        case maxSeedingTime = "max_seeding_time"
        case maxInactiveSeedingTimeEnabled = "max_inactive_seeding_time_enabled"
        case maxInactiveSeedingTime = "max_inactive_seeding_time"
        case maxRatioAct = "max_ratio_act"
        case shareLimitsMode = "share_limits_mode"
        case queueingEnabled = "queueing_enabled"
        case maxActiveDownloads = "max_active_downloads"
        case maxActiveUploads = "max_active_uploads"
        case maxActiveTorrents = "max_active_torrents"
        case preallocateAll = "preallocate_all"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.dlLimitBytesPerSec = max(try c.decodeIfPresent(Int.self, forKey: .dlLimitBytesPerSec) ?? 0, 0)
        self.upLimitBytesPerSec = max(try c.decodeIfPresent(Int.self, forKey: .upLimitBytesPerSec) ?? 0, 0)
        self.altDlLimitBytesPerSec = max(try c.decodeIfPresent(Int.self, forKey: .altDlLimitBytesPerSec) ?? 0, 0)
        self.altUpLimitBytesPerSec = max(try c.decodeIfPresent(Int.self, forKey: .altUpLimitBytesPerSec) ?? 0, 0)
        self.schedulerEnabled = try c.decodeIfPresent(Bool.self, forKey: .schedulerEnabled) ?? false
        self.scheduleFromHour = min(max(try c.decodeIfPresent(Int.self, forKey: .scheduleFromHour) ?? 8, 0), 23)
        self.scheduleFromMin = min(max(try c.decodeIfPresent(Int.self, forKey: .scheduleFromMin) ?? 0, 0), 59)
        self.scheduleToHour = min(max(try c.decodeIfPresent(Int.self, forKey: .scheduleToHour) ?? 20, 0), 23)
        self.scheduleToMin = min(max(try c.decodeIfPresent(Int.self, forKey: .scheduleToMin) ?? 0, 0), 59)
        self.schedulerDays = try c.decodeIfPresent(Int.self, forKey: .schedulerDays) ?? 0
        self.maxRatioEnabled = try c.decodeIfPresent(Bool.self, forKey: .maxRatioEnabled) ?? false
        self.maxRatio = try c.decodeIfPresent(Double.self, forKey: .maxRatio) ?? -1
        self.maxSeedingTimeEnabled = try c.decodeIfPresent(Bool.self, forKey: .maxSeedingTimeEnabled) ?? false
        self.maxSeedingTime = try c.decodeIfPresent(Int.self, forKey: .maxSeedingTime) ?? -1
        self.maxInactiveSeedingTimeEnabled = try c.decodeIfPresent(Bool.self, forKey: .maxInactiveSeedingTimeEnabled) ?? false
        self.maxInactiveSeedingTime = try c.decodeIfPresent(Int.self, forKey: .maxInactiveSeedingTime) ?? -1
        self.maxRatioAct = try c.decodeIfPresent(Int.self, forKey: .maxRatioAct) ?? 0
        self.shareLimitsMode = try c.decodeIfPresent(String.self, forKey: .shareLimitsMode)
        self.queueingEnabled = try c.decodeIfPresent(Bool.self, forKey: .queueingEnabled) ?? true
        self.maxActiveDownloads = try c.decodeIfPresent(Int.self, forKey: .maxActiveDownloads) ?? 3
        self.maxActiveUploads = try c.decodeIfPresent(Int.self, forKey: .maxActiveUploads) ?? 3
        self.maxActiveTorrents = try c.decodeIfPresent(Int.self, forKey: .maxActiveTorrents) ?? 5
        self.preallocateAll = try c.decodeIfPresent(Bool.self, forKey: .preallocateAll) ?? false
    }

    public init(
        dlLimitBytesPerSec: Int = 0,
        upLimitBytesPerSec: Int = 0,
        altDlLimitBytesPerSec: Int = 10_240,
        altUpLimitBytesPerSec: Int = 10_240,
        schedulerEnabled: Bool = false,
        scheduleFromHour: Int = 8,
        scheduleFromMin: Int = 0,
        scheduleToHour: Int = 20,
        scheduleToMin: Int = 0,
        schedulerDays: Int = 0,
        maxRatioEnabled: Bool = false,
        maxRatio: Double = -1,
        maxSeedingTimeEnabled: Bool = false,
        maxSeedingTime: Int = -1,
        maxInactiveSeedingTimeEnabled: Bool = false,
        maxInactiveSeedingTime: Int = -1,
        maxRatioAct: Int = 0,
        shareLimitsMode: String? = nil,
        queueingEnabled: Bool = true,
        maxActiveDownloads: Int = 3,
        maxActiveUploads: Int = 3,
        maxActiveTorrents: Int = 5,
        preallocateAll: Bool = false
    ) {
        self.dlLimitBytesPerSec = max(dlLimitBytesPerSec, 0)
        self.upLimitBytesPerSec = max(upLimitBytesPerSec, 0)
        self.altDlLimitBytesPerSec = max(altDlLimitBytesPerSec, 0)
        self.altUpLimitBytesPerSec = max(altUpLimitBytesPerSec, 0)
        self.schedulerEnabled = schedulerEnabled
        self.scheduleFromHour = min(max(scheduleFromHour, 0), 23)
        self.scheduleFromMin = min(max(scheduleFromMin, 0), 59)
        self.scheduleToHour = min(max(scheduleToHour, 0), 23)
        self.scheduleToMin = min(max(scheduleToMin, 0), 59)
        self.schedulerDays = schedulerDays
        self.maxRatioEnabled = maxRatioEnabled
        self.maxRatio = maxRatio
        self.maxSeedingTimeEnabled = maxSeedingTimeEnabled
        self.maxSeedingTime = maxSeedingTime
        self.maxInactiveSeedingTimeEnabled = maxInactiveSeedingTimeEnabled
        self.maxInactiveSeedingTime = maxInactiveSeedingTime
        self.maxRatioAct = maxRatioAct
        self.shareLimitsMode = shareLimitsMode
        self.queueingEnabled = queueingEnabled
        self.maxActiveDownloads = maxActiveDownloads
        self.maxActiveUploads = maxActiveUploads
        self.maxActiveTorrents = maxActiveTorrents
        self.preallocateAll = preallocateAll
    }
}

/// Strictly allowlisted minimal preference patch sent to `/api/v2/app/setPreferences`.
/// Never contains protected `QBT_SETTINGS` keys (network interface, ports, privacy, WebUI, AutoRun).
public struct QbtPreferencesPatch: Equatable, Sendable {
    public var dlLimitBytesPerSec: Int?
    public var upLimitBytesPerSec: Int?
    public var altDlLimitBytesPerSec: Int?
    public var altUpLimitBytesPerSec: Int?
    public var schedulerEnabled: Bool?
    public var scheduleFrom: (hour: Int, minute: Int)?
    public var scheduleTo: (hour: Int, minute: Int)?
    public var schedulerDays: SchedulerDays?
    public var maxRatioEnabled: Bool?
    public var maxRatio: Double?
    public var maxSeedingTimeEnabled: Bool?
    public var maxSeedingTimeMinutes: Int?
    public var maxInactiveSeedingTimeEnabled: Bool?
    public var maxInactiveSeedingTimeMinutes: Int?
    public var maxRatioAction: ShareLimitAction?
    public var shareLimitsMode: ShareLimitsMode?
    public var queueingEnabled: Bool?
    public var maxActiveDownloads: Int?
    public var maxActiveUploads: Int?
    public var maxActiveTorrents: Int?
    public var preallocateAll: Bool?

    public init() {}

    public static func == (lhs: QbtPreferencesPatch, rhs: QbtPreferencesPatch) -> Bool {
        lhs.dlLimitBytesPerSec == rhs.dlLimitBytesPerSec
            && lhs.upLimitBytesPerSec == rhs.upLimitBytesPerSec
            && lhs.altDlLimitBytesPerSec == rhs.altDlLimitBytesPerSec
            && lhs.altUpLimitBytesPerSec == rhs.altUpLimitBytesPerSec
            && lhs.schedulerEnabled == rhs.schedulerEnabled
            && lhs.scheduleFrom?.hour == rhs.scheduleFrom?.hour
            && lhs.scheduleFrom?.minute == rhs.scheduleFrom?.minute
            && lhs.scheduleTo?.hour == rhs.scheduleTo?.hour
            && lhs.scheduleTo?.minute == rhs.scheduleTo?.minute
            && lhs.schedulerDays == rhs.schedulerDays
            && lhs.maxRatioEnabled == rhs.maxRatioEnabled
            && lhs.maxRatio == rhs.maxRatio
            && lhs.maxSeedingTimeEnabled == rhs.maxSeedingTimeEnabled
            && lhs.maxSeedingTimeMinutes == rhs.maxSeedingTimeMinutes
            && lhs.maxInactiveSeedingTimeEnabled == rhs.maxInactiveSeedingTimeEnabled
            && lhs.maxInactiveSeedingTimeMinutes == rhs.maxInactiveSeedingTimeMinutes
            && lhs.maxRatioAction == rhs.maxRatioAction
            && lhs.shareLimitsMode == rhs.shareLimitsMode
            && lhs.queueingEnabled == rhs.queueingEnabled
            && lhs.maxActiveDownloads == rhs.maxActiveDownloads
            && lhs.maxActiveUploads == rhs.maxActiveUploads
            && lhs.maxActiveTorrents == rhs.maxActiveTorrents
            && lhs.preallocateAll == rhs.preallocateAll
    }

    public func encodedJSONDictionary() -> [String: Any] {
        var payload: [String: Any] = [:]
        if let v = dlLimitBytesPerSec { payload["dl_limit"] = max(v, 0) }
        if let v = upLimitBytesPerSec { payload["up_limit"] = max(v, 0) }
        if let v = altDlLimitBytesPerSec { payload["alt_dl_limit"] = max(v, 0) }
        if let v = altUpLimitBytesPerSec { payload["alt_up_limit"] = max(v, 0) }
        if let v = schedulerEnabled { payload["scheduler_enabled"] = v }
        if let from = scheduleFrom {
            // Upstream qBittorrent ignores schedule_from_hour unless schedule_from_min is paired.
            payload["schedule_from_hour"] = min(max(from.hour, 0), 23)
            payload["schedule_from_min"] = min(max(from.minute, 0), 59)
        }
        if let to = scheduleTo {
            payload["schedule_to_hour"] = min(max(to.hour, 0), 23)
            payload["schedule_to_min"] = min(max(to.minute, 0), 59)
        }
        if let days = schedulerDays { payload["scheduler_days"] = days.rawValue }
        if let enabled = maxRatioEnabled {
            payload["max_ratio_enabled"] = enabled
            if enabled, let ratio = maxRatio {
                payload["max_ratio"] = max(ratio, 0)
            }
        } else if let ratio = maxRatio {
            payload["max_ratio"] = ratio
        }
        if let enabled = maxSeedingTimeEnabled {
            payload["max_seeding_time_enabled"] = enabled
            if enabled, let mins = maxSeedingTimeMinutes {
                payload["max_seeding_time"] = max(mins, 0)
            }
        } else if let mins = maxSeedingTimeMinutes {
            payload["max_seeding_time"] = mins
        }
        if let enabled = maxInactiveSeedingTimeEnabled {
            payload["max_inactive_seeding_time_enabled"] = enabled
            if enabled, let mins = maxInactiveSeedingTimeMinutes {
                payload["max_inactive_seeding_time"] = max(mins, 0)
            }
        } else if let mins = maxInactiveSeedingTimeMinutes {
            payload["max_inactive_seeding_time"] = mins
        }
        if let act = maxRatioAction {
            payload["max_ratio_act"] = act.maxRatioActInt
        }
        if let mode = shareLimitsMode, mode != .defaultMode {
            payload["share_limits_mode"] = mode.rawValue
        }
        if let v = queueingEnabled { payload["queueing_enabled"] = v }
        if let v = maxActiveDownloads { payload["max_active_downloads"] = max(v, -1) }
        if let v = maxActiveUploads { payload["max_active_uploads"] = max(v, -1) }
        if let v = maxActiveTorrents { payload["max_active_torrents"] = max(v, -1) }
        if let v = preallocateAll { payload["preallocate_all"] = v }
        return payload
    }
}

// MARK: - Trackers & Swarm Peers Inspector Models

public enum TrackerStatus: Int, Codable, Equatable, Sendable {
    case disabled = 0
    case notContacted = 1
    case working = 2
    case updating = 3
    case notWorking = 4
    case trackerError = 5
    case unreachable = 6

    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        let raw = (try? c.decode(Int.self)) ?? 1
        self = TrackerStatus(rawValue: raw) ?? .notWorking
    }

    public var displayLabel: String {
        switch self {
        case .disabled: return "Disabled"
        case .notContacted: return "Not contacted"
        case .working: return "Working"
        case .updating: return "Updating"
        case .notWorking: return "Not working"
        case .trackerError: return "Error"
        case .unreachable: return "Unreachable"
        }
    }

    public var isHealthy: Bool {
        self == .working
    }

    public var isFailure: Bool {
        self == .notWorking || self == .trackerError || self == .unreachable
    }
}

public struct TorrentTrackerItem: Codable, Identifiable, Equatable, Sendable {
    public var id: String { "\(tier):\(url)" }
    public let url: String
    public let status: TrackerStatus
    public let updating: Bool
    public let tier: Int
    public let numPeers: Int
    public let numSeeds: Int
    public let numLeeches: Int
    public let numDownloaded: Int
    public let msg: String
    public let nextAnnounce: Int64?

    enum CodingKeys: String, CodingKey {
        case url
        case status
        case updating
        case tier
        case numPeers = "num_peers"
        case numSeeds = "num_seeds"
        case numLeeches = "num_leeches"
        case numDownloaded = "num_downloaded"
        case msg
        case nextAnnounce = "next_announce"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.url = try c.decodeIfPresent(String.self, forKey: .url) ?? ""
        self.status = try c.decodeIfPresent(TrackerStatus.self, forKey: .status) ?? .notContacted
        self.updating = try c.decodeIfPresent(Bool.self, forKey: .updating) ?? (self.status == .updating)
        self.tier = try c.decodeIfPresent(Int.self, forKey: .tier) ?? 0
        self.numPeers = try c.decodeIfPresent(Int.self, forKey: .numPeers) ?? -1
        self.numSeeds = try c.decodeIfPresent(Int.self, forKey: .numSeeds) ?? -1
        self.numLeeches = try c.decodeIfPresent(Int.self, forKey: .numLeeches) ?? -1
        self.numDownloaded = try c.decodeIfPresent(Int.self, forKey: .numDownloaded) ?? -1
        self.msg = try c.decodeIfPresent(String.self, forKey: .msg) ?? ""
        self.nextAnnounce = try c.decodeIfPresent(Int64.self, forKey: .nextAnnounce)
    }

    public init(
        url: String,
        status: TrackerStatus,
        updating: Bool = false,
        tier: Int = 0,
        numPeers: Int = -1,
        numSeeds: Int = -1,
        numLeeches: Int = -1,
        numDownloaded: Int = -1,
        msg: String = "",
        nextAnnounce: Int64? = nil
    ) {
        self.url = url
        self.status = status
        self.updating = updating
        self.tier = tier
        self.numPeers = numPeers
        self.numSeeds = numSeeds
        self.numLeeches = numLeeches
        self.numDownloaded = numDownloaded
        self.msg = msg
        self.nextAnnounce = nextAnnounce
    }

    public var isSticky: Bool {
        tier < 0 || url.hasPrefix("** [")
    }

    public var effectiveStatusLabel: String {
        updating ? "Updating" : status.displayLabel
    }
}

public struct TorrentPeerItem: Identifiable, Equatable, Sendable {
    public let id: String
    public let ip: String
    public let port: Int
    public let client: String
    public let connection: String
    public let country: String
    public let countryCode: String
    public let flags: String
    public let flagsDesc: String
    public let progress: Double
    public let dlSpeed: Int64
    public let upSpeed: Int64
    public let downloaded: Int64
    public let uploaded: Int64

    public init(
        id: String,
        ip: String = "",
        port: Int = 0,
        client: String = "",
        connection: String = "",
        country: String = "",
        countryCode: String = "",
        flags: String = "",
        flagsDesc: String = "",
        progress: Double = 0,
        dlSpeed: Int64 = 0,
        upSpeed: Int64 = 0,
        downloaded: Int64 = 0,
        uploaded: Int64 = 0
    ) {
        self.id = id
        self.ip = ip
        self.port = port
        self.client = client
        self.connection = connection
        self.country = country
        self.countryCode = countryCode
        self.flags = flags
        self.flagsDesc = flagsDesc
        self.progress = min(max(progress, 0), 1)
        self.dlSpeed = max(dlSpeed, 0)
        self.upSpeed = max(upSpeed, 0)
        self.downloaded = max(downloaded, 0)
        self.uploaded = max(uploaded, 0)
    }

    public var isEncrypted: Bool {
        flags.contains("E")
    }

    public var isIncoming: Bool {
        flags.contains("I")
    }

    public var isUTP: Bool {
        let conn = connection.lowercased()
        return flags.contains("P")
            || conn.contains("utp")
            || conn.contains("μtp")
            || conn.contains("µtp")
    }

    public func applying(_ delta: TorrentPeerDelta) -> TorrentPeerItem {
        TorrentPeerItem(
            id: id,
            ip: delta.ip ?? ip,
            port: delta.port ?? port,
            client: delta.client ?? client,
            connection: delta.connection ?? connection,
            country: delta.country ?? country,
            countryCode: delta.countryCode ?? countryCode,
            flags: delta.flags ?? flags,
            flagsDesc: delta.flagsDesc ?? flagsDesc,
            progress: delta.progress ?? progress,
            dlSpeed: delta.dlSpeed ?? dlSpeed,
            upSpeed: delta.upSpeed ?? upSpeed,
            downloaded: delta.downloaded ?? downloaded,
            uploaded: delta.uploaded ?? uploaded
        )
    }

    public static func fromDelta(id: String, delta: TorrentPeerDelta) -> TorrentPeerItem {
        TorrentPeerItem(
            id: id,
            ip: delta.ip ?? id,
            port: delta.port ?? 0,
            client: delta.client ?? "",
            connection: delta.connection ?? "",
            country: delta.country ?? "",
            countryCode: delta.countryCode ?? "",
            flags: delta.flags ?? "",
            flagsDesc: delta.flagsDesc ?? "",
            progress: delta.progress ?? 0,
            dlSpeed: delta.dlSpeed ?? 0,
            upSpeed: delta.upSpeed ?? 0,
            downloaded: delta.downloaded ?? 0,
            uploaded: delta.uploaded ?? 0
        )
    }
}

public struct TorrentPeerDelta: Codable, Equatable, Sendable {
    public let ip: String?
    public let port: Int?
    public let client: String?
    public let connection: String?
    public let country: String?
    public let countryCode: String?
    public let flags: String?
    public let flagsDesc: String?
    public let progress: Double?
    public let dlSpeed: Int64?
    public let upSpeed: Int64?
    public let downloaded: Int64?
    public let uploaded: Int64?

    enum CodingKeys: String, CodingKey {
        case ip
        case port
        case client
        case connection
        case country
        case countryCode = "country_code"
        case flags
        case flagsDesc = "flags_desc"
        case progress
        case dlSpeed = "dl_speed"
        case upSpeed = "up_speed"
        case downloaded
        case uploaded
    }
}

public struct TorrentPeersSyncResponse: Codable, Equatable, Sendable {
    public let rid: Int
    public let fullUpdate: Bool?
    public let showFlags: Bool?
    public let peers: [String: TorrentPeerDelta]?
    public let peersRemoved: [String]?

    enum CodingKeys: String, CodingKey {
        case rid
        case fullUpdate = "full_update"
        case showFlags = "show_flags"
        case peers
        case peersRemoved = "peers_removed"
    }
}

// MARK: - Incoming Torrents & Handlers

public struct ParsedTorrentFile: Identifiable, Equatable, Sendable {
    public let index: Int
    public let path: String
    public let size: Int64

    public var id: Int { index }

    public init(index: Int, path: String, size: Int64) {
        self.index = index
        self.path = path
        self.size = size
    }
}

public enum IncomingTorrentSource: Equatable, Sendable {
    case magnet(uri: String, displayName: String, infoHash: String)
    case torrentFile(
        filename: String,
        data: Data,
        displayName: String,
        infoHash: String?,
        files: [ParsedTorrentFile],
        isPrivate: Bool = false
    )

    public var displayName: String {
        switch self {
        case let .magnet(_, displayName, _):
            return displayName
        case let .torrentFile(_, _, displayName, _, _, _):
            return displayName
        }
    }

    public var sourceLabel: String {
        switch self {
        case .magnet:
            return "magnet"
        case let .torrentFile(filename, _, _, _, _, _):
            return filename
        }
    }

    public var infoHash: String? {
        switch self {
        case let .magnet(_, _, hash):
            return hash
        case let .torrentFile(_, _, _, hash, _, _):
            return hash
        }
    }

    public var files: [ParsedTorrentFile] {
        switch self {
        case .magnet:
            return []
        case let .torrentFile(_, _, _, _, files, _):
            return files
        }
    }

    public var isPrivate: Bool? {
        switch self {
        case .magnet:
            return nil
        case let .torrentFile(_, _, _, _, _, isPrivate):
            return isPrivate
        }
    }

    public var isMagnet: Bool {
        if case .magnet = self {
            return true
        }
        return false
    }
}

public struct AddTorrentOptions: Equatable, Sendable {
    public var subfolder: String
    public var startPaused: Bool
    public var selectedFileIndices: Set<Int>?
    /// Empty for no category.
    public var category: String

    public init(
        subfolder: String = "",
        startPaused: Bool = false,
        selectedFileIndices: Set<Int>? = nil,
        category: String = ""
    ) {
        self.category = category
        self.subfolder = subfolder
        self.startPaused = startPaused
        self.selectedFileIndices = selectedFileIndices
    }
}

public struct QueuedTorrentItem: Identifiable, Equatable, Sendable {
    public let id: UUID
    public let source: IncomingTorrentSource
    public let options: AddTorrentOptions
    public let queuedAt: Date

    public init(
        id: UUID = UUID(),
        source: IncomingTorrentSource,
        options: AddTorrentOptions = AddTorrentOptions(),
        queuedAt: Date = Date()
    ) {
        self.id = id
        self.source = source
        self.options = options
        self.queuedAt = queuedAt
    }
}

public enum TorrentAuthState: Equatable, Sendable {
    case unknown
    case authenticated
    case needsPassword(reason: String?)
}

public struct DefaultHandlerStatus: Equatable, Sendable {
    public let magnetIsDefault: Bool
    public let torrentFileIsDefault: Bool
    public let isAppBundle: Bool

    public init(
        magnetIsDefault: Bool = false,
        torrentFileIsDefault: Bool = false,
        isAppBundle: Bool = false
    ) {
        self.magnetIsDefault = magnetIsDefault
        self.torrentFileIsDefault = torrentFileIsDefault
        self.isAppBundle = isAppBundle
    }

    public var bothDefault: Bool {
        magnetIsDefault && torrentFileIsDefault
    }
}

public enum TorrentFormatters {
    /// Decimal units (1 MB = 1,000,000 bytes), so a size matches what Finder shows.
    public static func formatBytes(_ bytes: Int64, locale: Locale = .autoupdatingCurrent) -> String {
        max(bytes, 0).formatted(
            ByteCountFormatStyle(style: .file, spellsOutZero: false, locale: locale)
        )
    }

    public static func formatSpeed(_ bytesPerSecond: Int64, locale: Locale = .autoupdatingCurrent) -> String {
        let clamped = max(bytesPerSecond, 0)
        if clamped < 1_000 {
            return clamped == 0 ? "0 kB/s" : "\(clamped) B/s"
        }
        return "\(formatBytes(clamped, locale: locale))/s"
    }

    public static func formatMenuBarSpeed(_ bytesPerSecond: Int64, locale: Locale = .autoupdatingCurrent) -> String {
        let clamped = max(bytesPerSecond, 0)
        if clamped < 1_000 {
            return "↓ \(clamped)B"
        }
        // 999,500 and up would round to "1000K".
        if clamped < 999_500 {
            return "↓ \((Double(clamped) / 1_000).formatted(.number.precision(.fractionLength(0)).locale(locale)))K"
        }
        let megabytes = Double(clamped) / 1_000_000
        let digits = megabytes < 99.95 ? 1 : 0
        return "↓ \(megabytes.formatted(.number.precision(.fractionLength(digits)).locale(locale)))M"
    }

    public static func formatETA(_ seconds: Int64) -> String? {
        if seconds <= 0 || seconds >= 8_640_000 {
            return nil
        }
        let days = seconds / 86_400
        let hours = (seconds % 86_400) / 3_600
        let mins = (seconds % 3_600) / 60
        let secs = seconds % 60
        if days > 0 {
            return "\(days)d \(hours)h"
        }
        if hours > 0 {
            return "\(hours)h \(mins)m"
        }
        if mins > 0 {
            return "\(mins)m \(secs)s"
        }
        return "\(secs)s"
    }

    public static func formatDurationMinutes(_ minutes: Int) -> String {
        if minutes < 0 { return "Unlimited" }
        if minutes == 0 { return "0m" }
        let days = minutes / 1_440
        let hours = (minutes % 1_440) / 60
        let mins = minutes % 60
        if days > 0 {
            return hours > 0 ? "\(days)d \(hours)h" : "\(days)d"
        }
        if hours > 0 {
            return mins > 0 ? "\(hours)h \(mins)m" : "\(hours)h"
        }
        return "\(mins)m"
    }

    public static func formatDurationSeconds(_ seconds: Int64) -> String {
        let clamped = max(seconds, 0)
        if clamped < 60 { return "\(clamped)s" }
        return formatDurationMinutes(Int(clamped / 60))
    }

    /// Uses the reader's decimal separator, like the sizes and speeds beside it.
    public static func formatRatio(_ ratio: Double, locale: Locale = .autoupdatingCurrent) -> String {
        if ratio < 0 { return "∞" }
        return ratio.formatted(.number.precision(.fractionLength(2)).locale(locale))
    }

    /// One decimal while in progress; "100%" only when really complete.
    public static func formatPercent(_ progress: Double, locale: Locale = .autoupdatingCurrent) -> String {
        let clamped = min(max(progress, 0), 1)
        let isWhole = clamped <= 0 || clamped >= 1
        return clamped.formatted(
            .percent
                .precision(.fractionLength(isWhole ? 0 : 1))
                .rounded(rule: .down)
                .locale(locale)
        )
    }

    public static func validateTrackerURLs(_ raw: String) -> Result<[String], QbtAPIError> {
        let allowedSchemes: Set<String> = ["http", "https", "udp", "wss"]
        let lines = raw
            .components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        guard !lines.isEmpty else {
            return .failure(.invalidInput("Enter at least one tracker URL."))
        }
        var valid: [String] = []
        var seen: Set<String> = []
        for line in lines {
            if line.utf8.count > 2_048 {
                return .failure(.invalidInput("Tracker URL exceeds 2,048 bytes."))
            }
            if line.contains(where: { $0.isWhitespace || ($0.asciiValue.map { $0 < 0x20 || $0 == 0x7f } ?? false) }) {
                return .failure(.invalidInput("Invalid tracker URL: \(line)"))
            }
            guard let comps = URLComponents(string: line),
                  let scheme = comps.scheme?.lowercased(),
                  allowedSchemes.contains(scheme),
                  let host = comps.host,
                  !host.isEmpty else {
                return .failure(.invalidInput("Unsupported or malformed tracker URL: \(line)"))
            }
            if seen.insert(line).inserted {
                valid.append(line)
            }
        }
        return .success(valid)
    }
}
