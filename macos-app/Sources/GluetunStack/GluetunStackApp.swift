import AppKit
import GluetunStackCore
import GluetunStackUI
import SwiftUI

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    weak var controller: AppController?

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let controller, controller.status.state.isActiveOrTransitioning else {
            return .terminateNow
        }

        let alert = NSAlert()
        alert.messageText = "Keep VPN Running in Background?"
        alert.informativeText =
            "The host safety monitor runs independently of this app and will continue protecting your kill switch if you quit."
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
                appDelegate.controller = controller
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
                onQuit: { NSApp.terminate(nil) }
            )
        } label: {
            let appearance = StatusAppearance.forStatus(
                controller.status, busy: controller.busyOperation
            )
            let style = controller.menuBarIconStyle
            let image = appearance.makeMenuBarImage(style: style)
            Image(nsImage: image)
                .renderingMode(image.isTemplate ? .template : .original)
                .accessibilityLabel(appearance.menuBarAccessibilityLabel)
        }
        .menuBarExtraStyle(.window)

        Settings {
            SettingsView(controller: controller, model: settingsModel)
                .frame(width: 660, height: 580)
        }
    }
}
