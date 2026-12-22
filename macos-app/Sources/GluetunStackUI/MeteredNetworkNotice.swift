import GluetunStackCore
import SwiftUI

/// What the metered-connection action changed, and the button that undoes it.
struct MeteredNetworkNoticeText: Equatable {
    let title: String
    let message: String
    let undoTitle: String

    init(change: MeteredNetworkChange, isMetered: Bool) {
        let place = isMetered ? "Metered Connection" : "Back on a Normal Connection"
        let reason = isMetered
            ? "Your Mac is on a hotspot or a network in Low Data Mode."
            : "Nothing resumes on its own."
        let still = isMetered ? "" : "Still "
        switch change {
        case .turnedOnTurtleMode:
            title = "\(place) — Turtle Mode Is \(still)On"
            message = "\(reason) Transfers use the slower Turtle Mode limits until you turn it off."
            undoTitle = "Turn Off Turtle Mode"
        case let .pausedTransfers(hashes):
            title = "\(place) — Transfers Are \(still)Paused"
            message = "\(reason) \(hashes.count) transfer\(hashes.count == 1 ? "" : "s") will wait until you resume."
            undoTitle = "Resume"
        case .stoppedVPN:
            title = "\(place) — VPN Is \(still)Stopped"
            message = "\(reason) Start the VPN again whenever you like."
            undoTitle = "Start VPN"
        }
    }
}

struct MeteredNetworkNotice: View {
    var controller: AppController

    var body: some View {
        if let change = controller.meteredNetwork.change {
            let text = MeteredNetworkNoticeText(change: change, isMetered: controller.meteredNetwork.isMetered)
            NoticeBanner(
                symbol: "antenna.radiowaves.left.and.right",
                tint: controller.meteredNetwork.isMetered ? .orange : StatusPalette.inProgress,
                title: text.title,
                message: text.message,
                actions: [
                    NoticeAction(text.undoTitle, isDisabled: !canUndo(change)) {
                        Task { await controller.undoMeteredNetworkChange() }
                    },
                    NoticeAction("Dismiss") { controller.meteredNetwork.dismissChange() },
                ]
            )
        }
    }

    private func canUndo(_ change: MeteredNetworkChange) -> Bool {
        change == .stoppedVPN
            ? controller.canStartStack
            : controller.status.isVerifiedForTorrents && controller.torrents.authState == .authenticated
    }
}
