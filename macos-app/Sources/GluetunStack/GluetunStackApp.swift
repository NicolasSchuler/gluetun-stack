import AppKit
import GluetunStackCore
import GluetunStackUI
import SwiftUI

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    weak var controller: AppController?
    var openMainWindow: (() -> Void)?
    private var pendingIncomingURLs: [URL] = []

    func attach(controller: AppController, openMainWindow: @escaping () -> Void) {
        self.controller = controller
        self.openMainWindow = openMainWindow
        controller.torrents.onOpenDashboard = openMainWindow
        if !pendingIncomingURLs.isEmpty {
            let queued = pendingIncomingURLs
            pendingIncomingURLs.removeAll()
            dispatchIncomingURLs(queued, to: controller)
        }
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        guard !urls.isEmpty else { return }
        if let controller {
            dispatchIncomingURLs(urls, to: controller)
        } else {
            pendingIncomingURLs.append(contentsOf: urls)
        }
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
        if !controller.status.state.isActiveOrTransitioning && hasQueuedTorrents {
            let count = controller.torrents.queuedTorrents.count
            let alert = NSAlert()
            alert.messageText = count == 1
                ? "Quit With 1 Queued Torrent?"
                : "Quit With \(count) Queued Torrents?"
            alert.informativeText =
                "Your queued torrents are held safely in memory and have not been added yet because the VPN is stopped. Quitting will discard them."
            alert.addButton(withTitle: "Discard & Quit")
            alert.addButton(withTitle: "Cancel")
            return alert.runModal() == .alertFirstButtonReturn ? .terminateNow : .terminateCancel
        }

        guard controller.status.state.isActiveOrTransitioning else {
            return .terminateNow
        }

        let alert = NSAlert()
        alert.messageText = "Keep VPN Running in Background?"
        var info = "The host safety monitor runs independently of this app and will continue protecting your kill switch if you quit."
        if hasQueuedTorrents {
            let count = controller.torrents.queuedTorrents.count
            info += "\n\nNote: \(count) queued torrent(s) waiting for VPN verification will be discarded if you quit."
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
                guard controller.canMutateStack else {
                    sender.reply(toApplicationShouldTerminate: false)
                    return
                }
                await controller.stopStack()
                let safeToQuit = controller.lastErrorMessage == nil
                    && !controller.status.state.isActiveOrTransitioning
                sender.reply(toApplicationShouldTerminate: safeToQuit)
            }
            return .terminateLater
        default:
            return .terminateCancel
        }
    }
}

private struct MenuBarExtraLabelView: View {
    @ObservedObject var controller: AppController
    @ObservedObject var torrents: TorrentManager

    var body: some View {
        let appearance = StatusAppearance.forStatus(
            controller.status, busy: controller.busyOperation
        )
        let style = controller.menuBarIconStyle
        let image = appearance.makeMenuBarImage(style: style)
        HStack(spacing: 4) {
            Image(nsImage: image)
                .renderingMode(image.isTemplate ? .template : .original)
                .accessibilityLabel(appearance.menuBarAccessibilityLabel)
            if let speed = torrents.menuBarSpeedLabel {
                Text(speed)
                    .font(.system(size: 11, weight: .medium, design: .monospaced))
                    .monospacedDigit()
            }
        }
    }
}

@main
struct GluetunStackApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var controller = AppController()
    @StateObject private var dashboardModel = DashboardViewModel()
    @StateObject private var wizardModel = SetupWizardViewModel()
    @StateObject private var settingsModel = SettingsViewModel()
    @Environment(\.openWindow) private var openWindow

    var body: some Scene {
        WindowGroup("Gluetun Stack", id: "main") {
            Group {
                if controller.environment.isRunningFromDiskImageOrTranslocation {
                    TranslocationAlertView(
                        bundlePath: controller.environment.bundlePath,
                        onQuit: { NSApp.terminate(nil) }
                    )
                } else if controller.shouldShowSetupWizard {
                    SetupWizardView(controller: controller, model: wizardModel)
                } else {
                    DashboardView(controller: controller, viewModel: dashboardModel)
                }
            }
            .onAppear {
                appDelegate.attach(controller: controller) {
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)
                }
                controller.bootstrap()
            }
        }
        .windowResizability(.contentSize)

        MenuBarExtra {
            MenuBarView(
                controller: controller,
                onOpenDashboard: {
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)
                },
                onOpenVPNSettings: {
                    dashboardModel.settingsModel.syncFromController(controller, force: true)
                    dashboardModel.settingsModel.selectedTab = .vpn
                    dashboardModel.showSettingsSheet = true
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)
                },
                onQuit: { NSApp.terminate(nil) }
            )
        } label: {
            MenuBarExtraLabelView(controller: controller, torrents: controller.torrents)
        }
        .menuBarExtraStyle(.window)

        Settings {
            SettingsView(controller: controller, model: settingsModel)
                .frame(width: 660, height: 610)
        }
    }
}
