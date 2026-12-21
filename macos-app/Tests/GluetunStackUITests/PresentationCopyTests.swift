import AppKit
import Foundation
import GluetunStackCore
@testable import GluetunStackUI
import Testing

@Suite("GluetunStackUI Presentation Copy")
struct PresentationCopyTests {
    // MARK: - Safety states

    @Test("Monitor alert lines read as sentences without the verdict prefix or exit code")
    func safetyAlertMessageIsHumanized() {
        #expect(
            SafetyAlertPresentation.humanizedMessage(
                "LEAK: the live check detected a leak and stopped the stack (exit 3)"
            ) == "The live check detected a leak and stopped the stack."
        )
        #expect(
            SafetyAlertPresentation.humanizedMessage("monitor restarted after 2 inconclusive checks!")
                == "Monitor restarted after 2 inconclusive checks!"
        )
        #expect(SafetyAlertPresentation.humanizedMessage("   ") == "   ")
    }

    @Test("A leak alert keeps its own title and icon")
    func leakAlertPresentation() {
        let leak = SafetyAlertPresentation(
            alert: AlertRecord(id: 1, timestamp: "2026-12-18T05:15:00Z", severity: "leak", message: "LEAK: x")
        )
        #expect(leak.isLeak)
        #expect(leak.title == "Leak Protection Triggered")
        let warning = SafetyAlertPresentation(
            alert: AlertRecord(id: 2, timestamp: "not a date", severity: "warn", message: "check failed")
        )
        #expect(!warning.isLeak)
        #expect(warning.title == "Safety Monitor Alert")
        #expect(warning.recordedAt == "not a date")
    }

    @Test("A leak forces the colorized menu bar icon; other states keep the chosen style")
    func leakAlwaysUsesColorizedMenuBarIcon() {
        for icon in MenuBarIcon.allCases {
            for style in MenuBarIconStyle.allCases {
                let effective = StatusAppearance.effectiveMenuBarStyle(for: icon, requested: style)
                #expect(effective == (icon == .leak ? .colorized : style))
            }
        }
    }

    @Test("The hidden-transfers message names the real reason for each state")
    func transfersUnavailableMessagePerState() {
        let unmonitored = TransfersUnavailableMessage.forState(.runningUnmonitored, busy: nil)
        #expect(unmonitored.text.contains("safety monitor"))
        let leak = TransfersUnavailableMessage.forState(.leak, busy: nil)
        #expect(leak.text.contains("leak protection stopped the stack"))
        let notReady = TransfersUnavailableMessage.forState(.notReady, busy: nil)
        #expect(notReady.text.contains("kill switch"))
        // A running operation outranks the last observed state.
        let reconnecting = TransfersUnavailableMessage.forState(.running, busy: .reconnecting())
        #expect(reconnecting.text == "Transfers resume once the new tunnel is verified.")
        #expect(
            TransfersUnavailableMessage.forState(.leak, busy: .starting)
                == TransfersUnavailableMessage.forState(.starting, busy: nil)
        )
        let everyState: [StackState] = [
            .stopped, .starting, .running, .runningUnmonitored, .notReady,
            .degraded, .stopping, .leak, .unknown,
        ]
        for state in everyState {
            #expect(!TransfersUnavailableMessage.forState(state, busy: nil).text.isEmpty)
        }
    }

    @Test("The Start button absorbs waking the VM and adding queued torrents")
    func startPlanTitles() {
        let stoppedPodman = RuntimeInfo(engine: "podman", name: "podman-machine-default", available: false)
        let wake = VPNStartPlan(runtime: stoppedPodman, queuedTorrentCount: 2)
        #expect(wake.wakesVM)
        #expect(wake.title == "Wake VM & Start")

        let runningDocker = RuntimeInfo(engine: "docker", name: "colima", available: true)
        #expect(VPNStartPlan(runtime: runningDocker, queuedTorrentCount: 2).title == "Start VPN & Add 2")
        #expect(VPNStartPlan(runtime: runningDocker, queuedTorrentCount: 0).title == "Start VPN")

        // A stopped runtime that cannot be woken is not offered as a wake.
        let customDocker = RuntimeInfo(engine: "docker", name: "remote-builder", available: false)
        #expect(!VPNStartPlan(runtime: customDocker, queuedTorrentCount: 0).wakesVM)
    }

    @Test("Activity log lines are classified by their verdict prefix")
    func activityLogClassification() {
        #expect(ActivityLogLineKind.classify("PASS: kill switch verified") == .pass)
        #expect(ActivityLogLineKind.classify("  FAIL: DNS check") == .failure)
        #expect(ActivityLogLineKind.classify("LEAK: exit IP matched host") == .failure)
        #expect(ActivityLogLineKind.classify("\tWARN: slow handshake") == .warning)
        #expect(ActivityLogLineKind.classify("NOT READY: tunnel") == .warning)
        #expect(ActivityLogLineKind.classify("UNKNOWN: endpoint timed out") == .warning)
        #expect(ActivityLogLineKind.classify("Pulling images…") == .plain)
        #expect(ActivityLogLineKind.classify("note: PASS: inside text") == .plain)
    }

    @Test("Window shortcuts yield to focused text fields only")
    @MainActor
    func textInputFocusDetection() {
        #expect(!TextInputFocus.isEditingText(nil))
        #expect(!TextInputFocus.isEditingText(NSButton()))
        let editable = NSTextView()
        editable.isEditable = true
        #expect(TextInputFocus.isEditingText(editable))
        let readOnly = NSTextView()
        readOnly.isEditable = false
        #expect(!TextInputFocus.isEditingText(readOnly))
        readOnly.isFieldEditor = true
        #expect(TextInputFocus.isEditingText(readOnly))
    }

    // MARK: - Dashboard and transfers

    @Test("The sparkline labels only a measured peak")
    func sparklinePeakLabel() {
        #expect(SpeedSparklineView.measuredPeakText(maxRateBytesPerSec: 0) == nil)
        #expect(SpeedSparklineView.measuredPeakText(maxRateBytesPerSec: -1) == nil)
        let label = SpeedSparklineView.measuredPeakText(maxRateBytesPerSec: 13_500_000)
        #expect(label?.hasPrefix("5-min peak ") == true)
    }

    @Test("The reachability pill hides until qBittorrent reports a known status")
    func reachabilityPillPresentation() {
        #expect(ConnectionReachabilityPill.presentation(for: "", vpnMode: .portForwarding) == nil)
        #expect(ConnectionReachabilityPill.presentation(for: "starting", vpnMode: .portForwarding) == nil)
        #expect(
            ConnectionReachabilityPill.presentation(for: "Connected", vpnMode: .portForwarding)?.label
                == "Incoming OK"
        )
        #expect(
            ConnectionReachabilityPill.presentation(for: "firewalled", vpnMode: .portForwarding)?.label
                == "Firewalled"
        )
        // Firewalled is expected, not a fault, when the mode has no forwarded port.
        #expect(
            ConnectionReachabilityPill.presentation(for: "firewalled", vpnMode: .portForwardingOff)?.label
                == "No Port Forward"
        )
    }

    @Test("Swarm counts are spelled out with singular forms")
    func swarmSummaryWording() {
        #expect(TorrentRowView.swarmSummary(seeds: 1, peers: 1) == "1 seed · 1 peer")
        #expect(TorrentRowView.swarmSummary(seeds: 0, peers: 12) == "0 seeds · 12 peers")
    }

    @Test("The add sheet shows the host downloads folder with a trailing slash")
    func addSheetDownloadsPrefix() {
        #expect(AddTorrentSheetView.downloadsPrefix(hostPath: nil) == "Downloads folder/")
        #expect(AddTorrentSheetView.downloadsPrefix(hostPath: "") == "Downloads folder/")
        #expect(AddTorrentSheetView.downloadsPrefix(hostPath: "/Volumes/Media/") == "/Volumes/Media/")
        let home = NSHomeDirectory()
        #expect(AddTorrentSheetView.downloadsPrefix(hostPath: home + "/Torrents") == "~/Torrents/")
    }

    @Test("Tracker rows name qBittorrent's built-in peer sources and spell out counts")
    func trackerRowCopy() {
        #expect(TrackerRowPresentation.displayName(forTrackerURL: "** [DHT] **") == "DHT")
        #expect(TrackerRowPresentation.displayName(forTrackerURL: "** [PeX] **") == "Peer Exchange (PeX)")
        #expect(
            TrackerRowPresentation.displayName(forTrackerURL: "** [LSD] **") == "Local Peer Discovery (LSD)"
        )
        let url = "udp://tracker.example.org:1337/announce"
        #expect(TrackerRowPresentation.displayName(forTrackerURL: url) == url)

        #expect(
            TrackerRowPresentation.countsSummary(seeds: 12, leechers: 1, peers: 5)
                == "12 seeds · 1 leecher · 5 peers"
        )
        // qBittorrent sends -1 for a figure the tracker has not reported.
        #expect(TrackerRowPresentation.countsSummary(seeds: -1, leechers: 3, peers: -1) == "3 leechers")
        #expect(TrackerRowPresentation.countsSummary(seeds: -1, leechers: -1, peers: -1) == nil)
    }

    @Test("The popover transfer count shortens instead of wrapping")
    func popoverActiveTransfersText() {
        #expect(MenuBarView.activeTransfersText(0) == "No active transfers")
        #expect(MenuBarView.activeTransfersText(1) == "1 active transfer")
        #expect(MenuBarView.activeTransfersText(3) == "3 active transfers")
        #expect(MenuBarView.activeTransfersText(3, short: true) == "3 active")
        #expect(MenuBarView.activeTransfersText(0, short: true) == "None active")
    }

    // MARK: - Settings copy

    @Test("Durations in seconds are restated in at most two larger units")
    func durationRestatement() {
        #expect(DurationText.humanized(seconds: 0) == nil)
        #expect(DurationText.humanized(seconds: -5) == nil)
        #expect(DurationText.humanized(seconds: 45) == "45 seconds")
        #expect(DurationText.humanized(seconds: 90) == "1 minute 30 seconds")
        #expect(DurationText.humanized(seconds: 1_800) == "30 minutes")
        #expect(DurationText.humanized(seconds: 5_400) == "1 hour 30 minutes")
        #expect(DurationText.humanized(seconds: 3_661) == "1 hour 1 minute")
        // Days start at two, so the daily backstop reads as 24 hours.
        #expect(DurationText.humanized(seconds: 86_400) == "24 hours")
        #expect(DurationText.humanized(seconds: 172_800) == "2 days")
        #expect(DurationText.humanized(seconds: 4_320 * 60) == "3 days")
    }

    @Test("Time zones group by region, with region-less identifiers last")
    func timeZoneCatalogGrouping() {
        let regions = TimeZoneCatalog.regions(
            from: ["UTC", "Europe/Berlin", "America/New_York", "Europe/Amsterdam", "GMT"]
        )
        #expect(regions.map(\.name) == ["America", "Europe", "Other"])
        #expect(regions[1].identifiers == ["Europe/Amsterdam", "Europe/Berlin"])
        #expect(regions[2].identifiers == ["GMT", "UTC"])

        #expect(TimeZoneCatalog.placeName(for: "America/Argentina/Buenos_Aires") == "Argentina / Buenos Aires")
        #expect(TimeZoneCatalog.placeName(for: "Europe/Berlin") == "Berlin")
        #expect(TimeZoneCatalog.placeName(for: "UTC") == "UTC")
        #expect(!TimeZoneCatalog.regions().isEmpty)
    }

    @Test("Configuration warnings use the app's names instead of .env keys")
    func configWarningsAreHumanized() {
        #expect(
            ConfigWarningText.humanized(
                "switched VPN_MODE to port-forwarding-off (STACK_PROFILE=vpn-only does not use port forwarding)"
            ) == "VPN mode switched to Standard: the VPN Only profile doesn't use port forwarding."
        )
        #expect(
            ConfigWarningText.humanized("enabled VPN_PROXY_ENABLED=1 (required by VPN_SOCKS5_ENABLED=1)")
                == "Shared HTTP proxy turned on: the SOCKS5h listener requires it."
        )
        #expect(ConfigWarningText.humanized("restart required") == "Restart required")
        #expect(ConfigWarningText.humanized("") == "")
    }

    @Test("WireGuard preflight warnings say where to change the VPN mode")
    func wireGuardWarningsNameThePlaceToChangeMode() throws {
        func warning(_ code: String, _ message: String = "raw CLI text") throws -> WireGuardPreflightWarning {
            let json = #"{"severity":"warn","code":"\#(code)","message":"\#(message)"}"#
            return try JSONDecoder().decode(WireGuardPreflightWarning.self, from: Data(json.utf8))
        }
        let natOff = WireGuardWarningText.message(
            for: try warning("nat_pmp_disabled"),
            whereToChangeMode: "in step 4"
        )
        #expect(natOff.hasSuffix("choose Standard (No Port Forwarding) in step 4."))
        #expect(!natOff.contains("VPN_MODE"))
        #expect(
            WireGuardWarningText.message(for: try warning("future_code", "Keep this."), whereToChangeMode: "x")
                == "Keep this."
        )
    }

    @Test("The default-app row explains which links Gluetun Stack opens")
    func defaultHandlerSubtitles() {
        #expect(
            SettingsTransfersTab.defaultHandlerSubtitle(DefaultHandlerStatus())
                == "Available when running Gluetun Stack.app."
        )
        #expect(
            SettingsTransfersTab.defaultHandlerSubtitle(
                DefaultHandlerStatus(magnetIsDefault: true, torrentFileIsDefault: true, isAppBundle: true)
            ) == "Opens magnet links and .torrent files."
        )
        #expect(
            SettingsTransfersTab.defaultHandlerSubtitle(
                DefaultHandlerStatus(magnetIsDefault: true, torrentFileIsDefault: false, isAppBundle: true)
            ) == "Opens magnet links; another app opens .torrent files."
        )
    }

    @Test("Switching tracker mode explains the reconnect only while the VPN runs")
    func trackerSwitchSummaries() {
        let runningPrivate = SettingsTransfersTab.trackerSwitchSummary(to: .privateTrackers, stackIsRunning: true)
        #expect(runningPrivate.hasPrefix("Stops the VPN"))
        #expect(runningPrivate.contains("allows unencrypted peers"))
        let stoppedPublic = SettingsTransfersTab.trackerSwitchSummary(to: .publicTrackers, stackIsRunning: false)
        #expect(!stoppedPublic.contains("Stops the VPN"))
        #expect(stoppedPublic.contains("requires encrypted peers"))
        #expect(stoppedPublic.hasSuffix("Takes effect on the next start."))
    }

    @Test("The GeoIP status reads as a title")
    func geoipStatusTitles() {
        #expect(SettingsAdvancedTab.geoipStatusTitle(nil) == "Not Downloaded Yet")
        #expect(SettingsAdvancedTab.geoipStatusTitle(GeoIPStatus(exists: false)) == "Not Downloaded Yet")
        #expect(
            SettingsAdvancedTab.geoipStatusTitle(GeoIPStatus(exists: true, ageDays: 1, fresh: true))
                == "Up to Date (1 day old)"
        )
        #expect(
            SettingsAdvancedTab.geoipStatusTitle(GeoIPStatus(exists: true, ageDays: 40, fresh: false))
                == "Refresh Recommended (40 days old)"
        )
    }

    @Test("Dashboard shows the activity log by default")
    @MainActor
    func dashboardShowsActivityLogByDefault() {
        let model = DashboardViewModel()
        #expect(model.showActivityLog)
    }
}
