import AppKit
import GluetunStackCore
import SwiftUI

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
    @Published public var timezone: String = ""
    @Published public var generalSavedMessage: String?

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
    @Published public var showEnforcedProtections: Bool = false

    // Runtime
    @Published public var podmanComposeProvider: String = ""
    @Published public var runtimeSavedMessage: String?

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
            timezone = snap.value(for: "TZ", fallback: snap.localTz)
            if let mode = VpnModeOption(rawValue: snap.value(for: "VPN_MODE", fallback: "port-forwarding")) {
                selectedVpnMode = mode
            }
            podmanComposeProvider = snap.value(for: "PODMAN_COMPOSE_PROVIDER")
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
            timezone = controller.status.config.tz ?? TimeZone.current.identifier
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

    private func stopFirstMessage(for tab: SettingsTab) -> String {
        switch tab {
        case .general:
            return "Changing the downloads folder or running Setup Wizard requires stopping the VPN first. Timezone changes can be saved now."
        case .security:
            return "Replacing your WireGuard private key or qBittorrent password requires stopping the VPN first."
        case .runtime:
            return "Switching container runtimes or Podman Compose provider requires stopping the VPN first."
        default:
            return "Stop the VPN first to modify locked host settings."
        }
    }

    // MARK: - Tab 1: General

    private var generalTab: some View {
        let savedDownloads = controller.configSnapshot?.value(for: "DOWNLOADS_PATH")
            ?? controller.status.config.downloadsPath ?? ""
        let savedTz = controller.configSnapshot?.value(for: "TZ")
            ?? controller.status.config.tz ?? ""
        let localTz = controller.configSnapshot?.localTz ?? TimeZone.current.identifier
        let downloadsChanged = model.downloadsPath != savedDownloads && !model.downloadsPath.isEmpty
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

            Section("Enforced Protections") {
                DisclosureGroup(
                    "Hardened defaults locked for leak protection",
                    isExpanded: $model.showEnforcedProtections
                ) {
                    VStack(alignment: .leading, spacing: 5) {
                        protectionRow("Kill switch & firewall", "Enabled inside Gluetun; outbound DNS and non-VPN egress blocked")
                        protectionRow("Namespace isolation", "qBittorrent shares Gluetun's network namespace (service:gluetun)")
                        protectionRow("Web UI binding", "Loopback only (127.0.0.1:8080)")
                        protectionRow("Control server", "Namespace loopback only; deny-all policy (401 on all routes)")
                        protectionRow("IPv6 & restart policy", "IPv6 disabled; restart: \"no\" prevents unverified auto-recovery")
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
