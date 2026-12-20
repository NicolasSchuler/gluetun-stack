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
    public var trackerModeSavedMessage: String?
    public var proxyEnabled: Bool = false
    public var proxyPort: String = "8888"
    public var socks5Enabled: Bool = false
    public var socks5Port: String = "1080"
    public var dnsPreset: DnsResolverPreset = .balanced
    public var customDnsResolvers: String = "cloudflare,quad9"
    public var dnsBlockAds: Bool = false
    public var dnsBlockSurveillance: Bool = false
    public var dnsSavedMessage: String?
    public var generalSavedMessage: String?
    public var proxySavedMessage: String?

    // VPN & Countries
    public var selectedVpnMode: VpnModeOption = .portForwarding
    public var selectedCountries: Set<String> = []
    public var serverCities: String = ""
    public var serverHostnames: String = ""
    public var wireguardMtu: String = ""
    public var countrySearch: String = ""
    public var countryFilter: CountryFilterMode = .all
    public var vpnSavedMessage: String?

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
    public var bandwidthSavedMessage: String?

    public var maxRatioEnabled: Bool = false
    public var maxRatioText: String = "2.0"
    public var maxSeedingTimeEnabled: Bool = false
    public var maxSeedingTimeMinutes: String = "10080"
    public var maxInactiveSeedingTimeEnabled: Bool = false
    public var maxInactiveSeedingTimeMinutes: String = "1440"
    public var maxRatioAction: ShareLimitAction = .stop
    public var globalShareLimitsMode: ShareLimitsMode = .matchAny
    public var showDestructiveGlobalShareConfirm: Bool = false
    public var seedingSavedMessage: String?

    public var queueingEnabled: Bool = true
    public var maxActiveDownloads: String = "3"
    public var maxActiveUploads: String = "3"
    public var maxActiveTorrents: String = "5"
    public var preallocateAll: Bool = false
    public var queueingSavedMessage: String?

    // Completion Hooks
    public var completeFinderTag: String = ""
    public var completeWebhookEnabled: Bool = false
    public var completeWebhookFormat: String = "generic"
    public var completeWebhookViaProxy: Bool = false
    public var completeWebhookUrlInput: String = ""
    public var completeCommand: String = ""
    public var completeTimeoutSeconds: String = "30"
    public var hooksSavedMessage: String?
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
    public var advancedSavedMessage: String?

    @ObservationIgnored private var hasSyncedSnapshot = false
    @ObservationIgnored private var hasSyncedCountries = false

    public init(selectedTab: SettingsTab = .general, controller: AppController? = nil) {
        self.selectedTab = selectedTab
        if let controller {
            syncFromController(controller, force: true)
        }
    }

    public func syncFromController(_ controller: AppController, force: Bool) {
        if let snap = controller.configSnapshot, force || !hasSyncedSnapshot {
            hasSyncedSnapshot = true
            downloadsPath = snap.value(
                for: .downloadsPath,
                fallback: controller.status.config.downloadsPath ?? ""
            )
            torrentWatchPath = snap.value(
                for: .torrentWatchPath,
                fallback: controller.status.config.torrentWatchPath ?? ""
            )
            timezone = snap.value(for: .timezone, fallback: snap.localTz)
            if let profile = StackProfile(
                rawValue: snap.value(for: .stackProfile, fallback: "full")
            ) {
                selectedProfile = profile
            }
            if let trackerMode = TrackerMode(
                rawValue: snap.value(for: .trackerMode, fallback: "public")
            ) {
                selectedTrackerMode = trackerMode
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
            completeFinderTag = snap.value(for: .completeFinderTag)
            completeWebhookEnabled = snap.value(for: .completeWebhookEnabled, fallback: "0") == "1"
            completeWebhookFormat = snap.value(for: .completeWebhookFormat, fallback: "generic")
            completeWebhookViaProxy = snap.value(for: .completeWebhookViaProxy, fallback: "0") == "1"
            completeCommand = snap.value(for: .completeCommand)
            completeTimeoutSeconds = snap.value(for: .completeTimeoutSeconds, fallback: "30")
            podmanComposeProvider = snap.value(for: .podmanComposeProvider)
            autoStartVm = snap.value(for: .autoStartVm, fallback: "0") == "1"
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
        } else if !hasSyncedSnapshot {
            downloadsPath = controller.status.config.downloadsPath ?? ""
            torrentWatchPath = controller.status.config.torrentWatchPath ?? ""
            timezone = controller.status.config.tz ?? TimeZone.current.identifier
            selectedProfile = controller.status.profile
            selectedTrackerMode = controller.status.trackerMode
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
            autoStartVm = controller.status.config.autoStartVm == "1"
            if let rawMode = controller.status.config.vpnMode,
               let mode = VpnModeOption(rawValue: rawMode) {
                selectedVpnMode = mode
            }
            serverCities = controller.status.config.serverCities ?? ""
            serverHostnames = controller.status.config.serverHostnames ?? ""
            wireguardMtu = controller.status.config.wireguardMtu ?? ""
            completeFinderTag = controller.status.completionHooks.finderTag
            completeWebhookEnabled = controller.status.completionHooks.webhookEnabled
            completeWebhookFormat = controller.status.completionHooks.webhookFormat
            completeWebhookViaProxy = controller.status.completionHooks.webhookViaProxy
            completeTimeoutSeconds = String(controller.status.completionHooks.timeoutSeconds)
        }

        if let catalog = controller.countryCatalog, force || !hasSyncedCountries {
            hasSyncedCountries = true
            selectedCountries = Set(catalog.selected)
        }
        if let prefs = controller.torrents.qbtPreferences {
            syncQbtPreferences(prefs)
        }
    }

    public func syncQbtPreferences(_ prefs: QbtPreferencesSnapshot) {
        globalDlLimitKiB = String(prefs.dlLimitBytesPerSec / 1_024)
        globalUlLimitKiB = String(prefs.upLimitBytesPerSec / 1_024)
        altDlLimitKiB = String(prefs.altDlLimitBytesPerSec / 1_024)
        altUlLimitKiB = String(prefs.altUpLimitBytesPerSec / 1_024)
        schedulerEnabled = prefs.schedulerEnabled
        scheduleFromHour = prefs.scheduleFromHour
        scheduleFromMin = prefs.scheduleFromMin
        scheduleToHour = prefs.scheduleToHour
        scheduleToMin = prefs.scheduleToMin
        schedulerDays = SchedulerDays(rawValue: prefs.schedulerDays) ?? .everyDay

        maxRatioEnabled = prefs.maxRatioEnabled
        maxRatioText = prefs.maxRatio >= 0 ? String(format: "%.2f", prefs.maxRatio) : "2.0"
        maxSeedingTimeEnabled = prefs.maxSeedingTimeEnabled
        maxSeedingTimeMinutes = prefs.maxSeedingTime >= 0 ? String(prefs.maxSeedingTime) : "10080"
        maxInactiveSeedingTimeEnabled = prefs.maxInactiveSeedingTimeEnabled
        maxInactiveSeedingTimeMinutes = prefs.maxInactiveSeedingTime >= 0
            ? String(prefs.maxInactiveSeedingTime)
            : "1440"
        maxRatioAction = ShareLimitAction.fromMaxRatioAct(prefs.maxRatioAct)
        if let rawMode = prefs.shareLimitsMode {
            let parsed = ShareLimitsMode(apiString: rawMode)
            globalShareLimitsMode = (parsed == .defaultMode) ? .matchAny : parsed
        }

        queueingEnabled = prefs.queueingEnabled
        maxActiveDownloads = String(prefs.maxActiveDownloads)
        maxActiveUploads = String(prefs.maxActiveUploads)
        maxActiveTorrents = String(prefs.maxActiveTorrents)
        preallocateAll = prefs.preallocateAll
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

    private var tabNeedsStopFirstNotice: Bool {
        guard stackIsRunning else { return false }
        switch model.selectedTab {
        case .general, .security, .runtime:
            return true
        case .vpn, .transfers, .advanced:
            return false
        }
    }

    public var body: some View {
        VStack(spacing: 0) {
            tabBarHeader
            Divider()

            globalBanners

            Group {
                switch model.selectedTab {
                case .general:
                    SettingsGeneralTab(
                        controller: controller,
                        powerGuard: powerGuard,
                        model: model,
                        onDismiss: onDismiss
                    )
                case .vpn:
                    SettingsVpnTab(controller: controller, model: model)
                case .transfers:
                    SettingsTransfersTab(
                        controller: controller,
                        torrents: torrents,
                        diskGuard: diskGuard,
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
        .onChange(of: model.selectedTab) { _, tab in
            if tab == .transfers && qbtLiveReady {
                Task {
                    await torrents.loadQbtPreferences()
                    if let prefs = torrents.qbtPreferences {
                        model.syncQbtPreferences(prefs)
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
                model.syncQbtPreferences(prefs)
            }
        }
    }

    // MARK: - Toolbar Tab Strip

    private var tabBarHeader: some View {
        HStack(spacing: 4) {
            ForEach(SettingsTab.allCases) { tab in
                let isSelected = model.selectedTab == tab
                Button {
                    model.selectedTab = tab
                } label: {
                    VStack(spacing: 3) {
                        Image(systemName: tab.symbol)
                            .font(.system(size: 16, weight: isSelected ? .semibold : .regular))
                        Text(tab.title)
                            .font(.caption.weight(isSelected ? .semibold : .regular))
                    }
                    .foregroundStyle(isSelected ? Color.accentColor : .secondary)
                    .frame(width: 74, height: 44)
                    .background(
                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                            .fill(isSelected ? Color.accentColor.opacity(0.13) : Color.clear)
                    )
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(isSelected ? [.isSelected] : [])
            }
        }
        .frame(maxWidth: .infinity)
        .overlay(alignment: .trailing) {
            if let onDismiss {
                Button("Done", action: onDismiss)
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(Color(nsColor: .controlBackgroundColor))
    }

    // MARK: - Global Banners (Outside Form — No Nested Cards)

    @ViewBuilder
    private var globalBanners: some View {
        let hasPendingRestart = controller.pendingRestartToApply && stackIsRunning
        let hasError = controller.lastErrorMessage != nil
        if hasPendingRestart || hasError || tabNeedsStopFirstNotice {
            VStack(spacing: 8) {
                if hasPendingRestart {
                    NoticeBanner(
                        symbol: "arrow.triangle.2.circlepath",
                        tint: .accentColor,
                        title: "Settings Saved — Restart VPN to Apply",
                        message: "Your updated configuration is saved on disk and will take effect on the next verified start.",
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

                if tabNeedsStopFirstNotice {
                    NoticeBanner(
                        symbol: "info.circle",
                        tint: .orange,
                        title: "VPN Is Currently Running",
                        message: stopFirstMessage(for: model.selectedTab),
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
        case .general:
            return "Changing the downloads folder or running Setup Wizard requires stopping the VPN first. Timezone changes can be saved now."
        case .security:
            return "Replacing your WireGuard private key or qBittorrent password requires stopping the VPN first."
        case .runtime:
            return "Switching container runtimes or Podman Compose provider requires stopping the VPN first. Auto-Start VM and image updates work anytime."
        default:
            return "Stop the VPN first to modify locked host settings."
        }
    }

    static func defaultDiagnosticsFilename() -> String {
        DiagnosticsExportHelper.defaultFilename()
    }
}
