import AppIntents
import Foundation
import GluetunStackCore
import UniformTypeIdentifiers

// MARK: - App Enums & Entities

enum TurtleModeIntentAction: String, AppEnum {
    case toggle
    case enable
    case disable

    static var typeDisplayRepresentation: TypeDisplayRepresentation = "Turtle Mode Action"
    static var caseDisplayRepresentations: [TurtleModeIntentAction: DisplayRepresentation] = [
        .toggle: "Toggle",
        .enable: "Turn On",
        .disable: "Turn Off",
    ]

    var bridgeAction: TurtleModeAction {
        switch self {
        case .toggle: return .toggle
        case .enable: return .enable
        case .disable: return .disable
        }
    }
}

enum FocusTransferIntentAction: String, AppEnum {
    case noChange
    case pauseActiveTorrents
    case stopVPN

    static var typeDisplayRepresentation: TypeDisplayRepresentation = "Transfers & VPN Action"
    static var caseDisplayRepresentations: [FocusTransferIntentAction: DisplayRepresentation] = [
        .noChange: "No Change",
        .pauseActiveTorrents: "Pause Active Torrents",
        .stopVPN: "Stop VPN",
    ]

    var bridgeAction: FocusTransferAction {
        switch self {
        case .noChange: return .noChange
        case .pauseActiveTorrents: return .pauseActiveTorrents
        case .stopVPN: return .stopVPN
        }
    }
}

struct VPNCountryEntity: AppEntity {
    static var typeDisplayRepresentation: TypeDisplayRepresentation = "VPN Country"
    static var defaultQuery = VPNCountryEntityQuery()

    let id: String
    let name: String
    let subtitle: String?

    var displayRepresentation: DisplayRepresentation {
        DisplayRepresentation(
            title: "\(name)",
            subtitle: subtitle.map { "\($0)" }
        )
    }

    init(id: String, name: String, subtitle: String? = nil) {
        self.id = id
        self.name = name
        self.subtitle = subtitle
    }

    init(entry: CountryEntry) {
        self.id = entry.name
        self.name = entry.name
        var parts: [String] = []
        if let tier = entry.privacyTier {
            parts.append("Tier \(tier.uppercased())")
        }
        if let count = entry.serverCount {
            parts.append("\(count) servers")
        }
        self.subtitle = parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}

struct VPNCountryEntityQuery: EntityStringQuery {
    @Dependency
    private var bridge: IntentRuntimeBridge

    func entities(for identifiers: [String]) async throws -> [VPNCountryEntity] {
        let entries = await bridge.availableCountries()
        let lookup = Dictionary(uniqueKeysWithValues: entries.map { ($0.name.lowercased(), $0) })
        return identifiers.compactMap { ident in
            if let entry = lookup[ident.lowercased()] {
                return VPNCountryEntity(entry: entry)
            }
            return VPNCountryEntity(id: ident, name: ident)
        }
    }

    func entities(matching string: String) async throws -> [VPNCountryEntity] {
        let query = string.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let entries = await bridge.availableCountries()
        if query.isEmpty {
            return entries.map(VPNCountryEntity.init(entry:))
        }
        return entries
            .filter { $0.name.lowercased().contains(query) }
            .map(VPNCountryEntity.init(entry:))
    }

    func suggestedEntities() async throws -> [VPNCountryEntity] {
        let entries = await bridge.availableCountries()
        return entries.map(VPNCountryEntity.init(entry:))
    }
}

// MARK: - Core VPN & Torrent Intents

struct StartVPNIntent: AppIntent {
    static var title: LocalizedStringResource = "Start VPN"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Start Gluetun Stack and verify the WireGuard kill switch before returning."
    )
    static var openAppWhenRun: Bool = false

    @Parameter(title: "Wake Container VM if Stopped", default: false)
    var wakeVM: Bool

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let summary = try await bridge.startVPN(wakeVM: wakeVM)
        return .result(
            value: summary.exitIP ?? summary.state,
            dialog: IntentDialog(stringLiteral: summary.dialogSummary)
        )
    }
}

struct StopVPNIntent: AppIntent {
    static var title: LocalizedStringResource = "Stop VPN"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Stop Gluetun Stack and verify clean teardown."
    )
    static var openAppWhenRun: Bool = false

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let summary = try await bridge.stopVPN()
        return .result(
            value: summary.state,
            dialog: IntentDialog(stringLiteral: summary.dialogSummary)
        )
    }
}

struct RotateVPNExitIPIntent: AppIntent {
    static var title: LocalizedStringResource = "Rotate VPN Exit IP"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Stop and reconnect Gluetun Stack with full leak verification to obtain a fresh Proton exit IP."
    )
    static var openAppWhenRun: Bool = false

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let summary = try await bridge.rotateExitIP()
        return .result(
            value: summary.newExitIP ?? "",
            dialog: IntentDialog(stringLiteral: summary.dialogSummary)
        )
    }
}

struct SwitchVPNCountryIntent: AppIntent {
    static var title: LocalizedStringResource = "Switch VPN Country"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Switch the Proton VPN exit country (reconnects immediately if running, or saves for next start)."
    )
    static var openAppWhenRun: Bool = false

    @Parameter(title: "Country")
    var country: VPNCountryEntity

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let summary = try await bridge.switchCountry(country.name)
        return .result(
            value: summary.exitIP ?? summary.country,
            dialog: IntentDialog(stringLiteral: summary.dialogSummary)
        )
    }
}

struct ToggleTurtleModeIntent: AppIntent {
    static var title: LocalizedStringResource = "Toggle Turtle Mode"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Toggle, enable, or disable qBittorrent alternative speed limits (Turtle Mode)."
    )
    static var openAppWhenRun: Bool = false

    @Parameter(title: "Action", default: .toggle)
    var action: TurtleModeIntentAction

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<Bool> & ProvidesDialog {
        let enabled = try await bridge.setTurtleMode(action.bridgeAction)
        let msg = enabled ? "Turtle Mode is now on." : "Turtle Mode is now off."
        return .result(value: enabled, dialog: IntentDialog(stringLiteral: msg))
    }
}

struct PauseAllTorrentsIntent: AppIntent {
    static var title: LocalizedStringResource = "Pause All Torrents"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription("Pause every torrent in qBittorrent. The VPN keeps running.")
    static var openAppWhenRun: Bool = false

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<Int> & ProvidesDialog {
        let summary = try await bridge.pauseAllTorrents()
        return .result(
            value: summary.paused,
            dialog: IntentDialog(stringLiteral: "Torrents paused. \(summary.dialogSummary)")
        )
    }
}

struct ResumeAllTorrentsIntent: AppIntent {
    static var title: LocalizedStringResource = "Resume All Torrents"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription("Resume every paused torrent in qBittorrent.")
    static var openAppWhenRun: Bool = false

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<Int> & ProvidesDialog {
        let summary = try await bridge.resumeAllTorrents()
        return .result(
            value: summary.downloading + summary.seeding,
            dialog: IntentDialog(stringLiteral: "Torrents resumed. \(summary.dialogSummary)")
        )
    }
}

struct GetTransferSummaryIntent: AppIntent {
    static var title: LocalizedStringResource = "Get Transfer Summary"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Return how many torrents are downloading, seeding and paused, and the current speeds. Never includes torrent names."
    )
    static var openAppWhenRun: Bool = false

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let summary = try await bridge.currentTransferSummary()
        return .result(value: summary.dialogSummary, dialog: IntentDialog(stringLiteral: summary.dialogSummary))
    }
}

struct AddTorrentOrMagnetIntent: AppIntent {
    static var title: LocalizedStringResource = "Add Magnet or Torrent"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Add a magnet link or .torrent file safely through the verified VPN (queues in memory if the VPN is stopped)."
    )
    static var openAppWhenRun: Bool = false

    @Parameter(title: "Magnet Link")
    var magnetLink: String?

    @Parameter(
        title: "Torrent File",
        supportedTypeIdentifiers: ["org.bittorrent.torrent", "public.data"]
    )
    var torrentFile: IntentFile?

    @Parameter(title: "Subfolder")
    var subfolder: String?

    @Parameter(title: "Start Paused", default: false)
    var startPaused: Bool

    @Parameter(title: "Start VPN if Stopped", default: false)
    var startVPNIfStopped: Bool

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let message = try await bridge.addTorrent(
            magnetURI: magnetLink,
            torrentData: torrentFile?.data,
            filename: torrentFile?.filename,
            subfolder: subfolder ?? "",
            startPaused: startPaused,
            startVPNIfStopped: startVPNIfStopped
        )
        return .result(value: message, dialog: IntentDialog(stringLiteral: message))
    }
}

struct GetVPNStatusIntent: AppIntent {
    static var title: LocalizedStringResource = "Get VPN Status & Exit IP"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Return the live Gluetun Stack VPN state, exit IP, location, and forwarded port."
    )
    static var openAppWhenRun: Bool = false

    @Dependency
    private var bridge: IntentRuntimeBridge

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let summary = try await bridge.getStatus()
        return .result(
            value: summary.exitIP ?? summary.state,
            dialog: IntentDialog(stringLiteral: summary.dialogSummary)
        )
    }
}

// MARK: - Focus Filter

struct GluetunFocusFilterIntent: SetFocusFilterIntent {
    static var title: LocalizedStringResource = "Set Gluetun Stack Focus Behavior"
    // periphery:ignore - read statically by Apple AppIntents metadata processor
    static var description = IntentDescription(
        "Throttle or pause torrents, or stop the VPN, when this Focus Mode is active."
    )

    @Parameter(title: "Enable Turtle Mode", default: false)
    var enableTurtleMode: Bool

    @Parameter(title: "Transfers & VPN", default: .noChange)
    var transferAction: FocusTransferIntentAction

    @Dependency
    private var bridge: IntentRuntimeBridge

    var displayRepresentation: DisplayRepresentation {
        var parts: [String] = []
        if enableTurtleMode {
            parts.append("Turtle Mode On")
        }
        switch transferAction {
        case .noChange:
            break
        case .pauseActiveTorrents:
            parts.append("Pause Active Torrents")
        case .stopVPN:
            parts.append("Stop VPN")
        }
        let subtitle = parts.isEmpty ? "No changes" : parts.joined(separator: " · ")
        return DisplayRepresentation(
            title: "Gluetun Stack",
            subtitle: "\(subtitle)"
        )
    }

    func perform() async throws -> some IntentResult {
        try await bridge.applyFocusFilter(
            enableTurtleMode: enableTurtleMode,
            transferAction: transferAction.bridgeAction
        )
        return .result()
    }
}

// MARK: - App Shortcuts Provider

struct GluetunAppShortcutsProvider: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: StartVPNIntent(),
            phrases: [
                "Start \(.applicationName)",
                "Start VPN in \(.applicationName)",
            ],
            shortTitle: "Start VPN",
            systemImageName: "play.fill"
        )
        AppShortcut(
            intent: StopVPNIntent(),
            phrases: [
                "Stop \(.applicationName)",
                "Stop VPN in \(.applicationName)",
            ],
            shortTitle: "Stop VPN",
            systemImageName: "stop.fill"
        )
        AppShortcut(
            intent: RotateVPNExitIPIntent(),
            phrases: [
                "Rotate exit IP in \(.applicationName)",
                "Rotate VPN IP with \(.applicationName)",
            ],
            shortTitle: "Rotate Exit IP",
            systemImageName: "shuffle"
        )
        AppShortcut(
            intent: ToggleTurtleModeIntent(),
            phrases: [
                "Toggle Turtle Mode in \(.applicationName)",
            ],
            shortTitle: "Toggle Turtle Mode",
            systemImageName: "tortoise.fill"
        )
        AppShortcut(
            intent: PauseAllTorrentsIntent(),
            phrases: [
                "Pause torrents in \(.applicationName)",
                "Pause all torrents in \(.applicationName)",
            ],
            shortTitle: "Pause All Torrents",
            systemImageName: "pause.fill"
        )
        AppShortcut(
            intent: ResumeAllTorrentsIntent(),
            phrases: [
                "Resume torrents in \(.applicationName)",
                "Resume all torrents in \(.applicationName)",
            ],
            shortTitle: "Resume All Torrents",
            systemImageName: "play.circle.fill"
        )
        AppShortcut(
            intent: GetTransferSummaryIntent(),
            phrases: [
                "Get transfer summary from \(.applicationName)",
            ],
            shortTitle: "Transfer Summary",
            systemImageName: "arrow.up.arrow.down.circle"
        )
        AppShortcut(
            intent: GetVPNStatusIntent(),
            phrases: [
                "Get VPN status in \(.applicationName)",
                "Check \(.applicationName) status",
            ],
            shortTitle: "VPN Status",
            systemImageName: "shield.checkered"
        )
    }
}
