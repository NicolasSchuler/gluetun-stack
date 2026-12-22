import Foundation

public enum SchemaCompatibility {
    public static let supportedVersion = 1

    public static func validate(_ version: Int, codingPath: [CodingKey] = []) throws {
        guard version == supportedVersion else {
            throw DecodingError.dataCorrupted(
                DecodingError.Context(
                    codingPath: codingPath,
                    debugDescription: "Unsupported gluetun-stack CLI schema_version \(version); expected \(supportedVersion)."
                )
            )
        }
    }
}

public enum StackState: String, Codable, Equatable, Sendable {
    case stopped
    case starting
    case running
    case runningUnmonitored = "running_unmonitored"
    case notReady = "not_ready"
    case degraded
    case leak
    case unknown

    public var isActiveOrTransitioning: Bool {
        switch self {
        case .starting, .running, .runningUnmonitored, .notReady, .degraded:
            return true
        case .stopped, .leak, .unknown:
            return false
        }
    }

    /// A state this version doesn't know decodes as `.unknown`. Rejecting the whole
    /// status instead would hide a newer CLI's report, including a leak alert.
    public init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        self = StackState(rawValue: rawValue) ?? .unknown
    }
}

/// How far `AppController.status` can be trusted right now.
public enum StatusFreshness: Equatable, Sendable {
    /// Nothing has been read since launch; `status` still holds placeholders.
    case loading
    /// The first read failed, so the app knows nothing about the stack.
    case unavailable
    /// The latest read failed; `status` is the last one that succeeded.
    case stale
    case current

    /// Whether `AppController.status` describes the stack at all.
    public var hasStatus: Bool {
        switch self {
        case .loading, .unavailable: return false
        case .stale, .current: return true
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
        case ("podman", "podman-machine-default"):
            return "Rootless Podman"
        case ("podman", _):
            return "Rootless Podman (\(name))"
        default:
            return "\(engine.capitalized) (\(name))"
        }
    }

    public var supportsAutoWake: Bool {
        guard let engine, let name else { return false }
        if engine == "podman" { return true }
        if engine == "docker" {
            return name == "desktop-linux" || name == "colima" || name.hasPrefix("colima-")
        }
        return false
    }
}

public enum StackProfile: String, Codable, CaseIterable, Identifiable, Equatable, Sendable {
    case full
    case vpnOnly = "vpn-only"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .full: return "Full (qBittorrent + VPN)"
        case .vpnOnly: return "VPN Only (Shared Proxy)"
        }
    }

    public var shortTitle: String {
        switch self {
        case .full: return "Full"
        case .vpnOnly: return "VPN Only"
        }
    }
}

public enum TrackerMode: String, Codable, CaseIterable, Identifiable, Equatable, Sendable {
    case publicTrackers = "public"
    case privateTrackers = "private"

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .publicTrackers: return "Public Trackers"
        case .privateTrackers: return "Private Trackers"
        }
    }

    public var shortTitle: String {
        switch self {
        case .publicTrackers: return "Public"
        case .privateTrackers: return "Private"
        }
    }

    public var enforcedSummary: String {
        switch self {
        case .publicTrackers:
            return "Tracker sync on · DHT/PeX on · LSD off · Anonymous Mode on · Encryption required (1)"
        case .privateTrackers:
            return "Tracker sync off · DHT/PeX/LSD off · Anonymous Mode off · Encryption allowed (0 or 1)"
        }
    }
}

public struct ProxyTelemetry: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let startedAt: String?
    public let uptimeSeconds: Int
    public let activeConnections: Int
    public let activeHttpConnections: Int
    public let activeSocks5Connections: Int
    public let totalConnections: Int
    public let totalHttpConnections: Int
    public let totalSocks5Connections: Int
    public let bytesSent: Int64
    public let bytesReceived: Int64
    public let ssrfBlocked: Int
    public let authFailures: Int
    public let upstreamErrors: Int
    public let socks5Enabled: Bool

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case startedAt = "started_at"
        case uptimeSeconds = "uptime_seconds"
        case activeConnections = "active_connections"
        case activeHttpConnections = "active_http_connections"
        case activeSocks5Connections = "active_socks5_connections"
        case totalConnections = "total_connections"
        case totalHttpConnections = "total_http_connections"
        case totalSocks5Connections = "total_socks5_connections"
        case bytesSent = "bytes_sent"
        case bytesReceived = "bytes_received"
        case ssrfBlocked = "ssrf_blocked"
        case authFailures = "auth_failures"
        case upstreamErrors = "upstream_errors"
        case socks5Enabled = "socks5_enabled"
    }
}

public struct ProxyInfo: Codable, Equatable, Sendable {
    public let enabled: Bool
    public let port: Int
    public let urlRedacted: String
    public let socks5Enabled: Bool
    public let socks5Port: Int
    public let socks5UrlRedacted: String
    public let clientsNetwork: String
    public let reachable: Bool
    public let socks5Reachable: Bool
    public let credentialsConfigured: Bool
    public let telemetry: ProxyTelemetry?

    enum CodingKeys: String, CodingKey {
        case enabled
        case port
        case urlRedacted = "url_redacted"
        case socks5Enabled = "socks5_enabled"
        case socks5Port = "socks5_port"
        case socks5UrlRedacted = "socks5_url_redacted"
        case clientsNetwork = "clients_network"
        case reachable
        case socks5Reachable = "socks5_reachable"
        case credentialsConfigured = "credentials_configured"
        case telemetry
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.enabled = try c.decodeIfPresent(Bool.self, forKey: .enabled) ?? false
        self.port = try c.decodeIfPresent(Int.self, forKey: .port) ?? 8888
        self.urlRedacted = try c.decodeIfPresent(String.self, forKey: .urlRedacted)
            ?? "http://127.0.0.1:\(self.port)"
        self.socks5Enabled = try c.decodeIfPresent(Bool.self, forKey: .socks5Enabled) ?? false
        self.socks5Port = try c.decodeIfPresent(Int.self, forKey: .socks5Port) ?? 1080
        self.socks5UrlRedacted = try c.decodeIfPresent(String.self, forKey: .socks5UrlRedacted)
            ?? "socks5h://127.0.0.1:\(self.socks5Port)"
        self.clientsNetwork = try c.decodeIfPresent(String.self, forKey: .clientsNetwork)
            ?? "gluetun-vpn-clients"
        self.reachable = try c.decodeIfPresent(Bool.self, forKey: .reachable) ?? false
        self.socks5Reachable = try c.decodeIfPresent(Bool.self, forKey: .socks5Reachable) ?? false
        self.credentialsConfigured = try c.decodeIfPresent(Bool.self, forKey: .credentialsConfigured) ?? false
        self.telemetry = try c.decodeIfPresent(ProxyTelemetry.self, forKey: .telemetry)
    }

    public init(
        enabled: Bool = false,
        port: Int = 8888,
        urlRedacted: String = "http://127.0.0.1:8888",
        socks5Enabled: Bool = false,
        socks5Port: Int = 1080,
        socks5UrlRedacted: String = "socks5h://127.0.0.1:1080",
        clientsNetwork: String = "gluetun-vpn-clients",
        reachable: Bool = false,
        socks5Reachable: Bool = false,
        credentialsConfigured: Bool = false,
        telemetry: ProxyTelemetry? = nil
    ) {
        self.enabled = enabled
        self.port = port
        self.urlRedacted = urlRedacted
        self.socks5Enabled = socks5Enabled
        self.socks5Port = socks5Port
        self.socks5UrlRedacted = socks5UrlRedacted
        self.clientsNetwork = clientsNetwork
        self.reachable = reachable
        self.socks5Reachable = socks5Reachable
        self.credentialsConfigured = credentialsConfigured
        self.telemetry = telemetry
    }
}

public struct CompletionHooksSummary: Codable, Equatable, Sendable {
    public let anyEnabled: Bool
    public let finderTag: String
    public let webhookEnabled: Bool
    public let webhookFormat: String
    public let webhookUrlConfigured: Bool
    public let webhookViaProxy: Bool
    public let commandConfigured: Bool
    public let timeoutSeconds: Int

    enum CodingKeys: String, CodingKey {
        case anyEnabled = "any_enabled"
        case finderTag = "finder_tag"
        case webhookEnabled = "webhook_enabled"
        case webhookFormat = "webhook_format"
        case webhookUrlConfigured = "webhook_url_configured"
        case webhookViaProxy = "webhook_via_proxy"
        case commandConfigured = "command_configured"
        case timeoutSeconds = "timeout_seconds"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.anyEnabled = try c.decodeIfPresent(Bool.self, forKey: .anyEnabled) ?? false
        self.finderTag = try c.decodeIfPresent(String.self, forKey: .finderTag) ?? ""
        self.webhookEnabled = try c.decodeIfPresent(Bool.self, forKey: .webhookEnabled) ?? false
        self.webhookFormat = try c.decodeIfPresent(String.self, forKey: .webhookFormat) ?? "generic"
        self.webhookUrlConfigured = try c.decodeIfPresent(Bool.self, forKey: .webhookUrlConfigured) ?? false
        self.webhookViaProxy = try c.decodeIfPresent(Bool.self, forKey: .webhookViaProxy) ?? false
        self.commandConfigured = try c.decodeIfPresent(Bool.self, forKey: .commandConfigured) ?? false
        self.timeoutSeconds = try c.decodeIfPresent(Int.self, forKey: .timeoutSeconds) ?? 30
    }

    public init(
        anyEnabled: Bool = false,
        finderTag: String = "",
        webhookEnabled: Bool = false,
        webhookFormat: String = "generic",
        webhookUrlConfigured: Bool = false,
        webhookViaProxy: Bool = false,
        commandConfigured: Bool = false,
        timeoutSeconds: Int = 30
    ) {
        self.anyEnabled = anyEnabled
        self.finderTag = finderTag
        self.webhookEnabled = webhookEnabled
        self.webhookFormat = webhookFormat
        self.webhookUrlConfigured = webhookUrlConfigured
        self.webhookViaProxy = webhookViaProxy
        self.commandConfigured = commandConfigured
        self.timeoutSeconds = timeoutSeconds
    }
}

public struct WireGuardPreflightMetadata: Codable, Equatable, Sendable {
    public let isProtonConf: Bool
    public let natPmp: Bool?
    public let moderateNat: Bool?
    public let netshield: Int?
    public let vpnAccelerator: Bool?
    public let bouncing: Int?

    enum CodingKeys: String, CodingKey {
        case isProtonConf = "is_proton_conf"
        case natPmp = "nat_pmp"
        case moderateNat = "moderate_nat"
        case netshield
        case vpnAccelerator = "vpn_accelerator"
        case bouncing
    }
}

public struct WireGuardPreflightWarning: Codable, Equatable, Identifiable, Sendable {
    public let severity: String
    public let code: String
    public let message: String

    public var id: String { code }
}

public struct WireGuardPreflightReport: Codable, Equatable, Sendable {
    public let validPrivateKey: Bool
    public let vpnMode: String
    public let metadata: WireGuardPreflightMetadata
    public let warnings: [WireGuardPreflightWarning]

    enum CodingKeys: String, CodingKey {
        case validPrivateKey = "valid_private_key"
        case vpnMode = "vpn_mode"
        case metadata
        case warnings
    }
}

public struct StackConfigSummary: Codable, Equatable, Sendable {
    public let downloadsPath: String?
    public let torrentWatchPath: String?
    public let tz: String?
    public let vpnMode: String?
    public let serverCountries: String?
    public let serverCities: String?
    public let serverHostnames: String?
    public let wireguardMtu: String?
    public let qbtUnforwardedPort: String?
    public let stackProfile: String?
    public let trackerMode: String?
    public let vpnProxyEnabled: String?
    public let vpnProxyPort: String?
    public let vpnSocks5Enabled: String?
    public let vpnSocks5Port: String?
    public let dnsUpstreamResolvers: String?
    public let dnsBlockAds: String?
    public let dnsBlockSurveillance: String?
    public let autoStartVm: String?

    enum CodingKeys: String, CodingKey {
        case downloadsPath = "downloads_path"
        case torrentWatchPath = "torrent_watch_path"
        case tz
        case vpnMode = "vpn_mode"
        case serverCountries = "server_countries"
        case serverCities = "server_cities"
        case serverHostnames = "server_hostnames"
        case wireguardMtu = "wireguard_mtu"
        case qbtUnforwardedPort = "qbt_unforwarded_port"
        case stackProfile = "stack_profile"
        case trackerMode = "tracker_mode"
        case vpnProxyEnabled = "vpn_proxy_enabled"
        case vpnProxyPort = "vpn_proxy_port"
        case vpnSocks5Enabled = "vpn_socks5_enabled"
        case vpnSocks5Port = "vpn_socks5_port"
        case dnsUpstreamResolvers = "dns_upstream_resolvers"
        case dnsBlockAds = "dns_block_ads"
        case dnsBlockSurveillance = "dns_block_surveillance"
        case autoStartVm = "auto_start_vm"
    }

    public init(
        downloadsPath: String? = nil,
        torrentWatchPath: String? = nil,
        tz: String? = nil,
        vpnMode: String? = nil,
        serverCountries: String? = nil,
        serverCities: String? = nil,
        serverHostnames: String? = nil,
        wireguardMtu: String? = nil,
        qbtUnforwardedPort: String? = nil,
        stackProfile: String? = nil,
        trackerMode: String? = nil,
        vpnProxyEnabled: String? = nil,
        vpnProxyPort: String? = nil,
        vpnSocks5Enabled: String? = nil,
        vpnSocks5Port: String? = nil,
        dnsUpstreamResolvers: String? = nil,
        dnsBlockAds: String? = nil,
        dnsBlockSurveillance: String? = nil,
        autoStartVm: String? = nil
    ) {
        self.downloadsPath = downloadsPath
        self.torrentWatchPath = torrentWatchPath
        self.tz = tz
        self.vpnMode = vpnMode
        self.serverCountries = serverCountries
        self.serverCities = serverCities
        self.serverHostnames = serverHostnames
        self.wireguardMtu = wireguardMtu
        self.qbtUnforwardedPort = qbtUnforwardedPort
        self.stackProfile = stackProfile
        self.trackerMode = trackerMode
        self.vpnProxyEnabled = vpnProxyEnabled
        self.vpnProxyPort = vpnProxyPort
        self.vpnSocks5Enabled = vpnSocks5Enabled
        self.vpnSocks5Port = vpnSocks5Port
        self.dnsUpstreamResolvers = dnsUpstreamResolvers
        self.dnsBlockAds = dnsBlockAds
        self.dnsBlockSurveillance = dnsBlockSurveillance
        self.autoStartVm = autoStartVm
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
    public let credentialsSaved: Bool

    enum CodingKeys: String, CodingKey {
        case url
        case username
        case reachable
        case passwordConfigured = "password_configured"
        case credentialsSaved = "credentials_saved"
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.url = try container.decode(String.self, forKey: .url)
        self.username = try container.decode(String.self, forKey: .username)
        self.reachable = try container.decodeIfPresent(Bool.self, forKey: .reachable)
        self.passwordConfigured = try container.decode(Bool.self, forKey: .passwordConfigured)
        self.credentialsSaved = try container.decodeIfPresent(Bool.self, forKey: .credentialsSaved) ?? false
    }

    public init(
        url: String = "http://127.0.0.1:8080",
        username: String = "admin",
        reachable: Bool? = nil,
        passwordConfigured: Bool = false,
        credentialsSaved: Bool = false
    ) {
        self.url = url
        self.username = username
        self.reachable = reachable
        self.passwordConfigured = passwordConfigured
        self.credentialsSaved = credentialsSaved
    }

    /// Validated loopback-only HTTP URL (`http://127.0.0.1:<port>`), rejecting
    /// non-loopback hosts, userinfo, or unexpected schemes.
    public var validatedLoopbackURL: URL? {
        guard let components = URLComponents(string: url),
              components.scheme?.lowercased() == "http",
              components.host == "127.0.0.1",
              components.user == nil,
              components.password == nil else {
            return nil
        }
        let port = components.port ?? 8080
        return URL(string: "http://127.0.0.1:\(port)")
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

    public var isLeak: Bool { severity == "leak" }
}

/// Turns verdict lines of the stack scripts into sentences for banners and
/// notifications. The Activity Log and the monitor log keep the raw lines.
public enum CLIMessageText {
    private static let verdictPrefixes = [
        "LEAK:",
        "FAIL:",
        "Runtime:",
        "NOT READY:",
        "UNKNOWN:",
        "WARN:",
    ]

    /// `LEAK: the live check detected a leak and stopped the stack (exit 3)` becomes
    /// "The live check detected a leak and stopped the stack." The surface that shows
    /// it already names the verdict, and an exit code helps only in the log.
    public static func sentence(from raw: String) -> String {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if let prefix = verdictPrefixes.first(where: text.hasPrefix) {
            text = String(text.dropFirst(prefix.count)).trimmingCharacters(in: .whitespaces)
        }
        if let exitCode = text.range(of: #"\s*\(exit \d+\)$"#, options: .regularExpression) {
            text.removeSubrange(exitCode)
        }
        guard let first = text.first else {
            return raw
        }
        // The scripts print ASCII; in the app's text an apostrophe is curly.
        text = text.replacingOccurrences(of: #"(?<=\p{L})'(?=(s|t|re|ve|ll)\b)"#, with: "’", options: .regularExpression)
        // Names such as "qBittorrent", "tun0" and "compose.yaml" keep their spelling.
        let firstWord = text.prefix { !$0.isWhitespace }
        if firstWord.allSatisfy({ $0.isLowercase || "'’-,".contains($0) }) {
            text = first.uppercased() + text.dropFirst()
        }
        if let last = text.last, !".!?…".contains(last) {
            text += "."
        }
        return text
    }
}

public struct StackStatus: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let codeDir: String
    public let stateDir: String
    public let codeVersion: String
    public let monitorCodeVersion: String?
    public let profile: StackProfile
    public let trackerMode: TrackerMode
    public let state: StackState
    public let configured: ConfiguredFlags
    public let lifecycleLock: LifecycleLockInfo
    public let monitor: MonitorInfo
    public let runtime: RuntimeInfo
    public let config: StackConfigSummary
    public let completionHooks: CompletionHooksSummary
    public let vpn: VpnInfo
    public let webui: WebUIInfo
    public let proxy: ProxyInfo
    public let lastAlert: AlertRecord?
    /// `nil` while no key is stored, and with a CLI that doesn't report it.
    public let wireguardKeyAgeDays: Int?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case codeDir = "code_dir"
        case stateDir = "state_dir"
        case codeVersion = "code_version"
        case monitorCodeVersion = "monitor_code_version"
        case profile
        case trackerMode = "tracker_mode"
        case state
        case configured
        case lifecycleLock = "lifecycle_lock"
        case monitor
        case runtime
        case config
        case completionHooks = "completion_hooks"
        case vpn
        case webui
        case proxy
        case lastAlert = "last_alert"
        case wireguardKeyAgeDays = "wireguard_key_age_days"
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let version = try container.decode(Int.self, forKey: .schemaVersion)
        try SchemaCompatibility.validate(version, codingPath: container.codingPath)
        self.schemaVersion = version
        self.codeDir = try container.decode(String.self, forKey: .codeDir)
        self.stateDir = try container.decode(String.self, forKey: .stateDir)
        self.codeVersion = try container.decode(String.self, forKey: .codeVersion)
        self.monitorCodeVersion = try container.decodeIfPresent(
            String.self, forKey: .monitorCodeVersion
        )
        self.profile = try container.decodeIfPresent(
            StackProfile.self, forKey: .profile
        ) ?? .full
        self.trackerMode = try container.decodeIfPresent(
            TrackerMode.self, forKey: .trackerMode
        ) ?? .publicTrackers
        self.state = try container.decode(StackState.self, forKey: .state)
        self.configured = try container.decode(ConfiguredFlags.self, forKey: .configured)
        self.lifecycleLock = try container.decode(
            LifecycleLockInfo.self, forKey: .lifecycleLock
        )
        self.monitor = try container.decode(MonitorInfo.self, forKey: .monitor)
        self.runtime = try container.decode(RuntimeInfo.self, forKey: .runtime)
        self.config = try container.decode(StackConfigSummary.self, forKey: .config)
        self.completionHooks = try container.decodeIfPresent(
            CompletionHooksSummary.self, forKey: .completionHooks
        ) ?? CompletionHooksSummary()
        self.vpn = try container.decode(VpnInfo.self, forKey: .vpn)
        self.webui = try container.decode(WebUIInfo.self, forKey: .webui)
        self.proxy = try container.decodeIfPresent(
            ProxyInfo.self, forKey: .proxy
        ) ?? ProxyInfo()
        self.lastAlert = try container.decodeIfPresent(AlertRecord.self, forKey: .lastAlert)
        self.wireguardKeyAgeDays = try? container.decodeIfPresent(Int.self, forKey: .wireguardKeyAgeDays)
    }

    /// Strict fail-closed gate matching Python's `_require_verified_qbt_running`:
    /// qBittorrent API access is allowed only when the stack is running in `full`
    /// profile AND the host safety monitor is running and has completed initial verification.
    public var isVerifiedForTorrents: Bool {
        state == .running && profile == .full && monitor.running && monitor.ready
    }

    /// A leak was detected and the emergency stop is not confirmed: the checker reported
    /// exit 4, or containers are still counted as running. The scripts report exit 3 as
    /// soon as a stop is verified. Until then nothing may say that the stack stopped or
    /// offer to start it.
    public var isLeakStopUnconfirmed: Bool {
        state == .leak && (monitor.lastExitCode == 4 || (runtime.runningContainerCount ?? 0) > 0)
    }

    /// Containers run or may still run: quitting asks first, and settings that need a
    /// stopped stack stay locked.
    public var mayHaveRunningContainers: Bool {
        state.isActiveOrTransitioning || isLeakStopUnconfirmed
    }

    /// The one explanation of `isLeakStopUnconfirmed`, for the status and for refused starts.
    public static let leakStopUnconfirmedExplanation = "Containers may still be running. Stop them now."

    public var hasVersionSkew: Bool {
        guard monitor.running, let monitorCodeVersion, !monitorCodeVersion.isEmpty else {
            return false
        }
        return monitorCodeVersion != codeVersion
    }

    /// Proton configurations last a year. The CLI's `status` warns from the same day on.
    public static let keyAgeWarningDays = 335

    public var wireguardKeyNeedsRenewal: Bool {
        (wireguardKeyAgeDays ?? 0) >= Self.keyAgeWarningDays
    }

    public init(
        schemaVersion: Int = 1,
        codeDir: String = "",
        stateDir: String = "",
        codeVersion: String = "1.0.0",
        monitorCodeVersion: String? = nil,
        profile: StackProfile = .full,
        trackerMode: TrackerMode = .publicTrackers,
        state: StackState = .stopped,
        configured: ConfiguredFlags = ConfiguredFlags(
            env: false, wireguardKey: false, runtimeSaved: false, qbtPasswordSet: false
        ),
        lifecycleLock: LifecycleLockInfo = LifecycleLockInfo(active: false),
        monitor: MonitorInfo = MonitorInfo(running: false),
        runtime: RuntimeInfo = RuntimeInfo(),
        config: StackConfigSummary = StackConfigSummary(),
        completionHooks: CompletionHooksSummary = CompletionHooksSummary(),
        vpn: VpnInfo = VpnInfo(),
        webui: WebUIInfo = WebUIInfo(),
        proxy: ProxyInfo = ProxyInfo(),
        lastAlert: AlertRecord? = nil,
        wireguardKeyAgeDays: Int? = nil
    ) {
        self.schemaVersion = schemaVersion
        self.codeDir = codeDir
        self.stateDir = stateDir
        self.codeVersion = codeVersion
        self.monitorCodeVersion = monitorCodeVersion
        self.profile = profile
        self.trackerMode = trackerMode
        self.state = state
        self.configured = configured
        self.lifecycleLock = lifecycleLock
        self.monitor = monitor
        self.runtime = runtime
        self.config = config
        self.completionHooks = completionHooks
        self.vpn = vpn
        self.webui = webui
        self.proxy = proxy
        self.lastAlert = lastAlert
        self.wireguardKeyAgeDays = wireguardKeyAgeDays
    }
}
