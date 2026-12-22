import AppKit
import Foundation
import GluetunStackCore
@testable import GluetunStackUI
import Testing

@Suite("GluetunStackUI Presentation Copy")
struct PresentationCopyTests {
    // MARK: - Safety states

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

    @Test("ActionErrorPresentation distinguishes inconclusive and not-ready verdicts from failures and leaks")
    func actionErrorPresentation() {
        let inconclusive = ActionErrorPresentation(
            rawMessage: "UNKNOWN: could not confirm TCP and UDP service on 127.0.0.1:53 for wildcard DNS sockets"
        )
        #expect(inconclusive.title == "Verification Inconclusive")
        #expect(inconclusive.symbolName == "exclamationmark.triangle.fill")
        #expect(inconclusive.tint == .orange)
        #expect(inconclusive.message == "Could not confirm TCP and UDP service on 127.0.0.1:53 for wildcard DNS sockets.")

        let notReady = ActionErrorPresentation(rawMessage: "NOT READY: qBittorrent is parked on lo")
        #expect(notReady.title == "Stack Not Ready Yet")
        #expect(notReady.symbolName == "arrow.triangle.2.circlepath")
        #expect(notReady.tint == .orange)
        #expect(notReady.message == "qBittorrent is parked on lo.")

        let leak = ActionErrorPresentation(rawMessage: "LEAK: VPN exit equals host")
        #expect(leak.title == "Leak Detected")
        #expect(leak.symbolName == "xmark.shield.fill")
        #expect(leak.tint == .red)
        #expect(leak.message == "VPN exit equals host.")

        let failure = ActionErrorPresentation(rawMessage: "FAIL: port 8080 is in use")
        #expect(failure.title == "Last Action Failed")
        #expect(failure.symbolName == "exclamationmark.circle.fill")
        #expect(failure.tint == .red)
        #expect(failure.message == "Port 8080 is in use.")
    }

    @Test("Leaks and warnings force the colorized menu bar icon; other states keep the chosen style")
    func alertsAlwaysUseColorizedMenuBarIcon() {
        for icon in MenuBarIcon.allCases {
            for style in MenuBarIconStyle.allCases {
                let effective = StatusAppearance.effectiveMenuBarStyle(for: icon, requested: style)
                #expect(effective == ([.leak, .warning].contains(icon) ? .colorized : style))
            }
        }
    }

    @Test("Connected names what the VPN covers in each profile")
    func connectedSubtitleNamesCoverage() {
        let vpn = VpnInfo(mode: "port-forwarding", exitIp: "203.0.113.24", country: "Switzerland", city: "Zurich", forwardedPort: 47213)
        let full = StatusAppearance.forStatus(StackStatus(profile: .full, state: .running, vpn: vpn), busy: nil)
        #expect(full.subtitle.hasSuffix("Torrents protected · Kill switch active"))
        #expect(full.menuBarPrimaryLine.hasSuffix("Port 47213"))
        let vpnOnly = StatusAppearance.forStatus(StackStatus(profile: .vpnOnly, state: .running, vpn: vpn), busy: nil)
        #expect(!vpnOnly.subtitle.contains("Torrents"))
        for profile in StackProfile.allCases {
            #expect(StatusAppearance.scopeExplanation(for: profile).contains("Safari and other apps keep using"))
        }
    }

    @Test("A status that can't be confirmed never looks connected")
    func unconfirmedStatusAppearance() {
        let running = StackStatus(profile: .full, state: .running)
        let loading = StatusAppearance.forStatus(running, busy: nil, freshness: .loading)
        #expect(loading.title == "Checking Stack Status…")
        #expect(loading.menuBarIcon == .transitioning)
        #expect(StatusAppearance.forStatus(running, busy: nil, freshness: .unavailable).menuBarIcon == .warning)
        let stale = StatusAppearance.forStatus(running, busy: nil, freshness: .stale)
        #expect(stale.menuBarIcon == .warning)
        #expect(stale.subtitle == "Last known: Connected & Verified")
        // A leak stays the loudest state, and a running operation outranks staleness.
        let leak = StackStatus(profile: .full, state: .leak)
        #expect(StatusAppearance.forStatus(leak, busy: nil, freshness: .stale).menuBarIcon == .leak)
        #expect(StatusAppearance.forStatus(running, busy: .stopping, freshness: .stale).title == "Stopping VPN…")

        #expect(StatusLoadAlertPresentation(freshness: .loading, reason: nil) == nil)
        #expect(StatusLoadAlertPresentation(freshness: .current, reason: nil) == nil)
        #expect(
            StatusLoadAlertPresentation(freshness: .unavailable, reason: "Python is missing.")?.title
                == "Couldn’t Read Stack Status"
        )
        #expect(
            StatusLoadAlertPresentation(freshness: .stale, reason: "Python is missing.")?.message
                .hasPrefix("Python is missing.") == true
        )
    }

    @Test("Menu and Dock commands share titles and enabled states")
    @MainActor
    func stackCommandModel() {
        let ready = ConfiguredFlags(env: true, wireguardKey: true, runtimeSaved: true, qbtPasswordSet: true)
        func controller(
            _ state: StackState,
            configured: ConfiguredFlags = ready,
            busy: BusyOperation? = nil,
            loaded: Bool = true
        ) -> AppController {
            AppController.makePreview(
                environment: StackEnvironment(
                    codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
                    stateDir: URL(fileURLWithPath: "/Users/test/.local/share/gluetun-stack"),
                    pythonExecutable: "/usr/bin/python3",
                    bundlePath: "/Applications/Gluetun Stack.app",
                    runtimePath: "/usr/bin:/bin"
                ),
                initialStatus: StackStatus(state: state, configured: configured),
                busyOperation: busy,
                hasLoadedStatus: loaded
            )
        }

        let start = StackCommand.toggleVPN(controller(.stopped))
        #expect(start.title == "Start VPN")
        #expect(start.isEnabled)
        let stop = StackCommand.toggleVPN(controller(.running))
        #expect(stop.title == "Stop VPN")
        #expect(stop.isEnabled)
        #expect(!StackCommand.toggleVPN(controller(.running, busy: .stopping)).isEnabled)
        #expect(!StackCommand.toggleVPN(controller(.stopped, loaded: false)).isEnabled)
        let unconfigured = ConfiguredFlags(env: false, wireguardKey: false, runtimeSaved: false, qbtPasswordSet: false)
        #expect(!StackCommand.toggleVPN(controller(.stopped, configured: unconfigured)).isEnabled)

        for command in [StackCommand.verifyConnection, StackCommand.rotateExitIP, StackCommand.openWebUI] {
            #expect(command(controller(.running)).isEnabled)
            #expect(!command(controller(.stopped)).isEnabled)
        }
    }

    @Test("An unconfirmed leak stop never claims a stopped stack or offers a start")
    @MainActor
    func unconfirmedLeakStop() {
        func status(exitCode: Int) -> StackStatus {
            StackStatus(
                state: .leak,
                configured: ConfiguredFlags(env: true, wireguardKey: true, runtimeSaved: true, qbtPasswordSet: true),
                monitor: MonitorInfo(running: false, lastExitCode: exitCode)
            )
        }
        let unconfirmed = StatusAppearance.forStatus(status(exitCode: 4), busy: nil)
        #expect(unconfirmed.title == "Leak Detected — Stop Not Confirmed")
        #expect(unconfirmed.subtitle == "Containers may still be running. Stop them now.")
        #expect(unconfirmed.menuBarIcon == .leak)
        #expect(unconfirmed.tint == .red)
        // A status that can no longer be refreshed keeps the warning.
        #expect(
            StatusAppearance.forStatus(status(exitCode: 4), busy: nil, freshness: .stale).title == unconfirmed.title
        )
        #expect(
            StatusAppearance.forStatus(status(exitCode: 3), busy: nil).title == "Leak Detected — Stack Stopped"
        )

        let environment = StackEnvironment(
            codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
            stateDir: URL(fileURLWithPath: "/Users/test/.local/share/gluetun-stack"),
            pythonExecutable: "/usr/bin/python3",
            bundlePath: "/Applications/Gluetun Stack.app",
            runtimePath: "/usr/bin:/bin"
        )
        let command = StackCommand.toggleVPN(
            AppController.makePreview(environment: environment, initialStatus: status(exitCode: 4))
        )
        #expect(command.title == "Stop Everything Now")
        #expect(command.isEnabled)
        let contained = StackCommand.toggleVPN(
            AppController.makePreview(environment: environment, initialStatus: status(exitCode: 3))
        )
        #expect(contained.title == "Start VPN")

        let transfers = TransfersUnavailableMessage.forState(.leak, busy: nil, isLeakStopUnconfirmed: true)
        #expect(transfers.text.contains("Stop Everything Now"))
        #expect(!transfers.text.contains("stopped the stack"))

        // An uncontained kill switch failure renders the same red unconfirmed-stop appearance.
        let uncontainedAppearance = StatusAppearance.forStatus(
            StackStatus(state: .running),
            busy: nil,
            uncontainedKillSwitchFailure: true
        )
        #expect(uncontainedAppearance.title == "Leak Detected — Stop Not Confirmed")
        #expect(uncontainedAppearance.menuBarIcon == .leak)
        #expect(uncontainedAppearance.tint == .red)

        let autoStoppedReport = KillSwitchTestReport(
            verdict: .open,
            checks: [
                KillSwitchTestCheck(id: "kill_switch", status: "fail", message: "escaped"),
                KillSwitchTestCheck(id: "emergency_stop", status: "pass", message: "stopped"),
            ]
        )
        let autoStoppedCopy = KillSwitchTestPresentation(report: autoStoppedReport, stillRunning: false)
        #expect(autoStoppedCopy.message.contains("stopped automatically"))
        let stillRunningCopy = KillSwitchTestPresentation(report: autoStoppedReport, stillRunning: true)
        #expect(stillRunningCopy.message.contains("Stop everything now"))
    }

    @Test("Supporting text meets 4.5:1 on window and card backgrounds")
    func supportingTextContrast() throws {
        for name in [NSAppearance.Name.aqua, .darkAqua] {
            let appearance = try #require(NSAppearance(named: name))
            for background in [NSColor.windowBackgroundColor, .controlBackgroundColor, .textBackgroundColor] {
                var ratio: CGFloat = 0
                appearance.performAsCurrentDrawingAppearance {
                    ratio = Self.contrast(of: .supportingText, on: background)
                }
                #expect(ratio >= 4.5, "\(name.rawValue) on \(background) is \(ratio):1")
            }
        }
    }

    /// WCAG contrast of `text`, blended over an opaque `background`.
    private static func contrast(of text: NSColor, on background: NSColor) -> CGFloat {
        guard let front = text.usingColorSpace(.sRGB), let back = background.usingColorSpace(.sRGB) else {
            return 0
        }
        func luminance(_ channels: [CGFloat]) -> CGFloat {
            let linear = channels.map { $0 <= 0.04045 ? $0 / 12.92 : pow(($0 + 0.055) / 1.055, 2.4) }
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
        }
        let backChannels = [back.redComponent, back.greenComponent, back.blueComponent]
        let frontChannels = [front.redComponent, front.greenComponent, front.blueComponent]
        let blended = zip(frontChannels, backChannels).map {
            $0 * front.alphaComponent + $1 * (1 - front.alphaComponent)
        }
        let (a, b) = (luminance(blended), luminance(backChannels))
        return (max(a, b) + 0.05) / (min(a, b) + 0.05)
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
            .degraded, .leak, .unknown,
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
                == "Outgoing Only"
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
            ) == "VPN mode switched to Port Forwarding Off: the VPN Only profile doesn’t use port forwarding."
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
        #expect(natOff.hasSuffix("choose Port Forwarding Off in step 4."))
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

    @Test("Hiding the activity log is remembered; a failure reopens it without changing that")
    @MainActor
    func activityLogVisibilityPersists() throws {
        let suiteName = "local.gluetun.log-visibility.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let model = DashboardViewModel(defaults: defaults)
        #expect(model.showActivityLog)
        model.setActivityLogVisible(false)
        model.revealActivityLog()
        #expect(model.showActivityLog)
        #expect(model.isLogExpandedInShortWindow)
        #expect(!DashboardViewModel(defaults: defaults).showActivityLog)
    }

    @Test("The remove button says when it deletes files")
    @MainActor
    func removeButtonTitles() {
        #expect(RemoveTorrentConfirmationSheet.confirmTitle(count: 1, deletesFiles: false) == "Remove")
        #expect(RemoveTorrentConfirmationSheet.confirmTitle(count: 1, deletesFiles: true) == "Remove & Delete Files")
        #expect(RemoveTorrentConfirmationSheet.confirmTitle(count: 3, deletesFiles: true) == "Remove 3 & Delete Files")
    }

    @Test("A stopped runtime names the command that starts it")
    @MainActor
    func stoppedRuntimeHints() {
        func hint(_ engine: String, _ name: String, _ label: String) -> String {
            String(describing: SetupWizardView.stoppedRuntimeHint(
                for: DetectedRuntime(engine: engine, name: name, label: label, installed: true, running: false)
            ))
        }
        #expect(hint("docker", "colima", "Colima").contains("colima start"))
        #expect(hint("docker", "colima-work", "Colima (work)").contains("colima start work"))
        #expect(hint("podman", "podman-machine-default", "Rootless Podman").contains("podman machine start"))
        #expect(hint("docker", "desktop-linux", "Docker Desktop").contains("Open it"))
    }
}
