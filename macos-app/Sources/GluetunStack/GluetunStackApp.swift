import AppIntents
import AppKit
import GluetunStackCore
import GluetunStackUI
import SwiftUI
import UserNotifications

/// Bridges macOS app lifecycle events (URL opens, notification responses, and quit
/// confirmation) into the SwiftUI-owned `AppController`.
///
/// Incoming `magnet:`/`.torrent` URLs and notification actions that arrive before
/// the main window attaches are queued in memory and drained once `attach(...)` runs.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    private struct PendingNotificationAction {
        let actionID: String
        let rawHostPath: String?
        let torrentHash: String?
    }

    weak var controller: AppController?
    var openMainWindow: (() -> Void)?
    private var pendingIncomingURLs: [URL] = []
    private var pendingNotificationActions: [PendingNotificationAction] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        registerNotificationCategoriesIfBundled()
    }

    func attachController(_ controller: AppController) {
        self.controller = controller
        registerNotificationCategoriesIfBundled()
    }

    func attach(controller: AppController, openMainWindow: @escaping () -> Void) {
        self.controller = controller
        self.openMainWindow = openMainWindow
        controller.torrents.onOpenDashboard = openMainWindow
        registerNotificationCategoriesIfBundled()
        if !pendingIncomingURLs.isEmpty {
            let queued = pendingIncomingURLs
            pendingIncomingURLs.removeAll()
            dispatchIncomingURLs(queued, to: controller)
        }
        if !pendingNotificationActions.isEmpty {
            let queued = pendingNotificationActions
            pendingNotificationActions.removeAll()
            for pending in queued {
                handleNotificationAction(pending, controller: controller)
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        controller?.shutdown()
    }

    private func registerNotificationCategoriesIfBundled() {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        let center = UNUserNotificationCenter.current()
        center.delegate = self

        let revealAction = UNNotificationAction(
            identifier: TorrentManager.revealActionID,
            title: "Show in Finder",
            options: [.foreground]
        )
        let playAction = UNNotificationAction(
            identifier: TorrentManager.playActionID,
            title: "Play",
            options: [.foreground]
        )
        let downloadCategory = UNNotificationCategory(
            identifier: TorrentManager.downloadCompleteCategoryID,
            actions: [revealAction, playAction],
            intentIdentifiers: [],
            options: []
        )
        center.setNotificationCategories([downloadCategory])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let action = PendingNotificationAction(
            actionID: response.actionIdentifier,
            rawHostPath: response.notification.request.content.userInfo[TorrentManager.notificationHostPathKey] as? String,
            torrentHash: response.notification.request.content.userInfo[TorrentManager.notificationHashKey] as? String
        )

        Task { @MainActor [weak self] in
            defer { completionHandler() }
            guard let self else { return }
            guard let controller = self.controller, self.openMainWindow != nil else {
                self.pendingNotificationActions.append(action)
                return
            }
            self.handleNotificationAction(action, controller: controller)
        }
    }

    private func handleNotificationAction(
        _ action: PendingNotificationAction,
        controller: AppController
    ) {
        let downloadsRoot = controller.torrents.downloadsPath ?? controller.status.config.downloadsPath
        switch action.actionID {
        case TorrentManager.revealActionID:
            if let rawHostPath = action.rawHostPath,
               let safeURL = DownloadPathMapper.validateContainedHostURL(
                   rawHostPath,
                   hostDownloadsPath: downloadsRoot
               ) {
                NSWorkspace.shared.activateFileViewerSelecting([safeURL])
            } else if let hash = action.torrentHash,
                      let item = controller.torrents.torrents.first(where: { $0.hash == hash }) {
                controller.torrents.revealInFinder(item: item)
            }
        case TorrentManager.playActionID:
            if let hash = action.torrentHash,
               let item = controller.torrents.torrents.first(where: { $0.hash == hash }) {
                controller.torrents.playTorrent(item: item)
            } else if let rawHostPath = action.rawHostPath,
                      let safeURL = DownloadPathMapper.validateContainedHostURL(
                          rawHostPath,
                          hostDownloadsPath: downloadsRoot
                      ) {
                let ext = safeURL.pathExtension.lowercased()
                if DownloadPathMapper.playableMediaExtensions.contains(ext) {
                    SystemWorkspaceLauncher().openMedia(safeURL)
                } else {
                    NSWorkspace.shared.activateFileViewerSelecting([safeURL])
                }
            }
        default:
            if let hash = action.torrentHash {
                controller.torrents.openInspectorForTorrent(hash: hash)
            } else {
                self.openMainWindow?()
            }
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        guard !urls.isEmpty else { return }
        if let controller, openMainWindow != nil {
            dispatchIncomingURLs(urls, to: controller)
        } else {
            pendingIncomingURLs.append(contentsOf: urls)
        }
    }

    /// The Dock menu, rebuilt on every open so titles and enabled states are current.
    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
        guard let controller, !controller.environment.isRunningFromDiskImageOrTranslocation else {
            return nil
        }
        var commands = [StackCommand.toggleVPN(controller), .verifyConnection(controller)]
        if controller.status.profile == .full {
            commands.append(.openWebUI(controller))
        }
        let menu = NSMenu()
        menu.autoenablesItems = false
        for command in commands {
            let item = NSMenuItem(
                title: command.title,
                action: #selector(performDockCommand(_:)),
                keyEquivalent: ""
            )
            item.target = self
            item.representedObject = command.perform
            item.isEnabled = command.isEnabled
            menu.addItem(item)
        }
        return menu
    }

    @objc private func performDockCommand(_ sender: NSMenuItem) {
        (sender.representedObject as? () -> Void)?()
    }

    func applicationShouldHandleReopen(
        _ sender: NSApplication,
        hasVisibleWindows flag: Bool
    ) -> Bool {
        if !flag {
            openMainWindow?()
        }
        return true
    }

    private func dispatchIncomingURLs(_ urls: [URL], to controller: AppController) {
        openMainWindow?()
        NSApp.activate(ignoringOtherApps: true)
        controller.torrents.handleIncomingURLs(urls)
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let controller else {
            return .terminateNow
        }

        let hasQueuedTorrents = !controller.torrents.queuedTorrents.isEmpty
        if !controller.status.mayHaveRunningContainers && hasQueuedTorrents {
            let count = controller.torrents.queuedTorrents.count
            let alert = NSAlert()
            alert.messageText = count == 1
                ? "Quit With 1 Queued Torrent?"
                : "Quit With \(count) Queued Torrents?"
            alert.informativeText =
                "Your queued torrents are held safely in memory and have not been added yet because the VPN is stopped. Quitting will discard them."
            let discard = alert.addButton(withTitle: "Discard & Quit")
            discard.hasDestructiveAction = true
            // Return keeps the torrents: the button that loses work is never the default.
            discard.keyEquivalent = ""
            alert.addButton(withTitle: "Cancel").keyEquivalent = "\r"
            return alert.runModal() == .alertFirstButtonReturn ? .terminateNow : .terminateCancel
        }

        guard controller.status.mayHaveRunningContainers else {
            return .terminateNow
        }
        if controller.status.isLeakStopUnconfirmed {
            return confirmQuitDuringUncontainedLeak(sender, controller: controller)
        }

        let alert = NSAlert()
        alert.messageText = "Keep VPN Running in Background?"
        var info = "The host safety monitor runs independently of this app and will continue protecting your kill switch if you quit."
        if controller.powerGuard.isAutoStopActive {
            info += "\n\nNote: “Stop VPN when done” is on. Quitting turns it off, so the VPN keeps running."
        }
        if hasQueuedTorrents {
            let count = controller.torrents.queuedTorrents.count
            info += count == 1
                ? "\n\nNote: 1 queued torrent is waiting for the VPN to be verified. Quitting discards it."
                : "\n\nNote: \(count) queued torrents are waiting for the VPN to be verified. Quitting discards them."
        }
        alert.informativeText = info
        alert.addButton(withTitle: "Keep Running & Quit")
        alert.addButton(withTitle: "Stop VPN & Quit")
        alert.addButton(withTitle: "Cancel")

        switch alert.runModal() {
        case .alertFirstButtonReturn:
            return .terminateNow
        case .alertSecondButtonReturn:
            Task { @MainActor in
                if controller.busyOperation == .starting {
                    controller.cancelActiveOperation()
                    sender.reply(toApplicationShouldTerminate: false)
                    return
                }
                await self.stopThenReply(to: sender, controller: controller)
            }
            return .terminateLater
        default:
            return .terminateCancel
        }
    }

    /// Return stops everything first. Quitting alone could leave traffic outside the VPN,
    /// so that button never answers to a key.
    private func confirmQuitDuringUncontainedLeak(
        _ sender: NSApplication, controller: AppController
    ) -> NSApplication.TerminateReply {
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = "Stop Everything Before Quitting?"
        alert.informativeText =
            "A leak was detected, and the app couldn’t confirm that everything stopped. \(StackStatus.leakStopUnconfirmedExplanation)"
        alert.addButton(withTitle: "Stop Everything & Quit")
        alert.addButton(withTitle: "Cancel")
        let quitAnyway = alert.addButton(withTitle: "Quit Without Stopping")
        quitAnyway.hasDestructiveAction = true
        quitAnyway.keyEquivalent = ""

        switch alert.runModal() {
        case .alertFirstButtonReturn:
            Task { @MainActor in
                await self.stopThenReply(to: sender, controller: controller)
            }
            return .terminateLater
        case .alertThirdButtonReturn:
            return .terminateNow
        default:
            return .terminateCancel
        }
    }

    /// Quits only after a verified stop; otherwise the window stays and shows the error.
    private func stopThenReply(to sender: NSApplication, controller: AppController) async {
        guard controller.canStopStack else {
            sender.reply(toApplicationShouldTerminate: false)
            return
        }
        await controller.stopStack()
        sender.reply(
            toApplicationShouldTerminate: controller.lastErrorMessage == nil
                && !controller.status.mayHaveRunningContainers
        )
    }
}

private struct MenuBarExtraLabelView: View {
    var controller: AppController
    var torrents: TorrentManager

    var body: some View {
        let appearance = StatusAppearance.current(for: controller)
        let style = controller.menuBarIconStyle
        let image = appearance.makeMenuBarImage(style: style)
        HStack(spacing: 4) {
            Image(nsImage: image)
                .renderingMode(image.isTemplate ? .template : .original)
                .accessibilityLabel(appearance.menuBarAccessibilityLabel)
            if let speed = torrents.menuBarSpeedLabel {
                Text(speed)
                    .font(.system(size: 12).monospacedDigit())
            }
        }
    }
}

private struct StackCommandButton: View {
    let command: StackCommand

    var body: some View {
        Button(command.title, action: command.perform)
            .disabled(!command.isEnabled)
    }
}

@main
struct GluetunStackApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var controller: AppController
    @State private var dashboardModel: DashboardViewModel
    @State private var wizardModel = SetupWizardViewModel()
    @State private var settingsModel = SettingsViewModel()
    @State private var historyModel = HistoryViewModel()
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings

    init() {
        let sharedController = AppController(
            dockProgress: DockProgressController()
        )
        _controller = State(initialValue: sharedController)
        _dashboardModel = State(
            initialValue: DashboardViewModel(defaults: sharedController.environment.resolvedUserDefaults())
        )
        let bridge = IntentRuntimeBridge(controller: sharedController)
        AppDependencyManager.shared.add(dependency: bridge)
        appDelegate.attachController(sharedController)
    }

    var body: some Scene {
        // Single-instance scene so external magnet:/.torrent opens reuse the
        // existing dashboard window instead of spawning duplicates.
        Window("Gluetun Stack", id: "main") {
            Group {
                if controller.environment.isRunningFromDiskImageOrTranslocation {
                    TranslocationAlertView(
                        bundlePath: controller.environment.bundlePath,
                        onQuit: { NSApp.terminate(nil) }
                    )
                } else if controller.shouldShowSetupWizard {
                    SetupWizardView(controller: controller, model: wizardModel)
                } else {
                    DashboardView(
                        controller: controller,
                        viewModel: dashboardModel,
                        settingsModel: settingsModel
                    )
                }
            }
            .onAppear {
                appDelegate.attach(controller: controller) {
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)
                }
                controller.bootstrap()
            }
            .handlesExternalEvents(preferring: ["*"], allowing: ["*"])
        }
        .handlesExternalEvents(matching: ["*"])
        .defaultSize(width: 780, height: 780)
        .windowResizability(.contentMinSize)
        .commands {
            // Every shortcut is defined once, here, so it shows in a menu and
            // the Dashboard toolbar only names it in tooltips.
            CommandGroup(after: .newItem) {
                Button("Add Torrent File…") {
                    openWindow(id: "main")
                    TorrentFilePicker.present(into: controller.torrents)
                }
                .keyboardShortcut("o", modifiers: .command)
                .disabled(
                    controller.status.profile != .full
                        || !controller.statusFreshness.hasStatus
                        || controller.requiresEmergencyStop
                        || controller.shouldShowSetupWizard
                        || controller.environment.isRunningFromDiskImageOrTranslocation
                )
            }
            CommandGroup(before: .toolbar) {
                Button(dashboardModel.showActivityLog ? "Hide Activity Log" : "Show Activity Log") {
                    if !dashboardModel.showActivityLog {
                        openWindow(id: "main")
                    }
                    withAnimation(Motion.stateChange) {
                        dashboardModel.setActivityLogVisible(!dashboardModel.showActivityLog)
                    }
                }
                .keyboardShortcut("l", modifiers: .command)
                .disabled(
                    controller.shouldShowSetupWizard
                        || controller.environment.isRunningFromDiskImageOrTranslocation
                )

                Button(dashboardModel.isInspectorPresented ? "Hide Torrent Inspector" : "Show Torrent Inspector") {
                    if !dashboardModel.isInspectorPresented {
                        openWindow(id: "main")
                    }
                    dashboardModel.isInspectorPresented.toggle()
                }
                .keyboardShortcut("i", modifiers: .command)
                .disabled(controller.status.profile != .full || controller.status.state != .running)

                Divider()
            }
            CommandMenu("VPN & Transfers") {
                StackCommandButton(command: .toggleVPN(controller))
                    .keyboardShortcut("s", modifiers: [.command, .shift])

                Divider()

                Button(controller.torrents.isTurtleModeEnabled ? "Disable Turtle Mode" : "Enable Turtle Mode") {
                    Task { _ = try? await controller.torrents.toggleTurtleMode() }
                }
                .keyboardShortcut("t", modifiers: [.command, .shift])
                .disabled(
                    !controller.status.isVerifiedForTorrents
                        || controller.torrents.authState != .authenticated
                )

                StackCommandButton(command: .rotateExitIP(controller))
                    .keyboardShortcut("r", modifiers: [.command, .shift])

                StackCommandButton(command: .verifyConnection(controller))
                    .keyboardShortcut("r", modifiers: .command)

                StackCommandButton(command: .testKillSwitch(controller) {
                    openWindow(id: KillSwitchTestView.windowID)
                })

                Divider()

                StackCommandButton(command: .openWebUI(controller))
                    .keyboardShortcut("o", modifiers: [.command, .shift])
            }
            CommandGroup(replacing: .help) {
                Button("Gluetun Stack Help") {
                    NSWorkspace.shared.open(ProjectLinks.documentation)
                }
                Button("Troubleshooting Guide") {
                    NSWorkspace.shared.open(ProjectLinks.troubleshooting)
                }
                Divider()
                Button("Open Monitor Log") {
                    controller.openMonitorLog()
                }
                Button("Export Diagnostics…") {
                    DiagnosticsExportHelper.presentSavePanel(controller: controller) { url in
                        dashboardModel.lastExportedDiagnosticsURL = url
                    }
                }
                .disabled(controller.busyOperation != nil)
            }
        }

        // A `Window` scene lists itself in the Window menu, with this shortcut.
        Window("History", id: HistoryView.windowID) {
            HistoryView(controller: controller, model: historyModel)
        }
        .defaultSize(width: 640, height: 560)
        .windowResizability(.contentMinSize)
        .keyboardShortcut("y", modifiers: .command)
        // External magnet links and .torrent files always belong to the main window.
        .handlesExternalEvents(matching: [])

        Window("Test Kill Switch", id: KillSwitchTestView.windowID) {
            KillSwitchTestView(controller: controller)
        }
        .windowResizability(.contentSize)
        .handlesExternalEvents(matching: [])
        // Reached through "Test Kill Switch…"; the Window menu lists places, not actions.
        .commandsRemoved()

        MenuBarExtra {
            MenuBarView(
                controller: controller,
                onOpenDashboard: {
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)
                },
                onOpenHistory: {
                    openWindow(id: HistoryView.windowID)
                    NSApp.activate(ignoringOtherApps: true)
                },
                onTestKillSwitch: {
                    openWindow(id: KillSwitchTestView.windowID)
                    NSApp.activate(ignoringOtherApps: true)
                },
                onOpenVPNSettings: {
                    settingsModel.syncFromController(controller, force: true)
                    settingsModel.selectedTab = .vpn
                    openSettings()
                    DispatchQueue.main.async {
                        NSApp.activate(ignoringOtherApps: true)
                    }
                },
                onOpenSettings: {
                    settingsModel.syncFromController(controller, force: true)
                    openSettings()
                    DispatchQueue.main.async {
                        NSApp.activate(ignoringOtherApps: true)
                    }
                },
                onQuit: { NSApp.terminate(nil) }
            )
        } label: {
            MenuBarExtraLabelView(controller: controller, torrents: controller.torrents)
        }
        .menuBarExtraStyle(.window)

        Settings {
            SettingsView(
                controller: controller,
                model: settingsModel,
                onDismiss: {
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)
                }
            )
            .frame(width: 680, height: 640)
        }
    }
}
