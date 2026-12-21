import GluetunStackCore
import SwiftUI

/// Tunnel settings: mode, exit countries, servers, stack profile and shared
/// proxy, DNS and MTU. Edits stay local until the pane's single Save, which
/// sends only the keys that changed.
struct SettingsVpnTab: View {
    var controller: AppController
    @Bindable var model: SettingsViewModel

    private var stackIsRunning: Bool {
        controller.status.state.isActiveOrTransitioning
    }

    private func lockedWhileRunning(_ key: StackConfigKey) -> Bool {
        stackIsRunning && (controller.configSnapshot?.requiresStop(for: key) ?? key.fallbackRequiresStop)
    }

    var body: some View {
        let draft = VpnPaneDraft(controller: controller, model: model)

        return VStack(spacing: 0) {
            Form {
                Section("VPN Mode") {
                    VpnModePickerList(selection: $model.selectedVpnMode, framed: false) { option in
                        Task {
                            await controller.loadCountries(forMode: option.rawValue)
                        }
                    }
                    if draft.modeConflictsWithProfile {
                        SettingsFeedbackLabel(
                            "Port Forwarding isn't available with the VPN Only profile. Choose Standard or Secure Core.",
                            kind: .warning
                        )
                    }
                }

                Section {
                    CountryPickerSection(controller: controller, model: model)
                }

                serversSection
                profileAndProxySection(draft: draft)
                dnsSection(draft: draft)
                mtuSection
            }
            .formStyle(.grouped)

            SettingsSaveBar(
                feedback: model.vpnFeedback ?? draft.pendingFeedback(stackIsRunning: stackIsRunning),
                isDirty: draft.isDirty,
                canSave: draft.canSave(
                    canMutate: controller.canMutateStack,
                    profileLocked: lockedWhileRunning(.stackProfile) || lockedWhileRunning(.vpnProxyEnabled),
                    dnsLocked: lockedWhileRunning(.dnsUpstreamResolvers)
                ),
                onRevert: revert,
                onSave: { save(draft) }
            )
        }
        .onChange(of: draft.isDirty) { _, dirty in
            if dirty {
                model.vpnFeedback = nil
            }
        }
    }

    // MARK: - Sections

    private var serversSection: some View {
        Section {
            LabeledContent("Cities") {
                clearableField(
                    text: $model.serverCities,
                    prompt: "All cities, e.g. Zurich, Tokyo"
                )
            }
            LabeledContent("Hostnames") {
                clearableField(
                    text: $model.serverHostnames,
                    prompt: "Any server, e.g. ch-01.protonvpn.net"
                )
            }
        } header: {
            Text("Servers")
        } footer: {
            SettingsFooter {
                Text("Optional. Separate several entries with commas.")
            }
        }
    }

    private func profileAndProxySection(draft: VpnPaneDraft) -> some View {
        let locked = lockedWhileRunning(.stackProfile) || lockedWhileRunning(.vpnProxyEnabled)
        let isVpnOnly = model.selectedProfile == .vpnOnly

        return Section {
            Picker("Stack Profile", selection: $model.selectedProfile) {
                ForEach(StackProfile.allCases) { profile in
                    Text(profile.title).tag(profile)
                }
            }
            .disabled(locked || !controller.canMutateStack)
            .onChange(of: model.selectedProfile) { _, newValue in
                guard newValue == .vpnOnly else { return }
                // VPN Only always serves the proxy and never forwards a port,
                // so the dependent choices follow the profile.
                model.proxyEnabled = true
                if model.selectedVpnMode == .portForwarding {
                    model.selectedVpnMode = .portForwardingOff
                    Task {
                        await controller.loadCountries(forMode: VpnModeOption.portForwardingOff.rawValue)
                    }
                }
            }

            Toggle(
                isOn: Binding(
                    get: { isVpnOnly ? true : model.proxyEnabled },
                    set: { model.proxyEnabled = $0 }
                )
            ) {
                SettingLabel(
                    "Shared HTTP/HTTPS Proxy",
                    detail: isVpnOnly
                        ? "Always on with VPN Only: it's how other apps reach the VPN."
                        : "Lets other apps on this Mac send traffic through the VPN via 127.0.0.1."
                )
            }
            .help("Runs an isolated proxy guard on 127.0.0.1 with an internal-only container network.")
            .disabled(locked || !controller.canMutateStack || isVpnOnly)

            if isVpnOnly || model.proxyEnabled {
                LabeledContent("Proxy Port") {
                    portField(text: $model.proxyPort, prompt: "8888")
                        .disabled(locked || !controller.canMutateStack)
                }

                Toggle(isOn: $model.socks5Enabled) {
                    SettingLabel(
                        "SOCKS5h Listener",
                        detail: "A password-protected SOCKS5 proxy on 127.0.0.1, for IRC/XDCC clients and SSH."
                    )
                }
                .help("RFC 1929 username and password auth with an SSRF guard; CONNECT only.")
                .disabled(locked || !controller.canMutateStack)

                if model.socks5Enabled {
                    LabeledContent("SOCKS5h Port") {
                        portField(text: $model.socks5Port, prompt: "1080")
                            .disabled(locked || !controller.canMutateStack)
                    }
                }
            }
        } header: {
            Text("Stack Profile & Shared Proxy")
        } footer: {
            SettingsFooter {
                Text(
                    isVpnOnly
                        ? "VPN Only runs without qBittorrent; other apps use the VPN through the shared proxy."
                        : "Send another app through the VPN with gluetun-stack run -- <command>, or copy the proxy URL from the Dashboard."
                )
            }
        }
    }

    private func dnsSection(draft: VpnPaneDraft) -> some View {
        let locked = lockedWhileRunning(.dnsUpstreamResolvers)

        return Section {
            Picker("DNS-over-TLS Provider", selection: $model.dnsPreset) {
                ForEach(DnsResolverPreset.allCases) { preset in
                    Text(preset.title).tag(preset)
                }
            }
            .disabled(locked || !controller.canMutateStack)
            .onChange(of: model.dnsPreset) { _, newValue in
                if newValue != .custom {
                    model.customDnsResolvers = newValue.rawValue
                }
            }

            if model.dnsPreset == .custom {
                LabeledContent("Providers") {
                    TextField("", text: $model.customDnsResolvers, prompt: Text(verbatim: "quad9,libredns"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.leading)
                        .frame(width: 240)
                        .disabled(locked || !controller.canMutateStack)
                }
            }

            Toggle(isOn: $model.dnsBlockAds) {
                SettingLabel(
                    "Block Ads",
                    detail: "Filters ad domains in the VPN's DNS. Some public trackers or web seeds may stop resolving."
                )
            }
            .help("Gluetun BLOCK_ADS")
            .disabled(locked || !controller.canMutateStack)

            Toggle(isOn: $model.dnsBlockSurveillance) {
                SettingLabel(
                    "Block Surveillance",
                    detail: "Filters known telemetry and surveillance domains in the VPN's DNS."
                )
            }
            .help("Gluetun BLOCK_SURVEILLANCE")
            .disabled(locked || !controller.canMutateStack)
        } header: {
            Text("DNS")
        } footer: {
            SettingsFooter {
                Text("Always on: DNS over TLS, malicious-domain blocking and DNS rebinding protection. IPv6 stays off.")
            }
        }
    }

    private var mtuSection: some View {
        Section {
            LabeledContent("WireGuard MTU") {
                HStack(spacing: 8) {
                    TextField("", text: $model.wireguardMtu, prompt: Text("Automatic"))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .multilineTextAlignment(.trailing)
                        .monospacedDigit()
                        .frame(width: 96)
                    Menu("Presets") {
                        ForEach(["1420", "1380", "1320", "1280"], id: \.self) { preset in
                            Button(preset) { model.wireguardMtu = preset }
                        }
                        Divider()
                        Button("Automatic") { model.wireguardMtu = "" }
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                }
            }
        } header: {
            Text("Connection Tuning")
        } footer: {
            SettingsFooter {
                Text("Between 1280 and 1420. A lower value (1320 or 1280) can fix stalled TLS handshakes on PPPoE, mobile hotspots or hotel Wi-Fi. Every check verifies the live tunnel's MTU.")
            }
        }
    }

    // MARK: - Fields

    private func clearableField(text: Binding<String>, prompt: String) -> some View {
        HStack(spacing: 6) {
            TextField("", text: text, prompt: Text(prompt))
                .labelsHidden()
                .textFieldStyle(.roundedBorder)
                .multilineTextAlignment(.leading)
                .frame(width: 260)
            Button {
                text.wrappedValue = ""
            } label: {
                Image(systemName: "xmark.circle.fill")
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.borderless)
            .opacity(text.wrappedValue.isEmpty ? 0 : 1)
            .disabled(text.wrappedValue.isEmpty)
            .help("Clear")
            .accessibilityLabel("Clear")
        }
    }

    private func portField(text: Binding<String>, prompt: String) -> some View {
        TextField("", text: text, prompt: Text(verbatim: prompt))
            .labelsHidden()
            .textFieldStyle(.roundedBorder)
            .multilineTextAlignment(.trailing)
            .monospacedDigit()
            .frame(width: 80)
    }

    // MARK: - Commit

    private func revert() {
        model.syncVpnFromController(controller)
        model.vpnFeedback = nil
        let savedMode = model.selectedVpnMode.rawValue
        Task { await controller.loadCountries(forMode: savedMode) }
    }

    private func save(_ draft: VpnPaneDraft) {
        let update = draft.configUpdate()
        guard !update.isEmpty else { return }
        model.vpnFeedback = nil
        Task {
            if let res = await controller.updateConfig(update) {
                model.syncVpnFromController(controller)
                if let warning = res.warnings.first {
                    model.vpnFeedback = SettingsFeedback(
                        "Saved. \(ConfigWarningText.humanized(warning))",
                        kind: .warning
                    )
                } else if res.requiresRestart && stackIsRunning {
                    model.vpnFeedback = SettingsFeedback("Saved. Restart the VPN to apply.", kind: .info)
                } else {
                    model.vpnFeedback = SettingsFeedback("VPN settings saved.")
                }
            }
        }
    }
}

/// The VPN pane's unsaved edits compared with the saved configuration,
/// grouped the way the backend validates them.
struct VpnPaneDraft {
    let modeChanged: Bool
    let countriesChanged: Bool
    let citiesChanged: Bool
    let hostnamesChanged: Bool
    let mtuChanged: Bool
    let profileOrProxyChanged: Bool
    let dnsChanged: Bool
    let modeConflictsWithProfile: Bool
    let countryCatalogMatchesMode: Bool

    private let selectedMode: VpnModeOption
    private let compatibleCountries: [String]
    private let cities: String
    private let hostnames: String
    private let mtu: String
    private let profile: StackProfile
    private let proxyEnabled: Bool
    private let socks5Enabled: Bool
    private let proxyPort: String
    private let socks5Port: String
    private let resolvers: String
    private let blockAds: Bool
    private let blockSurveillance: Bool

    @MainActor
    init(controller: AppController, model: SettingsViewModel) {
        let snap = controller.configSnapshot
        let config = controller.status.config
        func trimmed(_ value: String) -> String {
            value.trimmingCharacters(in: .whitespacesAndNewlines)
        }

        let savedMode = snap?.value(for: .vpnMode, fallback: "port-forwarding")
            ?? config.vpnMode ?? "port-forwarding"
        let savedCities = snap?.value(for: .serverCities) ?? config.serverCities ?? ""
        let savedHostnames = snap?.value(for: .serverHostnames) ?? config.serverHostnames ?? ""
        let savedMtu = snap?.value(for: .wireguardMtu) ?? config.wireguardMtu ?? ""
        let savedCountries = Set(controller.countryCatalog?.selected ?? [])
        let offered = Set((controller.countryCatalog?.countries ?? []).map(\.name))

        selectedMode = model.selectedVpnMode
        compatibleCountries = offered.isEmpty
            ? Array(model.selectedCountries).sorted()
            : model.selectedCountries.filter { offered.contains($0) }.sorted()
        cities = trimmed(model.serverCities)
        hostnames = trimmed(model.serverHostnames)
        mtu = trimmed(model.wireguardMtu)

        modeChanged = model.selectedVpnMode.rawValue != savedMode
        countriesChanged = model.selectedCountries != savedCountries
        citiesChanged = cities != savedCities
        hostnamesChanged = hostnames != savedHostnames
        mtuChanged = mtu != savedMtu
        countryCatalogMatchesMode = controller.countryCatalog == nil
            || controller.countryCatalog?.mode == model.selectedVpnMode.rawValue

        let savedProfile = StackProfile(
            rawValue: snap?.value(for: .stackProfile, fallback: "full")
                ?? controller.status.profile.rawValue
        ) ?? .full
        let savedProxyEnabled = (snap?.value(for: .vpnProxyEnabled, fallback: "0") == "1")
            || savedProfile == .vpnOnly
        let savedProxyPort = snap?.value(for: .vpnProxyPort, fallback: "8888")
            ?? String(controller.status.proxy.port)
        let savedSocks5Enabled = snap?.value(for: .vpnSocks5Enabled, fallback: "0") == "1"
        let savedSocks5Port = snap?.value(for: .vpnSocks5Port, fallback: "1080")
            ?? String(controller.status.proxy.socks5Port)

        profile = model.selectedProfile
        proxyEnabled = model.selectedProfile == .vpnOnly ? true : model.proxyEnabled
        socks5Enabled = proxyEnabled && model.socks5Enabled
        proxyPort = trimmed(model.proxyPort)
        socks5Port = trimmed(model.socks5Port)
        profileOrProxyChanged = profile != savedProfile
            || proxyEnabled != savedProxyEnabled
            || (proxyEnabled && proxyPort != savedProxyPort)
            || socks5Enabled != savedSocks5Enabled
            || (socks5Enabled && socks5Port != savedSocks5Port)

        let savedResolvers = snap?.value(for: .dnsUpstreamResolvers, fallback: "cloudflare,quad9")
            ?? "cloudflare,quad9"
        let savedAds = snap?.value(for: .dnsBlockAds, fallback: "off") == "on"
        let savedSurveillance = snap?.value(for: .dnsBlockSurveillance, fallback: "off") == "on"
        resolvers = model.dnsPreset == .custom ? trimmed(model.customDnsResolvers) : model.dnsPreset.rawValue
        blockAds = model.dnsBlockAds
        blockSurveillance = model.dnsBlockSurveillance
        dnsChanged = resolvers != savedResolvers
            || blockAds != savedAds
            || blockSurveillance != savedSurveillance

        // The backend rejects an explicit Port Forwarding mode together with
        // the VPN Only profile.
        modeConflictsWithProfile = model.selectedProfile == .vpnOnly
            && model.selectedVpnMode == .portForwarding
            && modeChanged
    }

    var tunnelChanged: Bool {
        modeChanged || countriesChanged || citiesChanged || hostnamesChanged || mtuChanged
    }

    var isDirty: Bool {
        tunnelChanged || profileOrProxyChanged || dnsChanged
    }

    func canSave(canMutate: Bool, profileLocked: Bool, dnsLocked: Bool) -> Bool {
        guard canMutate, isDirty, !modeConflictsWithProfile else { return false }
        if profileOrProxyChanged && profileLocked { return false }
        if dnsChanged && (dnsLocked || resolvers.isEmpty) { return false }
        if tunnelChanged && (compatibleCountries.isEmpty || !countryCatalogMatchesMode) { return false }
        return true
    }

    /// What the save bar says while edits are pending and nothing was saved yet.
    func pendingFeedback(stackIsRunning: Bool) -> SettingsFeedback? {
        guard isDirty else { return nil }
        if stackIsRunning && (profileOrProxyChanged || dnsChanged) {
            return SettingsFeedback("Stop the VPN to save profile, proxy or DNS changes.", kind: .warning)
        }
        if dnsChanged && resolvers.isEmpty {
            return SettingsFeedback("Enter at least one DNS-over-TLS provider.", kind: .warning)
        }
        if tunnelChanged && compatibleCountries.isEmpty {
            return SettingsFeedback("Select at least one exit country for this mode.", kind: .warning)
        }
        if stackIsRunning {
            return SettingsFeedback("Saved changes apply after a VPN restart.", kind: .info)
        }
        return nil
    }

    /// Only changed keys are sent, so an untouched mode is never re-sent
    /// alongside a profile switch.
    func configUpdate() -> StackConfigUpdate {
        var update = StackConfigUpdate()
        if modeChanged {
            update.set(.vpnMode, selectedMode.rawValue)
        }
        if modeChanged || countriesChanged {
            update.set(.serverCountries, compatibleCountries.joined(separator: ","))
        }
        if citiesChanged {
            update.set(.serverCities, cities.isEmpty ? "none" : cities)
        }
        if hostnamesChanged {
            update.set(.serverHostnames, hostnames.isEmpty ? "none" : hostnames)
        }
        if mtuChanged {
            update.set(.wireguardMtu, mtu.isEmpty ? "default" : mtu)
        }
        if profileOrProxyChanged {
            update.set(.stackProfile, profile.rawValue)
            update.setOnOff(.vpnProxyEnabled, proxyEnabled)
            update.setOnOff(.vpnSocks5Enabled, socks5Enabled)
            if proxyEnabled {
                update.set(.vpnProxyPort, proxyPort)
            }
            if socks5Enabled {
                update.set(.vpnSocks5Port, socks5Port)
            }
        }
        if dnsChanged {
            update.set(.dnsUpstreamResolvers, resolvers)
            update.setOnOff(.dnsBlockAds, blockAds)
            update.setOnOff(.dnsBlockSurveillance, blockSurveillance)
        }
        return update
    }
}
