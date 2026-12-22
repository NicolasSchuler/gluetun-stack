import AppKit
import Foundation
import GluetunStackCore
import GluetunStackUI
import SwiftUI

/// Real window sizes, so snapshots show what people see instead of a cropped
/// layout below the window's minimum size.
enum SnapshotSize {
    /// The main window's default size (`defaultSize` in GluetunStackApp); the
    /// Dashboard and the Setup Wizard share that window.
    static let mainWindow = CGSize(width: 780, height: 780)
    /// The Dashboard's minimum window frame (`minWidth`/`minHeight` in DashboardView).
    static let mainWindowMin = CGSize(width: 700, height: 620)
    /// The Settings scene's fixed frame.
    static let settingsWindow = CGSize(width: 680, height: 640)
    /// The Torrent Inspector column's ideal width.
    static let inspectorWidth: CGFloat = 340
    /// The menu bar popover's fixed width; its height follows the content.
    static let popoverWidth: CGFloat = 336
}

@MainActor
enum SnapshotCounter {
    static var rendered = 0
}

/// Renders every major SwiftUI view and state in Light and Dark Mode to PNGs
/// for automated visual inspection. Output is at Retina (2x) scale; leave
/// `height` out to use the view's natural height, as popovers and sheets do.
@MainActor
func renderSnapshot<V: View>(
    _ view: V,
    width: CGFloat,
    height: CGFloat? = nil,
    dark: Bool,
    to url: URL,
    scale: CGFloat = 2
) throws {
    let appearance = NSAppearance(named: dark ? .darkAqua : .aqua)!
    let colorScheme: ColorScheme = dark ? .dark : .light
    let resolvedHeight: CGFloat
    if let height {
        resolvedHeight = height
    } else {
        let probe = NSHostingView(rootView: view.frame(width: width).environment(\.colorScheme, colorScheme))
        probe.appearance = appearance
        resolvedHeight = ceil(probe.fittingSize.height)
    }
    let wrapped = view
        .frame(width: width, height: resolvedHeight)
        .background(Color(nsColor: .windowBackgroundColor))
        .environment(\.colorScheme, colorScheme)
        .environment(\.controlActiveState, .key)

    let hosting = NSHostingView(rootView: wrapped)
    hosting.frame = NSRect(x: 0, y: 0, width: width, height: resolvedHeight)
    hosting.appearance = appearance

    let window = FrontmostLookWindow(
        contentRect: NSRect(x: 0, y: 0, width: width, height: resolvedHeight),
        styleMask: [.borderless],
        backing: .buffered,
        defer: false
    )
    window.appearance = appearance
    window.contentView = hosting
    window.layoutIfNeeded()
    hosting.layoutSubtreeIfNeeded()

    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: Int(width * scale),
        pixelsHigh: Int(resolvedHeight * scale),
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else {
        throw SnapshotError("could not allocate a bitmap")
    }
    rep.size = NSSize(width: width, height: resolvedHeight)
    hosting.cacheDisplay(in: hosting.bounds, to: rep)
    guard let png = rep.representation(using: .png, properties: [:]) else {
        throw SnapshotError("could not encode a PNG")
    }
    try png.write(to: url)
    SnapshotCounter.rendered += 1
    window.orderOut(nil)
}

/// Renders a realistic macOS menu bar strip and zoomed gallery of all six
/// custom Tunnel Crab menu bar icons in either monochrome or colorized style.
struct MenuBarIconsPreviewView: View {
    let dark: Bool
    let style: MenuBarIconStyle

    private static let sampleStates: [(String, StackState)] = [
        ("Connected", .running),
        ("Transitioning", .starting),
        ("Stopped", .stopped),
        ("Warning", .degraded),
        ("Leak", .leak),
        ("Unknown", .unknown),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 14) {
                Text("Gluetun Stack")
                    .font(.system(size: 13, weight: .semibold))
                Spacer()
                ForEach(Self.sampleStates, id: \.0) { _, state in
                    let appearance = StatusAppearance.forStatus(StackStatus(state: state), busy: nil)
                    let image = appearance.makeMenuBarImage(style: style)
                    Image(nsImage: image)
                        .renderingMode(image.isTemplate ? .template : .original)
                        .foregroundStyle(.primary)
                }
                Divider().frame(height: 12)
                Image(systemName: "wifi")
                    .font(.system(size: 13))
                Text("18:35")
                    .font(.system(size: 13, weight: .medium).monospacedDigit())
            }
            .padding(.horizontal, 14)
            .frame(height: 24)
            .background(dark ? Color(white: 0.17) : Color(white: 0.96))
            .overlay(
                Rectangle()
                    .frame(height: 0.5)
                    .foregroundStyle(dark ? Color(white: 0.28) : Color(white: 0.82)),
                alignment: .bottom
            )

            HStack(spacing: 0) {
                ForEach(Self.sampleStates, id: \.0) { label, state in
                    let appearance = StatusAppearance.forStatus(StackStatus(state: state), busy: nil)
                    let image = appearance.makeMenuBarImage(style: style)
                    let mode: Image.TemplateRenderingMode = image.isTemplate ? .template : .original
                    VStack(spacing: 8) {
                        HStack(spacing: 8) {
                            Image(nsImage: image)
                                .renderingMode(mode)
                                .foregroundStyle(.primary)
                            Image(nsImage: image)
                                .renderingMode(mode)
                                .resizable()
                                .frame(width: 36, height: 36)
                                .foregroundStyle(.primary)
                        }
                        Text(label)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                    .frame(maxWidth: .infinity)
                }
            }
            .padding(.horizontal, 10)
        }
        .padding(.vertical, 14)
    }
}

@MainActor
func runAllSnapshots(outputDir: URL) throws {
    try prepareSnapshotApplication()

    try FileManager.default.createDirectory(at: outputDir, withIntermediateDirectories: true)

    let env = StackEnvironment(
        codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
        stateDir: URL(fileURLWithPath: "/Users/alex/.local/share/gluetun-stack"),
        pythonExecutable: "/Applications/Gluetun Stack.app/Contents/Resources/python/bin/python3",
        bundlePath: "/Applications/Gluetun Stack.app",
        runtimePath: StackEnvironment.defaultRuntimePath()
    )
    let configured = ConfiguredFlags(env: true, wireguardKey: true, runtimeSaved: true, qbtPasswordSet: true)
    let configSummary = StackConfigSummary(
        downloadsPath: "/Users/alex/Torrents",
        tz: "Europe/Berlin",
        vpnMode: "port-forwarding",
        serverCountries: "Switzerland,Chile,Japan,Costa Rica,Mauritius"
    )

    // 1. Dashboard Connected
    let connectedController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            monitorCodeVersion: "1.0.0",
            state: .running,
            configured: configured,
            monitor: MonitorInfo(running: true, pid: 4812, ready: true, lastCheckAt: "2026-12-18T05:10:00Z", lastExitCode: 0),
            runtime: RuntimeInfo(engine: "docker", name: "desktop-linux", available: true, runningContainerCount: 3),
            config: configSummary,
            completionHooks: CompletionHooksSummary(webhookFormat: "ntfy", webhookUrlConfigured: true),
            vpn: VpnInfo(mode: "port-forwarding", exitIp: sampleExitIP, country: "Switzerland", city: "Zurich", forwardedPort: sampleForwardedPort),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: true, passwordConfigured: true)
        ),
        configSnapshot: makeSampleConfigSnapshot(),
        countryCatalog: makeSampleCountryCatalog(secureCore: false),
        detectedRuntimes: [
            DetectedRuntime(engine: "docker", name: "desktop-linux", label: "Docker Desktop", installed: true, running: true, saved: true),
            DetectedRuntime(engine: "docker", name: "colima", label: "Colima (Docker)", installed: true, running: true, saved: false),
            DetectedRuntime(engine: "podman", name: "podman-machine-default", label: "Rootless Podman", installed: true, running: false, saved: false),
        ],
        launchdStatus: LaunchdStatus(
            label: "local.gluetun-stack.monitor",
            plistPath: "/Users/alex/Library/LaunchAgents/local.gluetun-stack.monitor.plist",
            installed: true,
            loaded: true
        ),
        openAppAtLogin: true
    )
    let sampleTorrents: [TorrentItem] = [
        TorrentItem(
            hash: "0123456789abcdef0123456789abcdef01234567",
            name: "Ubuntu 24.04.2 LTS Desktop",
            size: 5_800_000_000,
            progress: 0.642,
            dlspeed: 8_900_000,
            upspeed: 0,
            eta: 134,
            state: .downloading,
            ratio: 0.12,
            upLimit: 500 * 1_024,
            seqDl: true,
            firstLastPiecePrio: true,
            numSeeds: 38,
            numComplete: 412,
            numLeechs: 6,
            numIncomplete: 95,
            category: "Linux ISOs",
            tags: "desktop, lts"
        ),
        TorrentItem(
            hash: "fedcba9876543210fedcba9876543210fedcba98",
            name: "Debian 12.10 Netinst",
            size: 654_000_000,
            progress: 1.0,
            dlspeed: 0,
            upspeed: 420_000,
            eta: 8_640_000,
            state: .uploading,
            ratio: 1.4,
            category: "Linux ISOs",
            tags: "server"
        ),
        TorrentItem(
            hash: "9b1c4e7f20d85a63c1f4be0972d6a835e47c10fb",
            name: "Fedora Workstation 41",
            size: 2_100_000_000,
            progress: 0.25,
            dlspeed: 0,
            upspeed: 0,
            eta: 8_640_000,
            state: .stoppedDL,
            ratio: 0.0
        ),
    ]
    let sampleLabels = TorrentLabels(
        categories: [
            TorrentCategory(name: "Linux ISOs", savePath: "/downloads/linux"),
            TorrentCategory(name: "Talks"),
            TorrentCategory(name: "Old Archive", savePath: "/archive"),
        ],
        tags: ["desktop", "lts", "server"]
    )
    let sampleTransferInfo = GlobalTransferInfo(
        dlInfoSpeed: 12_400_000,
        upInfoSpeed: 420_000,
        dlInfoData: 4_850_000_000,
        upInfoData: 1_210_000_000,
        connectionStatus: "connected",
        freeSpaceOnDisk: 52_400_000_000,
        dhtNodes: 142,
        useAltSpeedLimits: false,
        dlRateLimit: 15_000_000,
        upRateLimit: 0,
        alltimeDl: 280_000_000_000,
        alltimeUl: 398_000_000_000,
        globalRatio: "1.42",
        queueing: true
    )
    let sampleQbtPreferences = QbtPreferencesSnapshot(
        dlLimitBytesPerSec: 15_000_000,
        upLimitBytesPerSec: 0,
        altDlLimitBytesPerSec: 1_024_000,
        altUpLimitBytesPerSec: 256_000,
        schedulerEnabled: true,
        scheduleFromHour: 9,
        scheduleFromMin: 0,
        scheduleToHour: 18,
        scheduleToMin: 0,
        schedulerDays: 1,
        maxRatioEnabled: true,
        maxRatio: 2.0,
        maxSeedingTimeEnabled: true,
        maxSeedingTime: 4_320,
        maxInactiveSeedingTimeEnabled: false,
        maxInactiveSeedingTime: -1,
        maxRatioAct: 0,
        shareLimitsMode: "MatchAny",
        queueingEnabled: true,
        maxActiveDownloads: 3,
        maxActiveUploads: 3,
        maxActiveTorrents: 5,
        preallocateAll: false
    )
    var sampleHistory = SpeedHistoryBuffer(capacity: 150)
    let sampleDlCurve: [Int64] = [
        2_100_000, 3_400_000, 5_800_000, 7_200_000, 9_500_000, 11_800_000,
        13_100_000, 12_600_000, 10_900_000, 11_400_000, 12_900_000, 14_200_000,
        13_700_000, 12_200_000, 11_900_000, 12_800_000, 13_500_000, 12_400_000,
        11_600_000, 12_100_000, 12_900_000, 13_400_000, 12_800_000, 12_400_000,
    ]
    for (idx, dl) in sampleDlCurve.enumerated() {
        sampleHistory.append(
            downloadBytesPerSec: dl,
            uploadBytesPerSec: Int64(320_000 + (idx % 5) * 45_000)
        )
    }
    connectedController.torrents.applyPreviewFixture(
        authState: .authenticated,
        torrents: sampleTorrents,
        transferInfo: sampleTransferInfo,
        speedHistory: sampleHistory,
        qbtPreferences: sampleQbtPreferences,
        clipboardMagnet: .magnet(
            uri: "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Arch+Linux+ISO",
            displayName: "Arch Linux ISO",
            infoHash: "0123456789abcdef0123456789abcdef01234567"
        ),
        labels: sampleLabels
    )

    let sampleTrackers: [TorrentTrackerItem] = [
        TorrentTrackerItem(
            url: "** [DHT] **", status: .working, updating: false, tier: -1,
            numPeers: 34, numSeeds: 20, numLeeches: 14, numDownloaded: 0, msg: ""
        ),
        TorrentTrackerItem(
            url: "https://torrent.ubuntu.com/announce", status: .working, updating: false, tier: 0,
            numPeers: 28, numSeeds: 19, numLeeches: 9, numDownloaded: 840, msg: ""
        ),
        TorrentTrackerItem(
            url: "udp://tracker.opentrackr.org:1337/announce", status: .unreachable, updating: false, tier: 1,
            numPeers: 0, numSeeds: 0, numLeeches: 0, numDownloaded: 0, msg: "Connection timed out"
        ),
    ]
    let samplePeers: [TorrentPeerItem] = [
        TorrentPeerItem(
            id: "198.51.100.14:51413", ip: "198.51.100.14", port: 51413,
            client: "qBittorrent/5.1.0", connection: "uTP",
            country: "Switzerland", countryCode: "CH",
            flags: "u D E", flagsDesc: "uTP, Downloading, Encrypted",
            progress: 1.0, dlSpeed: 4_800_000, upSpeed: 0, downloaded: 1_200_000_000, uploaded: 0
        ),
        TorrentPeerItem(
            id: "203.0.113.42:49210", ip: "203.0.113.42", port: 49210,
            client: "Transmission 4.0.6", connection: "BT",
            country: "Iceland", countryCode: "IS",
            flags: "D E", flagsDesc: "Downloading, Encrypted",
            progress: 0.92, dlSpeed: 2_600_000, upSpeed: 120_000, downloaded: 540_000_000, uploaded: 12_000_000
        ),
        TorrentPeerItem(
            id: "192.0.2.88:6881", ip: "192.0.2.88", port: 6881,
            client: "libtorrent/2.0.10", connection: "uTP",
            country: "Norway", countryCode: "NO",
            flags: "u U E", flagsDesc: "uTP, Uploading, Encrypted",
            progress: 0.45, dlSpeed: 0, upSpeed: 300_000, downloaded: 0, uploaded: 45_000_000
        ),
    ]

    let multiSelectController = AppController.makePreview(
        environment: env,
        initialStatus: connectedController.status,
        configSnapshot: connectedController.configSnapshot,
        countryCatalog: connectedController.countryCatalog
    )
    multiSelectController.torrents.applyPreviewFixture(
        authState: .authenticated,
        torrents: sampleTorrents,
        transferInfo: connectedController.torrents.transferInfo,
        speedHistory: sampleHistory,
        labels: sampleLabels
    )
    multiSelectController.torrents.selectTorrent(
        hash: sampleTorrents[0].hash,
        modifier: .single,
        visibleOrder: sampleTorrents
    )
    multiSelectController.torrents.selectTorrent(
        hash: sampleTorrents[1].hash,
        modifier: .toggle,
        visibleOrder: sampleTorrents
    )

    let singleInspectorTorrents = TorrentManager(
        stateDir: env.stateDir,
        services: .preview
    )
    singleInspectorTorrents.applyPreviewFixture(
        authState: .authenticated,
        torrents: sampleTorrents,
        transferInfo: connectedController.torrents.transferInfo,
        labels: sampleLabels
    )
    singleInspectorTorrents.selectTorrent(
        hash: sampleTorrents[0].hash,
        modifier: .single,
        visibleOrder: sampleTorrents
    )
    let sampleAddSource: IncomingTorrentSource = .torrentFile(
        filename: "ubuntu-24.04.2.torrent",
        data: Data(),
        displayName: "Ubuntu 24.04.2 LTS Desktop",
        infoHash: "0123456789abcdef0123456789abcdef01234567",
        files: [
            ParsedTorrentFile(index: 0, path: "ubuntu-24.04.2-desktop-amd64.iso", size: 5_800_000_000),
            ParsedTorrentFile(index: 1, path: "SHA256SUMS", size: 1_240),
        ]
    )
    let sampleInspectorFiles: [TorrentFileItem] = [
        TorrentFileItem(index: 0, name: "ubuntu-24.04.2-desktop-amd64.iso", size: 5_800_000_000, progress: 0.642, priority: 1),
        TorrentFileItem(index: 1, name: "SHA256SUMS", size: 1_240, progress: 1.0, priority: 1),
    ]
    let queuedController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            state: .stopped,
            configured: configured,
            monitor: MonitorInfo(running: false),
            runtime: RuntimeInfo(engine: "docker", name: "colima", available: true, runningContainerCount: 0),
            config: configSummary,
            vpn: VpnInfo(mode: "port-forwarding"),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: false, passwordConfigured: true)
        )
    )
    queuedController.torrents.applyPreviewFixture(
        authState: .unknown,
        queuedTorrents: [
            QueuedTorrentItem(source: sampleAddSource),
            QueuedTorrentItem(
                source: .magnet(
                    uri: "magnet:?xt=urn:btih:9b1c4e7f20d85a63c1f4be0972d6a835e47c10fb&dn=Fedora+Workstation+41",
                    displayName: "Fedora Workstation 41",
                    infoHash: "9b1c4e7f20d85a63c1f4be0972d6a835e47c10fb"
                )
            ),
        ]
    )

    // 2. Dashboard Stopped
    let stoppedController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            state: .stopped,
            configured: configured,
            monitor: MonitorInfo(running: false),
            runtime: RuntimeInfo(engine: "docker", name: "desktop-linux", available: true, runningContainerCount: 0),
            config: configSummary,
            vpn: VpnInfo(mode: "port-forwarding"),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: false, passwordConfigured: true)
        )
    )

    // 2b. Dashboard Stopped with Unavailable VM (Auto-Wake banner)
    let stoppedVMController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            state: .stopped,
            configured: configured,
            monitor: MonitorInfo(running: false),
            runtime: RuntimeInfo(engine: "docker", name: "colima", available: false, runningContainerCount: 0),
            config: configSummary,
            vpn: VpnInfo(mode: "port-forwarding"),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: false, passwordConfigured: true)
        ),
        configSnapshot: makeSampleConfigSnapshot()
    )

    // 3. Dashboard Starting / Busy with Activity Log
    let startingController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            state: .starting,
            configured: configured,
            monitor: MonitorInfo(running: false),
            runtime: RuntimeInfo(engine: "docker", name: "desktop-linux", available: true, runningContainerCount: 3),
            config: configSummary,
            vpn: VpnInfo(mode: "port-forwarding"),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: false, passwordConfigured: true)
        ),
        busyOperation: .starting,
        liveLogLines: [
            "PASS: local secret permissions are restricted",
            "PASS: qBittorrent privacy and port-sync prerequisites are present",
            "Waiting for Gluetun to report healthy...",
            "PASS: Gluetun reports healthy",
            "Waiting for qBittorrent to apply forwarded port...",
        ]
    )
    startingController.operationProgress.begin(
        operation: .starting,
        vpnMode: .portForwarding,
        profile: .full
    )
    startingController.operationProgress.consumeLine("Waiting for Gluetun to report healthy...")
    startingController.operationProgress.consumeLine("PASS: Gluetun reports healthy")

    // 4. Secure Core mismatch preview controller (VPN tab)
    let scMismatchController = AppController.makePreview(
        environment: env,
        initialStatus: connectedController.status,
        configSnapshot: makeSampleConfigSnapshot(mode: "port-forwarding"),
        countryCatalog: makeSampleCountryCatalog(secureCore: true)
    )

    // 5. Podman runtime controller (Runtime tab showing Podman Compose Provider)
    let podmanController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            state: .stopped,
            configured: configured,
            runtime: RuntimeInfo(engine: "podman", name: "podman-machine-default", available: true, runningContainerCount: 0),
            config: configSummary
        ),
        configSnapshot: makeSampleConfigSnapshot(),
        detectedRuntimes: [
            DetectedRuntime(engine: "podman", name: "podman-machine-default", label: "Rootless Podman", installed: true, running: true, saved: true),
            DetectedRuntime(engine: "docker", name: "desktop-linux", label: "Docker Desktop", installed: true, running: false, saved: false),
        ]
    )

    // 6. Dashboard Not Ready
    let notReadyController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            monitorCodeVersion: "1.0.0",
            state: .notReady,
            configured: configured,
            monitor: MonitorInfo(running: true, pid: 4812, ready: true, lastCheckAt: "2026-12-18T05:12:00Z", lastExitCode: 5),
            runtime: RuntimeInfo(engine: "docker", name: "colima", available: true, runningContainerCount: 3),
            config: configSummary,
            vpn: VpnInfo(mode: "port-forwarding"),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: false, passwordConfigured: true)
        )
    )

    // 7. Dashboard Leak Alert + Update Banner
    let leakController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            state: .leak,
            configured: configured,
            monitor: MonitorInfo(running: false, pid: nil, ready: false, lastCheckAt: "2026-12-18T05:15:00Z", lastExitCode: 3),
            runtime: RuntimeInfo(engine: "podman", name: "podman-machine-default", available: true, runningContainerCount: 0),
            config: configSummary,
            vpn: VpnInfo(mode: "port-forwarding"),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: false, passwordConfigured: true),
            lastAlert: AlertRecord(
                id: 99,
                timestamp: "2026-12-18T05:15:00Z",
                severity: "leak",
                message: "LEAK: the live check detected a leak and stopped the stack (exit 3)"
            )
        ),
        availableUpdate: UpdateRelease(
            version: "9.9.9",
            releaseURL: URL(string: "https://github.com/NicolasSchuler/gluetun-stack/releases")!
        ),
        acknowledgedAlertId: 0
    )

    // 7b. A leak whose emergency stop is not confirmed (checker exit 4)
    let uncontainedLeakController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            state: .leak,
            configured: configured,
            monitor: MonitorInfo(running: false, ready: false, lastCheckAt: "2026-12-18T05:15:00Z", lastExitCode: 4),
            runtime: RuntimeInfo(engine: "docker", name: "colima", available: true, runningContainerCount: 1),
            config: configSummary,
            vpn: VpnInfo(mode: "port-forwarding"),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: false, passwordConfigured: true),
            lastAlert: AlertRecord(
                id: 100,
                timestamp: "2026-12-18T05:15:00Z",
                severity: "leak",
                message: "LEAK: the checker detected a leak but could not stop every container: "
                    + "the VPN exit address equals the Mac's public address"
            )
        ),
        acknowledgedAlertId: 0
    )

    // 8. Setup Wizard controllers
    let wizardController = AppController.makePreview(
        environment: env,
        detectedRuntimes: [
            DetectedRuntime(engine: "docker", name: "desktop-linux", label: "Docker Desktop", installed: true, running: true),
            DetectedRuntime(engine: "podman", name: "podman-machine-default", label: "Rootless Podman", installed: true, running: false),
        ]
    )
    let wizardNoRuntimeController = AppController.makePreview(environment: env)

    // Private Tracker Mode controller
    let privateConfigSummary = StackConfigSummary(
        downloadsPath: "/Users/alex/Torrents",
        tz: "Europe/Berlin",
        vpnMode: "port-forwarding",
        serverCountries: "Switzerland,Chile,Japan,Costa Rica,Mauritius",
        trackerMode: "private"
    )
    let privateController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            monitorCodeVersion: "1.0.0",
            trackerMode: .privateTrackers,
            state: .running,
            configured: configured,
            monitor: MonitorInfo(running: true, pid: 4812, ready: true, lastCheckAt: "2026-12-18T05:10:00Z", lastExitCode: 0),
            runtime: RuntimeInfo(engine: "docker", name: "colima", available: true, runningContainerCount: 2),
            config: privateConfigSummary,
            vpn: VpnInfo(mode: "port-forwarding", exitIp: sampleExitIP, country: "Switzerland", city: "Zurich", forwardedPort: sampleForwardedPort),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: true, passwordConfigured: true)
        ),
        configSnapshot: makeSampleConfigSnapshot(trackerMode: "private"),
        countryCatalog: makeSampleCountryCatalog(secureCore: false)
    )
    privateController.torrents.applyPreviewFixture(
        authState: .authenticated,
        torrents: sampleTorrents,
        transferInfo: GlobalTransferInfo(
            dlInfoSpeed: 12_400_000,
            upInfoSpeed: 420_000,
            connectionStatus: "connected"
        )
    )
    let sampleMismatchMagnet: IncomingTorrentSource = .magnet(
        uri: "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Arch+Linux+ISO",
        displayName: "Arch Linux ISO",
        infoHash: "0123456789abcdef0123456789abcdef01234567"
    )

    let crowdedController = AppController.makePreview(
        environment: env,
        initialStatus: StackStatus(
            codeVersion: "1.0.0",
            monitorCodeVersion: "1.0.0",
            state: .running,
            configured: configured,
            monitor: MonitorInfo(running: true, pid: 4812, ready: true, lastCheckAt: "2026-12-18T05:10:00Z", lastExitCode: 0),
            runtime: RuntimeInfo(engine: "docker", name: "desktop-linux", available: true, runningContainerCount: 4),
            config: configSummary,
            vpn: VpnInfo(mode: "port-forwarding", exitIp: sampleExitIP, country: "Switzerland", city: "Zurich", forwardedPort: sampleForwardedPort),
            webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: true, passwordConfigured: true),
            proxy: ProxyInfo(
                enabled: true,
                port: 8888,
                socks5Enabled: true,
                socks5Port: 1080,
                reachable: true,
                socks5Reachable: true,
                credentialsConfigured: true
            )
        ),
        configSnapshot: connectedController.configSnapshot,
        countryCatalog: connectedController.countryCatalog,
        liveLogLines: [
            "PASS: Gluetun reports healthy",
            "PASS: Gluetun refused the unauthenticated control request",
            "PASS: the namespace has no IPv6 route to the global internet",
        ]
    )
    crowdedController.quickSwitchNotice = "Reconnected — Proton selected the same exit IP."
    crowdedController.torrents.applyPreviewFixture(
        authState: .authenticated,
        torrents: sampleTorrents,
        transferInfo: sampleTransferInfo,
        speedHistory: sampleHistory
    )
    crowdedController.torrents.selectTorrent(
        hash: sampleTorrents[0].hash,
        modifier: .single,
        visibleOrder: sampleTorrents
    )
    crowdedController.torrents.selectTorrent(
        hash: sampleTorrents[1].hash,
        modifier: .toggle,
        visibleOrder: sampleTorrents
    )

    for (dark, suffix) in [(false, "light"), (true, "dark")] {
        try renderSnapshot(
            DashboardView(controller: connectedController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-connected-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: crowdedController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-crowded-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: crowdedController),
            width: SnapshotSize.mainWindowMin.width, height: SnapshotSize.mainWindowMin.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-crowded-min-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: multiSelectController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-multiselect-\(suffix).png")
        )
        try renderSnapshot(
            ZStack {
                DashboardView(controller: connectedController)
                FrostedDropOverlayView(stackProfile: .full, vpnReadyAndAuthed: true)
            },
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-drop-overlay-\(suffix).png")
        )
        try renderSnapshot(
            TorrentInspectorContentView(
                torrents: singleInspectorTorrents,
                trackerMode: .publicTrackers,
                showCountryFlags: true,
                initialTab: .general,
                initialFiles: sampleInspectorFiles,
                initialTrackers: sampleTrackers,
                initialPeers: samplePeers,
                onClose: {}
            ),
            width: SnapshotSize.inspectorWidth, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("inspector-general-\(suffix).png")
        )
        try renderSnapshot(
            TorrentInspectorContentView(
                torrents: singleInspectorTorrents,
                trackerMode: .publicTrackers,
                showCountryFlags: true,
                initialTab: .trackers,
                initialFiles: sampleInspectorFiles,
                initialTrackers: sampleTrackers,
                initialPeers: samplePeers,
                onClose: {}
            ),
            width: SnapshotSize.inspectorWidth, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("inspector-trackers-\(suffix).png")
        )
        try renderSnapshot(
            TorrentInspectorContentView(
                torrents: singleInspectorTorrents,
                trackerMode: .publicTrackers,
                showCountryFlags: true,
                initialTab: .swarm,
                initialFiles: sampleInspectorFiles,
                initialTrackers: sampleTrackers,
                initialPeers: samplePeers,
                onClose: {}
            ),
            width: SnapshotSize.inspectorWidth, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("inspector-swarm-\(suffix).png")
        )
        try renderSnapshot(
            TorrentInspectorContentView(
                torrents: multiSelectController.torrents,
                trackerMode: .publicTrackers,
                showCountryFlags: true,
                onClose: {}
            ),
            width: SnapshotSize.inspectorWidth, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("inspector-multiselect-\(suffix).png")
        )
        let transfersModel = SettingsViewModel(selectedTab: .transfers, controller: connectedController)
        try renderSnapshot(
            SettingsView(controller: connectedController, model: transfersModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-transfers-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarView(controller: queuedController, onOpenDashboard: {}, onQuit: {}),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-queue-\(suffix).png")
        )
        try renderSnapshot(
            AddTorrentSheetView(
                source: sampleAddSource, vpnIsReady: true, hostDownloadsPath: "/Users/alex/Torrents",
                categories: sampleLabels.categories, onCancel: {}, onSubmit: { _, _ in }
            ),
            width: 440, dark: dark,
            to: outputDir.appendingPathComponent("sheet-add-torrent-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: stoppedController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-stopped-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: stoppedVMController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-stopped-vm-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: startingController, initiallyShowLog: false),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-starting-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: notReadyController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-not-ready-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: leakController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-leak-\(suffix).png")
        )
        try renderSnapshot(
            DashboardView(controller: uncontainedLeakController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-leak-unconfirmed-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarView(controller: uncontainedLeakController, onOpenDashboard: {}, onQuit: {}),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-leak-unconfirmed-\(suffix).png")
        )

        // All 6 Setup Wizard steps + No Runtime state
        try renderSnapshot(
            SetupWizardView(controller: wizardController, initialStep: .runtime),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("setup-wizard-step1-\(suffix).png")
        )
        try renderSnapshot(
            SetupWizardView(controller: wizardNoRuntimeController, initialStep: .runtime),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("setup-wizard-step1-noruntime-\(suffix).png")
        )
        let step2Model = SetupWizardViewModel(initialStep: .downloads)
        step2Model.downloadsPath = "/Users/alex/Torrents"
        try renderSnapshot(
            SetupWizardView(controller: wizardController, model: step2Model),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("setup-wizard-step2-\(suffix).png")
        )
        let step3Model = SetupWizardViewModel(initialStep: .wireguardKey)
        step3Model.downloadsPath = "/Users/alex/Torrents"
        step3Model.wgConfPath = "/Users/alex/Downloads/wg-CH-42.conf"
        try renderSnapshot(
            SetupWizardView(controller: wizardController, model: step3Model),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("setup-wizard-step3-\(suffix).png")
        )
        try renderSnapshot(
            SetupWizardView(controller: wizardController, initialStep: .connection),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("setup-wizard-step4-\(suffix).png")
        )
        try renderSnapshot(
            SetupWizardView(controller: wizardController, initialStep: .webUI),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("setup-wizard-step5-\(suffix).png")
        )
        let reviewModel = SetupWizardViewModel(initialStep: .review)
        reviewModel.downloadsPath = "/Users/alex/Torrents"
        reviewModel.wgConfPath = "/Users/alex/Downloads/wg-CH-42.conf"
        reviewModel.qbtPassword = "secret"
        reviewModel.qbtPasswordConfirm = "secret"
        try renderSnapshot(
            SetupWizardView(controller: wizardController, model: reviewModel),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("setup-wizard-step6-\(suffix).png")
        )

        // Menu Bar states
        try renderSnapshot(
            MenuBarIconsPreviewView(dark: dark, style: .monochrome),
            width: 580, height: 128, dark: dark,
            to: outputDir.appendingPathComponent("menubar-icons-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarIconsPreviewView(dark: dark, style: .colorized),
            width: 580, height: 128, dark: dark,
            to: outputDir.appendingPathComponent("menubar-icons-color-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarView(controller: connectedController, onOpenDashboard: {}, onQuit: {}),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-connected-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarView(controller: stoppedController, onOpenDashboard: {}, onQuit: {}),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-stopped-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarView(controller: leakController, onOpenDashboard: {}, onQuit: {}),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-leak-\(suffix).png")
        )

        // Quick Menu Bar VPN Controls snapshots (336pt)
        let quickDefaults = UserDefaults(suiteName: "gluetun-snapshot-quick-\(suffix)")!
        quickDefaults.removePersistentDomain(forName: "gluetun-snapshot-quick-\(suffix)")
        let quickTorrentManager = TorrentManager(
            stateDir: env.stateDir,
            defaults: quickDefaults,
            services: .preview
        )
        quickTorrentManager.applyPreviewFixture(
            authState: .authenticated,
            torrents: [
                TorrentItem(
                    hash: "1111111111111111111111111111111111111111",
                    name: "ubuntu-24.04-desktop.iso",
                    size: 5_900_000_000,
                    totalSize: 5_900_000_000,
                    progress: 0.64,
                    dlspeed: 14_889_779,
                    upspeed: 0,
                    eta: 135,
                    state: .downloading,
                    ratio: 0.12,
                    savePath: "/downloads",
                    contentPath: "/downloads/ubuntu-24.04-desktop.iso"
                ),
                TorrentItem(
                    hash: "2222222222222222222222222222222222222222",
                    name: "archlinux-2026.04.iso",
                    size: 1_200_000_000,
                    totalSize: 1_200_000_000,
                    progress: 1.0,
                    dlspeed: 0,
                    upspeed: 1_153_433,
                    eta: 0,
                    state: .uploading,
                    ratio: 1.85,
                    savePath: "/downloads",
                    contentPath: "/downloads/archlinux-2026.04.iso"
                ),
            ],
            transferInfo: GlobalTransferInfo(dlInfoSpeed: 14_889_779, upInfoSpeed: 1_153_433)
        )
        let quickController = AppController.makePreview(
            environment: env,
            defaults: quickDefaults,
            initialStatus: StackStatus(
                codeVersion: "1.0.0",
                monitorCodeVersion: "1.0.0",
                profile: .full,
                state: .running,
                configured: configured,
                monitor: MonitorInfo(running: true, pid: 4812, ready: true, lastCheckAt: "2026-12-20T12:10:00Z", lastExitCode: 0),
                runtime: RuntimeInfo(engine: "docker", name: "colima", available: true, runningContainerCount: 4),
                config: StackConfigSummary(
                    downloadsPath: "/Users/alex/Downloads",
                    tz: "Europe/Berlin",
                    vpnMode: "port-forwarding",
                    serverCountries: "Switzerland",
                    stackProfile: "full",
                    vpnProxyEnabled: "1",
                    vpnProxyPort: "8888"
                ),
                vpn: VpnInfo(
                    mode: "port-forwarding",
                    exitIp: sampleExitIP,
                    country: "Switzerland",
                    city: "Zurich",
                    forwardedPort: sampleForwardedPort
                ),
                webui: WebUIInfo(url: "http://127.0.0.1:8080", username: "admin", reachable: true, passwordConfigured: true, credentialsSaved: true),
                proxy: ProxyInfo(enabled: true, port: 8888, urlRedacted: "http://127.0.0.1:8888", clientsNetwork: "gluetun-vpn-clients", reachable: true, credentialsConfigured: true)
            ),
            configSnapshot: makeSampleConfigSnapshot(mode: "port-forwarding"),
            countryCatalog: CountryCatalogResponse(
                schemaVersion: 1,
                mode: "port-forwarding",
                catalogAvailable: true,
                catalogTimestamp: 1_765_900_000,
                selected: ["Switzerland"],
                incompatibleSelected: [],
                defaults: makeSampleCountryCatalog().defaults,
                countries: makeSampleCountryCatalog().countries + [
                    CountryEntry(name: "Peru", compatible: true, selected: false, recommended: false, serverCount: 4, privacyRank: 25, privacyScore: 66, privacyTier: "C", routing: "mixed", smartRoutingVia: "United States")
                ]
            ),
            torrentManager: quickTorrentManager
        )
        quickController.favoriteCountries = ["Switzerland"]
        quickController.recentCountries = ["Japan", "Chile"]
        quickController.savedCountryPool = ["Switzerland", "Chile", "Japan", "Costa Rica"]

        try renderSnapshot(
            MenuBarView(controller: quickController, onOpenDashboard: {}, onQuit: {}),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-quick-controls-default-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarView(
                controller: quickController,
                initiallyOpenCountryDrawer: true,
                onOpenDashboard: {},
                onQuit: {}
            ),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-quick-controls-drawer-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarView(controller: leakController, onOpenDashboard: {}, onQuit: {}),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-quick-controls-leak-\(suffix).png")
        )

        try renderSnapshot(
            TranslocationAlertView(
                bundlePath: "/Volumes/Gluetun Stack/Gluetun Stack.app",
                onQuit: {}
            ),
            width: 480, dark: dark,
            to: outputDir.appendingPathComponent("translocation-\(suffix).png")
        )

        // All 5 Settings tabs (+ Podman Runtime + Secure Core mismatch)
        let generalModel = SettingsViewModel(selectedTab: .general, controller: connectedController)
        try renderSnapshot(
            SettingsView(controller: connectedController, model: generalModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-general-\(suffix).png")
        )

        let vpnModel = SettingsViewModel(selectedTab: .vpn, controller: connectedController)
        try renderSnapshot(
            SettingsView(controller: connectedController, model: vpnModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-vpn-\(suffix).png")
        )

        let vpnScModel = SettingsViewModel(selectedTab: .vpn, controller: scMismatchController)
        vpnScModel.selectedVpnMode = .secureCore
        try renderSnapshot(
            SettingsView(controller: scMismatchController, model: vpnScModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-vpn-securecore-\(suffix).png")
        )

        let securityModel = SettingsViewModel(selectedTab: .security, controller: connectedController)
        securityModel.showEnforcedProtections = true
        try renderSnapshot(
            SettingsView(controller: connectedController, model: securityModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-security-\(suffix).png")
        )

        let runtimeModel = SettingsViewModel(selectedTab: .runtime, controller: connectedController)
        try renderSnapshot(
            SettingsView(controller: connectedController, model: runtimeModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-runtime-\(suffix).png")
        )

        let podmanRuntimeModel = SettingsViewModel(selectedTab: .runtime, controller: podmanController)
        try renderSnapshot(
            SettingsView(controller: podmanController, model: podmanRuntimeModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-runtime-podman-\(suffix).png")
        )

        let advancedModel = SettingsViewModel(selectedTab: .advanced, controller: connectedController)
        try renderSnapshot(
            SettingsView(controller: connectedController, model: advancedModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-advanced-\(suffix).png")
        )

        let webhookModel = SettingsViewModel(selectedTab: .transfers, controller: connectedController)
        webhookModel.completeWebhookEnabled = true
        // Whole panes, so the sections below the fold are reviewed too.
        for (name, model, height) in [
            ("transfers", webhookModel, 2_080), ("advanced", advancedModel, 1_560), ("general", generalModel, 1_120),
        ] {
            try renderSnapshot(
                SettingsView(controller: connectedController, model: model, onDismiss: {}),
                width: SnapshotSize.settingsWindow.width, height: CGFloat(height), dark: dark,
                to: outputDir.appendingPathComponent("settings-\(name)-whole-\(suffix).png")
            )
        }

        try renderSnapshot(
            HistoryView(controller: connectedController, model: HistoryViewModel(entries: sampleHistoryEntries())),
            width: 640, height: 560, dark: dark,
            to: outputDir.appendingPathComponent("history-\(suffix).png")
        )
        for (name, report) in [
            ("ready", nil),
            ("holds", KillSwitchTestReport(verdict: .holds, checks: sampleKillSwitchChecks(status: "pass"))),
            ("open", KillSwitchTestReport(verdict: .open, checks: sampleKillSwitchChecks(status: "fail"))),
        ] as [(String, KillSwitchTestReport?)] {
            try renderSnapshot(
                KillSwitchTestView(controller: AppController.makePreview(
                    environment: env,
                    initialStatus: connectedController.status,
                    killSwitchTest: report
                )),
                width: 460, dark: dark,
                to: outputDir.appendingPathComponent("kill-switch-test-\(name)-\(suffix).png")
            )
        }

        // Private Tracker Mode views
        try renderSnapshot(
            DashboardView(controller: privateController),
            width: SnapshotSize.mainWindow.width, height: SnapshotSize.mainWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("dashboard-private-trackers-\(suffix).png")
        )
        try renderSnapshot(
            MenuBarView(controller: privateController, onOpenDashboard: {}, onQuit: {}),
            width: SnapshotSize.popoverWidth, dark: dark,
            to: outputDir.appendingPathComponent("menubar-private-trackers-\(suffix).png")
        )
        let privateGeneralModel = SettingsViewModel(selectedTab: .general, controller: privateController)
        try renderSnapshot(
            SettingsView(controller: privateController, model: privateGeneralModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-general-private-\(suffix).png")
        )
        let privateSecurityModel = SettingsViewModel(selectedTab: .security, controller: privateController)
        privateSecurityModel.showEnforcedProtections = true
        try renderSnapshot(
            SettingsView(controller: privateController, model: privateSecurityModel, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width, height: SnapshotSize.settingsWindow.height, dark: dark,
            to: outputDir.appendingPathComponent("settings-security-private-\(suffix).png")
        )
        try renderSnapshot(
            AddTorrentSheetView(
                source: sampleMismatchMagnet,
                vpnIsReady: true,
                trackerMode: .privateTrackers,
                onCancel: {},
                onSubmit: { _, _ in }
            ),
            width: 440, dark: dark,
            to: outputDir.appendingPathComponent("sheet-add-torrent-mismatch-\(suffix).png")
        )
    }
    print("PASS: rendered \(SnapshotCounter.rendered) snapshots to \(outputDir.path)")
}

// `OUTPUT_DIR` renders every view for review; `--docs OUTPUT_DIR` renders the
// published documentation images (see `just docs-images`).
let args = Array(CommandLine.arguments.dropFirst())
do {
    try MainActor.assumeIsolated {
        if args.first == "--docs" {
            guard args.count >= 2 else {
                throw SnapshotError("usage: GluetunStackSnapshotter --docs OUTPUT_DIR")
            }
            try relaunchWithPinnedLocale()
            try renderDocImages(outputDir: URL(fileURLWithPath: args[1]))
        } else {
            let outPath = args.first ?? "/tmp/gluetun-stack-snapshots"
            try runAllSnapshots(outputDir: URL(fileURLWithPath: outPath))
        }
    }
} catch {
    fputs("FAIL: \(error)\n", stderr)
    exit(1)
}
