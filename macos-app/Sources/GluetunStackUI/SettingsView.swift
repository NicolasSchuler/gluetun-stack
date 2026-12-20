import AppKit
import GluetunStackCore
import SwiftUI
import UniformTypeIdentifiers

public enum SettingsTab: String, CaseIterable, Identifiable, Sendable {
    case general
    case vpn
    case security
    case runtime
    case advanced

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .general: return "General"
        case .vpn: return "VPN"
        case .security: return "Security"
        case .runtime: return "Runtime"
        case .advanced: return "Advanced"
        }
    }

    public var symbol: String {
        switch self {
        case .general: return "gearshape"
        case .vpn: return "network.badge.shield.half.filled"
        case .security: return "lock.shield"
        case .runtime: return "shippingbox"
        case .advanced: return "slider.horizontal.3"
        }
    }
}

@MainActor
public final class SettingsViewModel: ObservableObject {
    @Published public var selectedTab: SettingsTab

    // General
    @Published public var downloadsPath: String = ""
    @Published public var torrentWatchPath: String = ""
    @Published public var timezone: String = ""
    @Published public var selectedProfile: StackProfile = .full
    @Published public var selectedTrackerMode: TrackerMode = .publicTrackers
    @Published public var pendingTrackerModeSwitch: TrackerMode?
    @Published public var showTrackerModeConfirmation: Bool = false
    @Published public var trackerModeSavedMessage: String?
    @Published public var proxyEnabled: Bool = false
    @Published public var proxyPort: String = "8888"
    @Published public var generalSavedMessage: String?
    @Published public var proxySavedMessage: String?

    // VPN & Countries
    @Published public var selectedVpnMode: VpnModeOption = .portForwarding
    @Published public var selectedCountries: Set<String> = []
    @Published public var countrySearch: String = ""
    @Published public var countryFilter: CountryFilterMode = .all
    @Published public var vpnSavedMessage: String?

    // Security
    @Published public var newPassword: String = ""
    @Published public var confirmPassword: String = ""
    @Published public var passwordSavedMessage: String?
    @Published public var keySavedMessage: String?
    @Published public var proxyRotateMessage: String?
    @Published public var showEnforcedProtections: Bool = false

    // Runtime
    @Published public var podmanComposeProvider: String = ""
    @Published public var autoStartVm: Bool = false
    @Published public var runtimeSavedMessage: String?
    @Published public var imageUpgradeMessage: String?
    @Published public var lastImageUpgradeResult: ImageUpgradeResult?
    @Published public var showUpgradeRestartConfirmation: Bool = false

    // Diagnostics
    @Published public var diagnosticsIncludeCheck: Bool = false
    @Published public var diagnosticsMessage: String?

    // Advanced
    @Published public var hostIpCheckUrl: String = ""
    @Published public var ipCheckUrl: String = ""
    @Published public var listenRecheckSeconds: String = ""
    @Published public var qbtUnforwardedPort: String = ""
    @Published public var startupTimeoutSeconds: String = ""
    @Published public var monitorTickSeconds: String = ""
    @Published public var monitorMinCheckIntervalSeconds: String = ""
    @Published public var monitorUnhealthyGraceSeconds: String = ""
    @Published public var monitorBackstopSeconds: String = ""
    @Published public var monitorBackstopJitterSeconds: String = ""
    @Published public var monitorMaxConsecutiveUnknown: String = ""
    @Published public var monitorAlertCommand: String = ""
    @Published public var geoipMaxAgeDays: String = ""
    @Published public var showAlertCommandSection: Bool = false
    @Published public var advancedSavedMessage: String?

    private var hasSyncedSnapshot = false
    private var hasSyncedCountries = false

    public init(selectedTab: SettingsTab = .general, controller: AppController? = nil) {
        self.selectedTab = selectedTab
        if let controller {
            syncFromController(controller, force: true)
        }
    }

    public func syncFromController(_ controller: AppController, force: Bool) {
        if let snap = controller.configSnapshot, force || !hasSyncedSnapshot {
            hasSyncedSnapshot = true
            downloadsPath = snap.value(for: "DOWNLOADS_PATH", fallback: controller.status.config.downloadsPath ?? "")
            torrentWatchPath = snap.value(for: "TORRENT_WATCH_PATH", fallback: controller.status.config.torrentWatchPath ?? "")
            timezone = snap.value(for: "TZ", fallback: snap.localTz)
            if let profile = StackProfile(rawValue: snap.value(for: "STACK_PROFILE", fallback: "full")) {
                selectedProfile = profile
            }
            if let trackerMode = TrackerMode(rawValue: snap.value(for: "TRACKER_MODE", fallback: "public")) {
                selectedTrackerMode = trackerMode
            }
            proxyEnabled = snap.value(for: "VPN_PROXY_ENABLED", fallback: "0") == "1"
                || selectedProfile == .vpnOnly
            proxyPort = snap.value(for: "VPN_PROXY_PORT", fallback: "8888")
            if let mode = VpnModeOption(rawValue: snap.value(for: "VPN_MODE", fallback: "port-forwarding")) {
                selectedVpnMode = mode
            }
            podmanComposeProvider = snap.value(for: "PODMAN_COMPOSE_PROVIDER")
            autoStartVm = snap.value(for: "AUTO_START_VM", fallback: "0") == "1"
            hostIpCheckUrl = snap.value(for: "HOST_IP_CHECK_URL")
            ipCheckUrl = snap.value(for: "IP_CHECK_URL", fallback: "https://api.ipify.org")
            listenRecheckSeconds = snap.value(for: "LISTEN_RECHECK_SECONDS", fallback: "2")
            qbtUnforwardedPort = snap.value(for: "QBT_UNFORWARDED_PORT", fallback: "6881")
            startupTimeoutSeconds = snap.value(for: "STARTUP_TIMEOUT_SECONDS", fallback: "180")
            monitorTickSeconds = snap.value(for: "MONITOR_TICK_SECONDS", fallback: "20")
            monitorMinCheckIntervalSeconds = snap.value(for: "MONITOR_MIN_CHECK_INTERVAL_SECONDS", fallback: "60")
            monitorUnhealthyGraceSeconds = snap.value(for: "MONITOR_UNHEALTHY_GRACE_SECONDS", fallback: "180")
            monitorBackstopSeconds = snap.value(for: "MONITOR_BACKSTOP_SECONDS", fallback: "86400")
            monitorBackstopJitterSeconds = snap.value(for: "MONITOR_BACKSTOP_JITTER_SECONDS", fallback: "1800")
            monitorMaxConsecutiveUnknown = snap.value(for: "MONITOR_MAX_CONSECUTIVE_UNKNOWN", fallback: "4")
            monitorAlertCommand = snap.value(for: "MONITOR_ALERT_COMMAND")
            geoipMaxAgeDays = snap.value(for: "GEOIP_DB_MAX_AGE_DAYS", fallback: "35")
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
            autoStartVm = controller.status.config.autoStartVm == "1"
            if let rawMode = controller.status.config.vpnMode,
               let mode = VpnModeOption(rawValue: rawMode) {
                selectedVpnMode = mode
            }
        }

        if let catalog = controller.countryCatalog, force || !hasSyncedCountries {
            hasSyncedCountries = true
            selectedCountries = Set(catalog.selected)
        }
    }
}

public struct SettingsView: View {
    @ObservedObject var controller: AppController
    @ObservedObject var model: SettingsViewModel
    public var onDismiss: (() -> Void)?

    public init(controller: AppController, onDismiss: (() -> Void)? = nil) {
        self.controller = controller
        self.model = SettingsViewModel(selectedTab: .general, controller: controller)
        self.onDismiss = onDismiss
    }

    public init(
        controller: AppController,
        model: SettingsViewModel,
        onDismiss: (() -> Void)? = nil
    ) {
        self.controller = controller
        self.model = model
        self.onDismiss = onDismiss
    }

    private var stackIsRunning: Bool {
        controller.status.state.isActiveOrTransitioning
    }

    private var tabNeedsStopFirstNotice: Bool {
        guard stackIsRunning else { return false }
        switch model.selectedTab {
        case .general, .security, .runtime:
            return true
        case .vpn, .advanced:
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
                    generalTab
                case .vpn:
                    vpnTab
                case .security:
                    securityTab
                case .runtime:
                    runtimeTab
                case .advanced:
                    advancedTab
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .onAppear {
            model.syncFromController(controller, force: false)
            Task {
                await controller.refreshConfig()
                await controller.loadCountries(forMode: model.selectedVpnMode.rawValue)
                await controller.detectRuntimes()
                await controller.refreshLaunchdStatus()
                model.syncFromController(controller, force: false)
            }
        }
        .onReceive(controller.$configSnapshot) { _ in
            model.syncFromController(controller, force: false)
        }
        .onReceive(controller.$countryCatalog) { _ in
            model.syncFromController(controller, force: false)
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

    private func defaultHandlerSubtitle(_ status: DefaultHandlerStatus) -> String {
        guard status.isAppBundle else {
            return "Available when running Gluetun Stack.app."
        }
        switch (status.magnetIsDefault, status.torrentFileIsDefault) {
        case (true, true):
            return "Default for magnet: links and .torrent files."
        case (true, false):
            return "Default for magnet: links (.torrent handled by another app)."
        case (false, true):
            return "Default for .torrent files (magnet: handled by another app)."
        case (false, false):
            return "Not yet default for magnet: links or .torrent files."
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

    // MARK: - Tab 1: General

    private var generalTab: some View {
        let savedDownloads = controller.configSnapshot?.value(for: "DOWNLOADS_PATH")
            ?? controller.status.config.downloadsPath ?? ""
        let savedWatchPath = controller.configSnapshot?.value(for: "TORRENT_WATCH_PATH")
            ?? controller.status.config.torrentWatchPath ?? ""
        let savedTz = controller.configSnapshot?.value(for: "TZ")
            ?? controller.status.config.tz ?? ""
        let localTz = controller.configSnapshot?.localTz ?? TimeZone.current.identifier
        let downloadsChanged = model.downloadsPath != savedDownloads && !model.downloadsPath.isEmpty
        let watchTrimmed = model.torrentWatchPath.trimmingCharacters(in: .whitespaces)
        let watchChanged = watchTrimmed != savedWatchPath
        let tzChanged = model.timezone.trimmingCharacters(in: .whitespaces) != savedTz
            && !model.timezone.trimmingCharacters(in: .whitespaces).isEmpty

        return Form {
            Section("Downloads & Timezone") {
                VStack(alignment: .leading, spacing: 6) {
                    LabeledContent("Downloads Folder") {
                        HStack(spacing: 6) {
                            TextField(
                                "",
                                text: $model.downloadsPath,
                                prompt: Text(verbatim: "/Users/you/Torrents")
                            )
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.leading)
                            .frame(width: 240)
                            .disabled(stackIsRunning || !controller.canMutateStack)
                            Button("Choose…") {
                                let panel = NSOpenPanel()
                                panel.canChooseFiles = false
                                panel.canChooseDirectories = true
                                panel.canCreateDirectories = true
                                panel.allowsMultipleSelection = false
                                if panel.runModal() == .OK, let url = panel.url {
                                    model.downloadsPath = url.path
                                    model.generalSavedMessage = nil
                                }
                            }
                            .frame(width: 78)
                            .disabled(stackIsRunning || !controller.canMutateStack)
                            Button("Save") {
                                Task {
                                    if await controller.updateConfig(
                                        arguments: ["--downloads", model.downloadsPath]
                                    ) != nil {
                                        model.generalSavedMessage = "Downloads folder updated."
                                    }
                                }
                            }
                            .frame(width: 54)
                            .disabled(stackIsRunning || !controller.canMutateStack || !downloadsChanged)
                        }
                    }
                    Text("Keep this folder inside your Mac home directory so your Linux VM can mount it.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                VStack(alignment: .leading, spacing: 6) {
                    LabeledContent("Watch Folder") {
                        HStack(spacing: 6) {
                            TextField(
                                "",
                                text: $model.torrentWatchPath,
                                prompt: Text(verbatim: "/Users/you/Torrents-Watch")
                            )
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.leading)
                            .frame(width: 240)
                            .disabled(stackIsRunning || !controller.canMutateStack)
                            Button("Choose…") {
                                let panel = NSOpenPanel()
                                panel.canChooseFiles = false
                                panel.canChooseDirectories = true
                                panel.canCreateDirectories = true
                                panel.allowsMultipleSelection = false
                                if panel.runModal() == .OK, let url = panel.url {
                                    model.torrentWatchPath = url.path
                                    model.generalSavedMessage = nil
                                }
                            }
                            .frame(width: 78)
                            .disabled(stackIsRunning || !controller.canMutateStack)
                            Button("Save") {
                                Task {
                                    if watchTrimmed.isEmpty {
                                        if await controller.resetConfig(
                                            keys: ["TORRENT_WATCH_PATH"]
                                        ) {
                                            model.torrentWatchPath = ""
                                            model.generalSavedMessage = "Watch folder cleared."
                                        }
                                    } else if await controller.updateConfig(
                                        arguments: ["--watch-path", watchTrimmed]
                                    ) != nil {
                                        model.generalSavedMessage = "Watch folder updated."
                                    }
                                }
                            }
                            .frame(width: 54)
                            .disabled(stackIsRunning || !controller.canMutateStack || !watchChanged)
                        }
                    }
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(
                            model.selectedProfile == .vpnOnly
                                ? "Optional folder mounted at /watch in full profile. qBittorrent deletes imported .torrent files. Ignored while VPN-only profile is selected."
                                : "Optional folder mounted at /watch in full profile. qBittorrent deletes imported .torrent files."
                        )
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        if !savedWatchPath.isEmpty {
                            Spacer(minLength: 8)
                            Button("Clear") {
                                Task {
                                    if await controller.resetConfig(
                                        keys: ["TORRENT_WATCH_PATH"]
                                    ) {
                                        model.torrentWatchPath = ""
                                        model.generalSavedMessage = "Watch folder cleared."
                                    }
                                }
                            }
                            .buttonStyle(.link)
                            .controlSize(.small)
                            .disabled(stackIsRunning || !controller.canMutateStack)
                        }
                    }
                }

                VStack(alignment: .leading, spacing: 6) {
                    LabeledContent("Timezone") {
                        HStack(spacing: 6) {
                            TextField(
                                "",
                                text: $model.timezone,
                                prompt: Text(verbatim: "Europe/Berlin")
                            )
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.leading)
                            .frame(width: 240)
                            .disabled(!controller.canMutateStack)
                            Button("Use Mac") {
                                model.timezone = localTz
                                model.generalSavedMessage = nil
                            }
                            .frame(width: 78)
                            .disabled(!controller.canMutateStack || model.timezone == localTz)
                            Button("Save") {
                                Task {
                                    let cleaned = model.timezone.trimmingCharacters(in: .whitespaces)
                                    if await controller.updateConfig(arguments: ["--tz", cleaned]) != nil {
                                        model.generalSavedMessage = stackIsRunning
                                            ? "Timezone saved — restart VPN to apply."
                                            : "Timezone updated."
                                    }
                                }
                            }
                            .frame(width: 54)
                            .disabled(!controller.canMutateStack || !tzChanged)
                        }
                    }
                    if let msg = model.generalSavedMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.green)
                    } else {
                        Text("IANA timezone used by containers (Mac detected: \(localTz)).")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Section("Stack Profile & Shared VPN Proxy") {
                let savedProfile = StackProfile(
                    rawValue: controller.configSnapshot?.value(for: "STACK_PROFILE", fallback: "full")
                        ?? controller.status.profile.rawValue
                ) ?? .full
                let savedTrackerMode = TrackerMode(
                    rawValue: controller.configSnapshot?.value(for: "TRACKER_MODE", fallback: "public")
                        ?? controller.status.trackerMode.rawValue
                ) ?? .publicTrackers
                let savedProxyEnabled = (controller.configSnapshot?.value(for: "VPN_PROXY_ENABLED", fallback: "0") == "1")
                    || savedProfile == .vpnOnly
                let savedProxyPort = controller.configSnapshot?.value(for: "VPN_PROXY_PORT", fallback: "8888")
                    ?? String(controller.status.proxy.port)
                let effectiveProxyEnabled = model.selectedProfile == .vpnOnly ? true : model.proxyEnabled
                let proxyChanged = model.selectedProfile != savedProfile
                    || effectiveProxyEnabled != savedProxyEnabled
                    || model.proxyPort.trimmingCharacters(in: .whitespaces) != savedProxyPort

                Picker("Stack Profile", selection: $model.selectedProfile) {
                    ForEach(StackProfile.allCases) { profile in
                        Text(profile.title).tag(profile)
                    }
                }
                .disabled(stackIsRunning || !controller.canMutateStack)
                .onChange(of: model.selectedProfile) { _, newValue in
                    if newValue == .vpnOnly {
                        model.proxyEnabled = true
                    }
                    model.proxySavedMessage = nil
                }

                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 8) {
                        Text("Tracker Mode")
                        Spacer(minLength: 8)
                        Picker("Tracker Mode", selection: $model.selectedTrackerMode) {
                            ForEach(TrackerMode.allCases) { mode in
                                Text(mode.title).tag(mode)
                            }
                        }
                        .labelsHidden()
                        .pickerStyle(.segmented)
                        .frame(width: 240)
                        .disabled(!controller.canMutateStack || model.selectedProfile == .vpnOnly)
                        .onChange(of: model.selectedTrackerMode) { _, newMode in
                            if newMode != savedTrackerMode {
                                model.trackerModeSavedMessage = nil
                            }
                        }

                        Button(stackIsRunning ? "Switch & Reconnect…" : "Switch Mode…") {
                            let target: TrackerMode = (model.selectedTrackerMode != savedTrackerMode)
                                ? model.selectedTrackerMode
                                : (savedTrackerMode == .privateTrackers ? .publicTrackers : .privateTrackers)
                            model.selectedTrackerMode = target
                            model.pendingTrackerModeSwitch = target
                            model.showTrackerModeConfirmation = true
                        }
                        .disabled(!controller.canMutateStack || model.selectedProfile == .vpnOnly)
                    }
                    if let msg = model.trackerModeSavedMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.green)
                    } else if model.selectedProfile == .vpnOnly {
                        Text("Ignored while VPN Only profile is selected.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else {
                        Text("Enforced: \(savedTrackerMode.enforcedSummary)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .sheet(isPresented: $model.showTrackerModeConfirmation) {
                    let target = model.pendingTrackerModeSwitch ?? .privateTrackers
                    let loadedCount = controller.torrents.torrents.count
                    VStack(alignment: .leading, spacing: 14) {
                        Text("Switch to \(target.title) Mode?")
                            .font(.headline)
                        Text(
                            target == .privateTrackers
                                ? (stackIsRunning
                                    ? "Stops VPN cleanly, clears saved automatic trackers, disables DHT, PeX & Anonymous Mode, allows encrypted/plaintext peers (0 or 1), omits trackers-sync, and reconnects."
                                    : "Updates qBittorrent.conf, clears saved automatic trackers, disables DHT, PeX & Anonymous Mode, allows encrypted/plaintext peers (0 or 1), and omits trackers-sync on next start.")
                                : (stackIsRunning
                                    ? "Stops VPN cleanly, re-enables trackers-sync, DHT, PeX & Anonymous Mode, requires peer encryption (1), and reconnects."
                                    : "Updates qBittorrent.conf, re-enables trackers-sync, DHT, PeX & Anonymous Mode, and requires peer encryption (1) on next start.")
                        )
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)

                        NoticeBanner(
                            symbol: "exclamationmark.triangle.fill",
                            tint: .orange,
                            title: loadedCount > 0 ? "\(loadedCount) Torrent\(loadedCount == 1 ? "" : "s") Currently Loaded" : "Existing Torrents Note",
                            message: target == .privateTrackers
                                ? "Existing torrents keep their saved trackers; newly added torrents will not receive public trackers."
                                : "Existing private torrents remain loaded while global DHT, PeX, and public tracker sync turn back on."
                        )

                        HStack {
                            Spacer()
                            Button("Cancel") {
                                model.selectedTrackerMode = savedTrackerMode
                                model.pendingTrackerModeSwitch = nil
                                model.showTrackerModeConfirmation = false
                            }
                            .keyboardShortcut(.cancelAction)
                            Button(stackIsRunning ? "Switch & Reconnect" : "Switch Mode") {
                                model.showTrackerModeConfirmation = false
                                let chosen = target
                                model.pendingTrackerModeSwitch = nil
                                Task {
                                    let ok = await controller.switchTrackerMode(to: chosen)
                                    if ok {
                                        model.syncFromController(controller, force: true)
                                        model.trackerModeSavedMessage = stackIsRunning
                                            ? "Switched to \(chosen.title) and verified."
                                            : "Switched to \(chosen.title)."
                                    } else {
                                        model.selectedTrackerMode = savedTrackerMode
                                    }
                                }
                            }
                            .buttonStyle(.borderedProminent)
                            .keyboardShortcut(.defaultAction)
                        }
                    }
                    .padding(20)
                    .frame(width: 440)
                }

                Toggle(
                    isOn: Binding(
                        get: { model.selectedProfile == .vpnOnly ? true : model.proxyEnabled },
                        set: { model.proxyEnabled = $0; model.proxySavedMessage = nil }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Enable Shared HTTP/HTTPS Proxy")
                        Text("Runs an isolated proxy guard on 127.0.0.1 and an internal-only gluetun-vpn-clients container network.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .disabled(stackIsRunning || !controller.canMutateStack || model.selectedProfile == .vpnOnly)

                if model.selectedProfile == .vpnOnly || model.proxyEnabled {
                    LabeledContent("Proxy Port (127.0.0.1)") {
                        TextField("", text: $model.proxyPort, prompt: Text(verbatim: "8888"))
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.leading)
                            .frame(width: 110)
                            .disabled(stackIsRunning || !controller.canMutateStack)
                    }
                }

                HStack {
                    if let msg = model.proxySavedMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.green)
                    } else if model.selectedProfile == .vpnOnly {
                        Text("VPN Only omits qBittorrent and switches Port Forwarding off automatically.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else {
                        Text("Use `gluetun-stack run -- <cmd>` or Copy Proxy URL to tunnel other apps.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("Save") {
                        Task {
                            let port = model.proxyPort.trimmingCharacters(in: .whitespaces)
                            var args = [
                                "--profile", model.selectedProfile.rawValue,
                                "--proxy", effectiveProxyEnabled ? "on" : "off",
                            ]
                            if effectiveProxyEnabled {
                                args.append(contentsOf: ["--proxy-port", port])
                            }
                            if let res = await controller.updateConfig(arguments: args) {
                                model.syncFromController(controller, force: true)
                                if let firstWarn = res.warnings.first {
                                    model.proxySavedMessage = "Saved (\(firstWarn))."
                                } else {
                                    model.proxySavedMessage = "Profile and proxy settings saved."
                                }
                            }
                        }
                    }
                    .disabled(stackIsRunning || !controller.canMutateStack || !proxyChanged)
                }
            }

            Section("Login & Background Safety") {
                Toggle(
                    isOn: Binding(
                        get: { controller.openAppAtLogin },
                        set: { controller.setOpenAppAtLogin($0) }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Open Gluetun Stack at Login")
                        Text("Shows the Menu Bar icon at login, ready for one-click Start. Containers are never auto-started unverified.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                Toggle(
                    isOn: Binding(
                        get: { controller.launchdStatus?.installed ?? false },
                        set: { newVal in Task { await controller.setLaunchdInstalled(newVal) } }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Reattach Safety Monitor Across Logins (LaunchAgent)")
                        Text("Installs a KeepAlive=false LaunchAgent that reattaches the host monitor if a stack stayed up across logins.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .disabled(controller.busyOperation != nil)
            }

            Section("Menu Bar") {
                VStack(alignment: .leading, spacing: 8) {
                    LabeledContent("Icon Style") {
                        Picker("", selection: $controller.menuBarIconStyle) {
                            ForEach(MenuBarIconStyle.allCases) { style in
                                Text(style.title).tag(style)
                            }
                        }
                        .labelsHidden()
                        .pickerStyle(.segmented)
                        .frame(width: 210)
                    }
                    Text(
                        controller.menuBarIconStyle == .monochrome
                            ? "Adapts automatically to light, dark, and wallpaper-tinted macOS menu bars."
                            : "Highlights VPN status with semantic color accents (green connected, blue transitioning, amber warning, red leak)."
                    )
                    .font(.caption)
                    .foregroundStyle(.secondary)

                    HStack(spacing: 0) {
                        ForEach(MenuBarIcon.allCases, id: \.self) { icon in
                            let img = MenuBarIconLoader.image(
                                for: icon,
                                style: controller.menuBarIconStyle
                            )
                            VStack(spacing: 4) {
                                Image(nsImage: img)
                                    .renderingMode(img.isTemplate ? .template : .original)
                                    .foregroundStyle(.primary)
                                    .accessibilityHidden(true)
                                Text(icon.previewLabel)
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            .frame(maxWidth: .infinity)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 8)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(Color(nsColor: .windowBackgroundColor))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                    )
                }
            }

            Section("Torrent Handling") {
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Default Torrent Handler")
                            .font(.callout)
                        Text(defaultHandlerSubtitle(controller.torrents.defaultHandlerStatus))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button(controller.torrents.defaultHandlerStatus.bothDefault ? "Default Active" : "Set as Default") {
                        Task { await controller.torrents.setAsDefaultTorrentHandler() }
                    }
                    .disabled(
                        !controller.torrents.defaultHandlerStatus.isAppBundle
                            || controller.torrents.defaultHandlerStatus.bothDefault
                    )
                }

                Toggle(
                    isOn: Binding(
                        get: { controller.torrents.skipAddConfirmation },
                        set: { controller.torrents.skipAddConfirmation = $0 }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Skip Add Torrent Confirmation Sheet")
                        Text("Adds magnet links and .torrent files immediately when the VPN is verified running.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                Toggle(
                    isOn: Binding(
                        get: { controller.torrents.showSpeedInMenuBar },
                        set: { controller.torrents.showSpeedInMenuBar = $0 }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Show Live Download Speed in Menu Bar")
                        Text("Displays compact download speed beside the Tunnel Crab icon while actively downloading.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                Toggle(
                    isOn: Binding(
                        get: { controller.torrents.notifyOnDownloadComplete },
                        set: { controller.torrents.notifyOnDownloadComplete = $0 }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Notify When Download Completes")
                        Text("Enables light background polling only while active downloads exist.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Section("Updates") {
                Toggle(isOn: $controller.autoUpdateChecksEnabled) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Check GitHub Releases Automatically")
                        Text("Opt-in; desktop app only (never auto-installs). Queries GitHub directly outside the VPN when enabled or when you click Check Now.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Installed version: \(controller.status.codeVersion)")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                        if let statusText = controller.updateCheckStatus {
                            Text(statusText)
                                .font(.caption)
                                .foregroundStyle(
                                    controller.availableUpdate != nil ? Color.accentColor : .secondary
                                )
                        }
                    }
                    Spacer()
                    Button(controller.isCheckingForUpdates ? "Checking…" : "Check Now") {
                        Task { await controller.checkForUpdates(userInitiated: true) }
                    }
                    .disabled(controller.isCheckingForUpdates)
                }
            }

            Section("Storage & Setup") {
                LabeledContent("State Directory") {
                    Text(controller.environment.stateDir.path)
                        .font(.callout.monospaced())
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                HStack {
                    Button("Open Data Folder") { controller.openDataFolder() }
                    Button("Open Monitor Log") { controller.openMonitorLog() }
                    Spacer()
                    Button("Run Setup Wizard…") {
                        controller.showSetupWizardOverride = true
                        onDismiss?()
                    }
                    .disabled(stackIsRunning)
                }
            }
        }
        .formStyle(.grouped)
    }

    // MARK: - Tab 2: VPN & Exit Countries

    private var vpnTab: some View {
        let savedMode = controller.configSnapshot?.value(for: "VPN_MODE", fallback: "port-forwarding")
            ?? controller.status.config.vpnMode ?? "port-forwarding"
        let savedCountries = Set(controller.countryCatalog?.selected ?? [])
        let offeredSet = Set((controller.countryCatalog?.countries ?? []).map(\.name))
        let compatibleSelected = offeredSet.isEmpty
            ? Array(model.selectedCountries).sorted()
            : model.selectedCountries.filter { offeredSet.contains($0) }.sorted()
        let isDirty = model.selectedVpnMode.rawValue != savedMode
            || model.selectedCountries != savedCountries

        return VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("VPN Mode")
                            .font(.callout.weight(.semibold))

                        VpnModePickerList(selection: $model.selectedVpnMode) { option in
                            model.vpnSavedMessage = nil
                            Task {
                                await controller.loadCountries(forMode: option.rawValue)
                            }
                        }
                    }

                    CountryPickerSection(controller: controller, model: model)
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 14)
            }

            Divider()

            HStack(spacing: 10) {
                if let msg = model.vpnSavedMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                } else if isDirty && stackIsRunning {
                    Text("Changes save now and apply after restarting VPN.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else if isDirty {
                    Text("Unsaved VPN changes.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    Text("VPN mode and country list match saved config.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer()

                if isDirty {
                    Button("Revert") {
                        model.syncFromController(controller, force: true)
                        model.vpnSavedMessage = nil
                    }
                }

                Button("Save VPN Settings") {
                    Task {
                        let csv = compatibleSelected.joined(separator: ",")
                        if let res = await controller.updateConfig(
                            arguments: [
                                "--vpn-mode", model.selectedVpnMode.rawValue,
                                "--countries", csv,
                            ]
                        ) {
                            model.selectedCountries = Set(compatibleSelected)
                            if res.requiresRestart && stackIsRunning {
                                model.vpnSavedMessage = "Saved — restart VPN to apply."
                            } else {
                                model.vpnSavedMessage = "VPN settings saved."
                            }
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(
                    !controller.canMutateStack
                        || !isDirty
                        || compatibleSelected.isEmpty
                        || (controller.countryCatalog != nil
                            && controller.countryCatalog?.mode != model.selectedVpnMode.rawValue)
                )
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            .background(Color(nsColor: .windowBackgroundColor))
        }
    }

    // MARK: - Tab 3: Security

    private var securityTab: some View {
        Form {
            Section("Proton WireGuard Private Key") {
                HStack {
                    Image(
                        systemName: controller.status.configured.wireguardKey
                            ? "checkmark.circle.fill"
                            : "exclamationmark.triangle.fill"
                    )
                    .foregroundStyle(
                        controller.status.configured.wireguardKey ? Color.green : Color.orange
                    )
                    VStack(alignment: .leading, spacing: 2) {
                        Text(
                            controller.status.configured.wireguardKey
                                ? "Private Key Installed"
                                : "Private Key Missing"
                        )
                        .font(.callout.weight(.medium))
                        Text("Stored privately in your state directory; never logged or committed.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("Replace from .conf…") {
                        let panel = NSOpenPanel()
                        panel.canChooseFiles = true
                        panel.canChooseDirectories = false
                        panel.allowsMultipleSelection = false
                        if panel.runModal() == .OK, let url = panel.url {
                            Task {
                                if await controller.replaceWireguardKey(confPath: url.path) {
                                    model.keySavedMessage = "WireGuard key replaced. Delete the downloaded .conf after verifying startup."
                                }
                            }
                        }
                    }
                    .disabled(stackIsRunning || !controller.canMutateStack)
                }

                if let msg = model.keySavedMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                }
            }

            Section("qBittorrent Web UI Password (Username: admin)") {
                Text("Updates both qBittorrent's PBKDF2 config hash and the local mode-600 Transfer HUD password secret.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                LabeledContent("New password") {
                    SecureField("", text: $model.newPassword, prompt: Text("Enter new password"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 265)
                        .disabled(stackIsRunning || !controller.canMutateStack)
                }
                LabeledContent("Confirm password") {
                    SecureField("", text: $model.confirmPassword, prompt: Text("Re-enter password"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 265)
                        .disabled(stackIsRunning || !controller.canMutateStack)
                }
                HStack {
                    if let msg = model.passwordSavedMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.green)
                    } else if !model.newPassword.isEmpty && model.newPassword != model.confirmPassword {
                        Text("Passwords do not match.")
                            .font(.caption)
                            .foregroundStyle(.red)
                    }
                    Spacer()
                    Button("Update Password") {
                        Task {
                            if await controller.updateQbtPassword(model.newPassword) {
                                model.newPassword = ""
                                model.confirmPassword = ""
                                model.passwordSavedMessage = "Password saved for user admin."
                            }
                        }
                    }
                    .disabled(
                        stackIsRunning
                            || !controller.canMutateStack
                            || model.newPassword.isEmpty
                            || model.newPassword != model.confirmPassword
                    )
                }
            }

            Section("Shared VPN Proxy Credentials") {
                HStack {
                    Image(
                        systemName: controller.status.proxy.credentialsConfigured
                            ? "checkmark.circle.fill"
                            : "circle.dashed"
                    )
                    .foregroundStyle(
                        controller.status.proxy.credentialsConfigured ? Color.green : Color.secondary
                    )
                    VStack(alignment: .leading, spacing: 2) {
                        Text(
                            controller.status.proxy.credentialsConfigured
                                ? "Proxy Credentials Installed"
                                : "Proxy Credentials Not Generated Yet"
                        )
                        .font(.callout.weight(.medium))
                        Text("Separate mode-600 client and upstream secrets under secrets/; rotated credentials take effect on next start.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("Rotate Credentials") {
                        Task {
                            if await controller.rotateProxyCredentials() {
                                model.proxyRotateMessage = "Rotated shared VPN proxy credentials."
                            }
                        }
                    }
                    .disabled(stackIsRunning || !controller.canMutateStack)
                }
                if let msg = model.proxyRotateMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                }
            }

            Section("Enforced Protections") {
                DisclosureGroup(
                    "Hardened defaults locked for leak protection",
                    isExpanded: $model.showEnforcedProtections
                ) {
                    VStack(alignment: .leading, spacing: 5) {
                        protectionRow("Kill switch & firewall", "Enabled inside Gluetun; outbound DNS and non-VPN egress blocked")
                        protectionRow("Namespace isolation", "qBittorrent shares Gluetun's netns; vpn-proxy stays outside Gluetun's netns")
                        protectionRow("Loopback bindings", "Web UI on 127.0.0.1:8080; optional proxy guard on 127.0.0.1:<port> with auth & SSRF blocks")
                        protectionRow("Control server", "Namespace loopback only; deny-all policy (401 on all routes)")
                        protectionRow("DNS & IPv6", "DNS-over-TLS with rebinding protection; IPv6 disabled; restart: \"no\"")
                        protectionRow(
                            "Tracker mode (\(controller.status.trackerMode.shortTitle))",
                            controller.status.trackerMode.enforcedSummary
                        )
                    }
                    .padding(.vertical, 4)
                }
            }
        }
        .formStyle(.grouped)
    }

    private func protectionRow(_ title: String, _ detail: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "checkmark.shield.fill")
                .font(.caption)
                .foregroundStyle(.green)
                .accessibilityHidden(true)
            Text(title)
                .font(.caption.weight(.medium))
                .frame(width: 140, alignment: .leading)
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer(minLength: 0)
        }
    }

    // MARK: - Tab 4: Runtime

    private var runtimeTab: some View {
        let savedProvider = controller.configSnapshot?.value(for: "PODMAN_COMPOSE_PROVIDER") ?? ""
        let providerChanged = model.podmanComposeProvider != savedProvider
        let isPodmanSaved = controller.status.runtime.engine == "podman"
            || controller.detectedRuntimes.contains(where: { $0.saved && $0.engine == "podman" })

        return Form {
            Section("Pinned Container Runtime") {
                if controller.detectedRuntimes.isEmpty {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("No local Docker or Podman runtimes detected.")
                                .font(.callout.weight(.medium))
                            Text("Start Docker Desktop, Colima, or a rootless Podman machine, then click Re-check.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("Open Docker Desktop") {
                            controller.openDockerDesktop()
                        }
                    }
                } else {
                    ForEach(controller.detectedRuntimes) { rt in
                        HStack(spacing: 10) {
                            Image(
                                systemName: rt.saved
                                    ? "checkmark.circle.fill"
                                    : (rt.running ? "circle" : "circle.dashed")
                            )
                            .foregroundStyle(
                                rt.saved ? Color.green : (rt.running ? Color.accentColor : Color.secondary)
                            )

                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text(rt.label)
                                        .font(.callout.weight(.medium))
                                    if rt.saved {
                                        Text("Active")
                                            .font(.caption2.weight(.semibold))
                                            .foregroundStyle(.green)
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 1.5)
                                            .background(
                                                Capsule(style: .continuous)
                                                    .fill(Color.green.opacity(0.14))
                                            )
                                    }
                                }
                                Text(
                                    rt.running
                                        ? "Running · \(rt.engine): \(rt.name)"
                                        : "Stopped · \(rt.engine): \(rt.name)"
                                )
                                .font(.caption)
                                .foregroundStyle(rt.running ? Color.secondary : Color.orange)
                            }

                            Spacer()

                            if rt.saved {
                                EmptyView()
                            } else if rt.running {
                                Button("Switch") {
                                    Task {
                                        if await controller.selectRuntime(rt) {
                                            model.runtimeSavedMessage = "Switched runtime to \(rt.label)."
                                        }
                                    }
                                }
                                .disabled(stackIsRunning || !controller.canMutateStack)
                            } else if rt.name == "desktop-linux" {
                                Button("Open Docker Desktop") {
                                    controller.openDockerDesktop()
                                }
                                .controlSize(.small)
                            }
                        }
                    }
                }

                HStack {
                    Button {
                        Task { await controller.detectRuntimes() }
                    } label: {
                        Label("Re-check Runtimes", systemImage: "arrow.clockwise")
                    }
                    .disabled(controller.busyOperation != nil)

                    Spacer()

                    if let msg = model.runtimeSavedMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.green)
                    }
                }
            }

            Section("Startup Behavior") {
                Toggle(
                    isOn: Binding(
                        get: { model.autoStartVm },
                        set: { newValue in
                            let previous = model.autoStartVm
                            model.autoStartVm = newValue
                            model.runtimeSavedMessage = nil
                            Task {
                                if await controller.updateConfig(
                                    arguments: ["--auto-start-vm", newValue ? "on" : "off"]
                                ) != nil {
                                    model.runtimeSavedMessage = newValue
                                        ? "Auto-Start VM enabled."
                                        : "Auto-Start VM disabled."
                                } else {
                                    model.autoStartVm = previous
                                }
                            }
                        }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Automatically Start Stopped Container VM")
                        Text("Wakes the pinned Colima, Docker Desktop, or rootless Podman machine on Start VPN without switching runtimes or changing global defaults.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .disabled(!controller.canMutateStack)
            }

            Section("Container Images") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Updates Gluetun, qBittorrent, and proxy images through the pinned runtime. Running stacks restart with live verification and automatic rollback on failure.")
                        .font(.caption)
                        .foregroundStyle(.secondary)

                    HStack(spacing: 8) {
                        if controller.busyOperation == .upgradingImages {
                            ProgressView()
                                .controlSize(.small)
                            Text("Updating images & verifying…")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        if stackIsRunning {
                            Button("Pull Only") {
                                runImageUpgrade(pullOnly: true)
                            }
                            .disabled(
                                !controller.canMutateStack
                                    || !controller.status.configured.runtimeSaved
                                    || controller.status.runtime.available == false
                            )
                            Button("Update & Restart") {
                                model.showUpgradeRestartConfirmation = true
                            }
                            .buttonStyle(.borderedProminent)
                            .disabled(
                                !controller.canMutateStack
                                    || !controller.status.configured.runtimeSaved
                                    || controller.status.runtime.available == false
                            )
                        } else {
                            Button("Update Images") {
                                runImageUpgrade(pullOnly: false)
                            }
                            .disabled(
                                !controller.canMutateStack
                                    || !controller.status.configured.runtimeSaved
                                    || controller.status.runtime.available == false
                            )
                        }
                    }

                    if let msg = model.imageUpgradeMessage {
                        Text(msg)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(
                                msg.contains("rolled back") || msg.contains("failed")
                                    ? Color.orange
                                    : Color.green
                            )
                    }

                    if let res = model.lastImageUpgradeResult {
                        VStack(alignment: .leading, spacing: 3) {
                            ForEach(res.images, id: \.image) { img in
                                let shortName = img.image.components(separatedBy: "/").last ?? img.image
                                if img.changed {
                                    Text(
                                        "\(shortName): \(shortDigest(img.beforeDigest ?? img.beforeId)) → \(shortDigest(img.afterDigest ?? img.afterId))"
                                    )
                                    .font(.caption2.monospaced())
                                    .foregroundStyle(.primary)
                                } else {
                                    Text("\(shortName): unchanged (\(shortDigest(img.afterDigest ?? img.afterId)))")
                                        .font(.caption2.monospaced())
                                        .foregroundStyle(.secondary)
                                }
                            }
                            if let hint = res.failure?.hint, !hint.isEmpty {
                                Text(hint)
                                    .font(.caption2)
                                    .foregroundStyle(.orange)
                            }
                        }
                        .padding(.top, 2)
                    }
                }
                .confirmationDialog(
                    "Update Container Images & Restart VPN?",
                    isPresented: $model.showUpgradeRestartConfirmation,
                    titleVisibility: .visible
                ) {
                    Button("Update & Restart") {
                        runImageUpgrade(pullOnly: false)
                    }
                    Button("Cancel", role: .cancel) {}
                } message: {
                    Text(
                        controller.status.profile == .full && controller.status.trackerMode == .privateTrackers
                            ? "If newer images are pulled, active transfers and shared proxy connections will briefly stop while the stack restarts and re-verifies. Previous images and qBittorrent config are restored automatically if verification fails.\n\nPrivate tracker reminder: some trackers take days or weeks to whitelist a newly released qBittorrent version."
                            : "If newer images are pulled, active transfers and shared proxy connections will briefly stop while the stack restarts and re-verifies. Previous images and qBittorrent config are restored automatically if verification fails."
                    )
                }
            }

            if isPodmanSaved || !savedProvider.isEmpty {
                Section("Podman Compose Provider") {
                    VStack(alignment: .leading, spacing: 6) {
                        LabeledContent("Compose Binary") {
                            HStack(spacing: 8) {
                                TextField(
                                    "",
                                    text: $model.podmanComposeProvider,
                                    prompt: Text("Auto-detect (leave blank)")
                                )
                                .labelsHidden()
                                .textFieldStyle(.roundedBorder)
                                .multilineTextAlignment(.leading)
                                .frame(width: 280)
                                .disabled(stackIsRunning || !controller.canMutateStack)
                                Button("Save") {
                                    Task {
                                        if await controller.updateConfig(
                                            arguments: [
                                                "--podman-compose-provider",
                                                model.podmanComposeProvider.trimmingCharacters(in: .whitespaces),
                                            ]
                                        ) != nil {
                                            model.runtimeSavedMessage = "Podman Compose provider updated."
                                        }
                                    }
                                }
                                .frame(width: 54)
                                .disabled(stackIsRunning || !controller.canMutateStack || !providerChanged)
                            }
                        }
                        Text("Optional absolute path to a Compose binary when using rootless Podman. Leave blank for auto-detection.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
        }
        .formStyle(.grouped)
    }

    // MARK: - Tab 5: Advanced

    private var advancedTab: some View {
        let geoip = controller.configSnapshot?.geoip

        return VStack(spacing: 0) {
            Form {
                Section("IP & Leak Verification") {
                    LabeledContent("VPN IP Check URL") {
                        TextField(
                            "",
                            text: $model.ipCheckUrl,
                            prompt: Text(verbatim: "https://api.ipify.org")
                        )
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 265)
                    }
                    LabeledContent("Host IP Check URL") {
                        TextField(
                            "",
                            text: $model.hostIpCheckUrl,
                            prompt: Text(verbatim: "Same as VPN URL (optional)")
                        )
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 265)
                    }
                    numericRow("Listen Recheck Delay", binding: $model.listenRecheckSeconds, unit: "seconds (default 2)")
                    Toggle(isOn: $controller.showHostIPsInManualChecks) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Show Full IP Addresses in Manual Checks")
                            Text("Passes SHOW_IPS=1 only when you click Verify Now in this app. Background monitor checks hide host and VM IPs and record only the VPN exit IP.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }

                Section("Startup & Non-Forwarded Port") {
                    numericRow("Unforwarded Listen Port", binding: $model.qbtUnforwardedPort, unit: "Standard / Secure Core")
                    numericRow("Startup Timeout", binding: $model.startupTimeoutSeconds, unit: "seconds (default 180)")
                }

                Section("Safety Monitor Tuning") {
                    numericRow("Polling Tick", binding: $model.monitorTickSeconds, unit: "seconds (default 20)")
                    numericRow("Min Check Cooldown", binding: $model.monitorMinCheckIntervalSeconds, unit: "seconds (default 60)")
                    numericRow("Unhealthy Grace Period", binding: $model.monitorUnhealthyGraceSeconds, unit: "seconds (default 180)")
                    numericRow("Backstop Full Check", binding: $model.monitorBackstopSeconds, unit: "seconds (default 86400)")
                    numericRow("Backstop Jitter", binding: $model.monitorBackstopJitterSeconds, unit: "seconds (default 1800)")
                    numericRow("Max Consecutive Unknowns", binding: $model.monitorMaxConsecutiveUnknown, unit: "checks (default 4)")

                    DisclosureGroup(
                        "Alert Command Hook (Power Users)",
                        isExpanded: $model.showAlertCommandSection
                    ) {
                        VStack(alignment: .leading, spacing: 6) {
                            TextField(
                                "",
                                text: $model.monitorAlertCommand,
                                prompt: Text(verbatim: "Optional shell command on alert")
                            )
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.leading)
                            .font(.callout.monospaced())
                            Text("Runs on your Mac whenever the safety monitor records an alert or leak shutdown. Leave blank to use native notifications and monitor.log.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        .padding(.top, 4)
                    }
                }

                Section("GeoIP Database") {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(geoipStatusTitle(geoip))
                                .font(.callout.weight(.medium))
                            Text("Offline DB-IP City Lite database used to label exit countries and cities locally.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button {
                            Task {
                                if await controller.refreshGeoIP() {
                                    model.advancedSavedMessage = "GeoIP database refreshed."
                                }
                            }
                        } label: {
                            Label("Refresh Now", systemImage: "arrow.clockwise")
                        }
                        .disabled(controller.busyOperation != nil)
                    }
                    numericRow("Max Database Age", binding: $model.geoipMaxAgeDays, unit: "days (default 35)")
                }

                Section("Troubleshooting & Diagnostics") {
                    Toggle(isOn: $model.diagnosticsIncludeCheck) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Include Live Verification Check")
                            Text("When the VPN is running, appends a redacted check-connection.sh summary (always hides host and VM IPs).")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Secrets, passwords, cookies, tokens, custom echo URLs, private paths, and public IPs are redacted automatically.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        HStack(spacing: 10) {
                            if controller.busyOperation == .exportingDiagnostics {
                                ProgressView()
                                    .controlSize(.small)
                                Text("Collecting…")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button {
                                model.diagnosticsMessage = nil
                                Task {
                                    if await controller.copyDiagnosticsToClipboard(
                                        includeCheck: model.diagnosticsIncludeCheck
                                    ) {
                                        model.diagnosticsMessage = "Redacted diagnostics copied to clipboard."
                                    }
                                }
                            } label: {
                                Label("Copy Report", systemImage: "doc.on.doc")
                            }
                            .disabled(controller.busyOperation != nil)
                            Button {
                                let panel = NSSavePanel()
                                panel.allowedContentTypes = [.plainText]
                                panel.nameFieldStringValue = Self.defaultDiagnosticsFilename()
                                panel.canCreateDirectories = true
                                if panel.runModal() == .OK, let url = panel.url {
                                    model.diagnosticsMessage = nil
                                    Task {
                                        if await controller.exportDiagnostics(
                                            to: url,
                                            includeCheck: model.diagnosticsIncludeCheck
                                        ) {
                                            model.diagnosticsMessage = "Saved redacted diagnostics."
                                        }
                                    }
                                }
                            } label: {
                                Label("Export Report…", systemImage: "square.and.arrow.up")
                            }
                            .disabled(controller.busyOperation != nil)
                        }
                    }
                    if let msg = model.diagnosticsMessage {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.green)
                    }
                }
            }
            .formStyle(.grouped)

            Divider()

            HStack(spacing: 10) {
                Button {
                    Task {
                        if await controller.resetConfig(keys: Self.advancedResetKeys) {
                            model.syncFromController(controller, force: true)
                            model.advancedSavedMessage = "Advanced settings reset to defaults."
                        }
                    }
                } label: {
                    Label("Reset Advanced to Defaults", systemImage: "arrow.counterclockwise")
                }
                .disabled(!controller.canMutateStack)

                if let msg = model.advancedSavedMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                        .lineLimit(1)
                }

                Spacer()

                Button("Save Advanced") {
                    Task { await saveAdvancedSettings() }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!controller.canMutateStack)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            .background(Color(nsColor: .windowBackgroundColor))
        }
    }

    private func numericRow(_ label: String, binding: Binding<String>, unit: String) -> some View {
        LabeledContent(label) {
            HStack(spacing: 8) {
                TextField("", text: binding)
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .multilineTextAlignment(.trailing)
                    .monospacedDigit()
                    .frame(width: 84)
                Text(unit)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(width: 173, alignment: .leading)
            }
        }
    }

    private func runImageUpgrade(pullOnly: Bool) {
        model.imageUpgradeMessage = nil
        model.lastImageUpgradeResult = nil
        Task {
            if let res = await controller.upgradeImages(pullOnly: pullOnly) {
                model.lastImageUpgradeResult = res
                let changedCount = res.images.filter(\.changed).count
                switch res.status {
                case "upgraded":
                    model.imageUpgradeMessage = "Updated \(changedCount) image(s) and verified tunnel."
                case "pulled":
                    model.imageUpgradeMessage = res.wasRunning
                        ? "Pulled \(changedCount) updated image(s). Restart VPN to apply."
                        : "Pulled \(changedCount) updated image(s). Start VPN to apply."
                case "up_to_date":
                    model.imageUpgradeMessage = "All container images are already up to date."
                case "rolled_back":
                    model.imageUpgradeMessage = "Update rolled back to previous verified images."
                case "failed":
                    model.imageUpgradeMessage = "Image update failed."
                default:
                    model.imageUpgradeMessage = "Image update status: \(res.status)."
                }
            }
        }
    }

    private func shortDigest(_ raw: String?) -> String {
        guard let raw, !raw.isEmpty else { return "none" }
        let stripped = raw.hasPrefix("sha256:") ? String(raw.dropFirst(7)) : raw
        return String(stripped.prefix(12))
    }

    static func defaultDiagnosticsFilename() -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd"
        formatter.locale = Locale(identifier: "en_US_POSIX")
        return "gluetun-stack-diagnostics-\(formatter.string(from: Date())).txt"
    }

    private func geoipStatusTitle(_ geoip: GeoIPStatus?) -> String {
        guard let geoip, geoip.exists else { return "Not downloaded yet" }
        let age = geoip.ageDays.map { "\($0) \($0 == 1 ? "day" : "days") old" } ?? "installed"
        return geoip.fresh ? "Up to date (\(age))" : "Refresh recommended (\(age))"
    }

    private static let advancedResetKeys: [String] = [
        "IP_CHECK_URL",
        "HOST_IP_CHECK_URL",
        "LISTEN_RECHECK_SECONDS",
        "QBT_UNFORWARDED_PORT",
        "STARTUP_TIMEOUT_SECONDS",
        "GEOIP_DB_MAX_AGE_DAYS",
        "MONITOR_TICK_SECONDS",
        "MONITOR_MIN_CHECK_INTERVAL_SECONDS",
        "MONITOR_UNHEALTHY_GRACE_SECONDS",
        "MONITOR_BACKSTOP_SECONDS",
        "MONITOR_BACKSTOP_JITTER_SECONDS",
        "MONITOR_MAX_CONSECUTIVE_UNKNOWN",
        "MONITOR_ALERT_COMMAND",
    ]

    private func saveAdvancedSettings() async {
        let pairs: [(String, String, String)] = [
            ("--ip-check-url", "IP_CHECK_URL", model.ipCheckUrl),
            ("--host-ip-check-url", "HOST_IP_CHECK_URL", model.hostIpCheckUrl),
            ("--listen-recheck", "LISTEN_RECHECK_SECONDS", model.listenRecheckSeconds),
            ("--qbt-unforwarded-port", "QBT_UNFORWARDED_PORT", model.qbtUnforwardedPort),
            ("--startup-timeout", "STARTUP_TIMEOUT_SECONDS", model.startupTimeoutSeconds),
            ("--geoip-max-age", "GEOIP_DB_MAX_AGE_DAYS", model.geoipMaxAgeDays),
            ("--monitor-tick", "MONITOR_TICK_SECONDS", model.monitorTickSeconds),
            ("--monitor-min-check-interval", "MONITOR_MIN_CHECK_INTERVAL_SECONDS", model.monitorMinCheckIntervalSeconds),
            ("--monitor-unhealthy-grace", "MONITOR_UNHEALTHY_GRACE_SECONDS", model.monitorUnhealthyGraceSeconds),
            ("--monitor-backstop", "MONITOR_BACKSTOP_SECONDS", model.monitorBackstopSeconds),
            ("--monitor-backstop-jitter", "MONITOR_BACKSTOP_JITTER_SECONDS", model.monitorBackstopJitterSeconds),
            ("--monitor-max-consecutive-unknown", "MONITOR_MAX_CONSECUTIVE_UNKNOWN", model.monitorMaxConsecutiveUnknown),
            ("--monitor-alert-command", "MONITOR_ALERT_COMMAND", model.monitorAlertCommand),
        ]

        var args: [String] = []
        for (flag, key, rawVal) in pairs {
            let trimmed = rawVal.trimmingCharacters(in: .whitespaces)
            let current = controller.configSnapshot?.value(for: key) ?? ""
            if trimmed != current {
                args.append(contentsOf: [flag, trimmed])
            }
        }
        guard !args.isEmpty else {
            model.advancedSavedMessage = "No changes to save."
            return
        }
        if let res = await controller.updateConfig(arguments: args) {
            model.advancedSavedMessage = (res.requiresRestart && stackIsRunning)
                ? "Saved — restart VPN to apply."
                : "Advanced settings saved."
        }
    }
}
