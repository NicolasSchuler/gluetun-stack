import Foundation

public enum StackState: String, Codable, Equatable, Sendable {
    case stopped
    case starting
    case running
    case runningUnmonitored = "running_unmonitored"
    case notReady = "not_ready"
    case degraded
    case stopping
    case leak
    case unknown

    public var isActiveOrTransitioning: Bool {
        switch self {
        case .starting, .running, .runningUnmonitored, .notReady, .degraded, .stopping:
            return true
        case .stopped, .leak, .unknown:
            return false
        }
    }
}

public struct ConfiguredFlags: Codable, Equatable, Sendable {
    public let env: Bool
    public let wireguardKey: Bool
    public let runtimeSaved: Bool
    public let qbtPasswordSet: Bool

    enum CodingKeys: String, CodingKey {
        case env
        case wireguardKey = "wireguard_key"
        case runtimeSaved = "runtime_saved"
        case qbtPasswordSet = "qbt_password_set"
    }

    public var isReadyForDashboard: Bool {
        env && wireguardKey
    }

    public init(env: Bool, wireguardKey: Bool, runtimeSaved: Bool, qbtPasswordSet: Bool) {
        self.env = env
        self.wireguardKey = wireguardKey
        self.runtimeSaved = runtimeSaved
        self.qbtPasswordSet = qbtPasswordSet
    }
}

public struct LifecycleLockInfo: Codable, Equatable, Sendable {
    public let active: Bool

    public init(active: Bool) {
        self.active = active
    }
}

public struct MonitorInfo: Codable, Equatable, Sendable {
    public let running: Bool
    public let pid: Int?
    public let ready: Bool
    public let lastCheckAt: String?
    public let lastExitCode: Int?

    enum CodingKeys: String, CodingKey {
        case running
        case pid
        case ready
        case lastCheckAt = "last_check_at"
        case lastExitCode = "last_exit_code"
    }

    public init(
        running: Bool,
        pid: Int? = nil,
        ready: Bool = false,
        lastCheckAt: String? = nil,
        lastExitCode: Int? = nil
    ) {
        self.running = running
        self.pid = pid
        self.ready = ready
        self.lastCheckAt = lastCheckAt
        self.lastExitCode = lastExitCode
    }
}

public struct RuntimeInfo: Codable, Equatable, Sendable {
    public let engine: String?
    public let name: String?
    public let available: Bool?
    public let runningContainerCount: Int?

    enum CodingKeys: String, CodingKey {
        case engine
        case name
        case available
        case runningContainerCount = "running_container_count"
    }

    public init(
        engine: String? = nil,
        name: String? = nil,
        available: Bool? = nil,
        runningContainerCount: Int? = nil
    ) {
        self.engine = engine
        self.name = name
        self.available = available
        self.runningContainerCount = runningContainerCount
    }

    public var displayName: String {
        guard let engine, let name else { return "Not selected" }
        switch (engine, name) {
        case ("docker", "desktop-linux"):
            return "Docker Desktop"
        case ("docker", "colima"):
            return "Colima (Docker)"
        case ("podman", _):
            return "Rootless Podman (\(name))"
        default:
            return "\(engine.capitalized) (\(name))"
        }
    }
}

public struct StackConfigSummary: Codable, Equatable, Sendable {
    public let downloadsPath: String?
    public let tz: String?
    public let vpnMode: String?
    public let serverCountries: String?
    public let qbtUnforwardedPort: String?

    enum CodingKeys: String, CodingKey {
        case downloadsPath = "downloads_path"
        case tz
        case vpnMode = "vpn_mode"
        case serverCountries = "server_countries"
        case qbtUnforwardedPort = "qbt_unforwarded_port"
    }

    public init(
        downloadsPath: String? = nil,
        tz: String? = nil,
        vpnMode: String? = nil,
        serverCountries: String? = nil,
        qbtUnforwardedPort: String? = nil
    ) {
        self.downloadsPath = downloadsPath
        self.tz = tz
        self.vpnMode = vpnMode
        self.serverCountries = serverCountries
        self.qbtUnforwardedPort = qbtUnforwardedPort
    }
}

public struct VpnInfo: Codable, Equatable, Sendable {
    public let mode: String?
    public let exitIp: String?
    public let country: String?
    public let city: String?
    public let forwardedPort: Int?

    enum CodingKeys: String, CodingKey {
        case mode
        case exitIp = "exit_ip"
        case country
        case city
        case forwardedPort = "forwarded_port"
    }

    public init(
        mode: String? = nil,
        exitIp: String? = nil,
        country: String? = nil,
        city: String? = nil,
        forwardedPort: Int? = nil
    ) {
        self.mode = mode
        self.exitIp = exitIp
        self.country = country
        self.city = city
        self.forwardedPort = forwardedPort
    }

    public var locationLabel: String? {
        let parts = [city, country].compactMap { value -> String? in
            guard let value, !value.isEmpty else { return nil }
            return value
        }
        return parts.isEmpty ? nil : parts.joined(separator: ", ")
    }
}

public struct WebUIInfo: Codable, Equatable, Sendable {
    public let url: String
    public let username: String
    public let reachable: Bool?
    public let passwordConfigured: Bool

    enum CodingKeys: String, CodingKey {
        case url
        case username
        case reachable
        case passwordConfigured = "password_configured"
    }

    public init(
        url: String = "http://127.0.0.1:8080",
        username: String = "admin",
        reachable: Bool? = nil,
        passwordConfigured: Bool = false
    ) {
        self.url = url
        self.username = username
        self.reachable = reachable
        self.passwordConfigured = passwordConfigured
    }
}

public struct AlertRecord: Codable, Equatable, Sendable {
    public let id: Int
    public let timestamp: String
    public let severity: String
    public let message: String

    public init(id: Int, timestamp: String, severity: String, message: String) {
        self.id = id
        self.timestamp = timestamp
        self.severity = severity
        self.message = message
    }
}

public struct StackStatus: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let codeDir: String
    public let stateDir: String
    public let codeVersion: String
    public let monitorCodeVersion: String?
    public let state: StackState
    public let configured: ConfiguredFlags
    public let lifecycleLock: LifecycleLockInfo
    public let monitor: MonitorInfo
    public let runtime: RuntimeInfo
    public let config: StackConfigSummary
    public let vpn: VpnInfo
    public let webui: WebUIInfo
    public let lastAlert: AlertRecord?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case codeDir = "code_dir"
        case stateDir = "state_dir"
        case codeVersion = "code_version"
        case monitorCodeVersion = "monitor_code_version"
        case state
        case configured
        case lifecycleLock = "lifecycle_lock"
        case monitor
        case runtime
        case config
        case vpn
        case webui
        case lastAlert = "last_alert"
    }

    public var hasVersionSkew: Bool {
        guard monitor.running, let monitorCodeVersion, !monitorCodeVersion.isEmpty else {
            return false
        }
        return monitorCodeVersion != codeVersion
    }

    public init(
        schemaVersion: Int = 1,
        codeDir: String = "",
        stateDir: String = "",
        codeVersion: String = "1.0.0",
        monitorCodeVersion: String? = nil,
        state: StackState = .stopped,
        configured: ConfiguredFlags = ConfiguredFlags(
            env: false, wireguardKey: false, runtimeSaved: false, qbtPasswordSet: false
        ),
        lifecycleLock: LifecycleLockInfo = LifecycleLockInfo(active: false),
        monitor: MonitorInfo = MonitorInfo(running: false),
        runtime: RuntimeInfo = RuntimeInfo(),
        config: StackConfigSummary = StackConfigSummary(),
        vpn: VpnInfo = VpnInfo(),
        webui: WebUIInfo = WebUIInfo(),
        lastAlert: AlertRecord? = nil
    ) {
        self.schemaVersion = schemaVersion
        self.codeDir = codeDir
        self.stateDir = stateDir
        self.codeVersion = codeVersion
        self.monitorCodeVersion = monitorCodeVersion
        self.state = state
        self.configured = configured
        self.lifecycleLock = lifecycleLock
        self.monitor = monitor
        self.runtime = runtime
        self.config = config
        self.vpn = vpn
        self.webui = webui
        self.lastAlert = lastAlert
    }
}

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

    public init(schemaVersion: Int = 1, runtimes: [DetectedRuntime]) {
        self.schemaVersion = schemaVersion
        self.runtimes = runtimes
    }
}

public struct ConfigSettingEntry: Codable, Equatable, Sendable {
    public let value: String
    public let defaultValue: String
    public let source: String
    public let requiresStop: Bool
    public let requiresRestart: Bool

    enum CodingKeys: String, CodingKey {
        case value
        case defaultValue = "default"
        case source
        case requiresStop = "requires_stop"
        case requiresRestart = "requires_restart"
    }

    public init(
        value: String,
        defaultValue: String,
        source: String = "default",
        requiresStop: Bool = false,
        requiresRestart: Bool = false
    ) {
        self.value = value
        self.defaultValue = defaultValue
        self.source = source
        self.requiresStop = requiresStop
        self.requiresRestart = requiresRestart
    }
}

public struct GeoIPStatus: Codable, Equatable, Sendable {
    public let exists: Bool
    public let ageDays: Int?
    public let fresh: Bool

    enum CodingKeys: String, CodingKey {
        case exists
        case ageDays = "age_days"
        case fresh
    }

    public init(exists: Bool, ageDays: Int? = nil, fresh: Bool = false) {
        self.exists = exists
        self.ageDays = ageDays
        self.fresh = fresh
    }
}

public struct ConfigSnapshot: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let stateDir: String
    public let localTz: String
    public let geoip: GeoIPStatus
    public let settings: [String: ConfigSettingEntry]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case stateDir = "state_dir"
        case localTz = "local_tz"
        case geoip
        case settings
    }

    public func value(for key: String, fallback: String = "") -> String {
        settings[key]?.value ?? fallback
    }

    public init(
        schemaVersion: Int = 1,
        stateDir: String = "",
        localTz: String = "Europe/Berlin",
        geoip: GeoIPStatus = GeoIPStatus(exists: false),
        settings: [String: ConfigSettingEntry] = [:]
    ) {
        self.schemaVersion = schemaVersion
        self.stateDir = stateDir
        self.localTz = localTz
        self.geoip = geoip
        self.settings = settings
    }
}

public struct ConfigSetResult: Codable, Equatable, Sendable {
    public let updated: [String]
    public let requiresRestart: Bool
    public let warnings: [String]

    enum CodingKeys: String, CodingKey {
        case updated
        case requiresRestart = "requires_restart"
        case warnings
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
        smartRoutingVia: String? = nil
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

public struct LaunchdStatus: Codable, Equatable, Sendable {
    public let label: String
    public let plistPath: String
    public let installed: Bool
    public let loaded: Bool

    enum CodingKeys: String, CodingKey {
        case label
        case plistPath = "plist_path"
        case installed
        case loaded
    }

    public init(label: String, plistPath: String, installed: Bool, loaded: Bool) {
        self.label = label
        self.plistPath = plistPath
        self.installed = installed
        self.loaded = loaded
    }
}

public struct UpdateRelease: Equatable, Sendable {
    public let version: String
    public let releaseURL: URL
    public let publishedAt: String?

    public init(version: String, releaseURL: URL, publishedAt: String? = nil) {
        self.version = version
        self.releaseURL = releaseURL
        self.publishedAt = publishedAt
    }
}

public enum MenuBarIconStyle: String, CaseIterable, Identifiable, Equatable, Sendable {
    case monochrome
    case colorized

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .monochrome: return "Monochrome"
        case .colorized: return "Colorized"
        }
    }
}

public enum VpnModeOption: String, CaseIterable, Identifiable, Sendable {
    case portForwarding = "port-forwarding"
    case portForwardingOff = "port-forwarding-off"
    case secureCore = "secure-core"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .portForwarding: return "Port Forwarding (Recommended)"
        case .portForwardingOff: return "Standard (No Port Forwarding)"
        case .secureCore: return "Secure Core (Multi-Hop)"
        }
    }

    public var subtitle: String {
        switch self {
        case .portForwarding:
            return "Best peer connectivity. Requires NAT-PMP enabled in your Proton WireGuard config."
        case .portForwardingOff:
            return "Standard WireGuard tunnel without NAT-PMP port forwarding."
        case .secureCore:
            return "Routes traffic through a hardened entry country first. Port forwarding is off."
        }
    }
}
