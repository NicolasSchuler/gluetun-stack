import Foundation
import GluetunStackCore
@testable import GluetunStackUI
import Testing

/// The VPN, Transfers and Advanced panes stage edits and save them together.
/// An untouched pane must stay clean, and Save must send only changed keys:
/// re-sending an unchanged Port Forwarding mode with the VPN Only profile is
/// rejected by `config set`.
@Suite("GluetunStackUI Settings Drafts")
@MainActor
struct SettingsDraftTests {
    private func makeController(
        settings: [String: String],
        catalogMode: String = "port-forwarding",
        selectedCountries: [String] = ["Switzerland", "Iceland"]
    ) -> AppController {
        let snapshot = ConfigSnapshot(
            schemaVersion: 1,
            stateDir: "/Users/alex/.local/share/gluetun-stack",
            localTz: "Europe/Berlin",
            geoip: GeoIPStatus(exists: true, ageDays: 1, fresh: true),
            settings: settings.mapValues { ConfigSettingEntry(value: $0, defaultValue: "") }
        )
        let catalog = CountryCatalogResponse(
            schemaVersion: 1,
            mode: catalogMode,
            catalogAvailable: true,
            catalogTimestamp: nil,
            selected: selectedCountries,
            incompatibleSelected: [],
            defaults: ["Switzerland"],
            countries: [
                CountryEntry(name: "Switzerland", selected: selectedCountries.contains("Switzerland")),
                CountryEntry(name: "Iceland", selected: selectedCountries.contains("Iceland")),
                CountryEntry(name: "Norway", selected: selectedCountries.contains("Norway")),
            ]
        )
        let suite = "gluetun-settings-draft-tests-\(UUID().uuidString)"
        let environment = StackEnvironment(
            codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
            stateDir: URL(fileURLWithPath: "/Users/alex/.local/share/gluetun-stack"),
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: StackEnvironment.defaultRuntimePath(),
            defaultsSuiteName: suite
        )
        return AppController.makePreview(
            environment: environment,
            defaults: UserDefaults(suiteName: suite),
            configSnapshot: snapshot,
            countryCatalog: catalog
        )
    }

    private let savedVpn: [String: String] = [
        "VPN_MODE": "port-forwarding",
        "SERVER_COUNTRIES": "Switzerland,Iceland",
        "STACK_PROFILE": "full",
    ]

    private func keys(_ update: StackConfigUpdate) -> [StackConfigKey] {
        update.values.map(\.key)
    }

    // MARK: - VPN pane

    @Test("An untouched VPN pane has nothing to save")
    func untouchedVpnPaneIsClean() {
        let controller = makeController(settings: savedVpn)
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        let draft = VpnPaneDraft(controller: controller, model: model)
        #expect(!draft.isDirty)
        #expect(draft.configUpdate().isEmpty)
        #expect(!draft.canSave(canMutate: true, profileLocked: false, dnsLocked: false))
    }

    @Test("Editing only the cities sends only the cities, and clearing them sends none")
    func vpnPaneSendsOnlyChangedKeys() {
        let controller = makeController(settings: savedVpn)
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        model.serverCities = " Zurich "
        var draft = VpnPaneDraft(controller: controller, model: model)
        #expect(keys(draft.configUpdate()) == [.serverCities])
        #expect(draft.configUpdate().values.first?.value == "Zurich")

        let withCities = makeController(settings: savedVpn.merging(["SERVER_CITIES": "Zurich"]) { $1 })
        let clearing = SettingsViewModel(selectedTab: .vpn, controller: withCities)
        clearing.serverCities = ""
        draft = VpnPaneDraft(controller: withCities, model: clearing)
        #expect(keys(draft.configUpdate()) == [.serverCities])
        #expect(draft.configUpdate().values.first?.value == "none")
    }

    @Test("Switching to VPN Only does not re-send the unchanged Port Forwarding mode")
    func profileSwitchLeavesModeOut() {
        let controller = makeController(settings: savedVpn)
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        model.selectedProfile = .vpnOnly
        let draft = VpnPaneDraft(controller: controller, model: model)
        let sent = keys(draft.configUpdate())
        #expect(sent.contains(.stackProfile))
        #expect(!sent.contains(.vpnMode))
        #expect(!draft.modeConflictsWithProfile)
        // VPN Only always runs the shared proxy.
        #expect(draft.configUpdate().values.contains { $0.key == .vpnProxyEnabled && $0.value == "on" })
        #expect(draft.canSave(canMutate: true, profileLocked: false, dnsLocked: false))
        #expect(!draft.canSave(canMutate: true, profileLocked: true, dnsLocked: false))
    }

    @Test("Choosing Port Forwarding with VPN Only blocks Save instead of failing in the backend")
    func explicitPortForwardingWithVpnOnlyCannotSave() {
        let controller = makeController(
            settings: [
                "VPN_MODE": "port-forwarding-off",
                "SERVER_COUNTRIES": "Switzerland,Iceland",
                "STACK_PROFILE": "vpn-only",
            ],
            catalogMode: "port-forwarding"
        )
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        model.selectedVpnMode = .portForwarding
        let draft = VpnPaneDraft(controller: controller, model: model)
        #expect(draft.modeConflictsWithProfile)
        #expect(!draft.canSave(canMutate: true, profileLocked: false, dnsLocked: false))
    }

    @Test("A mode change waits for that mode's country catalog")
    func modeChangeNeedsMatchingCatalog() {
        let controller = makeController(settings: savedVpn, catalogMode: "port-forwarding")
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        model.selectedVpnMode = .secureCore
        let draft = VpnPaneDraft(controller: controller, model: model)
        #expect(draft.isDirty)
        #expect(!draft.countryCatalogMatchesMode)
        #expect(!draft.canSave(canMutate: true, profileLocked: false, dnsLocked: false))
    }

    // MARK: - Advanced pane

    @Test("An untouched Advanced pane has nothing to save, even with no saved values")
    func untouchedAdvancedPaneIsClean() {
        let controller = makeController(settings: savedVpn)
        let model = SettingsViewModel(selectedTab: .advanced, controller: controller)
        let draft = AdvancedPaneDraft(controller: controller, model: model)
        #expect(draft.changedValues.isEmpty)
        #expect(!draft.isDirty)
        #expect(draft.configUpdate().isEmpty)
    }

    @Test("The Advanced pane sends only the field that changed, and keeps alert commands off argv")
    func advancedPaneSendsOnlyChangedKeys() {
        let controller = makeController(settings: savedVpn)
        let model = SettingsViewModel(selectedTab: .advanced, controller: controller)
        model.monitorBackstopSeconds = "0"
        var draft = AdvancedPaneDraft(controller: controller, model: model)
        #expect(keys(draft.configUpdate()) == [.monitorBackstopSeconds])
        #expect(draft.pendingFeedback(stackIsRunning: false) == nil)

        model.monitorAlertCommand = " /bin/alert --token secret "
        draft = AdvancedPaneDraft(controller: controller, model: model)
        #expect(draft.newMonitorAlertCommand == "/bin/alert --token secret")
        #expect(!keys(draft.configUpdate()).contains(.monitorAlertCommand))
    }

    // MARK: - Transfers pane

    @Test("An untouched Transfers pane has nothing to save")
    func untouchedTransfersPaneIsClean() {
        let controller = makeController(settings: savedVpn.merging(["DOWNLOADS_PATH": "/Users/alex/Torrents"]) { $1 })
        let model = SettingsViewModel(selectedTab: .transfers, controller: controller)
        let draft = TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model)
        #expect(!draft.isDirty)
        #expect(draft.configUpdate().isEmpty)
        #expect(!draft.canSave(canMutate: true, foldersLocked: false, qbtLiveReady: true))
    }

    @Test("A completion command never appears among the arguments, clearing it does")
    func completionCommandStaysOffTheArguments() {
        let controller = makeController(settings: savedVpn.merging(["TORRENT_COMPLETE_COMMAND": "/bin/old"]) { $1 })
        let model = SettingsViewModel(selectedTab: .transfers, controller: controller)
        model.completeCommand = " /bin/notify --token abc "
        var draft = TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model)
        #expect(draft.isDirty)
        #expect(draft.newCommand == "/bin/notify --token abc")
        #expect(draft.configUpdate().isEmpty)
        #expect(!draft.canSave(canMutate: false, foldersLocked: false, qbtLiveReady: true))

        model.completeCommand = ""
        draft = TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model)
        #expect(draft.newCommand == nil)
        #expect(draft.configUpdate().values.map(\.value) == ["none"])
    }

    @Test("Safety alerts by webhook are saved only when the CLI knows the setting")
    func safetyAlertWebhook() {
        let known = makeController(settings: savedVpn.merging(["SAFETY_ALERT_WEBHOOK_ENABLED": "0"]) { $1 })
        var model = SettingsViewModel(selectedTab: .transfers, controller: known)
        model.safetyAlertWebhookEnabled = true
        var draft = TransfersPaneDraft(controller: known, torrents: known.torrents, model: model)
        #expect(draft.configUpdate().cliArguments() == ["--safety-alert-webhook", "on"])

        let older = makeController(settings: savedVpn)
        model = SettingsViewModel(selectedTab: .transfers, controller: older)
        model.safetyAlertWebhookEnabled = true
        draft = TransfersPaneDraft(controller: older, torrents: older.torrents, model: model)
        #expect(!draft.isDirty)
    }

    @Test("Clearing the watch folder is a reset, not an empty path")
    func clearingWatchFolderIsAReset() {
        let controller = makeController(
            settings: savedVpn.merging([
                "DOWNLOADS_PATH": "/Users/alex/Torrents",
                "TORRENT_WATCH_PATH": "/Users/alex/Watch",
            ]) { $1 }
        )
        let model = SettingsViewModel(selectedTab: .transfers, controller: controller)
        model.torrentWatchPath = ""
        let draft = TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model)
        #expect(draft.clearsWatchFolder)
        #expect(draft.configUpdate().isEmpty)
        // Folders need a stopped VPN.
        #expect(!draft.canSave(canMutate: true, foldersLocked: true, qbtLiveReady: true))
        #expect(draft.pendingFeedback(foldersLocked: true)?.kind == .warning)
    }

    @Test("Passive syncFromController(force: false) preserves unsaved qBittorrent edits")
    func passiveSyncDoesNotClobberQbtEdits() {
        let controller = makeController(settings: savedVpn.merging(["DOWNLOADS_PATH": "/Users/alex/Torrents"]) { $1 })
        let prefs = QbtPreferencesSnapshot(
            dlLimitBytesPerSec: 1_024_000,
            upLimitBytesPerSec: 0,
            altDlLimitBytesPerSec: 102_400,
            altUpLimitBytesPerSec: 102_400
        )
        controller.torrents.applyPreviewFixture(
            authState: .authenticated,
            torrents: [],
            transferInfo: GlobalTransferInfo(),
            qbtPreferences: prefs
        )
        let model = SettingsViewModel(selectedTab: .transfers, controller: controller)
        // 1,024,000 bytes per second has no two-decimal form, so it is kept exactly.
        #expect(model.globalDlLimit.bytesPerSecond == 1_024_000)
        #expect(model.globalUlLimit.text.isEmpty)
        #expect(!TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model).qbtChanged)

        model.globalDlLimit.text = "5"
        model.syncFromController(controller, force: false)
        #expect(model.globalDlLimit.text == "5")

        model.syncQbtPreferences(prefs, force: false)
        #expect(model.globalDlLimit.text == "5")

        // Only the edited limit moves; the untouched ones are sent back unchanged.
        let draft = TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model)
        let patch = draft.qbtPatch(model.qbtFields)
        #expect(patch.dlLimitBytesPerSec == 4_883 * 1_024)
        #expect(patch.altDlLimitBytesPerSec == 102_400)
        #expect(draft.canSave(canMutate: true, foldersLocked: false, qbtLiveReady: true))

        model.globalDlLimit.text = "fast"
        let invalid = TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model)
        #expect(invalid.bandwidthChanged)
        #expect(!invalid.canSave(canMutate: true, foldersLocked: false, qbtLiveReady: true))
        #expect(invalid.pendingFeedback(foldersLocked: false)?.kind == .warning)

        // Ratio limit accepts decimal commas (1,5 -> 1.5) and rejects invalid input without falling back to 2.0.
        model.globalDlLimit.text = "5"
        model.maxRatioEnabled = true
        model.maxRatioText = "1,5"
        let commaDraft = TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model)
        #expect(commaDraft.seedingChanged)
        #expect(commaDraft.canSave(canMutate: true, foldersLocked: false, qbtLiveReady: true))
        #expect(commaDraft.qbtPatch(model.qbtFields).maxRatio == 1.5)

        model.maxRatioText = "abc"
        let badRatioDraft = TransfersPaneDraft(controller: controller, torrents: controller.torrents, model: model)
        #expect(badRatioDraft.seedingChanged)
        #expect(!badRatioDraft.canSave(canMutate: true, foldersLocked: false, qbtLiveReady: true))
        #expect(badRatioDraft.pendingFeedback(foldersLocked: false)?.kind == .warning)
    }

    @Test("Closing Settings marks the model unsynced so reopening picks up fresh values")
    func markUnsyncedAllowsFreshResync() {
        let controller = makeController(settings: savedVpn, selectedCountries: ["Switzerland", "Iceland"])
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        model.serverCities = "Zurich"
        model.vpnFeedback = SettingsFeedback("Saved.")

        model.markUnsynced()
        #expect(model.vpnFeedback == nil)

        model.syncFromController(controller, force: false)
        #expect(model.serverCities == "")
    }

    @Test("Pane-scoped sync does not discard unsaved edits in other panes")
    func paneScopedSyncPreservesOtherPanes() {
        let controller = makeController(settings: savedVpn.merging(["DOWNLOADS_PATH": "/Users/alex/Torrents"]) { $1 })
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        model.serverCities = "Zurich"
        model.monitorBackstopSeconds = "0"
        model.completeFinderTag = "Green"

        model.syncTransfersFromController(controller)
        #expect(model.completeFinderTag == "")
        #expect(model.serverCities == "Zurich")
        #expect(model.monitorBackstopSeconds == "0")

        model.syncVpnFromController(controller)
        #expect(model.serverCities == "")
        #expect(model.monitorBackstopSeconds == "0")
    }

    @Test("Empty custom DNS resolvers explain why Save is disabled")
    func emptyCustomDnsShowsWarningFeedback() {
        let controller = makeController(settings: savedVpn)
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        model.dnsPreset = .custom
        model.customDnsResolvers = "   "
        let draft = VpnPaneDraft(controller: controller, model: model)
        #expect(draft.dnsChanged)
        #expect(!draft.canSave(canMutate: true, profileLocked: false, dnsLocked: false))
        #expect(draft.pendingFeedback(stackIsRunning: false)?.kind == .warning)
    }
}
