import AppKit
import GluetunStackCore
import SwiftUI

struct SettingsGeneralTab: View {
    @Bindable var controller: AppController
    @Bindable var powerGuard: PowerGuardManager
    @Bindable var model: SettingsViewModel
    let onDismiss: (() -> Void)?

    private var stackIsRunning: Bool {
        controller.status.state.isActiveOrTransitioning
    }

    private func lockedWhileRunning(_ key: StackConfigKey) -> Bool {
        stackIsRunning && (controller.configSnapshot?.requiresStop(for: key) ?? key.fallbackRequiresStop)
    }

    var body: some View {
        let snap = controller.configSnapshot
        let savedDownloads = snap?.value(for: .downloadsPath)
            ?? controller.status.config.downloadsPath ?? ""
        let savedWatchPath = snap?.value(for: .torrentWatchPath)
            ?? controller.status.config.torrentWatchPath ?? ""
        let savedTz = snap?.value(for: .timezone)
            ?? controller.status.config.tz ?? ""
        let localTz = snap?.localTz ?? TimeZone.current.identifier
        let downloadsChanged = model.downloadsPath != savedDownloads && !model.downloadsPath.isEmpty
        let watchTrimmed = model.torrentWatchPath.trimmingCharacters(in: .whitespaces)
        let watchChanged = watchTrimmed != savedWatchPath
        let tzChanged = model.timezone.trimmingCharacters(in: .whitespaces) != savedTz
            && !model.timezone.trimmingCharacters(in: .whitespaces).isEmpty

        return Form {
            Section("Downloads & Timezone") {
                let downloadsLocked = lockedWhileRunning(.downloadsPath)
                let watchLocked = lockedWhileRunning(.torrentWatchPath)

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
                            .disabled(downloadsLocked || !controller.canMutateStack)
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
                            .disabled(downloadsLocked || !controller.canMutateStack)
                            Button("Save") {
                                Task {
                                    let update = StackConfigUpdate([
                                        (.downloadsPath, model.downloadsPath),
                                    ])
                                    if await controller.updateConfig(update) != nil {
                                        model.generalSavedMessage = "Downloads folder updated."
                                    }
                                }
                            }
                            .frame(width: 54)
                            .disabled(downloadsLocked || !controller.canMutateStack || !downloadsChanged)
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
                            .disabled(watchLocked || !controller.canMutateStack)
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
                            .disabled(watchLocked || !controller.canMutateStack)
                            Button("Save") {
                                Task {
                                    if watchTrimmed.isEmpty {
                                        if await controller.resetConfig([.torrentWatchPath]) {
                                            model.torrentWatchPath = ""
                                            model.generalSavedMessage = "Watch folder cleared."
                                        }
                                    } else {
                                        let update = StackConfigUpdate([
                                            (.torrentWatchPath, watchTrimmed),
                                        ])
                                        if await controller.updateConfig(update) != nil {
                                            model.generalSavedMessage = "Watch folder updated."
                                        }
                                    }
                                }
                            }
                            .frame(width: 54)
                            .disabled(watchLocked || !controller.canMutateStack || !watchChanged)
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
                                    if await controller.resetConfig([.torrentWatchPath]) {
                                        model.torrentWatchPath = ""
                                        model.generalSavedMessage = "Watch folder cleared."
                                    }
                                }
                            }
                            .buttonStyle(.link)
                            .controlSize(.small)
                            .disabled(watchLocked || !controller.canMutateStack)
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
                                    let update = StackConfigUpdate([(.timezone, cleaned)])
                                    if await controller.updateConfig(update) != nil {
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

            profileAndProxySection(snap: snap)
            dnsSection(snap: snap)
            loginAndSafetySection
            menuBarSection
            powerAndAutomationSection
            completionHooksSection
            updatesSection
            storageSection
        }
        .formStyle(.grouped)
    }

    private func profileAndProxySection(snap: ConfigSnapshot?) -> some View {
        let profileLocked = lockedWhileRunning(.stackProfile)
        let proxyLocked = lockedWhileRunning(.vpnProxyEnabled)
        let savedProfile = StackProfile(
            rawValue: snap?.value(for: .stackProfile, fallback: "full")
                ?? controller.status.profile.rawValue
        ) ?? .full
        let savedTrackerMode = TrackerMode(
            rawValue: snap?.value(for: .trackerMode, fallback: "public")
                ?? controller.status.trackerMode.rawValue
        ) ?? .publicTrackers
        let savedProxyEnabled = (snap?.value(for: .vpnProxyEnabled, fallback: "0") == "1")
            || savedProfile == .vpnOnly
        let savedProxyPort = snap?.value(for: .vpnProxyPort, fallback: "8888")
            ?? String(controller.status.proxy.port)
        let savedSocks5Enabled = snap?.value(for: .vpnSocks5Enabled, fallback: "0") == "1"
        let savedSocks5Port = snap?.value(for: .vpnSocks5Port, fallback: "1080")
            ?? String(controller.status.proxy.socks5Port)
        let effectiveProxyEnabled = model.selectedProfile == .vpnOnly ? true : model.proxyEnabled
        let effectiveSocks5Enabled = effectiveProxyEnabled && model.socks5Enabled
        let proxyChanged = model.selectedProfile != savedProfile
            || effectiveProxyEnabled != savedProxyEnabled
            || model.proxyPort.trimmingCharacters(in: .whitespaces) != savedProxyPort
            || effectiveSocks5Enabled != savedSocks5Enabled
            || model.socks5Port.trimmingCharacters(in: .whitespaces) != savedSocks5Port

        return Section("Stack Profile & Shared VPN Proxy") {
            Picker("Stack Profile", selection: $model.selectedProfile) {
                ForEach(StackProfile.allCases) { profile in
                    Text(profile.title).tag(profile)
                }
            }
            .disabled(profileLocked || !controller.canMutateStack)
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
            .disabled(proxyLocked || !controller.canMutateStack || model.selectedProfile == .vpnOnly)

            if model.selectedProfile == .vpnOnly || model.proxyEnabled {
                LabeledContent("Proxy Port (127.0.0.1)") {
                    TextField("", text: $model.proxyPort, prompt: Text(verbatim: "8888"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 110)
                        .disabled(proxyLocked || !controller.canMutateStack)
                }

                Toggle(
                    isOn: Binding(
                        get: { model.socks5Enabled },
                        set: { model.socks5Enabled = $0; model.proxySavedMessage = nil }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Enable Guarded SOCKS5h Listener")
                        Text("RFC 1929 auth + SSRF guard on 127.0.0.1 (CONNECT only; ideal for IRC/XDCC and SSH).")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .disabled(proxyLocked || !controller.canMutateStack)

                if model.socks5Enabled {
                    LabeledContent("SOCKS5h Port (127.0.0.1)") {
                        TextField("", text: $model.socks5Port, prompt: Text(verbatim: "1080"))
                            .labelsHidden()
                            .textFieldStyle(.roundedBorder)
                            .multilineTextAlignment(.leading)
                            .frame(width: 110)
                            .disabled(proxyLocked || !controller.canMutateStack)
                    }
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
                        let s5Port = model.socks5Port.trimmingCharacters(in: .whitespaces)
                        var update = StackConfigUpdate()
                        update.set(.stackProfile, model.selectedProfile.rawValue)
                        update.setOnOff(.vpnProxyEnabled, effectiveProxyEnabled)
                        update.setOnOff(.vpnSocks5Enabled, effectiveSocks5Enabled)
                        if effectiveProxyEnabled {
                            update.set(.vpnProxyPort, port)
                        }
                        if effectiveSocks5Enabled {
                            update.set(.vpnSocks5Port, s5Port)
                        }
                        if let res = await controller.updateConfig(update) {
                            model.syncFromController(controller, force: true)
                            if let firstWarn = res.warnings.first {
                                model.proxySavedMessage = "Saved (\(firstWarn))."
                            } else {
                                model.proxySavedMessage = "Profile and proxy settings saved."
                            }
                        }
                    }
                }
                .disabled(proxyLocked || !controller.canMutateStack || !proxyChanged)
            }
        }
    }

    private func dnsSection(snap: ConfigSnapshot?) -> some View {
        let dnsLocked = lockedWhileRunning(.dnsUpstreamResolvers)
        let savedResolvers = snap?.value(
            for: .dnsUpstreamResolvers, fallback: "cloudflare,quad9"
        ) ?? "cloudflare,quad9"
        let savedAds = snap?.value(for: .dnsBlockAds, fallback: "off") == "on"
        let savedSurv = snap?.value(for: .dnsBlockSurveillance, fallback: "off") == "on"
        let targetResolvers = model.dnsPreset == .custom
            ? model.customDnsResolvers.trimmingCharacters(in: .whitespaces)
            : model.dnsPreset.rawValue
        let dnsChanged = targetResolvers != savedResolvers
            || model.dnsBlockAds != savedAds
            || model.dnsBlockSurveillance != savedSurv

        return Section("DNS Privacy & Content Blocking") {
            Picker("DoT Upstream Preset", selection: $model.dnsPreset) {
                ForEach(DnsResolverPreset.allCases) { preset in
                    Text(preset.title).tag(preset)
                }
            }
            .disabled(dnsLocked || !controller.canMutateStack)
            .onChange(of: model.dnsPreset) { _, newValue in
                if newValue != .custom {
                    model.customDnsResolvers = newValue.rawValue
                }
                model.dnsSavedMessage = nil
            }

            if model.dnsPreset == .custom {
                LabeledContent("Allowlisted DoT Providers") {
                    TextField("", text: $model.customDnsResolvers, prompt: Text(verbatim: "quad9,libredns"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .disabled(dnsLocked || !controller.canMutateStack)
                        .onChange(of: model.customDnsResolvers) { _, _ in
                            model.dnsSavedMessage = nil
                        }
                }
            }

            Toggle(
                isOn: Binding(
                    get: { model.dnsBlockAds },
                    set: { model.dnsBlockAds = $0; model.dnsSavedMessage = nil }
                )
            ) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Block Ads (BLOCK_ADS)")
                    Text("Blocks ad domains via Gluetun's DoT server. May affect some public trackers or web seeds.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .disabled(dnsLocked || !controller.canMutateStack)

            Toggle(
                isOn: Binding(
                    get: { model.dnsBlockSurveillance },
                    set: { model.dnsBlockSurveillance = $0; model.dnsSavedMessage = nil }
                )
            ) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Block Surveillance (BLOCK_SURVEILLANCE)")
                    Text("Blocks known telemetry and surveillance domains via Gluetun's DoT server.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .disabled(dnsLocked || !controller.canMutateStack)

            HStack {
                if let msg = model.dnsSavedMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                } else {
                    Text("Mandatory: DNS-over-TLS, IPv6-off, BLOCK_MALICIOUS=on, and DNS rebinding protection.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button("Save") {
                    Task {
                        var update = StackConfigUpdate()
                        update.set(.dnsUpstreamResolvers, targetResolvers)
                        update.setOnOff(.dnsBlockAds, model.dnsBlockAds)
                        update.setOnOff(.dnsBlockSurveillance, model.dnsBlockSurveillance)
                        if await controller.updateConfig(update) != nil {
                            model.syncFromController(controller, force: true)
                            model.dnsSavedMessage = "DNS privacy settings saved."
                        }
                    }
                }
                .disabled(dnsLocked || !controller.canMutateStack || !dnsChanged || targetResolvers.isEmpty)
            }
        }
    }

    private var loginAndSafetySection: some View {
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
    }

    private var menuBarSection: some View {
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

                Toggle(isOn: $controller.showCountryFlags) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Show Country Flags Beside Exit Locations")
                        Text("Displays regional flag emojis beside VPN exit countries, quick country switcher entries, and swarm peers.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(.top, 4)
            }
        }
    }

    private var powerAndAutomationSection: some View {
        Section("Power & Automation") {
            Toggle(isOn: $powerGuard.preventIdleSleepWhileDownloading) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Prevent Idle Sleep While Downloading")
                    Text("Keeps container VM networking alive during active downloads (display may still sleep). Releases immediately when downloads finish or pause.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Toggle(isOn: $powerGuard.preventIdleSleepWhileSeeding) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Also Prevent Idle Sleep While Actively Uploading")
                    Text("Extends idle-sleep prevention while actively uploading to peers (idle seeding with no peers does not keep the Mac awake).")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .disabled(!powerGuard.preventIdleSleepWhileDownloading)

            VStack(alignment: .leading, spacing: 6) {
                Toggle(isOn: $powerGuard.batteryGuardEnabled) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Battery Guard")
                        Text("Automatically pauses idle-sleep prevention when unplugged at or below the threshold. Current power: \(powerGuard.batterySnapshot.summaryLabel).")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .disabled(!powerGuard.preventIdleSleepWhileDownloading)

                if powerGuard.preventIdleSleepWhileDownloading && powerGuard.batteryGuardEnabled {
                    LabeledContent("Pause Below Battery Level") {
                        Picker("", selection: $powerGuard.batteryGuardThresholdPercent) {
                            ForEach(PowerGuardManager.thresholdOptions, id: \.self) { pct in
                                Text("\(pct)%").tag(pct)
                            }
                        }
                        .labelsHidden()
                        .frame(width: 96)
                    }
                }
            }

            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("macOS Shortcuts & Focus Mode")
                        .font(.callout)
                    Text("Use Shortcuts.app for Start/Stop VPN, Rotate IP, Switch Country, Toggle Turtle Mode, Add Torrent, and Status, or add a Focus Filter in System Settings → Focus.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button("Open Shortcuts") {
                    let shortcutsURL = URL(fileURLWithPath: "/System/Applications/Shortcuts.app")
                    NSWorkspace.shared.openApplication(at: shortcutsURL, configuration: .init())
                }
            }
        }
    }

    private var completionHooksSection: some View {
        Section("Host-Side Completion Hooks & Notifications") {
            Text("Runs strictly on your Mac outside containers using host-owned .env and mode-600 secrets. qBittorrent's container AutoRun stays disabled.")
                .font(.caption)
                .foregroundStyle(.secondary)

            LabeledContent("Finder Tag on Complete") {
                Picker("", selection: $model.completeFinderTag) {
                    Text("None").tag("")
                    ForEach(["Green", "Blue", "Purple", "Orange", "Red", "Yellow", "Gray"], id: \.self) { tag in
                        Text(tag).tag(tag)
                    }
                }
                .labelsHidden()
                .frame(width: 150)
            }

            Toggle(isOn: $model.completeWebhookEnabled) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Send Redacted Push Webhook")
                    Text("Sends only torrent name, hash, category, and size (no tracker URLs, peer IPs, or local paths). Direct host webhooks use your Mac's normal network unless routed via the shared VPN proxy.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            if model.completeWebhookEnabled {
                LabeledContent("Webhook Format") {
                    Picker("", selection: $model.completeWebhookFormat) {
                        Text("Generic JSON").tag("generic")
                        Text("ntfy").tag("ntfy")
                        Text("Discord").tag("discord")
                        Text("Pushover").tag("pushover")
                    }
                    .labelsHidden()
                    .frame(width: 150)
                }

                Toggle(isOn: $model.completeWebhookViaProxy) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Route Webhook Through Shared VPN Proxy")
                        Text("Sends webhook HTTPS requests through the local 127.0.0.1 VPN proxy guard instead of your Mac's direct connection (requires Shared HTTP/HTTPS Proxy enabled).")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                LabeledContent("Webhook URL (mode-600 secret)") {
                    HStack(spacing: 6) {
                        SecureField(
                            "",
                            text: $model.completeWebhookUrlInput,
                            prompt: Text(
                                controller.status.completionHooks.webhookUrlConfigured
                                    ? "Configured (enter new https:// URL to replace)"
                                    : "https://ntfy.sh/your-topic"
                            )
                        )
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 240)
                        Button("Save URL") {
                            let url = model.completeWebhookUrlInput.trimmingCharacters(in: .whitespacesAndNewlines)
                            guard !url.isEmpty else { return }
                            Task {
                                if await controller.saveCompletionWebhookURL(url) {
                                    model.completeWebhookUrlInput = ""
                                    model.hooksSavedMessage = "Webhook URL saved to mode-600 secret."
                                }
                            }
                        }
                        .disabled(
                            !controller.canMutateStack
                                || model.completeWebhookUrlInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        )
                        if controller.status.completionHooks.webhookUrlConfigured {
                            Button("Clear") {
                                Task {
                                    if await controller.clearCompletionWebhookURL() {
                                        model.hooksSavedMessage = "Webhook URL secret cleared."
                                    }
                                }
                            }
                            .disabled(!controller.canMutateStack)
                        }
                    }
                }
            }

            LabeledContent("Host Command (optional)") {
                TextField(
                    "",
                    text: $model.completeCommand,
                    prompt: Text("e.g. /Users/you/bin/on-complete.sh")
                )
                .labelsHidden()
                .textFieldStyle(.roundedBorder)
                .frame(width: 280)
            }

            LabeledContent("Hook Timeout (seconds)") {
                TextField("", text: $model.completeTimeoutSeconds, prompt: Text("30"))
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 80)
            }

            HStack(spacing: 10) {
                Button("Save Completion Hooks") {
                    Task {
                        let tagArg = model.completeFinderTag.isEmpty ? "none" : model.completeFinderTag
                        let cmdArg = model.completeCommand.trimmingCharacters(in: .whitespacesAndNewlines)
                        let timeoutArg = model.completeTimeoutSeconds.trimmingCharacters(in: .whitespacesAndNewlines)
                        var update = StackConfigUpdate()
                        update.set(.completeFinderTag, tagArg)
                        update.setOnOff(.completeWebhookEnabled, model.completeWebhookEnabled)
                        update.set(.completeWebhookFormat, model.completeWebhookFormat)
                        update.setOnOff(.completeWebhookViaProxy, model.completeWebhookViaProxy)
                        update.set(.completeCommand, cmdArg.isEmpty ? "none" : cmdArg)
                        update.set(.completeTimeoutSeconds, timeoutArg.isEmpty ? "30" : timeoutArg)
                        if await controller.updateConfig(update) != nil {
                            model.hooksSavedMessage = "Completion hook settings saved."
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(!controller.canMutateStack)

                Button("Test Hooks") {
                    Task {
                        let res = await controller.testCompletionHooks()
                        model.hooksTestSucceeded = res.ok
                        model.hooksTestMessage = res.message
                    }
                }
                .disabled(!controller.status.completionHooks.anyEnabled)

                if let msg = model.hooksSavedMessage {
                    Text(msg).font(.caption).foregroundStyle(.green)
                }
                if let testMsg = model.hooksTestMessage {
                    Text(testMsg)
                        .font(.caption)
                        .foregroundStyle(model.hooksTestSucceeded ? Color.green : Color.orange)
                }
            }
        }
    }

    private var updatesSection: some View {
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
    }

    private var storageSection: some View {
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
}
