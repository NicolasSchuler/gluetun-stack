import AppKit
import GluetunStackCore
import GluetunStackUI
import SwiftUI

// The published documentation images. `just docs-images` renders them and
// packaging/encode-doc-images.sh compresses them into docs/assets/screens/.
//
// Rules: sample data only, real app views only, and only checker messages that
// the scripts really print. The composition around the views (backdrop, menu bar
// strip, shadows) is drawn here.

/// One published image. The alt text and caption travel with the picture into
/// `manifest.json`, so a changed scene and its description stay together.
struct DocImage {
    let name: String
    /// The `width` attribute for the docs; the file has twice as many pixels.
    let displayWidth: Int
    let alt: String
    let caption: String
}

enum DocImageCatalog {
    static let sampleCaption = "Rendered from sample data by the app’s snapshot tool."

    static let hero = DocImage(
        name: "hero",
        displayWidth: 880,
        alt: "The Mac app while connected: the window shows Connected & Verified in Zurich with three Linux ISOs "
            + "transferring, and the menu bar panel beside it shows the same status.",
        caption: sampleCaption
    )
    static let lifecycle = DocImage(
        name: "lifecycle",
        displayWidth: 760,
        alt: "Animation of the window going from Stopped through four startup steps to Connected & Verified, "
            + "then to Leak Detected — Stack Stopped after a simulated leak.",
        caption: "Sample data, sped up; the leak is simulated. The app shows Connected & Verified only after the "
            + "live checks pass, and a leak verdict stops the stack."
    )
    /// Shown instead of the animation when Reduce Motion is on.
    static let lifecycleStill = DocImage(
        name: "lifecycle-still",
        displayWidth: 760,
        alt: "The window while it starts the VPN: the first three of four steps are done and the live connection "
            + "check is running.",
        caption: sampleCaption
    )
    static let setupWizard = DocImage(
        name: "setup-wizard",
        displayWidth: 720,
        alt: "The last of six setup steps lists the runtime, downloads folder, WireGuard file, VPN mode, tracker "
            + "mode and login above a Verify & Finish Setup button.",
        caption: sampleCaption
    )
    static let menuBarCountries = DocImage(
        name: "menubar-countries",
        displayWidth: 400,
        alt: "The menu bar panel with its country list open, showing favorites, recent countries, privacy tiers "
            + "and server counts.",
        caption: "Rendered from sample data; server counts are examples."
    )
    static let leakAlert = DocImage(
        name: "leak-alert",
        displayWidth: 880,
        alt: "After a simulated leak the window and the menu bar panel show Leak Detected — Stack Stopped, the "
            + "reason in red, and buttons for the history and diagnostics.",
        caption: "A simulated leak with sample data."
    )
    static let exitCountries = DocImage(
        name: "exit-countries",
        displayWidth: 680,
        alt: "The VPN settings with three modes and a list of exit countries, each with its privacy tier, score "
            + "and server count.",
        caption: "Rendered from sample data. Scores match the project’s privacy ranking; server counts are examples."
    )
    static let dropToAdd = DocImage(
        name: "drop-to-add",
        displayWidth: 760,
        alt: "A torrent file dragged onto the connected window, which shows the target Drop to Add via Verified "
            + "VPN.",
        caption: sampleCaption
    )
}

/// Locale and time zone are process-wide in Foundation's formatters, so the
/// documentation mode restarts itself once with fixed ones.
func relaunchWithPinnedLocale() throws {
    guard !CommandLine.arguments.contains("-AppleLocale") else { return }
    guard let executable = Bundle.main.executablePath else {
        throw SnapshotError("could not find the snapshotter executable")
    }
    setenv("TZ", "UTC", 1)
    let arguments = CommandLine.arguments + ["-AppleLocale", "en_US", "-AppleLanguages", "(en)"]
    var argv = arguments.map { strdup($0) } + [nil]
    execv(executable, &argv)
    throw SnapshotError("could not restart with a fixed locale: \(String(cString: strerror(errno)))")
}

// MARK: - Sample stack states

@MainActor
private enum DocStack {
    static let environment = StackEnvironment(
        codeDir: URL(fileURLWithPath: "/Applications/Gluetun Stack.app/Contents/Resources/stack"),
        stateDir: URL(fileURLWithPath: "/Users/alex/.local/share/gluetun-stack"),
        pythonExecutable: "/usr/bin/false",
        bundlePath: "/Applications/Gluetun Stack.app",
        runtimePath: StackEnvironment.defaultRuntimePath()
    )

    static func status(_ state: StackState, countries: [String] = sampleDefaultCountries) -> StackStatus {
        let isUp = state == .running
        return StackStatus(
            codeVersion: "1.0.0",
            monitorCodeVersion: isUp ? "1.0.0" : nil,
            state: state,
            configured: ConfiguredFlags(env: true, wireguardKey: true, runtimeSaved: true, qbtPasswordSet: true),
            monitor: MonitorInfo(running: isUp, pid: isUp ? 4_812 : nil, ready: isUp, lastExitCode: isUp ? 0 : nil),
            runtime: RuntimeInfo(engine: "docker", name: "colima", available: true, runningContainerCount: isUp ? 3 : 0),
            config: StackConfigSummary(
                downloadsPath: "/Users/alex/Torrents",
                tz: "Europe/Berlin",
                vpnMode: "port-forwarding",
                serverCountries: countries.joined(separator: ",")
            ),
            vpn: isUp
                ? VpnInfo(
                    mode: "port-forwarding",
                    exitIp: sampleExitIP,
                    country: "Switzerland",
                    city: "Zurich",
                    forwardedPort: sampleForwardedPort
                )
                : VpnInfo(mode: "port-forwarding"),
            webui: WebUIInfo(
                url: "http://127.0.0.1:8080",
                username: "admin",
                reachable: isUp,
                passwordConfigured: true,
                credentialsSaved: true
            ),
            lastAlert: state == .leak
                ? AlertRecord(
                    id: 1,
                    timestamp: "2026-12-18T09:41:00Z",
                    severity: "leak",
                    message: "LEAK: the live check detected a leak and stopped the stack: "
                        + "the VPN exit address equals the Mac's public address"
                )
                : nil
        )
    }

    static func controller(
        _ state: StackState,
        busyOperation: BusyOperation? = nil,
        catalog: CountryCatalogResponse? = nil,
        countries: [String] = sampleDefaultCountries
    ) -> AppController {
        // A preview without saved settings, whatever this Mac has stored.
        let suite = "gluetun-stack-doc-images"
        let defaults = UserDefaults(suiteName: suite)
        defaults?.removePersistentDomain(forName: suite)
        return AppController.makePreview(
            environment: environment,
            defaults: defaults,
            initialStatus: status(state, countries: countries),
            configSnapshot: makeSampleConfigSnapshot(),
            countryCatalog: catalog ?? makeSampleCountryCatalog(),
            detectedRuntimes: [
                DetectedRuntime(engine: "docker", name: "colima", label: "Colima (Docker)", installed: true, running: true, saved: true),
                DetectedRuntime(engine: "podman", name: "podman-machine-default", label: "Rootless Podman", installed: true, running: false),
            ],
            busyOperation: busyOperation,
            acknowledgedAlertId: 0
        )
    }

    /// A verified stack with three transfers, `second` seconds after the
    /// first frame. The numbers follow from the speeds, as in a real session.
    static func connected(
        second: Int = 0,
        historySamples: Int = 150,
        catalog: CountryCatalogResponse? = nil,
        countries: [String] = sampleDefaultCountries
    ) -> AppController {
        let controller = controller(.running, catalog: catalog, countries: countries)
        let ubuntuSpeed: Int64 = [8_900_000, 9_200_000, 8_700_000][second % 3]
        let fedoraSpeed: Int64 = [3_500_000, 3_300_000, 3_600_000][second % 3]
        let uploadSpeed: Int64 = [420_000, 440_000, 410_000][second % 3]

        var history = SpeedHistoryBuffer(capacity: 150)
        for sample in 0..<(historySamples + second) {
            let t = Double(sample)
            let rampUp = min(1, Double(sample + 1) / 14)
            let wave = 11_600_000 + 1_500_000 * sin(t / 6.5) + 900_000 * sin(t / 2.3)
            history.append(
                downloadBytesPerSec: Int64(wave * rampUp),
                uploadBytesPerSec: Int64((430_000 + 150_000 * sin(t / 9)) * rampUp)
            )
        }
        history.append(downloadBytesPerSec: ubuntuSpeed + fedoraSpeed, uploadBytesPerSec: uploadSpeed)

        controller.torrents.applyPreviewFixture(
            torrents: [
                torrent(
                    "Ubuntu 24.04 LTS Desktop", hash: "c2a94f7be01d5386", size: 5_800_000_000,
                    done: 3_720_000_000 + Int64(second) * 8_900_000, down: ubuntuSpeed, seeds: 38, peers: 6
                ),
                torrent(
                    "Fedora Workstation 41", hash: "9b1c4e7f20d85a63", size: 2_300_000_000,
                    done: 575_000_000 + Int64(second) * 3_500_000, down: fedoraSpeed, seeds: 21, peers: 4
                ),
                torrent(
                    "Debian 12 Netinst", hash: "57e0d3b1964af82c", size: 654_000_000,
                    done: 654_000_000, up: uploadSpeed, seeds: 0, peers: 9
                ),
            ],
            transferInfo: GlobalTransferInfo(
                dlInfoSpeed: ubuntuSpeed + fedoraSpeed,
                upInfoSpeed: uploadSpeed,
                dlInfoData: 4_850_000_000 + Int64(second) * 12_400_000,
                upInfoData: 1_210_000_000 + Int64(second) * 420_000,
                connectionStatus: "connected",
                freeSpaceOnDisk: 412_000_000_000,
                dhtNodes: 142,
                alltimeDl: 280_000_000_000,
                alltimeUl: 398_000_000_000,
                globalRatio: "1.42",
                queueing: true
            ),
            speedHistory: history
        )
        return controller
    }

    private static func torrent(
        _ name: String,
        hash: String,
        size: Int64,
        done: Int64,
        down: Int64 = 0,
        up: Int64 = 0,
        seeds: Int,
        peers: Int
    ) -> TorrentItem {
        TorrentItem(
            hash: hash + hash + String(hash.prefix(8)),
            name: name,
            size: size,
            progress: Double(done) / Double(size),
            dlspeed: down,
            upspeed: up,
            eta: down > 0 ? (size - done) / down : 8_640_000,
            state: down > 0 ? .downloading : .uploading,
            ratio: down > 0 ? 0.12 : 1.4,
            numSeeds: seeds,
            numLeechs: peers
        )
    }

    /// Startup after the script printed `lines`, `seconds` into the operation.
    static func starting(after lines: [String], seconds: TimeInterval) -> AppController {
        let controller = controller(.starting, busyOperation: .starting)
        controller.operationProgress.begin(
            operation: .starting,
            vpnMode: .portForwarding,
            profile: .full,
            now: Date().addingTimeInterval(-seconds)
        )
        for line in lines {
            controller.operationProgress.consumeLine(line)
        }
        return controller
    }
}

// MARK: - Composition

private enum DocBackdrop {
    /// The two backgrounds of the project artwork (docs/artwork.md).
    static func color(dark: Bool) -> Color {
        dark
            ? Color(red: 9 / 255, green: 20 / 255, blue: 39 / 255)
            : Color(red: 254 / 255, green: 244 / 255, blue: 220 / 255)
    }
}

/// A rendered window or panel with the corners, edge and shadow that the
/// window server adds on screen.
private struct FloatingSurface: View {
    let image: CGImage
    let dark: Bool

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        Image(decorative: image, scale: WindowRenderer.scale)
            .clipShape(shape)
            .overlay(shape.strokeBorder(dark ? Color.white.opacity(0.2) : Color.black.opacity(0.14), lineWidth: 1))
            .shadow(color: .black.opacity(dark ? 0.55 : 0.26), radius: 20, y: 10)
    }
}

/// The macOS menu bar with the real menu titles and the app's own status icon.
private struct MenuBarStrip: View {
    let icon: NSImage
    let dark: Bool
    var menus = ["File", "Edit", "View", "VPN & Transfers", "Window", "Help"]

    var body: some View {
        HStack(spacing: 18) {
            if !menus.isEmpty {
                Image(systemName: "apple.logo")
                Text("Gluetun Stack").fontWeight(.bold)
                ForEach(menus, id: \.self) { Text($0) }
            }
            Spacer(minLength: 0)
            Image(nsImage: icon)
                .renderingMode(icon.isTemplate ? .template : .original)
                .padding(.horizontal, 8)
                .frame(height: 22)
                .background(
                    RoundedRectangle(cornerRadius: 5)
                        .fill(dark ? Color.white.opacity(0.2) : Color.black.opacity(0.1))
                )
            Image(systemName: "wifi")
            Text("Fri 9:41 AM").monospacedDigit()
        }
        .font(.system(size: 13))
        .foregroundStyle(dark ? .white : .black)
        .padding(.horizontal, 14)
        .frame(height: 26)
        .background(dark ? Color.white.opacity(0.1) : Color.white.opacity(0.6))
    }
}

/// A dragged .torrent file under the pointer.
private struct DraggedTorrentFile: View {
    let filename: String

    var body: some View {
        VStack(spacing: 5) {
            ZStack {
                Image(systemName: "doc.fill").foregroundStyle(.white)
                Image(systemName: "doc").foregroundStyle(Color(white: 0.55))
            }
            .font(.system(size: 42, weight: .light))
            .shadow(color: .black.opacity(0.25), radius: 3, y: 1)
            Text(filename)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.white)
                .padding(.horizontal, 7)
                .padding(.vertical, 2)
                .background(Capsule().fill(Color.accentColor))
        }
        .overlay(alignment: .top) {
            Image(nsImage: NSCursor.dragCopy.image)
                .offset(x: 14, y: 22)
        }
    }
}

// MARK: - Scenes

@MainActor
private struct DocSceneRenderer {
    let dark: Bool

    private func dashboard(_ controller: AppController, height: CGFloat = 620) throws -> CGImage {
        try WindowRenderer.render(
            DashboardView(controller: controller, viewModel: DashboardViewModel(showActivityLog: false)),
            width: SnapshotSize.mainWindowMin.width,
            contentHeight: height,
            chrome: .mainWindow,
            dark: dark
        )
    }

    private func panel(_ controller: AppController, countryListOpen: Bool = false) throws -> CGImage {
        try WindowRenderer.render(
            MenuBarView(
                controller: controller,
                initiallyOpenCountryDrawer: countryListOpen,
                onOpenDashboard: {},
                onQuit: {}
            ),
            width: SnapshotSize.popoverWidth,
            contentHeight: nil,
            chrome: .popover,
            dark: dark,
            prepare: { hosting in
                // A small scroll, so that the list ends between two countries.
                for case let list as NSScrollView in hosting.descendants where countryListOpen {
                    list.contentView.scroll(to: NSPoint(x: 0, y: 11))
                    list.reflectScrolledClipView(list.contentView)
                }
            }
        )
    }

    private func menuBarIcon(_ controller: AppController) -> NSImage {
        StatusAppearance.current(for: controller).makeMenuBarImage(style: controller.menuBarIconStyle)
    }

    private func compose<V: View>(width: CGFloat, height: CGFloat, @ViewBuilder _ content: () -> V) throws -> CGImage {
        let canvas = ZStack(alignment: .topLeading) {
            DocBackdrop.color(dark: dark)
            content()
        }
        .frame(width: width, height: height, alignment: .topLeading)
        .clipped()
        .environment(\.colorScheme, dark ? .dark : .light)
        let renderer = ImageRenderer(content: canvas)
        renderer.scale = WindowRenderer.scale
        renderer.isOpaque = true
        guard let image = renderer.cgImage else {
            throw SnapshotError("could not compose an image")
        }
        return image
    }

    /// The Dashboard and the menu bar panel of the same stack, side by side.
    private func desktop(
        _ controller: AppController, windowContentHeight: CGFloat, height: CGFloat
    ) throws -> CGImage {
        let window = try dashboard(controller, height: windowContentHeight)
        let panel = try panel(controller)
        let icon = menuBarIcon(controller)
        return try compose(width: 1_120, height: height) {
            MenuBarStrip(icon: icon, dark: dark)
            FloatingSurface(image: window, dark: dark).offset(x: 30, y: 52)
            FloatingSurface(image: panel, dark: dark).offset(x: 758, y: 32)
        }
    }

    func hero() throws -> CGImage {
        // The whole Transfers card fits, with the page margin below it.
        try desktop(DocStack.connected(), windowContentHeight: 640, height: 778)
    }

    /// The lower part of the window holds only empty space after a leak, so
    /// the picture ends above it.
    func leakAlert() throws -> CGImage {
        try desktop(DocStack.controller(.leak), windowContentHeight: 620, height: 560)
    }

    func setupWizard() throws -> CGImage {
        let model = SetupWizardViewModel(initialStep: .review)
        model.downloadsPath = "/Users/alex/Torrents"
        model.wgConfPath = "/Users/alex/Downloads/wg-CH-42.conf"
        model.qbtPassword = "sample"
        model.qbtPasswordConfirm = "sample"
        let window = try WindowRenderer.render(
            SetupWizardView(controller: DocStack.controller(.stopped), model: model),
            width: 720,
            contentHeight: 440,
            chrome: .mainWindow,
            dark: dark
        )
        return try singleWindow(window)
    }

    /// Ends below the country list; the sections after it are not the subject.
    func exitCountries() throws -> CGImage {
        let controller = DocStack.controller(.stopped)
        let model = SettingsViewModel(selectedTab: .vpn, controller: controller)
        let window = try WindowRenderer.render(
            SettingsView(controller: controller, model: model, onDismiss: {}),
            width: SnapshotSize.settingsWindow.width,
            contentHeight: SnapshotSize.settingsWindow.height,
            chrome: .settings(PreferenceToolbar(
                items: SettingsTab.allCases.map { .init(id: $0.id, title: $0.title, symbol: $0.symbol) },
                selectedID: SettingsTab.vpn.id
            )),
            title: SettingsTab.vpn.title,
            dark: dark,
            prepare: { hosting in
                // The Settings scene shows the tabs in the toolbar instead.
                for case let tabs as NSTabView in hosting.descendants {
                    tabs.tabViewType = .noTabsNoBorder
                }
            }
        )
        return try singleWindow(window, visibleHeight: 600)
    }

    /// A window with a margin around it. With `visibleHeight` the picture ends
    /// there and the window continues past its lower edge.
    private func singleWindow(_ window: CGImage, visibleHeight: CGFloat? = nil) throws -> CGImage {
        let margin: CGFloat = 32
        return try compose(
            width: CGFloat(window.width) / WindowRenderer.scale + 2 * margin,
            height: visibleHeight.map { $0 + margin - 4 }
                ?? CGFloat(window.height) / WindowRenderer.scale + 2 * margin
        ) {
            FloatingSurface(image: window, dark: dark).offset(x: margin, y: margin - 4)
        }
    }

    func menuBarCountries() throws -> CGImage {
        let base = makeSampleCountryCatalog()
        let controller = DocStack.connected(
            catalog: CountryCatalogResponse(
                schemaVersion: base.schemaVersion,
                mode: base.mode,
                catalogAvailable: true,
                catalogTimestamp: base.catalogTimestamp,
                selected: ["Switzerland"],
                incompatibleSelected: [],
                defaults: base.defaults,
                countries: base.countries
            ),
            countries: ["Switzerland"]
        )
        controller.favoriteCountries = ["Switzerland"]
        controller.recentCountries = ["Japan", "Chile"]
        controller.savedCountryPool = ["Switzerland", "Chile", "Japan", "Costa Rica"]
        let panel = try panel(controller, countryListOpen: true)
        let icon = menuBarIcon(controller)
        return try compose(width: 400, height: CGFloat(panel.height) / WindowRenderer.scale + 68) {
            MenuBarStrip(icon: icon, dark: dark, menus: [])
            FloatingSurface(image: panel, dark: dark).offset(x: 32, y: 32)
        }
    }

    /// SwiftUI materials do not blur offscreen, so the content behind the real
    /// drop target is blurred here, as it is on screen.
    func dropToAdd() throws -> CGImage {
        let window = try dashboard(DocStack.connected())
        let size = CGSize(
            width: CGFloat(window.width) / WindowRenderer.scale,
            height: CGFloat(window.height) / WindowRenderer.scale
        )
        // The drop target covers the scrolling part, below title bar and status header.
        let targetTop: CGFloat = size.height - 620 + 75
        let targetSize = CGSize(width: size.width, height: size.height - targetTop)
        let blurred = try blurredContent(of: window, below: targetTop)
        let target = try WindowRenderer.render(
            ZStack {
                Image(decorative: blurred, scale: WindowRenderer.scale)
                FrostedDropOverlayView(stackProfile: .full, vpnReadyAndAuthed: true)
            }
            .frame(width: targetSize.width, height: targetSize.height),
            width: targetSize.width,
            contentHeight: targetSize.height,
            chrome: .popover,
            dark: dark
        )
        let combined = try compose(width: size.width, height: size.height) {
            Image(decorative: window, scale: WindowRenderer.scale)
            Image(decorative: target, scale: WindowRenderer.scale).offset(y: targetTop)
            DraggedTorrentFile(filename: "arch-linux.torrent")
                .offset(x: size.width / 2 + 110, y: targetTop + targetSize.height / 2 + 44)
        }
        return try singleWindow(combined)
    }

    private func blurredContent(of window: CGImage, below top: CGFloat) throws -> CGImage {
        let source = CIImage(cgImage: window)
        // Core Image counts from the bottom, so the part below `top` starts at zero.
        let visible = CGRect(
            x: 0, y: 0,
            width: source.extent.width,
            height: source.extent.height - top * WindowRenderer.scale
        )
        let blurred = source.cropped(to: visible).clampedToExtent()
            .applyingGaussianBlur(sigma: 7 * WindowRenderer.scale)
        guard let image = CIContext().createCGImage(blurred, from: visible) else {
            throw SnapshotError("could not blur the content behind the drop target")
        }
        return image
    }

    // MARK: Lifecycle animation

    struct Frame {
        let image: CGImage
        let milliseconds: Int
    }

    private func lifecycleFrame(_ controller: AppController) throws -> CGImage {
        let window = try dashboard(controller)
        return try compose(width: 760, height: 620) {
            FloatingSurface(image: window, dark: dark).offset(x: 30, y: 26)
        }
    }

    private static let startupLines = [
        #"PROGRESS_EVENT: {"stage": "start", "step": "compose_up", "detail": "Starting stack containers"}"#,
        "Waiting for Gluetun to report healthy...",
        "PASS: Gluetun reports healthy",
        #"PROGRESS_EVENT: {"stage": "start", "step": "verify", "detail": "Running live connection check"}"#,
    ]

    func lifecycleStill() throws -> CGImage {
        try lifecycleFrame(DocStack.starting(after: Self.startupLines, seconds: 26))
    }

    /// Stopped, the four startup steps, verified, a simulated leak, stopped.
    func lifecycle() throws -> [Frame] {
        let stopped = try lifecycleFrame(DocStack.controller(.stopped))
        let lines = Self.startupLines
        var frames = [Frame(image: stopped, milliseconds: 1_300)]
        for (step, seconds) in [3, 9, 17, 26].enumerated() {
            let image = try lifecycleFrame(
                DocStack.starting(after: Array(lines.prefix(step + 1)), seconds: TimeInterval(seconds))
            )
            if step == 0 {
                frames += try crossfade(from: stopped, to: image)
            }
            frames.append(Frame(image: image, milliseconds: step == 3 ? 1_300 : 1_000))
        }
        for second in 0..<3 {
            let image = try lifecycleFrame(DocStack.connected(second: second, historySamples: 60))
            if second == 0, let last = frames.last {
                frames += try crossfade(from: last.image, to: image)
            }
            frames.append(Frame(image: image, milliseconds: 1_000))
        }
        let leak = try lifecycleFrame(DocStack.controller(.leak))
        if let last = frames.last {
            frames += try crossfade(from: last.image, to: leak)
        }
        frames.append(Frame(image: leak, milliseconds: 3_600))
        frames += try crossfade(from: leak, to: stopped)
        return frames
    }

    private func crossfade(from old: CGImage, to new: CGImage) throws -> [Frame] {
        try [0.3, 0.7].map { progress in
            guard let space = CGColorSpace(name: CGColorSpace.sRGB),
                  let context = CGContext(
                      data: nil, width: old.width, height: old.height, bitsPerComponent: 8, bytesPerRow: 0,
                      space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
                  ) else {
                throw SnapshotError("could not blend two frames")
            }
            let bounds = CGRect(x: 0, y: 0, width: old.width, height: old.height)
            context.draw(old, in: bounds)
            context.setAlpha(progress)
            context.draw(new, in: bounds)
            guard let image = context.makeImage() else {
                throw SnapshotError("could not blend two frames")
            }
            return Frame(image: image, milliseconds: 60)
        }
    }
}

private extension NSView {
    var descendants: [NSView] {
        subviews.flatMap { [$0] + $0.descendants }
    }
}

// MARK: - Output

/// Writes one PNG per image and theme, the animation frames, and two
/// tab-separated lists for packaging/encode-doc-images.sh:
/// - `images.tsv`: type, name, theme, source, width, height, display width, alt text, caption;
/// - `NAME-THEME/frames.tsv`: file name and duration in milliseconds.
@MainActor
func renderDocImages(outputDir: URL) throws {
    try prepareSnapshotApplication()
    try FileManager.default.createDirectory(at: outputDir, withIntermediateDirectories: true)

    var rows: [String] = []
    func record(_ type: String, _ image: DocImage, _ theme: String, _ source: String, _ pixels: CGImage) throws {
        let fields = [
            type, image.name, theme, source, "\(pixels.width)", "\(pixels.height)",
            "\(image.displayWidth)", image.alt, image.caption,
        ]
        // The encoder copies the texts into JSON strings as they are.
        guard fields.allSatisfy({ !$0.isEmpty && $0.rangeOfCharacter(from: CharacterSet(charactersIn: "\t\n\"\\")) == nil }) else {
            throw SnapshotError("\(image.name): texts must not be empty or contain tabs, line breaks, quotes or backslashes")
        }
        rows.append(fields.joined(separator: "\t"))
    }

    for (dark, theme) in [(false, "light"), (true, "dark")] {
        let scene = DocSceneRenderer(dark: dark)
        let stills: [(DocImage, () throws -> CGImage)] = [
            (DocImageCatalog.hero, scene.hero),
            (DocImageCatalog.lifecycleStill, scene.lifecycleStill),
            (DocImageCatalog.setupWizard, scene.setupWizard),
            (DocImageCatalog.menuBarCountries, scene.menuBarCountries),
            (DocImageCatalog.leakAlert, scene.leakAlert),
            (DocImageCatalog.exitCountries, scene.exitCountries),
            (DocImageCatalog.dropToAdd, scene.dropToAdd),
        ]
        for (image, render) in stills {
            let pixels = try render()
            let file = "\(image.name)-\(theme).png"
            try writePNG(pixels, to: outputDir.appendingPathComponent(file))
            try record("still", image, theme, file, pixels)
        }

        let animation = DocImageCatalog.lifecycle
        let folder = outputDir.appendingPathComponent("\(animation.name)-\(theme)")
        if FileManager.default.fileExists(atPath: folder.path) {
            try FileManager.default.removeItem(at: folder)
        }
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let frames = try scene.lifecycle()
        var list = ""
        for (index, frame) in frames.enumerated() {
            let file = String(format: "%02d.png", index)
            try writePNG(frame.image, to: folder.appendingPathComponent(file))
            list += "\(file)\t\(frame.milliseconds)\n"
        }
        try list.write(to: folder.appendingPathComponent("frames.tsv"), atomically: true, encoding: .utf8)
        if let first = frames.first {
            try record("animation", animation, theme, folder.lastPathComponent, first.image)
        }
    }
    try (rows.joined(separator: "\n") + "\n").write(
        to: outputDir.appendingPathComponent("images.tsv"), atomically: true, encoding: .utf8
    )
    print("PASS: rendered \(rows.count) documentation images to \(outputDir.path)")
}

private func writePNG(_ image: CGImage, to url: URL) throws {
    guard let png = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else {
        throw SnapshotError("could not encode \(url.lastPathComponent)")
    }
    try png.write(to: url)
}
