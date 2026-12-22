import AppKit
import GluetunStackCore
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Shared Drop Parsing

@MainActor
public func handleTorrentDropProviders(
    _ providers: [NSItemProvider],
    into torrents: TorrentManager
) -> Bool {
    guard !providers.isEmpty else { return false }
    var accepted = false
    for provider in providers {
        if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
            accepted = true
            provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                let url: URL?
                if let data = item as? Data {
                    url = URL(dataRepresentation: data, relativeTo: nil)
                } else if let direct = item as? URL {
                    url = direct
                } else if let str = item as? String {
                    url = URL(string: str)
                } else {
                    url = nil
                }
                guard let url else { return }
                Task { @MainActor in
                    torrents.handleIncomingURLs([url])
                }
            }
        } else if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
            accepted = true
            provider.loadItem(forTypeIdentifier: UTType.url.identifier, options: nil) { item, _ in
                let url: URL?
                if let data = item as? Data {
                    url = URL(dataRepresentation: data, relativeTo: nil)
                } else if let direct = item as? URL {
                    url = direct
                } else if let str = item as? String {
                    url = URL(string: str)
                } else {
                    url = nil
                }
                guard let url else { return }
                Task { @MainActor in
                    torrents.handleIncomingURLs([url])
                }
            }
        } else if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
            accepted = true
            provider.loadObject(ofClass: NSString.self) { object, _ in
                guard let text = object as? String else { return }
                Task { @MainActor in
                    torrents.handleIncomingMagnetString(text)
                }
            }
        }
    }
    return accepted
}

// MARK: - Torrent Row

public struct TorrentRowContextActions {
    public let targetCount: Int
    public let queueingEnabled: Bool
    let labels: TorrentLabels
    public let onTogglePause: () -> Void
    public let onForceStart: (Bool) -> Void
    public let onReveal: () -> Void
    public let onPlay: (() -> Void)?
    public let onInspect: () -> Void
    public let onReannounce: () -> Void
    public let onRecheck: () -> Void
    public let onQueuePriority: (QueuePriorityAction) -> Void
    let onSetCategory: (String) -> Void
    let onSetTag: (String, Bool) -> Void
    let onNewLabel: (LabelEditorRequest.Kind) -> Void
    public let onCopyMagnet: (() -> Void)?
    public let onExportTorrent: (() -> Void)?
    public let onRemove: () -> Void

    init(
        targetCount: Int = 1,
        queueingEnabled: Bool = false,
        labels: TorrentLabels = TorrentLabels(),
        onTogglePause: @escaping () -> Void,
        onForceStart: @escaping (Bool) -> Void,
        onReveal: @escaping () -> Void,
        onPlay: (() -> Void)? = nil,
        onInspect: @escaping () -> Void,
        onReannounce: @escaping () -> Void,
        onRecheck: @escaping () -> Void,
        onQueuePriority: @escaping (QueuePriorityAction) -> Void,
        onSetCategory: @escaping (String) -> Void,
        onSetTag: @escaping (String, Bool) -> Void,
        onNewLabel: @escaping (LabelEditorRequest.Kind) -> Void,
        onCopyMagnet: (() -> Void)? = nil,
        onExportTorrent: (() -> Void)? = nil,
        onRemove: @escaping () -> Void
    ) {
        self.targetCount = max(targetCount, 1)
        self.queueingEnabled = queueingEnabled
        self.labels = labels
        self.onTogglePause = onTogglePause
        self.onForceStart = onForceStart
        self.onReveal = onReveal
        self.onPlay = onPlay
        self.onInspect = onInspect
        self.onReannounce = onReannounce
        self.onRecheck = onRecheck
        self.onQueuePriority = onQueuePriority
        self.onSetCategory = onSetCategory
        self.onSetTag = onSetTag
        self.onNewLabel = onNewLabel
        self.onCopyMagnet = onCopyMagnet
        self.onExportTorrent = onExportTorrent
        self.onRemove = onRemove
    }
}

public struct TorrentRowView: View, Equatable {
    public let item: TorrentItem
    public let isSelected: Bool
    /// True while the list has keyboard focus. Like a native table, a
    /// focused selection uses the accent tint and an unfocused one turns gray.
    public let isSelectionEmphasized: Bool
    public let revealActionsOnHover: Bool
    public let onSelect: ((SelectionModifier) -> Void)?
    public let onDoubleClick: (() -> Void)?
    public let onTogglePause: () -> Void
    public let onReveal: () -> Void
    public let onInspect: () -> Void
    public let onRemove: () -> Void
    public let contextActions: TorrentRowContextActions?

    @State private var isHovered: Bool = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    public static func == (lhs: TorrentRowView, rhs: TorrentRowView) -> Bool {
        lhs.item == rhs.item
            && lhs.isSelected == rhs.isSelected
            && lhs.isSelectionEmphasized == rhs.isSelectionEmphasized
            && lhs.revealActionsOnHover == rhs.revealActionsOnHover
            && lhs.contextActions?.targetCount == rhs.contextActions?.targetCount
            && lhs.contextActions?.queueingEnabled == rhs.contextActions?.queueingEnabled
            && lhs.contextActions?.labels == rhs.contextActions?.labels
    }

    public init(
        item: TorrentItem,
        isSelected: Bool = false,
        isSelectionEmphasized: Bool = true,
        revealActionsOnHover: Bool = false,
        onSelect: ((SelectionModifier) -> Void)? = nil,
        onDoubleClick: (() -> Void)? = nil,
        onTogglePause: @escaping () -> Void,
        onReveal: @escaping () -> Void,
        onInspect: @escaping () -> Void,
        onRemove: @escaping () -> Void,
        contextActions: TorrentRowContextActions? = nil
    ) {
        self.item = item
        self.isSelected = isSelected
        self.isSelectionEmphasized = isSelectionEmphasized
        self.revealActionsOnHover = revealActionsOnHover
        self.onSelect = onSelect
        self.onDoubleClick = onDoubleClick
        self.onTogglePause = onTogglePause
        self.onReveal = onReveal
        self.onInspect = onInspect
        self.onRemove = onRemove
        self.contextActions = contextActions
    }

    private var barTint: Color {
        if item.state.isError { return .red }
        if item.state.isPaused { return Color.secondary.opacity(0.6) }
        if item.isCompleted { return .green }
        return StatusPalette.download
    }

    private var showActionButtons: Bool {
        !revealActionsOnHover || isHovered || isSelected
    }

    /// Spelled-out swarm counts; qBittorrent's "peers" are its leechers.
    public static func swarmSummary(seeds: Int, peers: Int) -> String {
        let seedText = seeds == 1 ? "1 seed" : "\(seeds) seeds"
        let peerText = peers == 1 ? "1 peer" : "\(peers) peers"
        return "\(seedText) · \(peerText)"
    }

    private var metadataLine: String {
        var parts: [String] = [TorrentFormatters.formatPercent(item.progress)]
        let total = TorrentFormatters.formatBytes(item.effectiveTotalBytes)
        if item.isCompleted {
            parts.append(total)
            parts.append(item.state.isPaused ? "Paused" : "Seeding")
            if item.upspeed > 0 {
                parts.append("↑ \(TorrentFormatters.formatSpeed(item.upspeed))")
            }
            parts.append("Ratio \(TorrentFormatters.formatRatio(item.ratio))")
        } else {
            let done = TorrentFormatters.formatBytes(item.downloadedBytes)
            parts.append("\(done) of \(total)")
            if item.state.isPaused {
                parts.append("Paused")
            } else if item.state.isError {
                parts.append(item.state.displayLabel)
            } else {
                if item.dlspeed > 0 {
                    parts.append("↓ \(TorrentFormatters.formatSpeed(item.dlspeed))")
                } else {
                    parts.append(item.state.displayLabel)
                }
                if let eta = TorrentFormatters.formatETA(item.eta) {
                    parts.append(eta)
                }
            }
        }
        if item.numSeeds > 0 || item.numLeechs > 0 {
            parts.append(Self.swarmSummary(seeds: item.numSeeds, peers: item.numLeechs))
        }
        return parts.joined(separator: " · ")
    }

    public var body: some View {
        HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 5) {
                    if item.priority > 0 {
                        Text("#\(item.priority)")
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(Color.supportingText)
                            .help("Queue position")
                    }
                    Text(item.name)
                        .font(.body.weight(.medium))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .help(item.name)
                    if item.forceStart {
                        Image(systemName: "bolt.fill")
                            .font(.subheadline)
                            .foregroundStyle(.orange)
                            .help("Force Start is on")
                            .accessibilityLabel("Force Start on")
                    }
                    if item.isPrivate == true {
                        Image(systemName: "lock.fill")
                            .font(.subheadline)
                            .foregroundStyle(.indigo)
                            .help("Private torrent")
                            .accessibilityLabel("Private torrent")
                    }
                }

                Capsule()
                    .fill(Color(nsColor: .separatorColor).opacity(0.45))
                    .overlay(alignment: .leading) {
                        Capsule()
                            .fill(barTint)
                            .scaleEffect(x: max(0, min(1, item.progress)), y: 1, anchor: .leading)
                            .animation(reduceMotion ? nil : .linear(duration: 0.9), value: item.progress)
                    }
                    .clipShape(Capsule())
                    .frame(height: 5)

                HStack(spacing: 4) {
                    if item.state.isError {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.subheadline)
                            .foregroundStyle(.red)
                            .accessibilityHidden(true)
                    }
                    Text(metadataLine)
                        .font(.subheadline.monospacedDigit())
                        .foregroundStyle(Color.supportingText)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .help(metadataLine)
                }
            }

            if showActionButtons {
                HStack(spacing: 2) {
                    rowButton(
                        symbol: item.state.isPaused ? "play.fill" : "pause.fill",
                        help: item.state.isPaused ? "Resume" : "Pause",
                        accessibilityLabel: item.state.isPaused ? "Resume \(item.name)" : "Pause \(item.name)",
                        action: onTogglePause
                    )
                    rowButton(
                        symbol: "folder",
                        help: "Show in Finder",
                        accessibilityLabel: "Show \(item.name) in Finder",
                        action: onReveal
                    )
                    rowButton(
                        symbol: "sidebar.right",
                        help: "Show in Inspector (⌘I)",
                        accessibilityLabel: "Inspect \(item.name)",
                        action: onInspect
                    )
                }
                .transition(.opacity)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .background(rowBackground)
        .contentShape(Rectangle())
        .onHover { hovering in
            withAnimation(Motion.feedback) {
                isHovered = hovering
            }
        }
        // Selection fires on the first click. The double-click recognizer runs
        // alongside it instead of making every single click wait out the
        // double-click interval first.
        .onTapGesture {
            guard let onSelect else { return }
            let flags = NSEvent.modifierFlags
            if flags.contains(.shift) {
                onSelect(.range)
            } else if flags.contains(.command) {
                onSelect(.toggle)
            } else {
                onSelect(.single)
            }
        }
        .simultaneousGesture(
            TapGesture(count: 2).onEnded {
                if let onDoubleClick {
                    onDoubleClick()
                } else {
                    onInspect()
                }
            }
        )
        .contextMenu {
            if let ctx = contextActions {
                let bulkSuffix = ctx.targetCount > 1 ? " \(ctx.targetCount) Torrents" : ""
                Button {
                    ctx.onTogglePause()
                } label: {
                    Label(
                        item.state.isPaused ? "Resume\(bulkSuffix)" : "Pause\(bulkSuffix)",
                        systemImage: item.state.isPaused ? "play.fill" : "pause.fill"
                    )
                }
                Button {
                    ctx.onForceStart(!item.forceStart)
                } label: {
                    Label(
                        item.forceStart ? "Disable Force Start\(bulkSuffix)" : "Force Start\(bulkSuffix)",
                        systemImage: "bolt.fill"
                    )
                }
                Divider()
                if ctx.targetCount == 1 {
                    if let onPlay = ctx.onPlay, item.isCompleted {
                        Button(action: onPlay) {
                            Label("Play", systemImage: "play.rectangle")
                        }
                    }
                    Button(action: ctx.onReveal) {
                        Label("Show in Finder", systemImage: "folder")
                    }
                }
                Button(action: ctx.onInspect) {
                    Label(
                        ctx.targetCount > 1 ? "Inspect \(ctx.targetCount) Torrents…" : "Inspect…",
                        systemImage: "sidebar.right"
                    )
                }
                Divider()
                Button(action: ctx.onReannounce) {
                    Label("Reannounce\(bulkSuffix)", systemImage: "antenna.radiowaves.left.and.right")
                }
                Button(action: ctx.onRecheck) {
                    Label("Recheck\(bulkSuffix)", systemImage: "checkmark.arrow.trianglehead.counterclockwise")
                }
                Menu("Queue\(bulkSuffix)") {
                    Button("Move to Top") { ctx.onQueuePriority(.top) }
                    Button("Move Up") { ctx.onQueuePriority(.increase) }
                    Button("Move Down") { ctx.onQueuePriority(.decrease) }
                    Button("Move to Bottom") { ctx.onQueuePriority(.bottom) }
                }
                .disabled(!ctx.queueingEnabled)
                Menu("Category\(bulkSuffix)") {
                    CategoryMenuItems(
                        categories: ctx.labels.categories,
                        current: item.category,
                        onSet: ctx.onSetCategory,
                        onNew: { ctx.onNewLabel(.category) }
                    )
                }
                Menu("Tags\(bulkSuffix)") {
                    TagMenuItems(
                        tags: ctx.labels.tags,
                        current: item.tagList,
                        onSet: ctx.onSetTag,
                        onNew: { ctx.onNewLabel(.tag) }
                    )
                }
                if ctx.targetCount == 1 {
                    Divider()
                    if let onCopyMagnet = ctx.onCopyMagnet, !(item.magnetUri ?? "").isEmpty {
                        Button(action: onCopyMagnet) {
                            Label("Copy Magnet Link", systemImage: "link")
                        }
                    }
                    if let onExport = ctx.onExportTorrent {
                        Button(action: onExport) {
                            Label("Export .torrent…", systemImage: "square.and.arrow.up")
                        }
                    }
                }
                Divider()
                Button(role: .destructive, action: ctx.onRemove) {
                    Label("Remove\(bulkSuffix)…", systemImage: "trash")
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(isSelected ? [.isSelected] : [])
        .accessibilityAction(named: item.state.isPaused ? "Resume" : "Pause", onTogglePause)
        .accessibilityAction(named: "Show in Finder", onReveal)
        .accessibilityAction(named: "Inspect", onInspect)
        .accessibilityAction(named: "Remove", onRemove)
    }

    private var rowBackground: Color {
        if isSelected {
            return isSelectionEmphasized ? Color.accentColor.opacity(0.16) : Color.primary.opacity(0.07)
        }
        return isHovered ? Color.primary.opacity(0.04) : Color.clear
    }

    /// A 24 pt borderless icon button, the same style for every row action.
    private func rowButton(
        symbol: String,
        help: String,
        accessibilityLabel: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: 24, height: 24)
                .contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        .help(help)
        .accessibilityLabel(accessibilityLabel)
    }
}

// MARK: - Fail-Closed Queue Banner

public struct QueuedTorrentsBannerView: View {
    public let items: [QueuedTorrentItem]
    public let compact: Bool
    public let onRemoveItem: (UUID) -> Void
    public let onClearAll: () -> Void

    /// The banner lists what is held and offers discarding it. Starting the
    /// VPN is the window's single primary action ("Start VPN & Add 2"), so
    /// the banner no longer repeats a competing start button.
    public init(
        items: [QueuedTorrentItem],
        compact: Bool = false,
        onRemoveItem: @escaping (UUID) -> Void,
        onClearAll: @escaping () -> Void
    ) {
        self.items = items
        self.compact = compact
        self.onRemoveItem = onRemoveItem
        self.onClearAll = onClearAll
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: "lock.shield.fill")
                    .font(.system(size: compact ? 14 : 16))
                    .foregroundStyle(.orange)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 1) {
                    Text(
                        items.count == 1
                            ? "1 Torrent Queued Safely"
                            : "\(items.count) Torrents Queued Safely"
                    )
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(.primary)
                    Text("Added automatically once the VPN is verified.")
                        .font(.subheadline)
                        .foregroundStyle(.primary.opacity(0.75))
                }
                Spacer(minLength: 0)
                Button("Discard All", role: .destructive, action: onClearAll)
                    .buttonStyle(.bordered)
                    .controlSize(.small)
            }

            VStack(spacing: 4) {
                ForEach(items) { queued in
                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 0) {
                            Text(queued.source.displayName)
                                .font(.subheadline)
                                .foregroundStyle(.primary)
                                .truncationMode(.middle)
                            Text(queued.source.sourceLabel)
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                                .truncationMode(.middle)
                        }
                        .lineLimit(1)
                        Spacer(minLength: 4)
                        Button {
                            onRemoveItem(queued.id)
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 13))
                                .foregroundStyle(.secondary)
                                .frame(width: 22, height: 22)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.borderless)
                        .help("Discard")
                        .accessibilityLabel("Discard \(queued.source.displayName)")
                    }
                    .padding(.leading, 8)
                    .padding(.trailing, 2)
                    .padding(.vertical, 2)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(Color(nsColor: .windowBackgroundColor).opacity(0.85))
                    )
                }
            }
        }
        .padding(compact ? 10 : 12)
        .tintedPanel(.orange)
    }
}

// MARK: - Inline Auth Card

@MainActor
private final class TorrentConnectCardModel: ObservableObject {
    @Published var password: String = ""
}

public struct TorrentConnectCardView: View {
    public let reason: String?
    public let isSigningIn: Bool
    public let onSignIn: (String) -> Void

    @StateObject private var model = TorrentConnectCardModel()

    public init(
        reason: String?,
        isSigningIn: Bool,
        onSignIn: @escaping (String) -> Void
    ) {
        self.reason = reason
        self.isSigningIn = isSigningIn
        self.onSignIn = onSignIn
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "key.fill")
                    .font(.system(size: 15))
                    .foregroundStyle(.secondary)
                    .padding(.top, 2)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Sign In to qBittorrent")
                        .font(.callout.weight(.semibold))
                    Text("Enter the qBittorrent admin password to see transfers here. It’s saved in a file only your user account can read.")
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
                        .fixedSize(horizontal: false, vertical: true)
                    if let reason {
                        Label {
                            Text(reason)
                                .foregroundStyle(.primary)
                        } icon: {
                            Image(systemName: "exclamationmark.circle.fill")
                                .foregroundStyle(.red)
                        }
                        .font(.subheadline)
                        .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }

            HStack(spacing: 8) {
                SecureField("Password", text: $model.password)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit {
                        let value = model.password
                        guard !value.isEmpty, !isSigningIn else { return }
                        onSignIn(value)
                    }
                Button {
                    let value = model.password
                    guard !value.isEmpty, !isSigningIn else { return }
                    onSignIn(value)
                } label: {
                    if isSigningIn {
                        ProgressView()
                            .controlSize(.small)
                    } else {
                        Text("Sign In & Save")
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(model.password.isEmpty || isSigningIn)
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .windowBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
    }
}

// MARK: - Add Torrent Confirmation Sheet

@MainActor
final class AddTorrentSheetModel: ObservableObject {
    @Published var subfolder: String = ""
    @Published var startPaused: Bool = false
    @Published var selectedFileIndices: Set<Int>
    @Published private(set) var category: String = ""

    init(source: IncomingTorrentSource) {
        self.selectedFileIndices = Set(source.files.map(\.index))
    }

    /// Fills in the category's folder, unless the user typed another one: qBittorrent
    /// always gets an explicit path, so the category alone wouldn't decide it.
    func chooseCategory(_ name: String, from categories: [TorrentCategory]) {
        func folder(of name: String) -> String {
            categories.first { $0.name == name }?.subfolder ?? ""
        }
        if subfolder.isEmpty || subfolder == folder(of: category) {
            subfolder = folder(of: name)
        }
        category = name
    }
}

public struct AddTorrentSheetView: View {
    public let source: IncomingTorrentSource
    public let vpnIsReady: Bool
    /// A leaked stack may still be running, so the sheet offers no start.
    public let isLeakStopUnconfirmed: Bool
    public let trackerMode: TrackerMode
    /// The Mac folder that the container's `/downloads` maps to, for example
    /// `/Users/me/Downloads/Torrents`. Shown instead of the container path.
    public let hostDownloadsPath: String?
    /// Categories that save inside the downloads folder. No picker without any.
    public let categories: [TorrentCategory]
    public let onCancel: () -> Void
    public let onSubmit: (AddTorrentOptions, Bool) -> Void

    @StateObject private var model: AddTorrentSheetModel

    public init(
        source: IncomingTorrentSource,
        vpnIsReady: Bool,
        isLeakStopUnconfirmed: Bool = false,
        trackerMode: TrackerMode = .publicTrackers,
        hostDownloadsPath: String? = nil,
        categories: [TorrentCategory] = [],
        onCancel: @escaping () -> Void,
        onSubmit: @escaping (AddTorrentOptions, Bool) -> Void
    ) {
        self.source = source
        self.vpnIsReady = vpnIsReady
        self.isLeakStopUnconfirmed = isLeakStopUnconfirmed
        self.trackerMode = trackerMode
        self.hostDownloadsPath = hostDownloadsPath
        self.categories = categories.filter { $0.subfolder != nil }
        self.onCancel = onCancel
        self.onSubmit = onSubmit
        _model = StateObject(wrappedValue: AddTorrentSheetModel(source: source))
    }

    /// `~/Downloads/Torrents/` for display, or a generic name when unknown.
    public static func downloadsPrefix(hostPath: String?) -> String {
        guard let hostPath, !hostPath.isEmpty else {
            return "Downloads folder/"
        }
        let abbreviated = (hostPath as NSString).abbreviatingWithTildeInPath
        return abbreviated.hasSuffix("/") ? abbreviated : abbreviated + "/"
    }

    private var trackerMismatchWarning: (title: String, message: String)? {
        if trackerMode == .publicTrackers && source.isPrivate == true {
            return (
                "Private Torrent in Public Tracker Mode",
                "Global DHT, PeX, and public tracker sync are active, and many private trackers require Private Trackers mode. To switch, cancel and change Tracker Mode in Settings → Transfers."
            )
        }
        if trackerMode == .privateTrackers && source.isMagnet {
            return (
                "Magnet Link in Private Tracker Mode",
                "DHT, PeX, and public tracker injection are off, so this magnet finds peers only through trackers listed in the link. If it lists none, add the .torrent file from your tracker instead."
            )
        }
        if trackerMode == .privateTrackers && source.isPrivate == false {
            return (
                "Public Torrent in Private Tracker Mode",
                "DHT, PeX, and public tracker injection are off, so this public torrent may find few peers. For public torrents, switch Tracker Mode to Public in Settings → Transfers."
            )
        }
        return nil
    }

    private var subfolderValidationError: String? {
        if case let .failure(err) = TorrentInputParser.validateSubfolder(model.subfolder) {
            return err.localizedDescription
        }
        return nil
    }

    private var selectedTotalBytes: Int64 {
        source.files
            .filter { model.selectedFileIndices.contains($0.index) }
            .reduce(0) { $0 + $1.size }
    }

    private var canSubmit: Bool {
        subfolderValidationError == nil && (source.files.isEmpty || !model.selectedFileIndices.isEmpty)
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Add Torrent")
                    .font(.headline)
                Text("\(source.displayName) · \(source.sourceLabel)")
                    .font(.subheadline)
                    .foregroundStyle(Color.supportingText)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }

            Divider()

            if let mismatch = trackerMismatchWarning {
                NoticeBanner(
                    symbol: "exclamationmark.triangle.fill",
                    tint: .orange,
                    title: mismatch.title,
                    message: mismatch.message
                )
            }

            if !categories.isEmpty {
                Picker("Category", selection: Binding(
                    get: { model.category },
                    set: { model.chooseCategory($0, from: categories) }
                )) {
                    Text("None").tag("")
                    ForEach(categories) { category in
                        Text(category.displayName).tag(category.name)
                    }
                }
                .font(.callout.weight(.medium))
                .fixedSize()
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("Subfolder (optional)")
                    .font(.callout.weight(.medium))
                HStack(spacing: 6) {
                    Text(Self.downloadsPrefix(hostPath: hostDownloadsPath))
                        .font(.callout)
                        .foregroundStyle(Color.supportingText)
                        .lineLimit(1)
                        .truncationMode(.head)
                        .help(hostDownloadsPath ?? "The downloads folder chosen in Settings → Transfers")
                    TextField("Linux ISOs", text: $model.subfolder)
                        .textFieldStyle(.roundedBorder)
                }
                if let err = subfolderValidationError {
                    Label {
                        Text(err)
                            .foregroundStyle(.primary)
                    } icon: {
                        Image(systemName: "exclamationmark.circle.fill")
                            .foregroundStyle(.red)
                    }
                    .font(.subheadline)
                }
            }

            Toggle("Start paused", isOn: $model.startPaused)

            if !source.files.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("Files")
                            .font(.callout.weight(.medium))
                        Text(
                            "\(model.selectedFileIndices.count) of \(source.files.count) selected · \(TorrentFormatters.formatBytes(selectedTotalBytes))"
                        )
                        .font(.subheadline.monospacedDigit())
                        .foregroundStyle(Color.supportingText)
                        Spacer()
                        Button("Select All") {
                            model.selectedFileIndices = Set(source.files.map(\.index))
                        }
                        .buttonStyle(.link)
                        .font(.subheadline)
                        Button("Select None") {
                            model.selectedFileIndices.removeAll()
                        }
                        .buttonStyle(.link)
                        .font(.subheadline)
                    }

                    ScrollView {
                        LazyVStack(spacing: 0) {
                            ForEach(Array(source.files.enumerated()), id: \.element.id) { idx, file in
                                if idx > 0 { Divider() }
                                HStack(spacing: 8) {
                                    Toggle(
                                        isOn: Binding(
                                            get: { model.selectedFileIndices.contains(file.index) },
                                            set: { checked in
                                                if checked {
                                                    model.selectedFileIndices.insert(file.index)
                                                } else {
                                                    model.selectedFileIndices.remove(file.index)
                                                }
                                            }
                                        )
                                    ) {
                                        Text(file.path)
                                            .font(.callout)
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                            .help(file.path)
                                    }
                                    .toggleStyle(.checkbox)
                                    Spacer(minLength: 8)
                                    Text(TorrentFormatters.formatBytes(file.size))
                                        .font(.subheadline.monospacedDigit())
                                        .foregroundStyle(Color.supportingText)
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                            }
                        }
                    }
                    .frame(minHeight: 80, maxHeight: 160)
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

            if isLeakStopUnconfirmed {
                NoticeBanner(
                    symbol: "xmark.shield.fill",
                    tint: .red,
                    title: "Leak Detected — Stop Not Confirmed",
                    message: "\(StackStatus.leakStopUnconfirmedExplanation) You can add torrents after the next verified start."
                )
            } else if !vpnIsReady {
                NoticeBanner(
                    symbol: "lock.shield",
                    tint: .orange,
                    title: "VPN Not Verified",
                    message: "This torrent will be queued safely in memory and added automatically once the VPN verifies."
                )
            }

            HStack {
                Spacer()
                Button("Cancel", role: .cancel, action: onCancel)
                    .keyboardShortcut(.cancelAction)
                Button(vpnIsReady || isLeakStopUnconfirmed ? "Add Torrent" : "Start VPN & Queue") {
                    let options = AddTorrentOptions(
                        subfolder: model.subfolder,
                        startPaused: model.startPaused,
                        selectedFileIndices: source.files.isEmpty ? nil : model.selectedFileIndices,
                        category: model.category
                    )
                    onSubmit(options, !vpnIsReady)
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(!canSubmit || isLeakStopUnconfirmed)
            }
        }
        .padding(20)
        .frame(width: 440)
    }
}

// MARK: - Safe Remove Confirmation Sheet

@MainActor
private final class RemoveTorrentConfirmationModel: ObservableObject {
    @Published var deleteFiles: Bool = false
}

public struct RemoveTorrentConfirmationSheet: View {
    public let items: [TorrentItem]
    public let onCancel: () -> Void
    public let onConfirm: (Bool) -> Void

    @StateObject private var model = RemoveTorrentConfirmationModel()

    public init(
        items: [TorrentItem],
        onCancel: @escaping () -> Void,
        onConfirm: @escaping (Bool) -> Void
    ) {
        self.items = items
        self.onCancel = onCancel
        self.onConfirm = onConfirm
    }

    /// The button names what it does, so deleting files is never a side effect of "Remove".
    static func confirmTitle(count: Int, deletesFiles: Bool) -> String {
        let removal = count == 1 ? "Remove" : "Remove \(count)"
        return deletesFiles ? "\(removal) & Delete Files" : removal
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(items.count == 1 ? "Remove Torrent?" : "Remove \(items.count) Torrents?")
                .font(.headline)

            if items.count == 1, let first = items.first {
                Text("Remove “\(first.name)” from qBittorrent?")
                    .font(.callout)
                    .foregroundStyle(Color.supportingText)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Remove \(items.count) selected torrents from qBittorrent?")
                        .font(.callout)
                        .foregroundStyle(Color.supportingText)
                    ForEach(items.prefix(5)) { target in
                        Text("• \(target.name)")
                            .font(.subheadline)
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                    if items.count > 5 {
                        Text("… and \(items.count - 5) more")
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                    }
                }
            }

            Toggle("Also delete downloaded files from disk", isOn: $model.deleteFiles)
            HStack {
                Spacer()
                Button("Cancel", role: .cancel, action: onCancel)
                    .keyboardShortcut(.cancelAction)
                Button(Self.confirmTitle(count: items.count, deletesFiles: model.deleteFiles), role: .destructive) {
                    onConfirm(model.deleteFiles)
                }
                .buttonStyle(.borderedProminent)
                .tint(.red)
            }
        }
        .padding(20)
        .frame(width: 400)
    }
}
