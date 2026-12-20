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

    public var isDownloading: Bool {
        switch self {
        case .downloading, .metaDL, .forcedDL, .forcedMetaDL, .stalledDL, .allocating:
            return true
        default:
            return false
        }
    }

    public var isSeeding: Bool {
        switch self {
        case .uploading, .forcedUP, .stalledUP:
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
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.hash = try c.decode(String.self, forKey: .hash).lowercased()
        self.name = try c.decodeIfPresent(String.self, forKey: .name) ?? self.hash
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
        completionOn: Int64 = 0
    ) {
        self.hash = hash.lowercased()
        self.name = name
        self.size = size
        self.totalSize = totalSize ?? size
        self.progress = min(max(progress, 0), 1)
        self.dlspeed = dlspeed
        self.upspeed = upspeed
        self.eta = eta
        self.state = state
        self.ratio = ratio
        self.savePath = savePath
        self.contentPath = contentPath
        self.dlLimit = dlLimit
        self.upLimit = upLimit
        self.seqDl = seqDl
        self.firstLastPiecePrio = firstLastPiecePrio
        self.addedOn = addedOn
        self.completionOn = completionOn
    }

    public var isCompleted: Bool {
        progress >= 1.0 || state.isCompleted
    }

    public var effectiveTotalBytes: Int64 {
        totalSize > 0 ? totalSize : size
    }

    public var downloadedBytes: Int64 {
        Int64(Double(effectiveTotalBytes) * progress)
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
        self.name = try c.decodeIfPresent(String.self, forKey: .name) ?? "File \(index)"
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

    enum CodingKeys: String, CodingKey {
        case dlInfoSpeed = "dl_info_speed"
        case upInfoSpeed = "up_info_speed"
        case dlInfoData = "dl_info_data"
        case upInfoData = "up_info_data"
        case connectionStatus = "connection_status"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.dlInfoSpeed = max(try c.decodeIfPresent(Int64.self, forKey: .dlInfoSpeed) ?? 0, 0)
        self.upInfoSpeed = max(try c.decodeIfPresent(Int64.self, forKey: .upInfoSpeed) ?? 0, 0)
        self.dlInfoData = max(try c.decodeIfPresent(Int64.self, forKey: .dlInfoData) ?? 0, 0)
        self.upInfoData = max(try c.decodeIfPresent(Int64.self, forKey: .upInfoData) ?? 0, 0)
        self.connectionStatus = try c.decodeIfPresent(String.self, forKey: .connectionStatus) ?? "disconnected"
    }

    public init(
        dlInfoSpeed: Int64 = 0,
        upInfoSpeed: Int64 = 0,
        dlInfoData: Int64 = 0,
        upInfoData: Int64 = 0,
        connectionStatus: String = "disconnected"
    ) {
        self.dlInfoSpeed = dlInfoSpeed
        self.upInfoSpeed = upInfoSpeed
        self.dlInfoData = dlInfoData
        self.upInfoData = upInfoData
        self.connectionStatus = connectionStatus
    }
}

public enum TorrentFilter: String, CaseIterable, Identifiable, Equatable, Sendable {
    case active
    case all
    case completed

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .active: return "Active"
        case .all: return "All"
        case .completed: return "Completed"
        }
    }
}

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

    public init(
        subfolder: String = "",
        startPaused: Bool = false,
        selectedFileIndices: Set<Int>? = nil
    ) {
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
    public static func formatBytes(_ bytes: Int64) -> String {
        let clamped = max(bytes, 0)
        if clamped < 1_024 {
            return "\(clamped) B"
        }
        let units = ["KB", "MB", "GB", "TB"]
        var value = Double(clamped) / 1_024.0
        var unitIndex = 0
        while value >= 1_000.0 && unitIndex < units.count - 1 {
            value /= 1_024.0
            unitIndex += 1
        }
        if value >= 100 {
            return String(format: "%.0f %@", value, units[unitIndex])
        }
        if value >= 10 {
            return String(format: "%.1f %@", value, units[unitIndex])
        }
        return String(format: "%.2f %@", value, units[unitIndex])
    }

    public static func formatSpeed(_ bytesPerSecond: Int64) -> String {
        let clamped = max(bytesPerSecond, 0)
        if clamped == 0 {
            return "0 B/s"
        }
        return "\(formatBytes(clamped))/s"
    }

    public static func formatMenuBarSpeed(_ bytesPerSecond: Int64) -> String {
        let clamped = max(bytesPerSecond, 0)
        if clamped < 1_024 {
            return "↓ \(clamped)B"
        }
        let kib = Double(clamped) / 1_024.0
        if kib < 1_000 {
            return String(format: "↓ %.0fK", kib)
        }
        let mib = kib / 1_024.0
        if mib < 100 {
            return String(format: "↓ %.1fM", mib)
        }
        return String(format: "↓ %.0fM", mib)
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

    public static func formatRatio(_ ratio: Double) -> String {
        String(format: "%.2f", max(ratio, 0))
    }

    public static func formatPercent(_ progress: Double) -> String {
        let pct = min(max(progress, 0), 1) * 100.0
        if pct >= 100.0 {
            return "100%"
        }
        if pct <= 0.0 {
            return "0%"
        }
        return String(format: "%.1f%%", pct)
    }
}
