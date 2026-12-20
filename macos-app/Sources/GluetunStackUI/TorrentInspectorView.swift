import AppKit
import GluetunStackCore
import Observation
import SwiftUI
import UniformTypeIdentifiers

public enum TorrentInspectorTab: String, CaseIterable, Identifiable, Sendable {
    case general
    case files
    case trackers
    case swarm

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .general: return "General"
        case .files: return "Files"
        case .trackers: return "Trackers"
        case .swarm: return "Swarm"
        }
    }
}

private enum SeedingTimePreset: Int, CaseIterable, Identifiable {
    case global = -2
    case unlimited = -1
    case hours24 = 1_440
    case hours72 = 4_320
    case days7 = 10_080
    case days14 = 20_160
    case days30 = 43_200
    case custom = -999

    var id: Int { rawValue }

    var title: String {
        switch self {
        case .global: return "Use Global"
        case .unlimited: return "Unlimited"
        case .hours24: return "24 hours"
        case .hours72: return "72 hours (3d)"
        case .days7: return "7 days"
        case .days14: return "14 days"
        case .days30: return "30 days"
        case .custom: return "Custom (min)…"
        }
    }

    static func fromMinutes(_ value: Int) -> SeedingTimePreset {
        if let exact = Self.allCases.first(where: { $0 != .custom && $0.rawValue == value }) {
            return exact
        }
        return .custom
    }
}

private enum RatioLimitMode: String, CaseIterable, Identifiable {
    case global
    case unlimited
    case custom

    var id: String { rawValue }

    var title: String {
        switch self {
        case .global: return "Use Global"
        case .unlimited: return "Unlimited"
        case .custom: return "Custom"
        }
    }
}

// MARK: - Standalone Inspector Host (Single, Multi-Selection, or Empty)

public struct TorrentInspectorContentView: View {
    var torrents: TorrentManager
    public let trackerMode: TrackerMode
    public let showCountryFlags: Bool
    public let initialTab: TorrentInspectorTab
    public let initialFiles: [TorrentFileItem]?
    public let initialTrackers: [TorrentTrackerItem]?
    public let initialPeers: [TorrentPeerItem]?
    public let onClose: () -> Void

    public init(
        torrents: TorrentManager,
        trackerMode: TrackerMode = .publicTrackers,
        showCountryFlags: Bool = true,
        initialTab: TorrentInspectorTab = .general,
        initialFiles: [TorrentFileItem]? = nil,
        initialTrackers: [TorrentTrackerItem]? = nil,
        initialPeers: [TorrentPeerItem]? = nil,
        onClose: @escaping () -> Void
    ) {
        self.torrents = torrents
        self.trackerMode = trackerMode
        self.showCountryFlags = showCountryFlags
        self.initialTab = initialTab
        self.initialFiles = initialFiles
        self.initialTrackers = initialTrackers
        self.initialPeers = initialPeers
        self.onClose = onClose
    }

    public var body: some View {
        let selected = torrents.selectedTorrents
        if selected.count == 1, let single = selected.first {
            SingleTorrentInspectorView(
                item: single,
                torrents: torrents,
                trackerMode: trackerMode,
                showCountryFlags: showCountryFlags,
                initialTab: initialTab,
                initialFiles: initialFiles,
                initialTrackers: initialTrackers,
                initialPeers: initialPeers,
                onClose: onClose
            )
            .id(single.hash)
        } else if selected.count > 1 {
            MultiTorrentInspectorView(
                items: selected,
                torrents: torrents,
                trackerMode: trackerMode,
                onClose: onClose
            )
        } else {
            VStack(spacing: 12) {
                HStack {
                    Text("Inspector")
                        .font(.headline)
                    Spacer()
                    Button(action: onClose) {
                        Image(systemName: "xmark")
                            .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(.borderless)
                    .help("Close Inspector")
                }
                .padding(.horizontal, 14)
                .padding(.top, 12)
                Divider()
                Spacer()
                ContentUnavailableView(
                    "No Torrent Selected",
                    systemImage: "sidebar.right",
                    description: Text("Select one or more transfers to inspect limits, files, trackers, or peers.")
                )
                Spacer()
            }
        }
    }
}

// MARK: - Single-Torrent 4-Tab Inspector

@MainActor
@Observable
private final class SingleInspectorModel {
    var selectedTab: TorrentInspectorTab
    var downloadLimitKiB: String
    var uploadLimitKiB: String
    var seqDl: Bool
    var firstLastPrio: Bool
    var forceStart: Bool

    var ratioMode: RatioLimitMode
    var customRatioText: String
    var seedTimePreset: SeedingTimePreset
    var customSeedMinutes: String
    var inactivePreset: SeedingTimePreset
    var customInactiveMinutes: String
    var shareAction: ShareLimitAction
    var shareMode: ShareLimitsMode
    var showDestructiveShareConfirm: Bool = false

    var files: [TorrentFileItem]
    var loadingFiles: Bool
    var trackers: [TorrentTrackerItem]
    var loadingTrackers: Bool
    var showAddTrackers: Bool = false
    var newTrackersText: String = ""
    var peers: [TorrentPeerItem]
    var loadingPeers: Bool
    @ObservationIgnored var peerReducer = TorrentPeersSyncReducer()

    var statusBanner: String?
    var isWindowVisible: Bool = true

    init(
        item: TorrentItem,
        initialTab: TorrentInspectorTab,
        initialFiles: [TorrentFileItem]?,
        initialTrackers: [TorrentTrackerItem]?,
        initialPeers: [TorrentPeerItem]?
    ) {
        self.selectedTab = initialTab
        self.downloadLimitKiB = String(item.dlLimit / 1_024)
        self.uploadLimitKiB = String(item.upLimit / 1_024)
        self.seqDl = item.seqDl
        self.firstLastPrio = item.firstLastPiecePrio
        self.forceStart = item.forceStart

        if item.ratioLimit == -2 {
            self.ratioMode = .global
            self.customRatioText = "2.0"
        } else if item.ratioLimit < 0 {
            self.ratioMode = .unlimited
            self.customRatioText = "2.0"
        } else {
            self.ratioMode = .custom
            self.customRatioText = String(format: "%.2f", item.ratioLimit)
        }

        let seedP = SeedingTimePreset.fromMinutes(item.seedingTimeLimit)
        self.seedTimePreset = seedP
        self.customSeedMinutes = item.seedingTimeLimit >= 0 ? String(item.seedingTimeLimit) : "1440"

        let inactP = SeedingTimePreset.fromMinutes(item.inactiveSeedingTimeLimit)
        self.inactivePreset = inactP
        self.customInactiveMinutes = item.inactiveSeedingTimeLimit >= 0 ? String(item.inactiveSeedingTimeLimit) : "1440"

        self.shareAction = item.effectiveShareLimitAction
        self.shareMode = item.effectiveShareLimitsMode

        self.files = initialFiles ?? []
        self.loadingFiles = initialFiles == nil
        self.trackers = initialTrackers ?? []
        self.loadingTrackers = initialTrackers == nil
        self.peers = initialPeers ?? []
        self.loadingPeers = initialPeers == nil
    }

    func resolvedRatioLimit() -> Double {
        switch ratioMode {
        case .global: return -2
        case .unlimited: return -1
        case .custom:
            return max(Double(customRatioText.trimmingCharacters(in: .whitespaces)) ?? 2.0, 0)
        }
    }

    func resolvedSeedMinutes() -> Int {
        if seedTimePreset == .custom {
            return max(Int(customSeedMinutes.trimmingCharacters(in: .whitespaces)) ?? 1_440, 0)
        }
        return seedTimePreset.rawValue
    }

    func resolvedInactiveMinutes() -> Int {
        if inactivePreset == .custom {
            return max(Int(customInactiveMinutes.trimmingCharacters(in: .whitespaces)) ?? 1_440, 0)
        }
        return inactivePreset.rawValue
    }
}

private struct SingleTorrentInspectorView: View {
    let item: TorrentItem
    var torrents: TorrentManager
    let trackerMode: TrackerMode
    let showCountryFlags: Bool
    let initialFiles: [TorrentFileItem]?
    let initialTrackers: [TorrentTrackerItem]?
    let initialPeers: [TorrentPeerItem]?
    let onClose: () -> Void

    @State private var model: SingleInspectorModel

    init(
        item: TorrentItem,
        torrents: TorrentManager,
        trackerMode: TrackerMode,
        showCountryFlags: Bool,
        initialTab: TorrentInspectorTab,
        initialFiles: [TorrentFileItem]?,
        initialTrackers: [TorrentTrackerItem]?,
        initialPeers: [TorrentPeerItem]?,
        onClose: @escaping () -> Void
    ) {
        self.item = item
        self.torrents = torrents
        self.trackerMode = trackerMode
        self.showCountryFlags = showCountryFlags
        self.initialFiles = initialFiles
        self.initialTrackers = initialTrackers
        self.initialPeers = initialPeers
        self.onClose = onClose
        _model = State(
            initialValue: SingleInspectorModel(
                item: item,
                initialTab: initialTab,
                initialFiles: initialFiles,
                initialTrackers: initialTrackers,
                initialPeers: initialPeers
            )
        )
    }

    private var isPrivateContext: Bool {
        item.isPrivate == true || trackerMode == .privateTrackers
    }

    private var hasHitAndRunRisk: Bool {
        guard isPrivateContext else { return false }
        let ratio = model.resolvedRatioLimit()
        let seedMins = model.resolvedSeedMinutes()
        return model.shareAction.isDestructive
            || (ratio >= 0 && ratio < 1.0)
            || (seedMins >= 0 && seedMins < 1_440)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Header
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 5) {
                            Text(item.name)
                                .font(.callout.weight(.semibold))
                                .lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                            if item.isPrivate == true {
                                Image(systemName: "lock.fill")
                                    .font(.caption2)
                                    .foregroundStyle(.indigo)
                                    .help("Private torrent")
                            }
                        }
                        Text(
                            "\(TorrentFormatters.formatBytes(item.downloadedBytes)) / \(TorrentFormatters.formatBytes(item.effectiveTotalBytes)) · \(TorrentFormatters.formatPercent(item.progress)) · \(item.state.displayLabel)"
                        )
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(item.state.isError ? .red : .secondary)
                    }
                    Spacer(minLength: 4)
                    Button(action: onClose) {
                        Image(systemName: "xmark")
                            .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(.borderless)
                    .help("Close Inspector")
                }

                if let err = item.error, !err.isEmpty {
                    Text(err)
                        .font(.caption2)
                        .foregroundStyle(.red)
                        .lineLimit(2)
                }

                Picker("", selection: $model.selectedTab) {
                    ForEach(TorrentInspectorTab.allCases) { tab in
                        Text(tab.title).tag(tab)
                    }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .controlSize(.small)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(Color(nsColor: .controlBackgroundColor))

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let banner = model.statusBanner {
                        Text(banner)
                            .font(.caption)
                            .foregroundStyle(.green)
                    }
                    switch model.selectedTab {
                    case .general:
                        generalTabContent
                    case .files:
                        filesTabContent
                    case .trackers:
                        trackersTabContent
                    case .swarm:
                        swarmTabContent
                    }
                }
                .padding(14)
            }
        }
        .confirmationDialog(
            "Delete Files When Share Limit Is Reached?",
            isPresented: $model.showDestructiveShareConfirm,
            titleVisibility: .visible
        ) {
            Button("Apply (Delete Files on Limit)", role: .destructive) {
                applyShareLimitsNow()
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Choosing 'Remove Torrent & Delete Files' will permanently erase downloaded data from disk once this torrent reaches its share limit.")
        }
        .background(
            WindowVisibilityObserverView { visible in
                model.isWindowVisible = visible
            }
            .frame(width: 0, height: 0)
        )
        .task(id: "\(item.hash)-files-\(model.selectedTab == .files)") {
            guard model.selectedTab == .files, initialFiles == nil else { return }
            model.loadingFiles = true
            let fetched = await torrents.fetchFiles(hash: item.hash)
            if model.files != fetched { model.files = fetched }
            model.loadingFiles = false
        }
        .task(id: "\(item.hash)-trackers-\(model.selectedTab == .trackers)-\(model.isWindowVisible)") {
            guard model.selectedTab == .trackers, initialTrackers == nil, model.isWindowVisible else { return }
            model.loadingTrackers = model.trackers.isEmpty
            let initial = await torrents.fetchTrackers(hash: item.hash)
            if model.trackers != initial { model.trackers = initial }
            model.loadingTrackers = false
            while !Task.isCancelled && model.isWindowVisible {
                try? await Task.sleep(nanoseconds: 4_000_000_000)
                guard !Task.isCancelled, model.isWindowVisible else { break }
                let updated = await torrents.fetchTrackers(hash: item.hash)
                if model.trackers != updated { model.trackers = updated }
            }
        }
        .task(id: "\(item.hash)-swarm-\(model.selectedTab == .swarm)-\(model.isWindowVisible)") {
            guard model.selectedTab == .swarm, initialPeers == nil, model.isWindowVisible else { return }
            model.peerReducer.reset()
            model.loadingPeers = model.peers.isEmpty
            if let resp = await torrents.syncTorrentPeers(hash: item.hash, rid: 0) {
                let updated = model.peerReducer.apply(resp)
                if model.peers != updated { model.peers = updated }
            }
            model.loadingPeers = false
            while !Task.isCancelled && model.isWindowVisible {
                try? await Task.sleep(nanoseconds: 3_000_000_000)
                guard !Task.isCancelled, model.isWindowVisible else { break }
                if let resp = await torrents.syncTorrentPeers(hash: item.hash, rid: model.peerReducer.rid) {
                    let updated = model.peerReducer.apply(resp)
                    if model.peers != updated { model.peers = updated }
                }
            }
        }
    }

    // MARK: - Tab 1: General

    private var generalTabContent: some View {
        VStack(alignment: .leading, spacing: 14) {
            // Quick Stats Grid
            VStack(alignment: .leading, spacing: 4) {
                inspectorSectionHeader("SWARM & PROGRESS")
                HStack {
                    statPair("Seeds", "\(item.numSeeds) (\(item.numComplete))")
                    Spacer()
                    statPair("Peers", "\(item.numLeechs) (\(item.numIncomplete))")
                    Spacer()
                    statPair("Ratio", TorrentFormatters.formatRatio(item.ratio))
                }
                HStack {
                    statPair("Seeded", TorrentFormatters.formatDurationSeconds(item.seedingTime))
                    Spacer()
                    let avail = item.availability >= 0 ? String(format: "%.2f", item.availability) : "—"
                    statPair("Availability", avail)
                    Spacer()
                    statPair("Queue", item.priority > 0 ? "#\(item.priority)" : "—")
                }
            }

            Divider()

            // Speed Limits
            VStack(alignment: .leading, spacing: 6) {
                inspectorSectionHeader("SPEED LIMITS (0 = UNLIMITED)")
                HStack(spacing: 8) {
                    Text("Down")
                        .font(.caption)
                        .frame(width: 40, alignment: .leading)
                    TextField("0", text: $model.downloadLimitKiB)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 72)
                        .monospacedDigit()
                    Text("KiB/s")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                    Spacer()
                }
                HStack(spacing: 8) {
                    Text("Up")
                        .font(.caption)
                        .frame(width: 40, alignment: .leading)
                    TextField("0", text: $model.uploadLimitKiB)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 72)
                        .monospacedDigit()
                    Text("KiB/s")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("Apply") {
                        let dl = Int(model.downloadLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
                        let ul = Int(model.uploadLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
                        Task {
                            if await torrents.setSpeedLimits(
                                hashes: [item.hash],
                                downloadKiBps: max(dl, 0),
                                uploadKiBps: max(ul, 0)
                            ) {
                                model.statusBanner = "Speed limits updated."
                            }
                        }
                    }
                    .controlSize(.small)
                }
            }

            Divider()

            // Share Limits (Seeding Governance)
            VStack(alignment: .leading, spacing: 7) {
                inspectorSectionHeader("SHARE LIMITS (SEEDING GOVERNANCE)")

                HStack(spacing: 6) {
                    Text("Ratio")
                        .font(.caption)
                        .frame(width: 56, alignment: .leading)
                    Picker("", selection: $model.ratioMode) {
                        ForEach(RatioLimitMode.allCases) { m in
                            Text(m.title).tag(m)
                        }
                    }
                    .labelsHidden()
                    .controlSize(.small)
                    if model.ratioMode == .custom {
                        TextField("2.0", text: $model.customRatioText)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 56)
                            .controlSize(.small)
                            .monospacedDigit()
                    }
                }

                HStack(spacing: 6) {
                    Text("Seed time")
                        .font(.caption)
                        .frame(width: 56, alignment: .leading)
                    Picker("", selection: $model.seedTimePreset) {
                        ForEach(SeedingTimePreset.allCases) { p in
                            Text(p.title).tag(p)
                        }
                    }
                    .labelsHidden()
                    .controlSize(.small)
                    if model.seedTimePreset == .custom {
                        TextField("1440", text: $model.customSeedMinutes)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 60)
                            .controlSize(.small)
                            .monospacedDigit()
                    }
                }

                HStack(spacing: 6) {
                    Text("Inactive")
                        .font(.caption)
                        .frame(width: 56, alignment: .leading)
                    Picker("", selection: $model.inactivePreset) {
                        ForEach(SeedingTimePreset.allCases) { p in
                            Text(p.title).tag(p)
                        }
                    }
                    .labelsHidden()
                    .controlSize(.small)
                    if model.inactivePreset == .custom {
                        TextField("1440", text: $model.customInactiveMinutes)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 60)
                            .controlSize(.small)
                            .monospacedDigit()
                    }
                }

                HStack(spacing: 6) {
                    Text("Action")
                        .font(.caption)
                        .frame(width: 56, alignment: .leading)
                    Picker("", selection: $model.shareAction) {
                        ForEach(ShareLimitAction.allCases) { act in
                            Text(act.title).tag(act)
                        }
                    }
                    .labelsHidden()
                    .controlSize(.small)
                }

                HStack(spacing: 6) {
                    Text("Match")
                        .font(.caption)
                        .frame(width: 56, alignment: .leading)
                    Picker("", selection: $model.shareMode) {
                        ForEach(ShareLimitsMode.allCases) { mode in
                            Text(mode.title).tag(mode)
                        }
                    }
                    .labelsHidden()
                    .controlSize(.small)
                }

                if hasHitAndRunRisk {
                    Label(
                        "Private-tracker reminder: low seed time/ratio or deleting files can trigger Hit-and-Run penalties.",
                        systemImage: "exclamationmark.triangle.fill"
                    )
                    .font(.caption2)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
                }

                HStack {
                    Spacer()
                    Button("Apply Share Limits") {
                        if model.shareAction.isDestructive {
                            model.showDestructiveShareConfirm = true
                        } else {
                            applyShareLimitsNow()
                        }
                    }
                    .controlSize(.small)
                }
            }

            Divider()

            // Download Order & Queue
            VStack(alignment: .leading, spacing: 6) {
                inspectorSectionHeader("DOWNLOAD ORDER & QUEUE")
                Toggle(
                    "Sequential download",
                    isOn: Binding(
                        get: { model.seqDl },
                        set: { newVal in
                            model.seqDl = newVal
                            Task {
                                if !(await torrents.toggleSequentialDownload(hashes: [item.hash])) {
                                    model.seqDl = !newVal
                                }
                            }
                        }
                    )
                )
                .controlSize(.small)

                Toggle(
                    "Prioritize first & last pieces",
                    isOn: Binding(
                        get: { model.firstLastPrio },
                        set: { newVal in
                            model.firstLastPrio = newVal
                            Task {
                                if !(await torrents.toggleFirstLastPiecePrio(hashes: [item.hash])) {
                                    model.firstLastPrio = !newVal
                                }
                            }
                        }
                    )
                )
                .controlSize(.small)

                Toggle(
                    "Force start (bypass queue)",
                    isOn: Binding(
                        get: { model.forceStart },
                        set: { newVal in
                            model.forceStart = newVal
                            Task {
                                if !(await torrents.setForceStart(hashes: [item.hash], enabled: newVal)) {
                                    model.forceStart = !newVal
                                }
                            }
                        }
                    )
                )
                .controlSize(.small)

                HStack(spacing: 6) {
                    Text("Queue")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    queueButton("Top", symbol: "arrow.up.to.line", action: .top)
                    queueButton("Up", symbol: "arrow.up", action: .increase)
                    queueButton("Down", symbol: "arrow.down", action: .decrease)
                    queueButton("Bottom", symbol: "arrow.down.to.line", action: .bottom)
                }
                if !torrents.transferInfo.queueing {
                    Text("Enable torrent queueing in Settings → Transfers to reorder queue priority.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }

            Divider()

            // Repair & Export Actions
            VStack(alignment: .leading, spacing: 6) {
                inspectorSectionHeader("REPAIR & UTILITIES")
                HStack(spacing: 6) {
                    Button {
                        Task {
                            if await torrents.reannounce(hashes: [item.hash]) {
                                model.statusBanner = "Tracker reannounce sent."
                            }
                        }
                    } label: {
                        Label("Reannounce", systemImage: "antenna.radiowaves.left.and.right")
                            .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)

                    Button {
                        Task {
                            if await torrents.recheck(hashes: [item.hash]) {
                                model.statusBanner = "Force recheck started."
                            }
                        }
                    } label: {
                        Label("Recheck", systemImage: "checkmark.arrow.trianglehead.counterclockwise")
                            .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                }

                HStack(spacing: 6) {
                    Button {
                        if torrents.copyMagnetLink(item: item) {
                            model.statusBanner = item.isPrivate == true
                                ? "Magnet copied (contains private tracker info)."
                                : "Magnet link copied."
                        }
                    } label: {
                        Label("Copy Magnet", systemImage: "link")
                            .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                    .disabled((item.magnetUri ?? "").isEmpty)

                    Button {
                        exportTorrentWithSavePanel()
                    } label: {
                        Label("Export .torrent…", systemImage: "square.and.arrow.up")
                            .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                }

                HStack(spacing: 6) {
                    Button {
                        torrents.revealInFinder(item: item)
                    } label: {
                        Label("Reveal", systemImage: "folder")
                            .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)

                    if item.isCompleted {
                        Button {
                            torrents.playTorrent(item: item)
                        } label: {
                            Label("Play", systemImage: "play.rectangle")
                                .frame(maxWidth: .infinity)
                        }
                        .controlSize(.small)
                    }

                    Button(role: .destructive) {
                        torrents.removeConfirmationTargets = [item]
                    } label: {
                        Label("Remove…", systemImage: "trash")
                            .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                }
            }
        }
    }

    private func queueButton(_ helpText: String, symbol: String, action: QueuePriorityAction) -> some View {
        Button {
            Task { _ = await torrents.setQueuePriority(hashes: [item.hash], action: action) }
        } label: {
            Image(systemName: symbol)
                .font(.caption2)
        }
        .buttonStyle(.bordered)
        .controlSize(.mini)
        .disabled(!torrents.transferInfo.queueing)
        .help(helpText)
    }

    private func applyShareLimitsNow() {
        Task {
            if await torrents.setShareLimits(
                hashes: [item.hash],
                ratioLimit: model.resolvedRatioLimit(),
                seedingTimeLimit: model.resolvedSeedMinutes(),
                inactiveSeedingTimeLimit: model.resolvedInactiveMinutes(),
                action: model.shareAction,
                mode: model.shareMode
            ) {
                model.statusBanner = "Share limits updated."
            }
        }
    }

    private func exportTorrentWithSavePanel() {
        TorrentExportCoordinator.exportTorrentWithSavePanel(item: item, torrents: torrents) {
            model.statusBanner = "Exported .torrent."
        }
    }

    // MARK: - Tab 2: Files

    private var filesTabContent: some View {
        let selectedCount = model.files.filter(\.isSelected).count
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Files (\(selectedCount) of \(model.files.count))")
                    .font(.caption.weight(.semibold))
                Spacer()
                Button("All") {
                    let ids = model.files.map(\.index)
                    guard !ids.isEmpty else { return }
                    Task {
                        if await torrents.setFilePriority(hash: item.hash, fileIds: ids, priority: 1) {
                            model.files = await torrents.fetchFiles(hash: item.hash)
                        }
                    }
                }
                .buttonStyle(.link)
                .font(.caption)
                .disabled(model.files.isEmpty)
                Text("·").font(.caption).foregroundStyle(.secondary)
                Button("None") {
                    let ids = model.files.map(\.index)
                    guard !ids.isEmpty else { return }
                    Task {
                        if await torrents.setFilePriority(hash: item.hash, fileIds: ids, priority: 0) {
                            model.files = await torrents.fetchFiles(hash: item.hash)
                        }
                    }
                }
                .buttonStyle(.link)
                .font(.caption)
                .disabled(model.files.isEmpty)
            }

            if model.loadingFiles {
                HStack {
                    Spacer()
                    ProgressView().controlSize(.small)
                    Text("Loading files…").font(.caption).foregroundStyle(.secondary)
                    Spacer()
                }
                .padding(.vertical, 20)
            } else if model.files.isEmpty {
                Text("No file metadata available yet (waiting for peers/metadata).")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                LazyVStack(spacing: 0) {
                    ForEach(Array(model.files.enumerated()), id: \.element.id) { idx, file in
                        if idx > 0 { Divider() }
                        HStack(spacing: 6) {
                            Toggle(
                                isOn: Binding(
                                    get: { file.isSelected },
                                    set: { checked in
                                        Task {
                                            if await torrents.setFilePriority(
                                                hash: item.hash,
                                                fileIds: [file.index],
                                                priority: checked ? 1 : 0
                                            ) {
                                                model.files = await torrents.fetchFiles(hash: item.hash)
                                            }
                                        }
                                    }
                                )
                            ) {
                                Text(file.name)
                                    .font(.caption)
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                            }
                            .toggleStyle(.checkbox)
                            Spacer(minLength: 4)
                            Text("\(TorrentFormatters.formatBytes(file.size)) · \(TorrentFormatters.formatPercent(file.progress))")
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 5)
                    }
                }
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color(nsColor: .controlBackgroundColor))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )
            }
        }
    }

    // MARK: - Tab 3: Trackers

    private var trackersTabContent: some View {
        let sticky = model.trackers.filter(\.isSticky)
        let realTrackers = model.trackers.filter { !$0.isSticky }

        return VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("Trackers (\(realTrackers.count))")
                    .font(.caption.weight(.semibold))
                Spacer()
                Button {
                    Task {
                        _ = await torrents.reannounce(hashes: [item.hash])
                        model.trackers = await torrents.fetchTrackers(hash: item.hash)
                    }
                } label: {
                    Label("Reannounce", systemImage: "arrow.clockwise")
                }
                .controlSize(.mini)

                Button {
                    model.showAddTrackers.toggle()
                } label: {
                    Label("Add…", systemImage: "plus")
                }
                .controlSize(.mini)
            }

            if model.showAddTrackers {
                VStack(alignment: .leading, spacing: 6) {
                    if isPrivateContext {
                        Label(
                            "Warning: Adding external trackers to a private torrent can violate private-tracker rules.",
                            systemImage: "exclamationmark.triangle.fill"
                        )
                        .font(.caption2)
                        .foregroundStyle(.orange)
                        .fixedSize(horizontal: false, vertical: true)
                    }
                    TextEditor(text: $model.newTrackersText)
                        .font(.system(.caption, design: .monospaced))
                        .frame(height: 62)
                        .overlay(
                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                        )
                    HStack {
                        Text("One http/https/udp/wss URL per line")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button("Cancel") {
                            model.showAddTrackers = false
                            model.newTrackersText = ""
                        }
                        .controlSize(.mini)
                        Button("Add Trackers") {
                            let raw = model.newTrackersText
                            Task {
                                if await torrents.addTrackers(hash: item.hash, rawURLs: raw) {
                                    model.newTrackersText = ""
                                    model.showAddTrackers = false
                                    model.trackers = await torrents.fetchTrackers(hash: item.hash)
                                }
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.mini)
                        .disabled(model.newTrackersText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }
                .padding(8)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color(nsColor: .controlBackgroundColor))
                )
            }

            if model.loadingTrackers {
                HStack {
                    Spacer()
                    ProgressView().controlSize(.small)
                    Text("Loading trackers…").font(.caption).foregroundStyle(.secondary)
                    Spacer()
                }
                .padding(.vertical, 16)
            } else {
                if !sticky.isEmpty {
                    inspectorSectionHeader("PEER DISCOVERY")
                    trackerListCard(sticky)
                }
                if !realTrackers.isEmpty {
                    inspectorSectionHeader("ANNOUNCE TRACKERS")
                    trackerListCard(realTrackers)
                } else if sticky.isEmpty {
                    Text("No trackers reported yet.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private func trackerListCard(_ list: [TorrentTrackerItem]) -> some View {
        LazyVStack(spacing: 0) {
            ForEach(Array(list.enumerated()), id: \.element.id) { idx, tr in
                if idx > 0 { Divider() }
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(tr.url)
                            .font(.caption.weight(.medium))
                            .lineLimit(1)
                            .truncationMode(.middle)
                            .textSelection(.enabled)
                        Spacer(minLength: 4)
                        Text(tr.effectiveStatusLabel)
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(trackerColor(tr))
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1.5)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(trackerColor(tr).opacity(0.14))
                            )
                    }
                    HStack(spacing: 8) {
                        if tr.numSeeds >= 0 {
                            Text("S: \(tr.numSeeds)")
                        }
                        if tr.numLeeches >= 0 {
                            Text("L: \(tr.numLeeches)")
                        }
                        if tr.numPeers >= 0 {
                            Text("P: \(tr.numPeers)")
                        }
                        if !tr.msg.isEmpty {
                            Text(tr.msg)
                                .foregroundStyle(tr.status.isFailure ? .red : .secondary)
                                .lineLimit(2)
                        }
                    }
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
    }

    private func trackerColor(_ tr: TorrentTrackerItem) -> Color {
        if tr.updating { return .accentColor }
        if tr.status.isHealthy { return .green }
        if tr.status.isFailure { return .red }
        return .secondary
    }

    // MARK: - Tab 4: Swarm (Peers — strictly tab-scoped)

    private var swarmTabContent: some View {
        let incomingCount = model.peers.filter(\.isIncoming).count
        let encryptedCount = model.peers.filter(\.isEncrypted).count

        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Connected Peers (\(model.peers.count))")
                    .font(.caption.weight(.semibold))
                Spacer()
                if !model.peers.isEmpty {
                    Text("\(incomingCount) in · \(encryptedCount) enc")
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }

            if model.loadingPeers {
                HStack {
                    Spacer()
                    ProgressView().controlSize(.small)
                    Text("Loading swarm peers…").font(.caption).foregroundStyle(.secondary)
                    Spacer()
                }
                .padding(.vertical, 16)
            } else if model.peers.isEmpty {
                Text("No connected peers right now.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 8)
            } else {
                LazyVStack(spacing: 0) {
                    ForEach(Array(model.peers.enumerated()), id: \.element.id) { idx, peer in
                        if idx > 0 { Divider() }
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 5) {
                                if showCountryFlags,
                                   let flag = CountryFlagLookup.flag(forISOCode: peer.countryCode)
                                       ?? CountryFlagLookup.flag(forCountryName: peer.country) {
                                    Text(flag).font(.caption)
                                } else if !peer.countryCode.isEmpty {
                                    Text(peer.countryCode.uppercased())
                                        .font(.caption2.monospaced())
                                        .foregroundStyle(.secondary)
                                }
                                Text(peer.client.isEmpty ? "Unknown client" : peer.client)
                                    .font(.caption.weight(.medium))
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                                Spacer(minLength: 4)
                                peerFlagBadges(peer)
                            }
                            HStack(spacing: 8) {
                                Text(TorrentFormatters.formatPercent(peer.progress))
                                if peer.dlSpeed > 0 {
                                    Text("↓ \(TorrentFormatters.formatSpeed(peer.dlSpeed))")
                                        .foregroundStyle(Color.accentColor)
                                }
                                if peer.upSpeed > 0 {
                                    Text("↑ \(TorrentFormatters.formatSpeed(peer.upSpeed))")
                                        .foregroundStyle(.green)
                                }
                                if !peer.connection.isEmpty {
                                    Text(peer.connection)
                                }
                                Spacer(minLength: 0)
                            }
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 6)
                        .help(peer.flagsDesc.isEmpty ? peer.flags : peer.flagsDesc)
                    }
                }
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color(nsColor: .controlBackgroundColor))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )
            }
        }
    }

    private func peerFlagBadges(_ peer: TorrentPeerItem) -> some View {
        HStack(spacing: 3) {
            if peer.isIncoming {
                flagPill("I", tint: .green, help: "Incoming peer connection (port forwarding working)")
            }
            if peer.isEncrypted {
                flagPill("E", tint: .accentColor, help: "Encrypted peer connection")
            }
            if peer.isUTP {
                flagPill("uTP", tint: .secondary, help: "uTP transport")
            }
        }
    }

    private func flagPill(_ label: String, tint: Color, help: String) -> some View {
        Text(label)
            .font(.system(size: 9, weight: .semibold).monospaced())
            .foregroundStyle(tint)
            .padding(.horizontal, 4)
            .padding(.vertical, 1)
            .background(
                RoundedRectangle(cornerRadius: 3, style: .continuous)
                    .fill(tint.opacity(0.14))
            )
            .help(help)
    }

    private func statPair(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(label)
                .font(.caption2)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.caption.monospacedDigit().weight(.medium))
        }
    }
}

// MARK: - Multi-Selection Bulk Inspector

@MainActor
@Observable
private final class MultiInspectorModel {
    var downloadLimitKiB: String = "0"
    var uploadLimitKiB: String = "0"
    var ratioMode: RatioLimitMode = .global
    var customRatioText: String = "2.0"
    var seedTimePreset: SeedingTimePreset = .global
    var customSeedMinutes: String = "1440"
    var inactivePreset: SeedingTimePreset = .global
    var customInactiveMinutes: String = "1440"
    var shareAction: ShareLimitAction = .defaultAction
    var shareMode: ShareLimitsMode = .defaultMode
    var showDestructiveShareConfirm: Bool = false
    var statusBanner: String?

    func resolvedRatioLimit() -> Double {
        switch ratioMode {
        case .global: return -2
        case .unlimited: return -1
        case .custom:
            return max(Double(customRatioText.trimmingCharacters(in: .whitespaces)) ?? 2.0, 0)
        }
    }

    func resolvedSeedMinutes() -> Int {
        if seedTimePreset == .custom {
            return max(Int(customSeedMinutes.trimmingCharacters(in: .whitespaces)) ?? 1_440, 0)
        }
        return seedTimePreset.rawValue
    }

    func resolvedInactiveMinutes() -> Int {
        if inactivePreset == .custom {
            return max(Int(customInactiveMinutes.trimmingCharacters(in: .whitespaces)) ?? 1_440, 0)
        }
        return inactivePreset.rawValue
    }
}

private struct MultiTorrentInspectorView: View {
    let items: [TorrentItem]
    var torrents: TorrentManager
    let trackerMode: TrackerMode
    let onClose: () -> Void

    @State private var model = MultiInspectorModel()

    private var hashes: [String] { items.map(\.hash) }
    private var totalBytes: Int64 { items.reduce(0) { $0 + $1.effectiveTotalBytes } }
    private var downloadedBytes: Int64 { items.reduce(0) { $0 + $1.downloadedBytes } }
    private var combinedDL: Int64 { items.reduce(0) { $0 + $1.dlspeed } }
    private var combinedUL: Int64 { items.reduce(0) { $0 + $1.upspeed } }
    private var pausedCount: Int { items.filter { $0.state.isPaused }.count }
    private var completedCount: Int { items.filter(\.isCompleted).count }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text("\(items.count) Torrents Selected")
                        .font(.callout.weight(.semibold))
                    Spacer()
                    Button(action: onClose) {
                        Image(systemName: "xmark")
                            .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(.borderless)
                    .help("Close Inspector")
                }
                Text(
                    "\(TorrentFormatters.formatBytes(downloadedBytes)) / \(TorrentFormatters.formatBytes(totalBytes)) · ↓ \(TorrentFormatters.formatSpeed(combinedDL)) · ↑ \(TorrentFormatters.formatSpeed(combinedUL))"
                )
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
                Text("\(completedCount) completed · \(pausedCount) paused")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(Color(nsColor: .controlBackgroundColor))

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let banner = model.statusBanner {
                        Text(banner)
                            .font(.caption)
                            .foregroundStyle(.green)
                    }

                    VStack(alignment: .leading, spacing: 6) {
                        inspectorSectionHeader("BULK ACTIONS")
                        HStack(spacing: 6) {
                            Button {
                                Task {
                                    await torrents.pause(hashes: hashes)
                                    model.statusBanner = "Paused \(items.count) torrents."
                                }
                            } label: {
                                Label("Pause", systemImage: "pause.fill")
                                    .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)

                            Button {
                                Task {
                                    await torrents.resume(hashes: hashes)
                                    model.statusBanner = "Resumed \(items.count) torrents."
                                }
                            } label: {
                                Label("Resume", systemImage: "play.fill")
                                    .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)
                        }

                        HStack(spacing: 6) {
                            Button {
                                Task {
                                    if await torrents.reannounce(hashes: hashes) {
                                        model.statusBanner = "Reannounced \(items.count) torrents."
                                    }
                                }
                            } label: {
                                Label("Reannounce", systemImage: "antenna.radiowaves.left.and.right")
                                    .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)

                            Button {
                                Task {
                                    if await torrents.recheck(hashes: hashes) {
                                        model.statusBanner = "Rechecking \(items.count) torrents."
                                    }
                                }
                            } label: {
                                Label("Recheck", systemImage: "checkmark.arrow.trianglehead.counterclockwise")
                                    .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)
                        }

                        HStack(spacing: 6) {
                            Button {
                                Task {
                                    if await torrents.setForceStart(hashes: hashes, enabled: true) {
                                        model.statusBanner = "Force start enabled for \(items.count) torrents."
                                    }
                                }
                            } label: {
                                Label("Force Start", systemImage: "bolt.fill")
                                    .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)

                            Button(role: .destructive) {
                                torrents.removeConfirmationTargets = items
                            } label: {
                                Label("Remove (\(items.count))…", systemImage: "trash")
                                    .frame(maxWidth: .infinity)
                            }
                            .controlSize(.small)
                        }
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 6) {
                        inspectorSectionHeader("BULK SPEED LIMITS (0 = UNLIMITED)")
                        HStack(spacing: 8) {
                            Text("Down")
                                .font(.caption)
                                .frame(width: 40, alignment: .leading)
                            TextField("0", text: $model.downloadLimitKiB)
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 72)
                                .monospacedDigit()
                            Text("KiB/s").font(.caption2).foregroundStyle(.secondary)
                            Spacer()
                        }
                        HStack(spacing: 8) {
                            Text("Up")
                                .font(.caption)
                                .frame(width: 40, alignment: .leading)
                            TextField("0", text: $model.uploadLimitKiB)
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 72)
                                .monospacedDigit()
                            Text("KiB/s").font(.caption2).foregroundStyle(.secondary)
                            Spacer()
                            Button("Apply to \(items.count)") {
                                let dl = Int(model.downloadLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
                                let ul = Int(model.uploadLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
                                Task {
                                    if await torrents.setSpeedLimits(
                                        hashes: hashes,
                                        downloadKiBps: max(dl, 0),
                                        uploadKiBps: max(ul, 0)
                                    ) {
                                        model.statusBanner = "Updated speed limits for \(items.count) torrents."
                                    }
                                }
                            }
                            .controlSize(.small)
                        }
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 7) {
                        inspectorSectionHeader("BULK SHARE LIMITS")
                        HStack(spacing: 6) {
                            Text("Ratio").font(.caption).frame(width: 56, alignment: .leading)
                            Picker("", selection: $model.ratioMode) {
                                ForEach(RatioLimitMode.allCases) { m in Text(m.title).tag(m) }
                            }
                            .labelsHidden()
                            .controlSize(.small)
                            if model.ratioMode == .custom {
                                TextField("2.0", text: $model.customRatioText)
                                    .textFieldStyle(.roundedBorder)
                                    .frame(width: 56)
                                    .controlSize(.small)
                            }
                        }
                        HStack(spacing: 6) {
                            Text("Seed time").font(.caption).frame(width: 56, alignment: .leading)
                            Picker("", selection: $model.seedTimePreset) {
                                ForEach(SeedingTimePreset.allCases) { p in Text(p.title).tag(p) }
                            }
                            .labelsHidden()
                            .controlSize(.small)
                            if model.seedTimePreset == .custom {
                                TextField("1440", text: $model.customSeedMinutes)
                                    .textFieldStyle(.roundedBorder)
                                    .frame(width: 60)
                                    .controlSize(.small)
                            }
                        }
                        HStack(spacing: 6) {
                            Text("Action").font(.caption).frame(width: 56, alignment: .leading)
                            Picker("", selection: $model.shareAction) {
                                ForEach(ShareLimitAction.allCases) { act in Text(act.title).tag(act) }
                            }
                            .labelsHidden()
                            .controlSize(.small)
                        }
                        HStack {
                            Spacer()
                            Button("Apply to \(items.count)") {
                                if model.shareAction.isDestructive {
                                    model.showDestructiveShareConfirm = true
                                } else {
                                    applyBulkShareLimits()
                                }
                            }
                            .controlSize(.small)
                        }
                    }

                    if torrents.transferInfo.queueing {
                        Divider()
                        HStack(spacing: 6) {
                            Text("Queue All Selected")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Spacer()
                            ForEach(
                                [
                                    ("Top", "arrow.up.to.line", QueuePriorityAction.top),
                                    ("Up", "arrow.up", QueuePriorityAction.increase),
                                    ("Down", "arrow.down", QueuePriorityAction.decrease),
                                    ("Bottom", "arrow.down.to.line", QueuePriorityAction.bottom),
                                ],
                                id: \.0
                            ) { label, sym, act in
                                Button {
                                    Task { _ = await torrents.setQueuePriority(hashes: hashes, action: act) }
                                } label: {
                                    Image(systemName: sym).font(.caption2)
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                                .help(label)
                            }
                        }
                    }

                    Text("Select a single torrent to inspect individual files, trackers, or swarm peers.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .padding(.top, 4)
                }
                .padding(14)
            }
        }
        .confirmationDialog(
            "Delete Files for \(items.count) Torrents When Share Limit Is Reached?",
            isPresented: $model.showDestructiveShareConfirm,
            titleVisibility: .visible
        ) {
            Button("Apply (Delete Files on Limit)", role: .destructive) {
                applyBulkShareLimits()
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Choosing 'Remove Torrent & Delete Files' will permanently erase downloaded data from disk once these torrents reach their share limit.")
        }
    }

    private func applyBulkShareLimits() {
        Task {
            if await torrents.setShareLimits(
                hashes: hashes,
                ratioLimit: model.resolvedRatioLimit(),
                seedingTimeLimit: model.resolvedSeedMinutes(),
                inactiveSeedingTimeLimit: model.resolvedInactiveMinutes(),
                action: model.shareAction,
                mode: model.shareMode
            ) {
                model.statusBanner = "Updated share limits for \(items.count) torrents."
            }
        }
    }
}

private func inspectorSectionHeader(_ title: String) -> some View {
    Text(title)
        .font(.system(size: 10, weight: .semibold))
        .foregroundStyle(.secondary)
}
