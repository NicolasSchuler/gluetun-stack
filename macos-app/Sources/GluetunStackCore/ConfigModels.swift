import Foundation

public enum DnsResolverPreset: String, CaseIterable, Identifiable, Sendable {
    case balanced = "cloudflare,quad9"
    case quad9 = "quad9"
    case privacy = "quad9,libredns"
    case cloudflare = "cloudflare"
    case cloudflareSecurity = "cloudflare security,quad9"
    case family = "cloudflare family,cleanbrowsing family"
    case custom = "custom"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .balanced: return "Cloudflare + Quad9 (Default)"
        case .quad9: return "Quad9 Only (Swiss)"
        case .privacy: return "Quad9 + LibreDNS"
        case .cloudflare: return "Cloudflare Only"
        case .cloudflareSecurity: return "Cloudflare Security + Quad9"
        case .family: return "Family Filter (Cloudflare + CleanBrowsing)"
        case .custom: return "Custom Allowlisted DoT…"
        }
    }

    public static func from(resolvers: String) -> DnsResolverPreset {
        let normalized = resolvers
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespaces).lowercased() }
            .filter { !$0.isEmpty }
            .joined(separator: ",")
        if let exact = DnsResolverPreset.allCases.first(where: { $0 != .custom && $0.rawValue == normalized }) {
            return exact
        }
        return .custom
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

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let version = try c.decode(Int.self, forKey: .schemaVersion)
        try SchemaCompatibility.validate(version, codingPath: c.codingPath)
        self.schemaVersion = version
        self.stateDir = try c.decode(String.self, forKey: .stateDir)
        self.localTz = try c.decode(String.self, forKey: .localTz)
        self.geoip = try c.decode(GeoIPStatus.self, forKey: .geoip)
        self.settings = try c.decode([String: ConfigSettingEntry].self, forKey: .settings)
    }

    public func value(for key: String, fallback: String = "") -> String {
        if let entry = settings[key] {
            return entry.value.isEmpty ? (entry.defaultValue.isEmpty ? fallback : entry.defaultValue) : entry.value
        }
        return fallback
    }

    public func rawValue(for key: String, fallback: String = "") -> String {
        settings[key]?.value ?? fallback
    }

    public func value(for key: StackConfigKey, fallback: String = "") -> String {
        value(for: key.rawValue, fallback: fallback)
    }

    public func rawValue(for key: StackConfigKey, fallback: String = "") -> String {
        rawValue(for: key.rawValue, fallback: fallback)
    }

    public func defaultValue(for key: StackConfigKey, fallback: String = "") -> String {
        settings[key.rawValue]?.defaultValue ?? fallback
    }

    public func requiresStop(for key: StackConfigKey) -> Bool {
        settings[key.rawValue]?.requiresStop ?? key.fallbackRequiresStop
    }

    public func requiresRestart(for key: StackConfigKey) -> Bool {
        settings[key.rawValue]?.requiresRestart ?? false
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
    public let schemaVersion: Int
    public let updated: [String]
    public let requiresRestart: Bool
    public let warnings: [String]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case updated
        case requiresRestart = "requires_restart"
        case warnings
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let version = try c.decodeIfPresent(Int.self, forKey: .schemaVersion) ?? 1
        try SchemaCompatibility.validate(version, codingPath: c.codingPath)
        self.schemaVersion = version
        self.updated = try c.decode([String].self, forKey: .updated)
        self.requiresRestart = try c.decode(Bool.self, forKey: .requiresRestart)
        self.warnings = try c.decodeIfPresent([String].self, forKey: .warnings) ?? []
    }

    public init(
        schemaVersion: Int = 1,
        updated: [String],
        requiresRestart: Bool,
        warnings: [String] = []
    ) {
        self.schemaVersion = schemaVersion
        self.updated = updated
        self.requiresRestart = requiresRestart
        self.warnings = warnings
    }
}

public enum StackConfigKey: String, CaseIterable, Sendable {
    case downloadsPath = "DOWNLOADS_PATH"
    case torrentWatchPath = "TORRENT_WATCH_PATH"
    case timezone = "TZ"
    case stackProfile = "STACK_PROFILE"
    case trackerMode = "TRACKER_MODE"
    case vpnProxyEnabled = "VPN_PROXY_ENABLED"
    case vpnProxyPort = "VPN_PROXY_PORT"
    case vpnSocks5Enabled = "VPN_SOCKS5_ENABLED"
    case vpnSocks5Port = "VPN_SOCKS5_PORT"
    case dnsUpstreamResolvers = "DNS_UPSTREAM_RESOLVERS"
    case dnsBlockAds = "DNS_BLOCK_ADS"
    case dnsBlockSurveillance = "DNS_BLOCK_SURVEILLANCE"
    case vpnMode = "VPN_MODE"
    case serverCountries = "SERVER_COUNTRIES"
    case serverCities = "SERVER_CITIES"
    case serverHostnames = "SERVER_HOSTNAMES"
    case wireguardMtu = "WIREGUARD_MTU"
    case completeFinderTag = "TORRENT_COMPLETE_FINDER_TAG"
    case completeWebhookEnabled = "TORRENT_COMPLETE_WEBHOOK_ENABLED"
    case completeWebhookFormat = "TORRENT_COMPLETE_WEBHOOK_FORMAT"
    case completeWebhookViaProxy = "TORRENT_COMPLETE_WEBHOOK_VIA_PROXY"
    case completeCommand = "TORRENT_COMPLETE_COMMAND"
    case completeTimeoutSeconds = "TORRENT_COMPLETE_TIMEOUT_SECONDS"
    case podmanComposeProvider = "PODMAN_COMPOSE_PROVIDER"
    case autoStartVm = "AUTO_START_VM"
    case ipCheckUrl = "IP_CHECK_URL"
    case hostIpCheckUrl = "HOST_IP_CHECK_URL"
    case listenRecheckSeconds = "LISTEN_RECHECK_SECONDS"
    case qbtUnforwardedPort = "QBT_UNFORWARDED_PORT"
    case startupTimeoutSeconds = "STARTUP_TIMEOUT_SECONDS"
    case geoipDbMaxAgeDays = "GEOIP_DB_MAX_AGE_DAYS"
    case monitorTickSeconds = "MONITOR_TICK_SECONDS"
    case monitorMinCheckIntervalSeconds = "MONITOR_MIN_CHECK_INTERVAL_SECONDS"
    case monitorUnhealthyGraceSeconds = "MONITOR_UNHEALTHY_GRACE_SECONDS"
    case monitorBackstopSeconds = "MONITOR_BACKSTOP_SECONDS"
    case monitorBackstopJitterSeconds = "MONITOR_BACKSTOP_JITTER_SECONDS"
    case monitorMaxConsecutiveUnknown = "MONITOR_MAX_CONSECUTIVE_UNKNOWN"
    case monitorAlertCommand = "MONITOR_ALERT_COMMAND"

    public var cliFlag: String {
        switch self {
        case .downloadsPath: return "--downloads"
        case .torrentWatchPath: return "--watch-path"
        case .timezone: return "--tz"
        case .stackProfile: return "--profile"
        case .trackerMode: return "--tracker-mode"
        case .vpnProxyEnabled: return "--proxy"
        case .vpnProxyPort: return "--proxy-port"
        case .vpnSocks5Enabled: return "--socks5"
        case .vpnSocks5Port: return "--socks5-port"
        case .dnsUpstreamResolvers: return "--dns-resolvers"
        case .dnsBlockAds: return "--dns-block-ads"
        case .dnsBlockSurveillance: return "--dns-block-surveillance"
        case .vpnMode: return "--vpn-mode"
        case .serverCountries: return "--countries"
        case .serverCities: return "--cities"
        case .serverHostnames: return "--hostnames"
        case .wireguardMtu: return "--wireguard-mtu"
        case .completeFinderTag: return "--complete-finder-tag"
        case .completeWebhookEnabled: return "--complete-webhook"
        case .completeWebhookFormat: return "--complete-webhook-format"
        case .completeWebhookViaProxy: return "--complete-webhook-via-proxy"
        case .completeCommand: return "--complete-command"
        case .completeTimeoutSeconds: return "--complete-timeout"
        case .podmanComposeProvider: return "--podman-compose-provider"
        case .autoStartVm: return "--auto-start-vm"
        case .ipCheckUrl: return "--ip-check-url"
        case .hostIpCheckUrl: return "--host-ip-check-url"
        case .listenRecheckSeconds: return "--listen-recheck"
        case .qbtUnforwardedPort: return "--qbt-unforwarded-port"
        case .startupTimeoutSeconds: return "--startup-timeout"
        case .geoipDbMaxAgeDays: return "--geoip-max-age"
        case .monitorTickSeconds: return "--monitor-tick"
        case .monitorMinCheckIntervalSeconds: return "--monitor-min-check-interval"
        case .monitorUnhealthyGraceSeconds: return "--monitor-unhealthy-grace"
        case .monitorBackstopSeconds: return "--monitor-backstop"
        case .monitorBackstopJitterSeconds: return "--monitor-backstop-jitter"
        case .monitorMaxConsecutiveUnknown: return "--monitor-max-consecutive-unknown"
        case .monitorAlertCommand: return "--monitor-alert-command"
        }
    }

    public var fallbackRequiresStop: Bool {
        switch self {
        case .downloadsPath, .torrentWatchPath, .stackProfile, .trackerMode,
             .vpnProxyEnabled, .vpnProxyPort, .vpnSocks5Enabled, .vpnSocks5Port,
             .dnsUpstreamResolvers, .dnsBlockAds, .dnsBlockSurveillance,
             .podmanComposeProvider:
            return true
        default:
            return false
        }
    }

    public static let advancedResetKeys: [StackConfigKey] = [
        .ipCheckUrl,
        .hostIpCheckUrl,
        .listenRecheckSeconds,
        .qbtUnforwardedPort,
        .startupTimeoutSeconds,
        .geoipDbMaxAgeDays,
        .monitorTickSeconds,
        .monitorMinCheckIntervalSeconds,
        .monitorUnhealthyGraceSeconds,
        .monitorBackstopSeconds,
        .monitorBackstopJitterSeconds,
        .monitorMaxConsecutiveUnknown,
        .monitorAlertCommand,
    ]
}

/// Typed configuration mutation payload so `GluetunStackUI` never constructs raw
/// CLI flag arrays or embeds `.env` key literals.
public struct StackConfigUpdate: Equatable, Sendable {
    public var values: [(key: StackConfigKey, value: String)]

    public init(_ values: [(StackConfigKey, String)] = []) {
        self.values = values.map { (key: $0.0, value: $0.1) }
    }

    public mutating func set(_ key: StackConfigKey, _ value: String) {
        values.append((key: key, value: value))
    }

    public mutating func setOnOff(_ key: StackConfigKey, _ enabled: Bool) {
        values.append((key: key, value: enabled ? "on" : "off"))
    }

    public var isEmpty: Bool {
        values.isEmpty
    }

    public func cliArguments() -> [String] {
        var args: [String] = []
        args.reserveCapacity(values.count * 2)
        for pair in values {
            args.append(pair.key.cliFlag)
            args.append(pair.value)
        }
        return args
    }

    public static func == (lhs: StackConfigUpdate, rhs: StackConfigUpdate) -> Bool {
        guard lhs.values.count == rhs.values.count else { return false }
        for (l, r) in zip(lhs.values, rhs.values) {
            if l.key != r.key || l.value != r.value { return false }
        }
        return true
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

    public var shortTitle: String {
        switch self {
        case .portForwarding: return "Port Forwarding"
        case .portForwardingOff: return "Standard"
        case .secureCore: return "Secure Core"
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
