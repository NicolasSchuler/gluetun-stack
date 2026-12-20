import Foundation

public struct DetectedRuntime: Codable, Identifiable, Equatable, Sendable {
    public let engine: String
    public let name: String
    public let label: String
    public let endpoint: String?
    public let installed: Bool
    public let running: Bool
    public let saved: Bool

    public var id: String { "\(engine):\(name)" }

    public var cliFlags: [String] {
        if engine == "docker" {
            return ["--runtime", "docker", "--context", name]
        }
        return ["--runtime", "podman", "--connection", name]
    }

    public init(
        engine: String,
        name: String,
        label: String,
        endpoint: String? = nil,
        installed: Bool,
        running: Bool,
        saved: Bool = false
    ) {
        self.engine = engine
        self.name = name
        self.label = label
        self.endpoint = endpoint
        self.installed = installed
        self.running = running
        self.saved = saved
    }
}

public struct RuntimeListResponse: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let runtimes: [DetectedRuntime]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case runtimes
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let version = try c.decode(Int.self, forKey: .schemaVersion)
        try SchemaCompatibility.validate(version, codingPath: c.codingPath)
        self.schemaVersion = version
        self.runtimes = try c.decode([DetectedRuntime].self, forKey: .runtimes)
    }

    public init(schemaVersion: Int = 1, runtimes: [DetectedRuntime]) {
        self.schemaVersion = schemaVersion
        self.runtimes = runtimes
    }
}

public struct CountryCityEntry: Codable, Identifiable, Equatable, Sendable {
    public let name: String
    public let serverCount: Int
    public let hostnames: [String]

    public var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name
        case serverCount = "server_count"
        case hostnames
    }

    public init(name: String, serverCount: Int = 0, hostnames: [String] = []) {
        self.name = name
        self.serverCount = serverCount
        self.hostnames = hostnames
    }
}

public struct CountryEntry: Codable, Identifiable, Equatable, Sendable {
    public let name: String
    public let compatible: Bool
    public let selected: Bool
    public let recommended: Bool
    public let serverCount: Int?
    public let privacyRank: Int?
    public let privacyScore: Int?
    public let privacyTier: String?
    public let intelligenceSharing: String?
    public let routing: String?
    public let smartRoutingVia: String?
    public let cities: [CountryCityEntry]?

    public var id: String { name }
    public var isMixedRouting: Bool { routing == "mixed" }

    enum CodingKeys: String, CodingKey {
        case name
        case compatible
        case selected
        case recommended
        case serverCount = "server_count"
        case privacyRank = "privacy_rank"
        case privacyScore = "privacy_score"
        case privacyTier = "privacy_tier"
        case intelligenceSharing = "intelligence_sharing"
        case routing
        case smartRoutingVia = "smart_routing_via"
        case cities
    }

    public init(
        name: String,
        compatible: Bool = true,
        selected: Bool = false,
        recommended: Bool = false,
        serverCount: Int? = nil,
        privacyRank: Int? = nil,
        privacyScore: Int? = nil,
        privacyTier: String? = nil,
        intelligenceSharing: String? = nil,
        routing: String? = nil,
        smartRoutingVia: String? = nil,
        cities: [CountryCityEntry]? = nil
    ) {
        self.name = name
        self.compatible = compatible
        self.selected = selected
        self.recommended = recommended
        self.serverCount = serverCount
        self.privacyRank = privacyRank
        self.privacyScore = privacyScore
        self.privacyTier = privacyTier
        self.intelligenceSharing = intelligenceSharing
        self.routing = routing
        self.smartRoutingVia = smartRoutingVia
        self.cities = cities
    }
}

public struct CountryCatalogResponse: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let mode: String
    public let catalogAvailable: Bool
    public let catalogTimestamp: Int?
    public let selected: [String]
    public let incompatibleSelected: [String]
    public let smartRoutingSelected: [String]?
    public let defaults: [String]
    public let countries: [CountryEntry]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case mode
        case catalogAvailable = "catalog_available"
        case catalogTimestamp = "catalog_timestamp"
        case selected
        case incompatibleSelected = "incompatible_selected"
        case smartRoutingSelected = "smart_routing_selected"
        case defaults
        case countries
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let version = try c.decode(Int.self, forKey: .schemaVersion)
        try SchemaCompatibility.validate(version, codingPath: c.codingPath)
        self.schemaVersion = version
        self.mode = try c.decode(String.self, forKey: .mode)
        self.catalogAvailable = try c.decode(Bool.self, forKey: .catalogAvailable)
        self.catalogTimestamp = try c.decodeIfPresent(Int.self, forKey: .catalogTimestamp)
        self.selected = try c.decode([String].self, forKey: .selected)
        self.incompatibleSelected = try c.decode([String].self, forKey: .incompatibleSelected)
        self.smartRoutingSelected = try c.decodeIfPresent([String].self, forKey: .smartRoutingSelected)
        self.defaults = try c.decode([String].self, forKey: .defaults)
        self.countries = try c.decode([CountryEntry].self, forKey: .countries)
    }

    public init(
        schemaVersion: Int = 1,
        mode: String = "port-forwarding",
        catalogAvailable: Bool = false,
        catalogTimestamp: Int? = nil,
        selected: [String] = [],
        incompatibleSelected: [String] = [],
        smartRoutingSelected: [String]? = nil,
        defaults: [String] = [],
        countries: [CountryEntry] = []
    ) {
        self.schemaVersion = schemaVersion
        self.mode = mode
        self.catalogAvailable = catalogAvailable
        self.catalogTimestamp = catalogTimestamp
        self.selected = selected
        self.incompatibleSelected = incompatibleSelected
        self.smartRoutingSelected = smartRoutingSelected
        self.defaults = defaults
        self.countries = countries
    }
}

public struct ImageUpgradeEntry: Codable, Equatable, Sendable {
    public let image: String
    public let services: [String]
    public let beforeId: String?
    public let beforeDigest: String?
    public let afterId: String?
    public let afterDigest: String?
    public let changed: Bool

    enum CodingKeys: String, CodingKey {
        case image
        case services
        case beforeId = "before_id"
        case beforeDigest = "before_digest"
        case afterId = "after_id"
        case afterDigest = "after_digest"
        case changed
    }

    public init(
        image: String,
        services: [String],
        beforeId: String? = nil,
        beforeDigest: String? = nil,
        afterId: String? = nil,
        afterDigest: String? = nil,
        changed: Bool
    ) {
        self.image = image
        self.services = services
        self.beforeId = beforeId
        self.beforeDigest = beforeDigest
        self.afterId = afterId
        self.afterDigest = afterDigest
        self.changed = changed
    }
}

public struct ImageUpgradeRollback: Codable, Equatable, Sendable {
    public let attempted: Bool
    public let tagsRestored: Bool
    public let configRestored: Bool?
    public let verifiedRunning: Bool

    enum CodingKeys: String, CodingKey {
        case attempted
        case tagsRestored = "tags_restored"
        case configRestored = "config_restored"
        case verifiedRunning = "verified_running"
    }

    public init(
        attempted: Bool,
        tagsRestored: Bool,
        configRestored: Bool? = nil,
        verifiedRunning: Bool
    ) {
        self.attempted = attempted
        self.tagsRestored = tagsRestored
        self.configRestored = configRestored
        self.verifiedRunning = verifiedRunning
    }
}

public struct ImageUpgradeFailure: Codable, Equatable, Sendable {
    public let stage: String
    public let category: String
    public let summary: String
    public let hint: String?
    public let matchedLines: [String]

    enum CodingKeys: String, CodingKey {
        case stage
        case category
        case summary
        case hint
        case matchedLines = "matched_lines"
    }

    public init(
        stage: String,
        category: String,
        summary: String,
        hint: String? = nil,
        matchedLines: [String] = []
    ) {
        self.stage = stage
        self.category = category
        self.summary = summary
        self.hint = hint
        self.matchedLines = matchedLines
    }
}

public struct ImageUpgradeResult: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let status: String
    public let wasRunning: Bool
    public let pullOnly: Bool
    public let profile: String?
    public let images: [ImageUpgradeEntry]
    public let rollback: ImageUpgradeRollback
    public let failure: ImageUpgradeFailure?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case status
        case wasRunning = "was_running"
        case pullOnly = "pull_only"
        case profile
        case images
        case rollback
        case failure
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let version = try c.decodeIfPresent(Int.self, forKey: .schemaVersion) ?? 1
        try SchemaCompatibility.validate(version, codingPath: c.codingPath)
        self.schemaVersion = version
        self.status = try c.decode(String.self, forKey: .status)
        self.wasRunning = try c.decode(Bool.self, forKey: .wasRunning)
        self.pullOnly = try c.decode(Bool.self, forKey: .pullOnly)
        self.profile = try c.decodeIfPresent(String.self, forKey: .profile)
        self.images = try c.decodeIfPresent([ImageUpgradeEntry].self, forKey: .images) ?? []
        self.rollback = try c.decode(ImageUpgradeRollback.self, forKey: .rollback)
        self.failure = try c.decodeIfPresent(ImageUpgradeFailure.self, forKey: .failure)
    }

    public init(
        schemaVersion: Int = 1,
        status: String,
        wasRunning: Bool,
        pullOnly: Bool,
        profile: String? = nil,
        images: [ImageUpgradeEntry] = [],
        rollback: ImageUpgradeRollback,
        failure: ImageUpgradeFailure? = nil
    ) {
        self.schemaVersion = schemaVersion
        self.status = status
        self.wasRunning = wasRunning
        self.pullOnly = pullOnly
        self.profile = profile
        self.images = images
        self.rollback = rollback
        self.failure = failure
    }
}

public struct ReconnectResult: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let status: String
    public let previousExitIp: String?
    public let exitIp: String?
    public let ipChanged: Bool?
    public let mode: String?
    public let countries: [String]
    public let previousMode: String?
    public let previousCountries: [String]
    public let trackerMode: String?
    public let previousTrackerMode: String?
    public let warnings: [String]
    public let configChanged: Bool
    public let revertedConfig: Bool
    public let cancelled: Bool
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case status
        case previousExitIp = "previous_exit_ip"
        case exitIp = "exit_ip"
        case ipChanged = "ip_changed"
        case mode
        case countries
        case previousMode = "previous_mode"
        case previousCountries = "previous_countries"
        case trackerMode = "tracker_mode"
        case previousTrackerMode = "previous_tracker_mode"
        case warnings
        case configChanged = "config_changed"
        case revertedConfig = "reverted_config"
        case cancelled
        case error
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let version = try container.decodeIfPresent(Int.self, forKey: .schemaVersion) ?? 1
        try SchemaCompatibility.validate(version, codingPath: container.codingPath)
        self.schemaVersion = version
        self.status = try container.decode(String.self, forKey: .status)
        self.previousExitIp = try container.decodeIfPresent(String.self, forKey: .previousExitIp)
        self.exitIp = try container.decodeIfPresent(String.self, forKey: .exitIp)
        self.ipChanged = try container.decodeIfPresent(Bool.self, forKey: .ipChanged)
        self.mode = try container.decodeIfPresent(String.self, forKey: .mode)
        self.countries = try container.decodeIfPresent([String].self, forKey: .countries) ?? []
        self.previousMode = try container.decodeIfPresent(String.self, forKey: .previousMode)
        self.previousCountries = try container.decodeIfPresent([String].self, forKey: .previousCountries) ?? []
        self.trackerMode = try container.decodeIfPresent(String.self, forKey: .trackerMode)
        self.previousTrackerMode = try container.decodeIfPresent(String.self, forKey: .previousTrackerMode)
        self.warnings = try container.decodeIfPresent([String].self, forKey: .warnings) ?? []
        self.configChanged = try container.decodeIfPresent(Bool.self, forKey: .configChanged) ?? false
        self.revertedConfig = try container.decodeIfPresent(Bool.self, forKey: .revertedConfig) ?? false
        self.cancelled = try container.decodeIfPresent(Bool.self, forKey: .cancelled) ?? false
        self.error = try container.decodeIfPresent(String.self, forKey: .error)
    }

    public init(
        schemaVersion: Int = 1,
        status: String,
        previousExitIp: String? = nil,
        exitIp: String? = nil,
        ipChanged: Bool? = nil,
        mode: String? = nil,
        countries: [String] = [],
        previousMode: String? = nil,
        previousCountries: [String] = [],
        trackerMode: String? = nil,
        previousTrackerMode: String? = nil,
        warnings: [String] = [],
        configChanged: Bool = false,
        revertedConfig: Bool = false,
        cancelled: Bool = false,
        error: String? = nil
    ) {
        self.schemaVersion = schemaVersion
        self.status = status
        self.previousExitIp = previousExitIp
        self.exitIp = exitIp
        self.ipChanged = ipChanged
        self.mode = mode
        self.countries = countries
        self.previousMode = previousMode
        self.previousCountries = previousCountries
        self.trackerMode = trackerMode
        self.previousTrackerMode = previousTrackerMode
        self.warnings = warnings
        self.configChanged = configChanged
        self.revertedConfig = revertedConfig
        self.cancelled = cancelled
        self.error = error
    }
}
