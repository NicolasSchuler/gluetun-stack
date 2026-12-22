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

/// Copy for rows in the inspector's Trackers tab.
public enum TrackerRowPresentation {
    /// qBittorrent lists its built-in peer sources as pseudo-trackers with
    /// placeholder URLs such as `** [DHT] **`; those get their feature names.
    /// Real tracker URLs come back unchanged.
    public static func displayName(forTrackerURL url: String) -> String {
        switch url {
        case "** [DHT] **": return "DHT"
        case "** [PeX] **": return "Peer Exchange (PeX)"
        case "** [LSD] **": return "Local Peer Discovery (LSD)"
        default: return url
        }
    }

    /// Spells out a tracker's counts, such as "12 seeds · 3 leechers · 5 peers".
    /// A negative count means the tracker has not reported that figure
    /// (qBittorrent sends -1), so it is left out. Returns nil when none is known.
    public static func countsSummary(seeds: Int, leechers: Int, peers: Int) -> String? {
        let parts = [
            countPhrase(seeds, singular: "seed", plural: "seeds"),
            countPhrase(leechers, singular: "leecher", plural: "leechers"),
            countPhrase(peers, singular: "peer", plural: "peers"),
        ].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    private static func countPhrase(_ count: Int, singular: String, plural: String) -> String? {
        guard count >= 0 else { return nil }
        return "\(count) \(count == 1 ? singular : plural)"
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
                onClose: onClose
            )
        } else {
            VStack(spacing: 12) {
                HStack {
                    Text("Inspector")
                        .font(.headline)
                    Spacer()
                    inspectorCloseButton(action: onClose)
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
    var downloadLimit: SpeedLimitField
    var uploadLimit: SpeedLimitField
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
        self.downloadLimit = SpeedLimitField(bytesPerSecond: Int(item.dlLimit))
        self.uploadLimit = SpeedLimitField(bytesPerSecond: Int(item.upLimit))
        self.seqDl = item.seqDl
        self.firstLastPrio = item.firstLastPiecePrio
        self.forceStart = item.forceStart

        if item.ratioLimit == -2 {
            self.ratioMode = .global
            self.customRatioText = RatioLimitField.format(2.0)
        } else if item.ratioLimit < 0 {
            self.ratioMode = .unlimited
            self.customRatioText = RatioLimitField.format(2.0)
        } else {
            self.ratioMode = .custom
            self.customRatioText = RatioLimitField.format(item.ratioLimit)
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

    var shareLimitsAreValid: Bool {
        (ratioMode != .custom || RatioLimitField.parse(customRatioText) != nil)
            && (seedTimePreset != .custom || QbtPreferenceFields.Seeding.parseNonNegativeInt(customSeedMinutes) != nil)
            && (inactivePreset != .custom || QbtPreferenceFields.Seeding.parseNonNegativeInt(customInactiveMinutes) != nil)
    }

    func resolvedRatioLimit() -> Double {
        switch ratioMode {
        case .global: return -2
        case .unlimited: return -1
        case .custom:
            return max(RatioLimitField.parse(customRatioText) ?? 2.0, 0)
        }
    }

    func resolvedSeedMinutes() -> Int {
        if seedTimePreset == .custom {
            return max(QbtPreferenceFields.Seeding.parseNonNegativeInt(customSeedMinutes) ?? 1_440, 0)
        }
        return seedTimePreset.rawValue
    }

    func resolvedInactiveMinutes() -> Int {
        if inactivePreset == .custom {
            return max(QbtPreferenceFields.Seeding.parseNonNegativeInt(customInactiveMinutes) ?? 1_440, 0)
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

    /// An error state or message. Red marks it on a glyph, not on the text.
    private var hasErrorToShow: Bool {
        item.state.isError || !(item.error ?? "").isEmpty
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
                        HStack(spacing: 4) {
                            if hasErrorToShow {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .foregroundStyle(.red)
                                    .accessibilityHidden(true)
                            }
                            Text(
                                "\(TorrentFormatters.formatBytes(item.downloadedBytes)) / \(TorrentFormatters.formatBytes(item.effectiveTotalBytes)) · \(TorrentFormatters.formatPercent(item.progress)) · \(item.state.displayLabel)"
                            )
                            .foregroundStyle(Color.supportingText)
                        }
                        .font(.subheadline.monospacedDigit())
                    }
                    Spacer(minLength: 4)
                    inspectorCloseButton(action: onClose)
                        // Lifts the larger hit area so the glyph stays level
                        // with the first line of the name.
                        .padding(.top, -4)
                }

                if let err = item.error, !err.isEmpty {
                    // The red glyph on the status line above marks the error;
                    // the message itself stays at full text contrast.
                    Text(err)
                        .font(.subheadline)
                        .foregroundStyle(.primary)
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
                        inspectorStatusBanner(banner)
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
            VStack(alignment: .leading, spacing: 6) {
                inspectorSectionHeader("Swarm & Progress")
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 8) {
                    GridRow {
                        statPair("Seeds", "\(item.numSeeds) (\(item.numComplete))")
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .help("Connected seeds (total seeds reported in swarm)")
                        statPair("Peers", "\(item.numLeechs) (\(item.numIncomplete))")
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .help("Connected peers/leechers (total reported in swarm)")
                        statPair("Ratio", TorrentFormatters.formatRatio(item.ratio))
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .help("Uploaded divided by downloaded for this torrent")
                    }
                    GridRow {
                        statPair("Seeded", TorrentFormatters.formatDurationSeconds(item.seedingTime))
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .help("Total active seeding time")
                        let avail = item.availability >= 0
                            ? TorrentFormatters.formatRatio(item.availability)
                            : "—"
                        statPair("Availability", avail)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .help("Distributed copies available in the swarm. Below 1.00 means no complete copy is currently reachable.")
                        statPair("Queue", item.priority > 0 ? "#\(item.priority)" : "—")
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .help("Position in qBittorrent’s transfer queue")
                    }
                }
            }

            Divider()

            TorrentLabelsSection(torrents: torrents, items: [item])

            Divider()

            // Speed Limits
            VStack(alignment: .leading, spacing: 6) {
                inspectorSectionHeader("Speed Limits")
                speedLimitRow("Download", limit: $model.downloadLimit)
                speedLimitRow("Upload", limit: $model.uploadLimit)
                HStack {
                    speedLimitNote(isValid: model.downloadLimit.isValid && model.uploadLimit.isValid)
                    Spacer()
                    inspectorApplyButton("Apply", accessibilityLabel: "Apply Speed Limits") {
                        guard let download = model.downloadLimit.bytesPerSecond,
                              let upload = model.uploadLimit.bytesPerSecond else { return }
                        Task {
                            if await torrents.setSpeedLimits(
                                hashes: [item.hash],
                                downloadBytesPerSecond: download,
                                uploadBytesPerSecond: upload
                            ) {
                                model.statusBanner = "Speed limits updated."
                            }
                        }
                    }
                }
            }

            Divider()

            // Share Limits (Seeding Governance)
            VStack(alignment: .leading, spacing: 7) {
                inspectorSectionHeader("Share Limits")

                HStack(spacing: 6) {
                    Text("Ratio")
                        .font(.subheadline)
                        .frame(width: 62, alignment: .leading)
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
                        .font(.subheadline)
                        .frame(width: 62, alignment: .leading)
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
                    Text("Idle time")
                        .font(.subheadline)
                        .frame(width: 62, alignment: .leading)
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
                .help("Stop seeding after this long with no upload activity.")

                HStack(spacing: 6) {
                    Text("When")
                        .font(.subheadline)
                        .frame(width: 62, alignment: .leading)
                    Picker("", selection: $model.shareMode) {
                        ForEach(ShareLimitsMode.allCases) { mode in
                            Text(mode.title).tag(mode)
                        }
                    }
                    .labelsHidden()
                    .controlSize(.small)
                }
                .help("Whether one reached limit is enough, or all of them have to be reached.")

                HStack(spacing: 6) {
                    Text("Action")
                        .font(.subheadline)
                        .frame(width: 62, alignment: .leading)
                    Picker("", selection: $model.shareAction) {
                        ForEach(ShareLimitAction.allCases) { act in
                            Text(act.title).tag(act)
                        }
                    }
                    .labelsHidden()
                    .controlSize(.small)
                }
                .help("What qBittorrent does once share limits are met.")

                if hasHitAndRunRisk {
                    inspectorWarning(
                        "Private-tracker reminder: low seed time/ratio or deleting files can trigger Hit-and-Run penalties."
                    )
                }

                HStack {
                    if !model.shareLimitsAreValid {
                        Text("Enter a valid number.")
                            .font(.caption)
                            .foregroundStyle(.orange)
                    }
                    Spacer()
                    inspectorApplyButton("Apply", accessibilityLabel: "Apply Share Limits") {
                        if model.shareAction.isDestructive {
                            model.showDestructiveShareConfirm = true
                        } else {
                            applyShareLimitsNow()
                        }
                    }
                    .disabled(!model.shareLimitsAreValid)
                }
            }

            Divider()

            // Download Order & Queue
            VStack(alignment: .leading, spacing: 6) {
                inspectorSectionHeader("Download Order & Queue")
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
                .help("Download pieces in order. Useful for streaming, but can slow swarm distribution.")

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
                .help("Download file headers and footers first for faster media previews.")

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
                .help("Start immediately, ignoring qBittorrent’s active-transfer queue limits.")

                HStack(spacing: 6) {
                    Text("Queue")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Spacer()
                    HStack(spacing: 2) {
                        ForEach(QueueMove.all) { move in
                            inspectorIconButton(move.title, systemImage: move.symbol) {
                                Task { _ = await torrents.setQueuePriority(hashes: [item.hash], action: move.action) }
                            }
                        }
                    }
                    .disabled(!torrents.isQueueingEnabled)
                }
                if !torrents.isQueueingEnabled {
                    Text("Enable torrent queueing in Settings → Transfers to reorder queue priority.")
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
                }
            }

            Divider()

            // Repair & Export Actions
            VStack(alignment: .leading, spacing: 6) {
                inspectorSectionHeader("Repair & Utilities")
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
                    .help("Ask trackers immediately for fresh peers")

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
                    .help("Re-verify downloaded files against torrent piece hashes")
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
                    .help(
                        (item.magnetUri ?? "").isEmpty
                            ? "Magnet link unavailable for this torrent"
                            : "Copy this torrent’s magnet URI to the clipboard"
                    )

                    Button {
                        exportTorrentWithSavePanel()
                    } label: {
                        Label("Export .torrent…", systemImage: "square.and.arrow.up")
                            .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                    .help("Save a copy of the .torrent metadata file")
                }

                HStack(spacing: 6) {
                    Button {
                        torrents.revealInFinder(item: item)
                    } label: {
                        Label("Show in Finder", systemImage: "folder")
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
                        .help("Open completed media in your default player")
                    }

                    Button(role: .destructive) {
                        torrents.removeConfirmationTargets = [item]
                    } label: {
                        Label("Remove…", systemImage: "trash")
                            .frame(maxWidth: .infinity)
                    }
                    .controlSize(.small)
                    .help("Remove torrent from qBittorrent (optionally deleting files)")
                }
            }
        }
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
                inspectorSectionHeader("Files (\(selectedCount) of \(model.files.count))")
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
                .font(.subheadline)
                .disabled(model.files.isEmpty)
                Text("·").font(.subheadline).foregroundStyle(.secondary)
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
                .font(.subheadline)
                .disabled(model.files.isEmpty)
            }

            if model.loadingFiles {
                HStack {
                    Spacer()
                    ProgressView().controlSize(.small)
                    Text("Loading files…").font(.subheadline).foregroundStyle(Color.supportingText)
                    Spacer()
                }
                .padding(.vertical, 20)
            } else if model.files.isEmpty {
                Text("No file metadata available yet (waiting for peers/metadata).")
                    .font(.subheadline)
                    .foregroundStyle(Color.supportingText)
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
                                    .font(.subheadline)
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                                    .help(file.name)
                            }
                            .toggleStyle(.checkbox)
                            Spacer(minLength: 4)
                            Text("\(TorrentFormatters.formatBytes(file.size)) · \(TorrentFormatters.formatPercent(file.progress))")
                                .font(.subheadline.monospacedDigit())
                                .foregroundStyle(Color.supportingText)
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
                inspectorSectionHeader("Trackers (\(realTrackers.count))")
                Spacer()
                Button {
                    Task {
                        _ = await torrents.reannounce(hashes: [item.hash])
                        model.trackers = await torrents.fetchTrackers(hash: item.hash)
                    }
                } label: {
                    Label("Reannounce", systemImage: "antenna.radiowaves.left.and.right")
                }
                .controlSize(.small)
                .help("Ask trackers for fresh peers now")

                Button {
                    model.showAddTrackers.toggle()
                } label: {
                    Label("Add…", systemImage: "plus")
                }
                .controlSize(.small)
            }

            if model.showAddTrackers {
                VStack(alignment: .leading, spacing: 6) {
                    if isPrivateContext {
                        inspectorWarning(
                            "Warning: Adding external trackers to a private torrent can violate private-tracker rules."
                        )
                    }
                    TextEditor(text: $model.newTrackersText)
                        .font(.system(.subheadline, design: .monospaced))
                        .frame(height: 62)
                        .overlay(
                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                        )
                    HStack {
                        Text("One http/https/udp/wss URL per line")
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                        Spacer()
                        Button("Cancel") {
                            model.showAddTrackers = false
                            model.newTrackersText = ""
                        }
                        .controlSize(.small)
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
                        .controlSize(.small)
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
                    Text("Loading trackers…").font(.subheadline).foregroundStyle(Color.supportingText)
                    Spacer()
                }
                .padding(.vertical, 16)
            } else {
                if !sticky.isEmpty {
                    inspectorSectionHeader("Peer Discovery")
                    trackerListCard(sticky)
                }
                if !realTrackers.isEmpty {
                    inspectorSectionHeader("Announce Trackers")
                    trackerListCard(realTrackers)
                } else if sticky.isEmpty {
                    Text("No trackers reported yet.")
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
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
                        Text(TrackerRowPresentation.displayName(forTrackerURL: tr.url))
                            .font(.subheadline.weight(.medium))
                            .lineLimit(1)
                            .truncationMode(.middle)
                            .textSelection(.enabled)
                            .help(tr.url)
                        Spacer(minLength: 4)
                        trackerStatusBadge(tr)
                    }
                    if let counts = TrackerRowPresentation.countsSummary(
                        seeds: tr.numSeeds,
                        leechers: tr.numLeeches,
                        peers: tr.numPeers
                    ) {
                        Text(counts)
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(Color.supportingText)
                    }
                    if !tr.msg.isEmpty {
                        // The status badge carries the failure colour; a
                        // failure message reads at full contrast instead.
                        Text(tr.msg)
                            .font(.subheadline)
                            .foregroundStyle(tr.status.isFailure ? Color.primary : Color.supportingText)
                            .lineLimit(2)
                            .help(tr.msg)
                    }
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
        if tr.updating { return StatusPalette.inProgress }
        if tr.status.isHealthy { return .green }
        if tr.status.isFailure { return .red }
        return .secondary
    }

    private func trackerStatusSymbol(_ tr: TorrentTrackerItem) -> String {
        if tr.updating { return "arrow.triangle.2.circlepath" }
        switch tr.status {
        case .working: return "checkmark.circle.fill"
        case .notWorking, .trackerError, .unreachable: return "xmark.circle.fill"
        case .updating: return "arrow.triangle.2.circlepath"
        case .disabled: return "minus.circle.fill"
        case .notContacted: return "clock"
        }
    }

    /// The status colour sits on the glyph and the fill; the label stays
    /// primary so it keeps full contrast.
    private func trackerStatusBadge(_ tr: TorrentTrackerItem) -> some View {
        let tint = trackerColor(tr)
        return HStack(spacing: 3) {
            Image(systemName: trackerStatusSymbol(tr))
                .foregroundStyle(tint)
                .accessibilityHidden(true)
            Text(tr.effectiveStatusLabel)
                .foregroundStyle(.primary)
        }
        .font(.caption2.weight(.semibold))
        .lineLimit(1)
        .fixedSize()
        .padding(.horizontal, 5)
        .padding(.vertical, 1.5)
        .background(
            Capsule(style: .continuous)
                .fill(tint.opacity(0.14))
        )
        .accessibilityElement(children: .combine)
    }

    // MARK: - Tab 4: Swarm (Peers — strictly tab-scoped)

    private var swarmTabContent: some View {
        let incomingCount = model.peers.filter(\.isIncoming).count
        let encryptedCount = model.peers.filter(\.isEncrypted).count

        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                inspectorSectionHeader("Connected Peers (\(model.peers.count))")
                Spacer()
                if !model.peers.isEmpty {
                    Text("\(incomingCount) incoming · \(encryptedCount) encrypted")
                        .font(.subheadline.monospacedDigit())
                        .foregroundStyle(Color.supportingText)
                }
            }

            if model.loadingPeers {
                HStack {
                    Spacer()
                    ProgressView().controlSize(.small)
                    Text("Loading swarm peers…").font(.subheadline).foregroundStyle(Color.supportingText)
                    Spacer()
                }
                .padding(.vertical, 16)
            } else if model.peers.isEmpty {
                Text("No connected peers right now.")
                    .font(.subheadline)
                    .foregroundStyle(Color.supportingText)
                    .padding(.vertical, 8)
            } else {
                LazyVStack(spacing: 0) {
                    ForEach(Array(model.peers.enumerated()), id: \.element.id) { idx, peer in
                        if idx > 0 { Divider() }
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 5) {
                                let peerCountryLabel = peer.country.isEmpty
                                    ? peer.countryCode.uppercased()
                                    : peer.country
                                if showCountryFlags,
                                   let flag = CountryFlagLookup.flag(forISOCode: peer.countryCode)
                                       ?? CountryFlagLookup.flag(forCountryName: peer.country) {
                                    Text(flag)
                                        .font(.subheadline)
                                        .help(peerCountryLabel)
                                } else if !peer.countryCode.isEmpty {
                                    Text(peer.countryCode.uppercased())
                                        .font(.subheadline.monospaced())
                                        .foregroundStyle(Color.supportingText)
                                        .help(peerCountryLabel)
                                }
                                Text(peer.client.isEmpty ? "Unknown client" : peer.client)
                                    .font(.subheadline.weight(.medium))
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                                Spacer(minLength: 4)
                                peerFlagBadges(peer)
                            }
                            HStack(spacing: 8) {
                                Text(TorrentFormatters.formatPercent(peer.progress))
                                if peer.dlSpeed > 0 {
                                    peerSpeedLabel(
                                        peer.dlSpeed,
                                        symbol: "arrow.down",
                                        tint: StatusPalette.download,
                                        name: "Download"
                                    )
                                }
                                if peer.upSpeed > 0 {
                                    peerSpeedLabel(
                                        peer.upSpeed,
                                        symbol: "arrow.up",
                                        tint: StatusPalette.upload,
                                        name: "Upload"
                                    )
                                }
                                if !peer.connection.isEmpty {
                                    Text(peer.connection)
                                }
                                Spacer(minLength: 0)
                            }
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(Color.supportingText)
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

    /// The arrow glyph carries the direction colour; the rate stays in the
    /// row's secondary text style.
    private func peerSpeedLabel(
        _ bytesPerSecond: Int64,
        symbol: String,
        tint: Color,
        name: String
    ) -> some View {
        let speed = TorrentFormatters.formatSpeed(bytesPerSecond)
        return HStack(spacing: 2) {
            Image(systemName: symbol)
                .font(.caption2.weight(.bold))
                .foregroundStyle(tint)
            Text(speed)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(name) \(speed)")
    }

    private func peerFlagBadges(_ peer: TorrentPeerItem) -> some View {
        HStack(spacing: 3) {
            if peer.isIncoming {
                flagPill("Incoming", tint: .green, help: "Incoming peer connection (port forwarding working)")
            }
            if peer.isEncrypted {
                // A lock reads as "encrypted" at a glance, and a neutral tint
                // keeps the pill from looking like a status.
                flagPill("Encrypted", symbol: "lock.fill", tint: .secondary, help: "Encrypted peer connection")
            }
            if peer.isUTP {
                flagPill("uTP", tint: .secondary, help: "uTP transport")
            }
        }
    }

    /// A peer flag on a tinted fill. Text pills keep primary text for
    /// contrast; a symbol pill shows only its glyph, and `label` names it for
    /// VoiceOver either way.
    private func flagPill(
        _ label: String,
        symbol: String? = nil,
        tint: Color,
        help: String
    ) -> some View {
        Group {
            if let symbol {
                Image(systemName: symbol)
                    .foregroundStyle(tint)
            } else {
                Text(label)
                    .foregroundStyle(.primary)
            }
        }
        .font(.caption2.weight(.semibold).monospaced())
        .padding(.horizontal, 4)
        .padding(.vertical, 1)
        .background(
            RoundedRectangle(cornerRadius: 3, style: .continuous)
                .fill(tint.opacity(0.14))
        )
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .help(help)
    }

    private func statPair(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(label)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.subheadline.monospacedDigit().weight(.medium))
        }
    }
}

// MARK: - Multi-Selection Bulk Inspector

@MainActor
@Observable
private final class MultiInspectorModel {
    var downloadLimit = SpeedLimitField()
    var uploadLimit = SpeedLimitField()
    var ratioMode: RatioLimitMode = .global
    var customRatioText: String = RatioLimitField.format(2.0)
    var seedTimePreset: SeedingTimePreset = .global
    var customSeedMinutes: String = "1440"
    var inactivePreset: SeedingTimePreset = .global
    var customInactiveMinutes: String = "1440"
    var shareAction: ShareLimitAction = .defaultAction
    var shareMode: ShareLimitsMode = .defaultMode
    var showDestructiveShareConfirm: Bool = false
    var statusBanner: String?

    var shareLimitsAreValid: Bool {
        (ratioMode != .custom || RatioLimitField.parse(customRatioText) != nil)
            && (seedTimePreset != .custom || QbtPreferenceFields.Seeding.parseNonNegativeInt(customSeedMinutes) != nil)
            && (inactivePreset != .custom || QbtPreferenceFields.Seeding.parseNonNegativeInt(customInactiveMinutes) != nil)
    }

    func resolvedRatioLimit() -> Double {
        switch ratioMode {
        case .global: return -2
        case .unlimited: return -1
        case .custom:
            return max(RatioLimitField.parse(customRatioText) ?? 2.0, 0)
        }
    }

    func resolvedSeedMinutes() -> Int {
        if seedTimePreset == .custom {
            return max(QbtPreferenceFields.Seeding.parseNonNegativeInt(customSeedMinutes) ?? 1_440, 0)
        }
        return seedTimePreset.rawValue
    }

    func resolvedInactiveMinutes() -> Int {
        if inactivePreset == .custom {
            return max(QbtPreferenceFields.Seeding.parseNonNegativeInt(customInactiveMinutes) ?? 1_440, 0)
        }
        return inactivePreset.rawValue
    }
}

private struct MultiTorrentInspectorView: View {
    let items: [TorrentItem]
    var torrents: TorrentManager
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
                    inspectorCloseButton(action: onClose)
                }
                Text(
                    "\(TorrentFormatters.formatBytes(downloadedBytes)) / \(TorrentFormatters.formatBytes(totalBytes)) · ↓ \(TorrentFormatters.formatSpeed(combinedDL)) · ↑ \(TorrentFormatters.formatSpeed(combinedUL))"
                )
                .font(.subheadline.monospacedDigit())
                .foregroundStyle(Color.supportingText)
                Text("\(completedCount) completed · \(pausedCount) paused")
                    .font(.subheadline.monospacedDigit())
                    .foregroundStyle(Color.supportingText)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(Color(nsColor: .controlBackgroundColor))

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let banner = model.statusBanner {
                        inspectorStatusBanner(banner)
                    }

                    VStack(alignment: .leading, spacing: 6) {
                        inspectorSectionHeader("Bulk Actions")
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

                    TorrentLabelsSection(torrents: torrents, items: items)

                    Divider()

                    VStack(alignment: .leading, spacing: 6) {
                        inspectorSectionHeader("Bulk Speed Limits")
                        speedLimitRow("Download", limit: $model.downloadLimit)
                        speedLimitRow("Upload", limit: $model.uploadLimit)
                        HStack {
                            speedLimitNote(isValid: model.downloadLimit.isValid && model.uploadLimit.isValid)
                            Spacer()
                            inspectorApplyButton(
                                "Apply to \(items.count)",
                                accessibilityLabel: "Apply Speed Limits to \(items.count) Torrents"
                            ) {
                                guard let download = model.downloadLimit.bytesPerSecond,
                                      let upload = model.uploadLimit.bytesPerSecond else { return }
                                Task {
                                    if await torrents.setSpeedLimits(
                                        hashes: hashes,
                                        downloadBytesPerSecond: download,
                                        uploadBytesPerSecond: upload
                                    ) {
                                        model.statusBanner = "Updated speed limits for \(items.count) torrents."
                                    }
                                }
                            }
                        }
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 7) {
                        inspectorSectionHeader("Bulk Share Limits")
                        HStack(spacing: 6) {
                            Text("Ratio").font(.subheadline).frame(width: 62, alignment: .leading)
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
                            Text("Seed time").font(.subheadline).frame(width: 62, alignment: .leading)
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
                            Text("Action").font(.subheadline).frame(width: 62, alignment: .leading)
                            Picker("", selection: $model.shareAction) {
                                ForEach(ShareLimitAction.allCases) { act in Text(act.title).tag(act) }
                            }
                            .labelsHidden()
                            .controlSize(.small)
                        }
                        HStack {
                            if !model.shareLimitsAreValid {
                                Text("Enter a valid number.")
                                    .font(.caption)
                                    .foregroundStyle(.orange)
                            }
                            Spacer()
                            inspectorApplyButton(
                                "Apply to \(items.count)",
                                accessibilityLabel: "Apply Share Limits to \(items.count) Torrents"
                            ) {
                                if model.shareAction.isDestructive {
                                    model.showDestructiveShareConfirm = true
                                } else {
                                    applyBulkShareLimits()
                                }
                            }
                            .disabled(!model.shareLimitsAreValid)
                        }
                    }

                    if torrents.isQueueingEnabled {
                        Divider()
                        HStack(spacing: 6) {
                            Text("Queue All Selected")
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                            Spacer()
                            HStack(spacing: 2) {
                                ForEach(QueueMove.all) { move in
                                    inspectorIconButton(move.title, systemImage: move.symbol) {
                                        Task { _ = await torrents.setQueuePriority(hashes: hashes, action: move.action) }
                                    }
                                }
                            }
                        }
                    }

                    Text("Select a single torrent to inspect individual files, trackers, or swarm peers.")
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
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

// MARK: - Shared Inspector Pieces

/// Section headers match the Dashboard card titles: Title Case headline text
/// in the primary colour.
private func inspectorSectionHeader(_ title: String) -> some View {
    Text(title)
        .font(.headline)
        .foregroundStyle(.primary)
        .accessibilityAddTraits(.isHeader)
}

/// Icon-only inspector buttons share one style: borderless, with a 24 pt hit
/// area because the bare glyph is too small to click reliably.
private func inspectorIconButton(
    _ title: String,
    systemImage: String,
    action: @escaping () -> Void
) -> some View {
    Button(action: action) {
        Image(systemName: systemImage)
            .font(.callout)
            .frame(width: 24, height: 24)
            .contentShape(Rectangle())
    }
    .buttonStyle(.borderless)
    .help(title)
    .accessibilityLabel(title)
}

private func inspectorCloseButton(action: @escaping () -> Void) -> some View {
    inspectorIconButton("Close Inspector", systemImage: "xmark", action: action)
}

/// The one commit button of an editable group, always bordered and trailing
/// so every group commits the same way. Groups share the visible title, so
/// `accessibilityLabel` names the group for VoiceOver and the tooltip.
private func inspectorApplyButton(
    _ title: String,
    accessibilityLabel: String,
    action: @escaping () -> Void
) -> some View {
    Button(title, action: action)
        .buttonStyle(.bordered)
        .controlSize(.small)
        .help(accessibilityLabel)
        .accessibilityLabel(accessibilityLabel)
}

/// Confirms a finished action. Green sits on the glyph so the text keeps full
/// contrast.
private func inspectorStatusBanner(_ text: String) -> some View {
    Label {
        Text(text)
            .foregroundStyle(.primary)
    } icon: {
        Image(systemName: "checkmark.circle.fill")
            .foregroundStyle(.green)
    }
    .font(.subheadline)
}

/// A caution note. Orange sits on the glyph so the text keeps full contrast.
private func inspectorWarning(_ text: String) -> some View {
    Label {
        Text(text)
            .foregroundStyle(.primary)
    } icon: {
        Image(systemName: "exclamationmark.triangle.fill")
            .foregroundStyle(.orange)
    }
    .font(.subheadline)
    .fixedSize(horizontal: false, vertical: true)
}

/// One speed-limit field in MB/s. Empty or 0 means unlimited.
private func speedLimitRow(_ label: String, limit: Binding<SpeedLimitField>) -> some View {
    HStack(spacing: 8) {
        Text(label)
            .font(.subheadline)
            .frame(width: 62, alignment: .leading)
            // The field below carries the same name for VoiceOver.
            .accessibilityHidden(true)
        TextField("\(label) limit in megabytes per second", text: limit.text, prompt: Text("Unlimited"))
            .textFieldStyle(.roundedBorder)
            .frame(width: 80)
            .monospacedDigit()
        Text("MB/s")
            .font(.subheadline)
            .foregroundStyle(.secondary)
            .help("Megabytes per second. Empty or 0 means unlimited.")
        Spacer(minLength: 0)
    }
}

/// What an empty field means, or what to correct before Apply does anything.
private func speedLimitNote(isValid: Bool) -> some View {
    Text(isValid ? "Empty means unlimited." : "Enter a number, such as 2.5.")
        .font(.subheadline)
        .foregroundStyle(isValid ? Color.supportingText : Color.orange)
}

/// A queue-position move, named for what it does to the queue.
private struct QueueMove: Identifiable {
    let title: String
    let symbol: String
    let action: QueuePriorityAction

    var id: String { action.rawValue }

    static let all = [
        QueueMove(title: "Move to Top of Queue", symbol: "arrow.up.to.line", action: .top),
        QueueMove(title: "Move Up in Queue", symbol: "arrow.up", action: .increase),
        QueueMove(title: "Move Down in Queue", symbol: "arrow.down", action: .decrease),
        QueueMove(title: "Move to Bottom of Queue", symbol: "arrow.down.to.line", action: .bottom),
    ]
}
