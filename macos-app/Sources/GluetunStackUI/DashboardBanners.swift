import AppKit
import GluetunStackCore
import SwiftUI

/// Inputs that add or remove a banner, so one implicit animation covers
/// every banner change.
struct DashboardBannerInputs: Equatable {
    let freshness: StatusFreshness
    let alertID: Int?
    let state: StackState
    let busy: Bool
    let diskAlert: String
    let autoStopCountdown: Bool
    let batteryGuard: Bool
    let lastError: String?
    let torrentError: String?
    let notice: String?
    let queuedCount: Int
    let lockActive: Bool
    let versionSkew: Bool
    let pendingRestart: Bool
    let updateVersion: String?
    let showsKeyReminder: Bool
    let meteredChange: MeteredNetworkChange?
    let hasUncontainedKillSwitchFailure: Bool

    @MainActor
    init(controller: AppController, viewModel: DashboardViewModel) {
        let torrents = controller.torrents
        let powerGuard = controller.powerGuard
        let diskGuard = controller.diskGuard
        freshness = controller.statusFreshness
        alertID = controller.unacknowledgedAlert?.id
        state = controller.status.state
        busy = controller.busyOperation != nil
        diskAlert = String(describing: diskGuard.alertState)
        autoStopCountdown = powerGuard.autoStopState.remainingCountdownSeconds != nil
        batteryGuard = powerGuard.sleepBlockedByBatteryGuard
        lastError = controller.lastErrorMessage
        torrentError = torrents.errorMessage
        notice = torrents.noticeMessage
        queuedCount = torrents.queuedTorrents.count
        lockActive = controller.status.lifecycleLock.active
        versionSkew = controller.status.hasVersionSkew
        pendingRestart = controller.pendingRestartToApply
        updateVersion = controller.availableUpdate?.version
        showsKeyReminder = controller.status.wireguardKeyNeedsRenewal && !viewModel.isKeyReminderHidden
        meteredChange = controller.meteredNetwork.change
        hasUncontainedKillSwitchFailure = controller.hasUncontainedKillSwitchFailure
    }
}

/// Everything the Dashboard has to say above the details: safety first, then what
/// went wrong, then what can wait.
struct DashboardBannersView: View {
    var controller: AppController
    var torrents: TorrentManager
    var powerGuard: PowerGuardManager
    var diskGuard: DiskGuardManager
    @Bindable var viewModel: DashboardViewModel
    let openSettings: (SettingsTab?) -> Void
    let onRevealLog: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.openWindow) private var openWindow

    @ViewBuilder
    var body: some View {
        let bannerTransition = Motion.banner(reduceMotion: reduceMotion)

        if let info = StatusLoadAlertPresentation(
            freshness: controller.statusFreshness,
            reason: controller.statusLoadError
        ) {
            NoticeBanner(
                symbol: "exclamationmark.triangle.fill",
                tint: .orange,
                title: info.title,
                message: info.message,
                actions: [
                    NoticeAction(
                        controller.isRetryingStatusRead ? "Checking…" : "Retry",
                        isProminent: true,
                        isDisabled: controller.isRetryingStatusRead
                    ) {
                        Task { await controller.retryStatusRead() }
                    },
                    NoticeAction("Export Diagnostics…", isDisabled: controller.busyOperation != nil) {
                        DiagnosticsExportHelper.presentSavePanel(controller: controller) { url in
                            viewModel.lastExportedDiagnosticsURL = url
                        }
                    },
                ]
            )
            .transition(bannerTransition)
        }

        if controller.hasUncontainedKillSwitchFailure && controller.status.state != .leak {
            let stop = StackCommand.stopEverythingNow(controller)
            NoticeBanner(
                symbol: "exclamationmark.octagon.fill",
                tint: .red,
                title: "Kill Switch Failed — Stop Not Confirmed",
                message: StackStatus.leakStopUnconfirmedExplanation,
                actions: [
                    NoticeAction(stop.title, isProminent: true, isDisabled: !stop.isEnabled) {
                        stop.perform()
                    },
                ]
            )
            .transition(bannerTransition)
        }

        if let alert = controller.unacknowledgedAlert {
            let info = SafetyAlertPresentation(alert: alert)
            NoticeBanner(
                symbol: info.symbolName,
                tint: info.tint,
                title: info.title,
                message: info.message,
                footnote: "Recorded \(info.recordedAt)",
                actions: [
                    NoticeAction("Show History…") { openWindow(id: HistoryView.windowID) },
                    NoticeAction("Export Diagnostics…") {
                        DiagnosticsExportHelper.presentSavePanel(controller: controller) { url in
                            viewModel.lastExportedDiagnosticsURL = url
                        }
                    },
                    // Stopping comes first while the leak isn't contained.
                    NoticeAction("Acknowledge", isProminent: !controller.status.isLeakStopUnconfirmed) {
                        controller.acknowledgeAlert()
                    },
                ]
            )
            .help(alert.message)
            .transition(bannerTransition)
        }

        if controller.status.state == .runningUnmonitored && controller.busyOperation == nil {
            NoticeBanner(
                symbol: "eye.slash.fill",
                tint: .orange,
                title: "Safety Monitor Isn’t Watching",
                message: "The VPN is up, but nothing is checking the tunnel, so a leak wouldn’t stop the stack automatically. Restarting the monitor verifies the tunnel again; qBittorrent stops briefly.",
                actions: [
                    NoticeAction(
                        "Restart Monitor",
                        isProminent: true,
                        isDisabled: !controller.canMutateStack
                    ) {
                        Task { await controller.startStack() }
                    },
                ]
            )
            .transition(bannerTransition)
        }

        switch diskGuard.alertState {
        case let .driveDetachedWhileStopped(volumeName):
            NoticeBanner(
                symbol: "externaldrive.badge.xmark",
                tint: .red,
                title: "External Downloads Drive Disconnected (\(volumeName))",
                message: "Reconnect \(volumeName) before starting the VPN so qBittorrent can mount your downloads folder.",
                actionTitle: "Re-check Drive",
                onAction: { diskGuard.recheckNow() }
            )
            .transition(bannerTransition)
        case let .driveDetachedWhileRunning(volumeName, reconnectedNeedsRestart):
            NoticeBanner(
                symbol: "externaldrive.badge.xmark",
                tint: .red,
                title: reconnectedNeedsRestart
                    ? "Drive Reconnected (\(volumeName)) — Restart VPN Required"
                    : "External Downloads Drive Disconnected (\(volumeName))",
                message: reconnectedNeedsRestart
                    ? "\(volumeName) is mounted again, but the container’s bind mount is stale. Restart VPN to reattach /downloads cleanly, then Recheck affected torrents."
                    : "Active downloads were paused to prevent writes to a detached mount. Reconnect \(volumeName) and restart the VPN to reattach /downloads.",
                actionTitle: reconnectedNeedsRestart ? "Restart VPN" : "Re-check Drive",
                onAction: {
                    if reconnectedNeedsRestart {
                        Task { await controller.restartStack() }
                    } else {
                        diskGuard.recheckNow()
                    }
                }
            )
            .transition(bannerTransition)
        case let .lowDiskPaused(freeBytes, pausedCount):
            NoticeBanner(
                symbol: "internaldrive.trianglebadge.exclamationmark",
                tint: .red,
                title: "Low Disk Space — \(pausedCount) Download\(pausedCount == 1 ? "" : "s") Paused",
                message: "Free space is \(TorrentFormatters.formatBytes(freeBytes)) (pause threshold \(diskGuard.pauseThresholdGB) GB). Free space and click Resume when ready.",
                actionTitle: pausedCount > 0 ? "Resume Paused" : nil,
                onAction: pausedCount > 0 ? {
                    Task { await controller.resumeDiskGuardPausedDownloads() }
                } : nil
            )
            .transition(bannerTransition)
        case let .lowDiskWarning(freeBytes):
            NoticeBanner(
                symbol: "internaldrive.trianglebadge.exclamationmark",
                tint: .orange,
                title: "Low Disk Space Warning",
                message: "Only \(TorrentFormatters.formatBytes(freeBytes)) free on the downloads volume (warning threshold \(diskGuard.warnThresholdGB) GB)."
            )
            .transition(bannerTransition)
        case .healthy:
            EmptyView()
        }

        if let remaining = powerGuard.autoStopState.remainingCountdownSeconds {
            NoticeBanner(
                symbol: "timer",
                tint: .orange,
                title: "Downloads Finished — Stopping VPN in \(remaining)s",
                message: "Allowing final tracker announces before verified VPN teardown.",
                actionTitle: "Cancel",
                onAction: { powerGuard.cancelAutoStop() }
            )
            .transition(bannerTransition)
        }

        MeteredNetworkNotice(controller: controller)
            .transition(bannerTransition)

        if powerGuard.sleepBlockedByBatteryGuard {
            let pct = powerGuard.batterySnapshot.percentage.map { "\($0)%" } ?? "low"
            NoticeBanner(
                symbol: "battery.25",
                tint: .orange,
                title: "Sleep Prevention Paused (Battery Guard)",
                message: "Mac battery is at \(pct) (threshold \(powerGuard.batteryGuardThresholdPercent)%). Idle sleep is allowed until plugged in or above threshold."
            )
            .transition(bannerTransition)
        }

        if let err = controller.lastErrorMessage {
            let info = ActionErrorPresentation(rawMessage: err)
            NoticeBanner(
                symbol: info.symbolName,
                tint: info.tint,
                title: info.title,
                message: info.message,
                actions: [
                    NoticeAction("Show Log") { onRevealLog() },
                    NoticeAction("Dismiss") { controller.lastErrorMessage = nil },
                ]
            )
            .transition(bannerTransition)
        }

        if let torrentErr = torrents.errorMessage {
            NoticeBanner(
                symbol: "exclamationmark.circle.fill",
                tint: .red,
                title: "Torrent Action Failed",
                message: torrentErr,
                actionTitle: "Dismiss",
                onAction: { torrents.errorMessage = nil }
            )
            .transition(bannerTransition)
        }

        if let notice = torrents.noticeMessage {
            NoticeBanner(
                symbol: "checkmark.circle.fill",
                tint: .green,
                title: "Transfers",
                message: notice,
                actionTitle: "Dismiss",
                onAction: { torrents.noticeMessage = nil }
            )
            .transition(bannerTransition)
        }

        if !torrents.queuedTorrents.isEmpty && controller.status.state != .running {
            QueuedTorrentsBannerView(
                items: torrents.queuedTorrents,
                compact: false,
                onRemoveItem: { id in torrents.removeQueuedTorrent(id: id) },
                onClearAll: { torrents.clearQueuedTorrents() }
            )
            .transition(bannerTransition)
        }

        if controller.status.configured.runtimeSaved
            && !controller.status.mayHaveRunningContainers
            && controller.status.runtime.available == false
            && controller.busyOperation == nil {
            let runtimeName = controller.status.runtime.displayName
            let autoStartEnabled = (controller.configSnapshot?.value(for: "AUTO_START_VM") == "1")
                || (controller.status.config.autoStartVm == "1")
            NoticeBanner(
                symbol: "power.circle",
                tint: controller.status.runtime.supportsAutoWake ? StatusPalette.inProgress : .orange,
                title: "\(runtimeName) Is Stopped",
                message: autoStartEnabled
                    ? "Starting the VPN wakes it automatically and verifies the tunnel."
                    : controller.status.runtime.supportsAutoWake
                        ? "Wake VM & Start wakes it for this start. To wake it on every start, turn on Start the Container VM When Needed in Settings → Runtime."
                        : "Start your container runtime, then choose Start VPN."
            )
            .transition(bannerTransition)
        }

        if controller.status.lifecycleLock.active && controller.busyOperation == nil {
            NoticeBanner(
                symbol: "lock.fill",
                tint: StatusPalette.inProgress,
                title: "Another Operation Is Active",
                message: "A Terminal command currently holds the stack lifecycle lock. Controls unlock automatically when it finishes."
            )
            .transition(bannerTransition)
        }

        if controller.status.hasVersionSkew {
            NoticeBanner(
                symbol: "arrow.triangle.2.circlepath",
                tint: .orange,
                title: "Monitor Running Earlier Version",
                message: "The active monitor was started by version \(controller.status.monitorCodeVersion ?? "unknown") (installed: \(controller.status.codeVersion)). Restart the VPN to align them.",
                actions: [
                    NoticeAction("Restart VPN", isDisabled: !controller.canMutateStack) {
                        Task { await controller.restartStack() }
                    },
                ]
            )
            .transition(bannerTransition)
        }

        if controller.pendingRestartToApply && controller.status.state.isActiveOrTransitioning {
            NoticeBanner(
                symbol: "arrow.triangle.2.circlepath",
                tint: StatusPalette.inProgress,
                title: "Settings Saved — Restart VPN to Apply",
                message: "Your updated mode, countries, timezone, or monitor settings will apply on the next verified start.",
                actionTitle: "Restart VPN",
                onAction: {
                    Task { await controller.restartStack() }
                }
            )
            .transition(bannerTransition)
        }

        if controller.status.wireguardKeyNeedsRenewal && !viewModel.isKeyReminderHidden,
           let age = controller.status.wireguardKeyAgeDays {
            NoticeBanner(
                symbol: "key.fill",
                tint: .orange,
                title: age >= 365 ? "WireGuard Key Has Probably Expired" : "WireGuard Key Expires Soon",
                message: "It is \(age) days old, and Proton configurations last a year. Extend yours at account.protonvpn.com, or download a new one, stop the VPN and choose it in Settings → Security.",
                actions: [
                    NoticeAction("Open Proton Account") {
                        if let url = URL(string: "https://account.protonvpn.com") {
                            NSWorkspace.shared.open(url)
                        }
                    },
                    NoticeAction("Security Settings…") { openSettings(.security) },
                    NoticeAction("Later") { viewModel.isKeyReminderHidden = true },
                ]
            )
            .transition(bannerTransition)
        }

        // An update notice never competes with a safety alert.
        if let update = controller.availableUpdate,
           controller.unacknowledgedAlert == nil,
           controller.status.state != .leak {
            NoticeBanner(
                symbol: "arrow.down.circle.fill",
                tint: StatusPalette.inProgress,
                title: "Gluetun Stack \(update.version) Is Available",
                message: "Before replacing the app, stop the VPN and quit Gluetun Stack first.",
                actionTitle: "View Release",
                onAction: { NSWorkspace.shared.open(update.releaseURL) }
            )
            .transition(bannerTransition)
        }
    }
}
