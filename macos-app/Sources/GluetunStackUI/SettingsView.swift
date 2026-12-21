import AppKit
import GluetunStackCore
import Observation
import SwiftUI

public enum SettingsTab: String, CaseIterable, Identifiable, Sendable {
    case general
    case vpn
    case transfers
    case security
    case runtime
    case advanced

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .general: return "General"
        case .vpn: return "VPN"
        case .transfers: return "Transfers"
        case .security: return "Security"
        case .runtime: return "Runtime"
        case .advanced: return "Advanced"
        }
    }

    public var symbol: String {
        switch self {
        case .general: return "gearshape"
        case .vpn: return "network.badge.shield.half.filled"
        case .transfers: return "arrow.up.arrow.down.circle"
        case .security: return "lock.shield"
        case .runtime: return "shippingbox"
        case .advanced: return "slider.horizontal.3"
        }
    }
}

@MainActor
@Observable
public final class SettingsViewModel {
    public var selectedTab: SettingsTab

    // General
    public var downloadsPath: String = ""
    public var torrentWatchPath: String = ""
    public var timezone: String = ""
    public var selectedProfile: StackProfile = .full
    public var selectedTrackerMode: TrackerMode = .publicTrackers
    public var pendingTrackerModeSwitch: TrackerMode?
    public var showTrackerModeConfirmation: Bool = false
    public var proxyEnabled: Bool = false
    public var proxyPort: String = "8888"
    public var socks5Enabled: Bool = false
    public var socks5Port: String = "1080"
    public var dnsPreset: DnsResolverPreset = .balanced
    public var customDnsResolvers: String = "cloudflare,quad9"
    public var dnsBlockAds: Bool = false
    public var dnsBlockSurveillance: Bool = false

    // Feedback shown in each pane's save bar.
    public var vpnFeedback: SettingsFeedback?
    public var transfersFeedback: SettingsFeedback?
    public var advancedFeedback: SettingsFeedback?

    // App preferences staged in panes that commit with Save, so a pane never
    // mixes instant toggles with saved fields.
    public var skipAddConfirmation: Bool = false
    public var notifyOnDownloadComplete: Bool = true
    public var showHostIPsInManualChecks: Bool = false

    // VPN & Countries
    public var selectedVpnMode: VpnModeOption = .portForwarding
    public var selectedCountries: Set<String> = []
    public var serverCities: String = ""
    public var serverHostnames: String = ""
    public var wireguardMtu: String = ""
    public var countrySearch: String = ""
    public var countryFilter: CountryFilterMode = .all

    /// The country picker clears this when the selection changes.
    public var vpnSavedMessage: String? {
        get { vpnFeedback?.text }
        set { vpnFeedback = newValue.map { SettingsFeedback($0) } }
    }

    // Transfers (Live qBittorrent Web API; aligned with QbtPreferencesSnapshot defaults)
    public var globalDlLimitKiB: String = "0"
    public var globalUlLimitKiB: String = "0"
    public var altDlLimitKiB: String = "10"
    public var altUlLimitKiB: String = "10"
    public var schedulerEnabled: Bool = false
    public var scheduleFromHour: Int = 8
    public var scheduleFromMin: Int = 0
    public var scheduleToHour: Int = 20
    public var scheduleToMin: Int = 0
    public var schedulerDays: SchedulerDays = .weekdays

    public var maxRatioEnabled: Bool = false
    public var maxRatioText: String = "2.0"
    public var maxSeedingTimeEnabled: Bool = false
    public var maxSeedingTimeMinutes: String = "10080"
    public var maxInactiveSeedingTimeEnabled: Bool = false
    public var maxInactiveSeedingTimeMinutes: String = "1440"
    public var maxRatioAction: ShareLimitAction = .stop
    public var globalShareLimitsMode: ShareLimitsMode = .matchAny
    public var showDestructiveGlobalShareConfirm: Bool = false

    public var queueingEnabled: Bool = true
    public var maxActiveDownloads: String = "3"
    public var maxActiveUploads: String = "3"
    public var maxActiveTorrents: String = "5"
    public var preallocateAll: Bool = false

    // Completion Hooks
    public var completeFinderTag: String = ""
    public var completeWebhookEnabled: Bool = false
    public var completeWebhookFormat: String = "generic"
    public var completeWebhookViaProxy: Bool = false
    public var completeWebhookUrlInput: String = ""
    public var completeCommand: String = ""
    public var completeTimeoutSeconds: String = "30"
    public var hooksTestMessage: String?
    public var hooksTestSucceeded: Bool = true
    public var lastWgPreflight: WireGuardPreflightReport?

    // Security
    public var newPassword: String = ""
    public var confirmPassword: String = ""
    public var passwordSavedMessage: String?
    public var keySavedMessage: String?
    public var proxyRotateMessage: String?
    public var showEnforcedProtections: Bool = false

    // Runtime
    public var podmanComposeProvider: String = ""
    public var autoStartVm: Bool = false
    public var runtimeSavedMessage: String?
    public var imageUpgradeMessage: String?
    public var lastImageUpgradeResult: ImageUpgradeResult?
    public var showUpgradeRestartConfirmation: Bool = false

    // Diagnostics
    public var diagnosticsIncludeCheck: Bool = false
    public var diagnosticsMessage: String?

    // Advanced
    public var hostIpCheckUrl: String = ""
    public var ipCheckUrl: String = ""
    public var listenRecheckSeconds: String = ""
    public var qbtUnforwardedPort: String = ""
    public var startupTimeoutSeconds: String = ""
    public var monitorTickSeconds: String = ""
    public var monitorMinCheckIntervalSeconds: String = ""
    public var monitorUnhealthyGraceSeconds: String = ""
    public var monitorBackstopSeconds: String = ""
    public var monitorBackstopJitterSeconds: String = ""
    public var monitorMaxConsecutiveUnknown: String = ""
    public var monitorAlertCommand: String = ""
    public var geoipMaxAgeDays: String = ""
    public var showAlertCommandSection: Bool = false

    @ObservationIgnored private var hasSyncedSnapshot = false
    @ObservationIgnored private var hasSyncedCountries = false
    @ObservationIgnored private var hasSyncedAppPreferences = false
    @ObservationIgnored private var hasSyncedQbtPreferences = false

    public init(selectedTab: SettingsTab = .general, controller: AppController? = nil) {
        self.selectedTab = selectedTab
        if let controller {
            syncFromController(controller, force: true)
        }
    }

    /// Marks the model ready to resync fresh values when the Settings window
    /// opens again (for example via ⌘, after a Menu Bar Quick Switch).
    public func markUnsynced() {
        hasSyncedSnapshot = false
        hasSyncedCountries = false
        hasSyncedAppPreferences = false
        hasSyncedQbtPreferences = false
        vpnFeedback = nil
        transfersFeedback = nil
        advancedFeedback = nil
    }

    public func syncFromController(_ controller: AppController, force: Bool) {
        if let snap = controller.configSnapshot, force || !hasSyncedSnapshot {
            hasSyncedSnapshot = true
            syncVpnSnapshot(snap, controller: controller)
            syncTransfersSnapshot(snap, controller: controller)
            syncAdvancedSnapshot(snap, controller: controller)
            podmanComposeProvider = snap.value(for: .podmanComposeProvider)
            autoStartVm = snap.value(for: .autoStartVm, fallback: "0") == "1"
        } else if !hasSyncedSnapshot {
            syncVpnFallback(controller)
            syncTransfersFallback(controller)
            timezone = controller.status.config.tz ?? TimeZone.current.identifier
            autoStartVm = controller.status.config.autoStartVm == "1"
        }

        if let catalog = controller.countryCatalog, force || !hasSyncedCountries {
            hasSyncedCountries = true
            selectedCountries = Set(catalog.selected)
        }
        if force || !hasSyncedAppPreferences {
            hasSyncedAppPreferences = true
            skipAddConfirmation = controller.torrents.skipAddConfirmation
            notifyOnDownloadComplete = controller.torrents.notifyOnDownloadComplete
            showHostIPsInManualChecks = controller.showHostIPsInManualChecks
        }
        if let prefs = controller.torrents.qbtPreferences, force || !hasSyncedQbtPreferences {
            syncQbtPreferences(prefs)
        }
    }

    public func syncVpnFromController(_ controller: AppController) {
        if let snap = controller.configSnapshot {
            hasSyncedSnapshot = true
            syncVpnSnapshot(snap, controller: controller)
        } else {
            syncVpnFallback(controller)
        }
        if let catalog = controller.countryCatalog {
            hasSyncedCountries = true
            selectedCountries = Set(catalog.selected)
        }
    }

    public func syncTransfersFromController(_ controller: AppController) {
        if let snap = controller.configSnapshot {
            hasSyncedSnapshot = true
            syncTransfersSnapshot(snap, controller: controller)
        } else {
            syncTransfersFallback(controller)
        }
        skipAddConfirmation = controller.torrents.skipAddConfirmation
        notifyOnDownloadComplete = controller.torrents.notifyOnDownloadComplete
        if let prefs = controller.torrents.qbtPreferences {
            syncQbtPreferences(prefs)
        }
    }

    public func syncAdvancedFromController(_ controller: AppController) {
        if let snap = controller.configSnapshot {
            hasSyncedSnapshot = true
            syncAdvancedSnapshot(snap, controller: controller)
        } else {
            timezone = controller.status.config.tz ?? TimeZone.current.identifier
        }
        showHostIPsInManualChecks = controller.showHostIPsInManualChecks
    }

    private func syncVpnSnapshot(_ snap: ConfigSnapshot, controller: AppController) {
        if let profile = StackProfile(
            rawValue: snap.value(for: .stackProfile, fallback: "full")
        ) {
            selectedProfile = profile
        }
        proxyEnabled = snap.value(for: .vpnProxyEnabled, fallback: "0") == "1"
            || selectedProfile == .vpnOnly
        proxyPort = snap.value(for: .vpnProxyPort, fallback: "8888")
        socks5Enabled = snap.value(for: .vpnSocks5Enabled, fallback: "0") == "1"
        socks5Port = snap.value(for: .vpnSocks5Port, fallback: "1080")
        let rawResolvers = snap.value(
            for: .dnsUpstreamResolvers,
            fallback: snap.defaultValue(for: .dnsUpstreamResolvers, fallback: "cloudflare,quad9")
        )
        dnsPreset = DnsResolverPreset.from(resolvers: rawResolvers)
        customDnsResolvers = rawResolvers
        dnsBlockAds = snap.value(for: .dnsBlockAds, fallback: "off") == "on"
        dnsBlockSurveillance = snap.value(for: .dnsBlockSurveillance, fallback: "off") == "on"
        if let mode = VpnModeOption(
            rawValue: snap.value(for: .vpnMode, fallback: "port-forwarding")
        ) {
            selectedVpnMode = mode
        }
        serverCities = snap.value(for: .serverCities)
        serverHostnames = snap.value(for: .serverHostnames)
        wireguardMtu = snap.value(for: .wireguardMtu)
    }

    private func syncVpnFallback(_ controller: AppController) {
        selectedProfile = controller.status.profile
        proxyEnabled = controller.status.proxy.enabled
        proxyPort = String(controller.status.proxy.port)
        socks5Enabled = controller.status.proxy.socks5Enabled
        socks5Port = String(controller.status.proxy.socks5Port)
        if let rawResolvers = controller.status.config.dnsUpstreamResolvers,
           !rawResolvers.isEmpty {
            dnsPreset = DnsResolverPreset.from(resolvers: rawResolvers)
            customDnsResolvers = rawResolvers
        }
        if let ads = controller.status.config.dnsBlockAds {
            dnsBlockAds = ads == "on"
        }
        if let surv = controller.status.config.dnsBlockSurveillance {
            dnsBlockSurveillance = surv == "on"
        }
        if let rawMode = controller.status.config.vpnMode,
           let mode = VpnModeOption(rawValue: rawMode) {
            selectedVpnMode = mode
        }
        serverCities = controller.status.config.serverCities ?? ""
        serverHostnames = controller.status.config.serverHostnames ?? ""
        wireguardMtu = controller.status.config.wireguardMtu ?? ""
    }

    private func syncTransfersSnapshot(_ snap: ConfigSnapshot, controller: AppController) {
        downloadsPath = snap.value(
            for: .downloadsPath,
            fallback: controller.status.config.downloadsPath ?? ""
        )
        torrentWatchPath = snap.value(
            for: .torrentWatchPath,
            fallback: controller.status.config.torrentWatchPath ?? ""
        )
        if let trackerMode = TrackerMode(
            rawValue: snap.value(for: .trackerMode, fallback: "public")
        ) {
            selectedTrackerMode = trackerMode
        }
        completeFinderTag = snap.value(for: .completeFinderTag)
        completeWebhookEnabled = snap.value(for: .completeWebhookEnabled, fallback: "0") == "1"
        completeWebhookFormat = snap.value(for: .completeWebhookFormat, fallback: "generic")
        completeWebhookViaProxy = snap.value(for: .completeWebhookViaProxy, fallback: "0") == "1"
        completeCommand = snap.value(for: .completeCommand)
        completeTimeoutSeconds = snap.value(for: .completeTimeoutSeconds, fallback: "30")
    }

    private func syncTransfersFallback(_ controller: AppController) {
        downloadsPath = controller.status.config.downloadsPath ?? ""
        torrentWatchPath = controller.status.config.torrentWatchPath ?? ""
        selectedTrackerMode = controller.status.trackerMode
        completeFinderTag = controller.status.completionHooks.finderTag
        completeWebhookEnabled = controller.status.completionHooks.webhookEnabled
        completeWebhookFormat = controller.status.completionHooks.webhookFormat
        completeWebhookViaProxy = controller.status.completionHooks.webhookViaProxy
        completeTimeoutSeconds = String(controller.status.completionHooks.timeoutSeconds)
    }

    private func syncAdvancedSnapshot(_ snap: ConfigSnapshot, controller: AppController) {
        timezone = snap.value(for: .timezone, fallback: snap.localTz)
        hostIpCheckUrl = snap.value(for: .hostIpCheckUrl)
        ipCheckUrl = snap.value(for: .ipCheckUrl, fallback: "https://api.ipify.org")
        listenRecheckSeconds = snap.value(for: .listenRecheckSeconds, fallback: "2")
        qbtUnforwardedPort = snap.value(for: .qbtUnforwardedPort, fallback: "6881")
        startupTimeoutSeconds = snap.value(for: .startupTimeoutSeconds, fallback: "180")
        monitorTickSeconds = snap.value(for: .monitorTickSeconds, fallback: "20")
        monitorMinCheckIntervalSeconds = snap.value(
            for: .monitorMinCheckIntervalSeconds, fallback: "60"
        )
        monitorUnhealthyGraceSeconds = snap.value(
            for: .monitorUnhealthyGraceSeconds, fallback: "180"
        )
        monitorBackstopSeconds = snap.value(for: .monitorBackstopSeconds, fallback: "86400")
        monitorBackstopJitterSeconds = snap.value(
            for: .monitorBackstopJitterSeconds, fallback: "1800"
        )
        monitorMaxConsecutiveUnknown = snap.value(
            for: .monitorMaxConsecutiveUnknown, fallback: "4"
        )
        monitorAlertCommand = snap.value(for: .monitorAlertCommand)
        geoipMaxAgeDays = snap.value(for: .geoipDbMaxAgeDays, fallback: "35")
        if !monitorAlertCommand.isEmpty {
            showAlertCommandSection = true
        }
    }

    public func syncQbtPreferences(_ prefs: QbtPreferencesSnapshot, force: Bool = true) {
        guard force || !hasSyncedQbtPreferences else { return }
        hasSyncedQbtPreferences = true
        qbtFields = QbtPreferenceFields(snapshot: prefs, fallbackShareMode: globalShareLimitsMode)
    }

    /// The Transfers pane's qBittorrent fields as one value, so syncing and
    /// unsaved-change checks share a single conversion from the live snapshot.
    var qbtFields: QbtPreferenceFields {
        get {
            QbtPreferenceFields(
                bandwidth: .init(
                    globalDlLimitKiB: globalDlLimitKiB,
                    globalUlLimitKiB: globalUlLimitKiB,
                    altDlLimitKiB: altDlLimitKiB,
                    altUlLimitKiB: altUlLimitKiB,
                    schedulerEnabled: schedulerEnabled,
                    scheduleFromHour: scheduleFromHour,
                    scheduleFromMin: scheduleFromMin,
                    scheduleToHour: scheduleToHour,
                    scheduleToMin: scheduleToMin,
                    schedulerDays: schedulerDays
                ),
                seeding: .init(
                    maxRatioEnabled: maxRatioEnabled,
                    maxRatioText: maxRatioText,
                    maxSeedingTimeEnabled: maxSeedingTimeEnabled,
                    maxSeedingTimeMinutes: maxSeedingTimeMinutes,
                    maxInactiveSeedingTimeEnabled: maxInactiveSeedingTimeEnabled,
                    maxInactiveSeedingTimeMinutes: maxInactiveSeedingTimeMinutes,
                    maxRatioAction: maxRatioAction,
                    globalShareLimitsMode: globalShareLimitsMode
                ),
                queueing: .init(
                    queueingEnabled: queueingEnabled,
                    maxActiveDownloads: maxActiveDownloads,
                    maxActiveUploads: maxActiveUploads,
                    maxActiveTorrents: maxActiveTorrents,
                    preallocateAll: preallocateAll
                )
            )
        }
        set {
            globalDlLimitKiB = newValue.bandwidth.globalDlLimitKiB
            globalUlLimitKiB = newValue.bandwidth.globalUlLimitKiB
            altDlLimitKiB = newValue.bandwidth.altDlLimitKiB
            altUlLimitKiB = newValue.bandwidth.altUlLimitKiB
            schedulerEnabled = newValue.bandwidth.schedulerEnabled
            scheduleFromHour = newValue.bandwidth.scheduleFromHour
            scheduleFromMin = newValue.bandwidth.scheduleFromMin
            scheduleToHour = newValue.bandwidth.scheduleToHour
            scheduleToMin = newValue.bandwidth.scheduleToMin
            schedulerDays = newValue.bandwidth.schedulerDays
            maxRatioEnabled = newValue.seeding.maxRatioEnabled
            maxRatioText = newValue.seeding.maxRatioText
            maxSeedingTimeEnabled = newValue.seeding.maxSeedingTimeEnabled
            maxSeedingTimeMinutes = newValue.seeding.maxSeedingTimeMinutes
            maxInactiveSeedingTimeEnabled = newValue.seeding.maxInactiveSeedingTimeEnabled
            maxInactiveSeedingTimeMinutes = newValue.seeding.maxInactiveSeedingTimeMinutes
            maxRatioAction = newValue.seeding.maxRatioAction
            globalShareLimitsMode = newValue.seeding.globalShareLimitsMode
            queueingEnabled = newValue.queueing.queueingEnabled
            maxActiveDownloads = newValue.queueing.maxActiveDownloads
            maxActiveUploads = newValue.queueing.maxActiveUploads
            maxActiveTorrents = newValue.queueing.maxActiveTorrents
            preallocateAll = newValue.queueing.preallocateAll
        }
    }
}

/// qBittorrent's global preferences as the Transfers pane edits them: limits
/// as KiB/s text and durations as minutes text, in the groups the pane shows.
struct QbtPreferenceFields: Equatable {
    struct Bandwidth: Equatable {
        var globalDlLimitKiB: String
        var globalUlLimitKiB: String
        var altDlLimitKiB: String
        var altUlLimitKiB: String
        var schedulerEnabled: Bool
        var scheduleFromHour: Int
        var scheduleFromMin: Int
        var scheduleToHour: Int
        var scheduleToMin: Int
        var schedulerDays: SchedulerDays
    }

    struct Seeding: Equatable {
        var maxRatioEnabled: Bool
        var maxRatioText: String
        var maxSeedingTimeEnabled: Bool
        var maxSeedingTimeMinutes: String
        var maxInactiveSeedingTimeEnabled: Bool
        var maxInactiveSeedingTimeMinutes: String
        var maxRatioAction: ShareLimitAction
        var globalShareLimitsMode: ShareLimitsMode
    }

    struct Queueing: Equatable {
        var queueingEnabled: Bool
        var maxActiveDownloads: String
        var maxActiveUploads: String
        var maxActiveTorrents: String
        var preallocateAll: Bool
    }

    var bandwidth: Bandwidth
    var seeding: Seeding
    var queueing: Queueing
}

extension QbtPreferenceFields {
    /// `fallbackShareMode` stands in when qBittorrent predates share-limit modes.
    init(snapshot prefs: QbtPreferencesSnapshot, fallbackShareMode: ShareLimitsMode) {
        var shareMode = fallbackShareMode
        if let rawMode = prefs.shareLimitsMode {
            let parsed = ShareLimitsMode(apiString: rawMode)
            shareMode = (parsed == .defaultMode) ? .matchAny : parsed
        }
        self.init(
            bandwidth: Bandwidth(
                globalDlLimitKiB: String(prefs.dlLimitBytesPerSec / 1_024),
                globalUlLimitKiB: String(prefs.upLimitBytesPerSec / 1_024),
                altDlLimitKiB: String(prefs.altDlLimitBytesPerSec / 1_024),
                altUlLimitKiB: String(prefs.altUpLimitBytesPerSec / 1_024),
                schedulerEnabled: prefs.schedulerEnabled,
                scheduleFromHour: prefs.scheduleFromHour,
                scheduleFromMin: prefs.scheduleFromMin,
                scheduleToHour: prefs.scheduleToHour,
                scheduleToMin: prefs.scheduleToMin,
                schedulerDays: SchedulerDays(rawValue: prefs.schedulerDays) ?? .everyDay
            ),
            seeding: Seeding(
                maxRatioEnabled: prefs.maxRatioEnabled,
                maxRatioText: prefs.maxRatio >= 0 ? String(format: "%.2f", prefs.maxRatio) : "2.0",
                maxSeedingTimeEnabled: prefs.maxSeedingTimeEnabled,
                maxSeedingTimeMinutes: prefs.maxSeedingTime >= 0 ? String(prefs.maxSeedingTime) : "10080",
                maxInactiveSeedingTimeEnabled: prefs.maxInactiveSeedingTimeEnabled,
                maxInactiveSeedingTimeMinutes: prefs.maxInactiveSeedingTime >= 0
                    ? String(prefs.maxInactiveSeedingTime)
                    : "1440",
                maxRatioAction: ShareLimitAction.fromMaxRatioAct(prefs.maxRatioAct),
                globalShareLimitsMode: shareMode
            ),
            queueing: Queueing(
                queueingEnabled: prefs.queueingEnabled,
                maxActiveDownloads: String(prefs.maxActiveDownloads),
                maxActiveUploads: String(prefs.maxActiveUploads),
                maxActiveTorrents: String(prefs.maxActiveTorrents),
                preallocateAll: prefs.preallocateAll
            )
        )
    }
}

public struct SettingsView: View {
    @Bindable var controller: AppController
    @Bindable var torrents: TorrentManager
    @Bindable var powerGuard: PowerGuardManager
    @Bindable var diskGuard: DiskGuardManager
    @State private var model: SettingsViewModel
    public var onDismiss: (() -> Void)?

    public init(controller: AppController, onDismiss: (() -> Void)? = nil) {
        self.controller = controller
        self.torrents = controller.torrents
        self.powerGuard = controller.powerGuard
        self.diskGuard = controller.diskGuard
        self._model = State(initialValue: SettingsViewModel(selectedTab: .general, controller: controller))
        self.onDismiss = onDismiss
    }

    public init(
        controller: AppController,
        model: SettingsViewModel,
        onDismiss: (() -> Void)? = nil
    ) {
        self.controller = controller
        self.torrents = controller.torrents
        self.powerGuard = controller.powerGuard
        self.diskGuard = controller.diskGuard
        self._model = State(initialValue: model)
        self.onDismiss = onDismiss
    }

    private var stackIsRunning: Bool {
        controller.status.state.isActiveOrTransitioning
    }

    private var qbtLiveReady: Bool {
        controller.status.isVerifiedForTorrents && torrents.authState == .authenticated
    }

    /// Panes whose settings mostly need a stopped stack explain the lock once,
    /// above the form. Transfers explains its few locked rows inline instead.
    private func needsStopFirstNotice(_ tab: SettingsTab) -> Bool {
        guard stackIsRunning else { return false }
        switch tab {
        case .vpn, .security, .runtime:
            return true
        case .general, .transfers, .advanced:
            return false
        }
    }

    public var body: some View {
        TabView(selection: $model.selectedTab) {
            ForEach(SettingsTab.allCases) { tab in
                pane(for: tab)
                    .tabItem { Label(tab.title, systemImage: tab.symbol) }
                    .tag(tab)
            }
        }
        .onAppear {
            model.syncFromController(controller, force: false)
            Task {
                async let cfg: Void = controller.refreshConfig()
                async let countries: Void = controller.loadCountries(
                    forMode: model.selectedVpnMode.rawValue
                )
                async let launchd: Void = controller.refreshLaunchdStatus()
                if model.selectedTab == .runtime {
                    await controller.detectRuntimes()
                }
                if qbtLiveReady {
                    await torrents.loadQbtPreferences()
                }
                _ = await (cfg, countries, launchd)
                model.syncFromController(controller, force: false)
            }
        }
        .onDisappear {
            model.markUnsynced()
        }
        .onChange(of: model.selectedTab) { _, tab in
            if tab == .transfers && qbtLiveReady {
                Task {
                    await torrents.loadQbtPreferences()
                    if let prefs = torrents.qbtPreferences {
                        let draft = TransfersPaneDraft(
                            controller: controller,
                            torrents: torrents,
                            model: model
                        )
                        model.syncQbtPreferences(prefs, force: !draft.qbtChanged)
                    }
                }
            } else if tab == .runtime {
                Task { await controller.detectRuntimes() }
            }
        }
        .onChange(of: controller.configSnapshot) { _, _ in
            model.syncFromController(controller, force: false)
        }
        .onChange(of: controller.countryCatalog) { _, _ in
            model.syncFromController(controller, force: false)
        }
        .onChange(of: torrents.qbtPreferences) { _, prefs in
            if let prefs {
                let draft = TransfersPaneDraft(
                    controller: controller,
                    torrents: torrents,
                    model: model
                )
                model.syncQbtPreferences(prefs, force: !draft.qbtChanged)
            }
        }
    }

    @ViewBuilder
    private func pane(for tab: SettingsTab) -> some View {
        VStack(spacing: 0) {
            globalBanners(for: tab)

            Group {
                switch tab {
                case .general:
                    SettingsGeneralTab(
                        controller: controller,
                        torrents: torrents,
                        powerGuard: powerGuard,
                        diskGuard: diskGuard,
                        model: model,
                        onDismiss: onDismiss
                    )
                case .vpn:
                    SettingsVpnTab(controller: controller, model: model)
                case .transfers:
                    SettingsTransfersTab(
                        controller: controller,
                        torrents: torrents,
                        model: model
                    )
                case .security:
                    SettingsSecurityTab(controller: controller, model: model)
                case .runtime:
                    SettingsRuntimeTab(controller: controller, model: model)
                case .advanced:
                    SettingsAdvancedTab(controller: controller, model: model)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    // MARK: - Pane Banners

    @ViewBuilder
    private func globalBanners(for tab: SettingsTab) -> some View {
        let hasPendingRestart = controller.pendingRestartToApply && stackIsRunning
        let hasError = controller.lastErrorMessage != nil
        let needsStop = needsStopFirstNotice(tab)
        if hasPendingRestart || hasError || needsStop {
            VStack(spacing: 8) {
                if hasPendingRestart {
                    NoticeBanner(
                        symbol: "arrow.triangle.2.circlepath",
                        tint: StatusPalette.inProgress,
                        title: "Settings Saved — Restart VPN to Apply",
                        message: "Your changes are saved and take effect on the next verified start.",
                        actionTitle: "Restart VPN",
                        onAction: {
                            Task { await controller.restartStack() }
                        }
                    )
                }

                if let err = controller.lastErrorMessage {
                    NoticeBanner(
                        symbol: "exclamationmark.circle.fill",
                        tint: .red,
                        title: "Could Not Apply Setting",
                        message: err,
                        actionTitle: "Dismiss",
                        onAction: { controller.lastErrorMessage = nil }
                    )
                }

                if needsStop {
                    NoticeBanner(
                        symbol: "lock.fill",
                        tint: .secondary,
                        title: "Some Settings Are Locked While the VPN Runs",
                        message: stopFirstMessage(for: tab),
                        actionTitle: "Stop VPN",
                        onAction: { Task { await controller.stopStack() } }
                    )
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 12)
            .padding(.bottom, 4)
        }
    }

    private func stopFirstMessage(for tab: SettingsTab) -> String {
        switch tab {
        case .vpn:
            return "Stack profile, shared proxy and DNS need a stopped VPN. Mode, countries, servers and MTU save now and apply after a restart."
        case .security:
            return "Replacing the WireGuard key, changing the qBittorrent password and rotating proxy credentials need a stopped VPN."
        case .runtime:
            return "Switching runtimes or the Podman Compose binary needs a stopped VPN. Auto-start and image updates work anytime."
        default:
            return "Stop the VPN to change locked settings."
        }
    }

    static func defaultDiagnosticsFilename() -> String {
        DiagnosticsExportHelper.defaultFilename()
    }
}
