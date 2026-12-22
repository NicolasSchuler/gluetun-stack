import Foundation
import GluetunStackCore
@testable import GluetunStackUI
import Observation
import SwiftUI
import Testing

/// While transfers run, qBittorrent is polled every two seconds. Only the views that
/// show what a poll changed may be redrawn.
@MainActor
@Suite("Redraws per transfer poll")
struct RedrawScopeTests {
    private final class Flag: @unchecked Sendable {
        var isSet = false
    }

    private let controller = AppController.makePreview(
        initialStatus: StackStatus(
            state: .running,
            configured: ConfiguredFlags(env: true, wireguardKey: true, runtimeSaved: true, qbtPasswordSet: true),
            monitor: MonitorInfo(running: true, ready: true)
        )
    )

    private func poll(speed: Int64, progress: Double) {
        controller.torrents.applyPreviewFixture(
            torrents: [
                TorrentItem(hash: "a", name: "debian.iso", size: 1_000, progress: progress, state: .downloading),
                TorrentItem(hash: "b", name: "ubuntu.iso", size: 1_000, progress: 1, state: .uploading),
            ],
            transferInfo: GlobalTransferInfo(dlInfoSpeed: speed, queueing: true)
        )
    }

    private func isInvalidated(by change: () -> Void, _ body: () -> Void) -> Bool {
        let flag = Flag()
        withObservationTracking(body) { flag.isSet = true }
        change()
        return flag.isSet
    }

    @Test("Moving speeds and progress leave the window, the banners and the details alone")
    func pollsDoNotRedrawTheDashboard() {
        poll(speed: 1_000_000, progress: 0.1)
        let viewModel = DashboardViewModel()
        let torrents = controller.torrents
        let views: [(String, () -> Void)] = [
            ("window", { _ = DashboardView(controller: controller, viewModel: viewModel).body }),
            ("banners", {
                _ = DashboardBannersView(
                    controller: controller, torrents: torrents, powerGuard: controller.powerGuard,
                    diskGuard: controller.diskGuard, viewModel: viewModel, openSettings: { _ in }, onRevealLog: {}
                ).body
            }),
            ("details", {
                _ = DashboardDetailsSection(controller: controller, viewModel: viewModel, openSettings: { _ in }).body
            }),
            ("transfers card", {
                _ = DashboardTransfersSection(
                    controller: controller, torrents: torrents, powerGuard: controller.powerGuard,
                    diskGuard: controller.diskGuard, viewModel: viewModel, hidesSparkline: false,
                    openSettings: { _ in }
                ).body
            }),
        ]
        // The speeds themselves have to be noticed, or the checks below prove nothing.
        #expect(isInvalidated(by: { poll(speed: 1_500_000, progress: 0.1) }) { _ = torrents.transferInfo })
        for (index, view) in views.enumerated() {
            let invalidated = isInvalidated(
                by: { poll(speed: 2_000_000 + Int64(index), progress: 0.2 + Double(index) / 10) },
                view.1
            )
            #expect(!invalidated, "The \(view.0) redraws with every poll")
        }
    }

    @Test("A list served from the cache still learns about changes")
    func cachedListStaysObserved() {
        poll(speed: 1, progress: 0.1)
        let torrents = controller.torrents
        _ = torrents.filteredTorrents(filter: .all)
        let changes: [(String, () -> Void)] = [
            ("poll", { poll(speed: 1, progress: 0.5) }),
            ("search", { torrents.searchQuery = "deb" }),
            ("sort", { torrents.chooseSortOption(.name) }),
        ]
        for change in changes {
            _ = torrents.filteredTorrents(filter: .all)
            #expect(isInvalidated(by: change.1) { _ = torrents.filteredTorrents(filter: .all) }, "\(change.0)")
        }
    }
}
