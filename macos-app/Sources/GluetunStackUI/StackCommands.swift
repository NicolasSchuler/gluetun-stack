import GluetunStackCore

/// A command offered outside the windows: in the "VPN & Transfers" menu and the
/// Dock menu. Both build it from here, so a title and its enabled state never differ.
@MainActor
public struct StackCommand {
    public let title: String
    public let isEnabled: Bool
    public let perform: () -> Void

    /// Starts or stops the VPN, whichever applies. Disabled while the state is
    /// unknown, during setup, and while another operation runs.
    public static func toggleVPN(_ controller: AppController) -> StackCommand {
        if controller.status.isLeakStopUnconfirmed {
            return stopEverythingNow(controller)
        }
        if controller.status.state.isActiveOrTransitioning {
            return StackCommand(title: "Stop VPN", isEnabled: controller.canMutateStack) {
                Task { await controller.stopStack() }
            }
        }
        let plan = VPNStartPlan(
            runtime: controller.status.runtime,
            queuedTorrentCount: controller.torrents.queuedTorrents.count
        )
        return StackCommand(
            title: "Start VPN",
            isEnabled: controller.canStartStack
                && !controller.shouldShowSetupWizard
                && !controller.diskGuard.isDriveDetachedWhileStopped
        ) {
            Task { await controller.startStack(autoStartVM: plan.wakesVM) }
        }
    }

    /// The only primary action while a leaked stack may still be running. It skips
    /// qBittorrent's grace period.
    public static func stopEverythingNow(_ controller: AppController) -> StackCommand {
        StackCommand(title: "Stop Everything Now", isEnabled: controller.canStopStack) {
            Task { await controller.stopStack(timeoutSeconds: 0) }
        }
    }

    public static func verifyConnection(_ controller: AppController) -> StackCommand {
        StackCommand(
            title: "Verify Connection",
            isEnabled: controller.busyOperation == nil && controller.status.state.isActiveOrTransitioning
        ) {
            Task { await controller.checkConnection() }
        }
    }

    /// Opens the test window, where the test itself is started.
    public static func testKillSwitch(
        _ controller: AppController, openWindow: @escaping () -> Void
    ) -> StackCommand {
        StackCommand(
            title: "Test Kill Switch…",
            isEnabled: controller.status.state.isActiveOrTransitioning,
            perform: openWindow
        )
    }

    public static func rotateExitIP(_ controller: AppController) -> StackCommand {
        StackCommand(
            title: "Rotate Exit IP",
            isEnabled: controller.canMutateStack && controller.status.state.isActiveOrTransitioning
        ) {
            Task { _ = await controller.reconnectStack(detail: "Rotating exit IP…") }
        }
    }

    public static func openWebUI(_ controller: AppController) -> StackCommand {
        StackCommand(
            title: "Open qBittorrent Web UI",
            isEnabled: controller.status.profile == .full && controller.status.state == .running
        ) {
            controller.openWebUI()
        }
    }
}
