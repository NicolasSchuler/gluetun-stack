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
    public let onTogglePause: () -> Void
    public let onForceStart: (Bool) -> Void
    public let onReveal: () -> Void
    public let onPlay: (() -> Void)?
    public let onInspect: () -> Void
    public let onReannounce: () -> Void
    public let onRecheck: () -> Void
    public let onQueuePriority: (QueuePriorityAction) -> Void
    public let onCopyMagnet: (() -> Void)?
    public let onExportTorrent: (() -> Void)?
    public let onRemove: () -> Void

    public init(
        targetCount: Int = 1,
        queueingEnabled: Bool = false,
        onTogglePause: @escaping () -> Void,
        onForceStart: @escaping (Bool) -> Void,
        onReveal: @escaping () -> Void,
        onPlay: (() -> Void)? = nil,
        onInspect: @escaping () -> Void,
        onReannounce: @escaping () -> Void,
        onRecheck: @escaping () -> Void,
        onQueuePriority: @escaping (QueuePriorityAction) -> Void,
        onCopyMagnet: (() -> Void)? = nil,
        onExportTorrent: (() -> Void)? = nil,
        onRemove: @escaping () -> Void
    ) {
        self.targetCount = max(targetCount, 1)
        self.queueingEnabled = queueingEnabled
        self.onTogglePause = onTogglePause
        self.onForceStart = onForceStart
        self.onReveal = onReveal
        self.onPlay = onPlay
        self.onInspect = onInspect
        self.onReannounce = onReannounce
        self.onRecheck = onRecheck
        self.onQueuePriority = onQueuePriority
        self.onCopyMagnet = onCopyMagnet
        self.onExportTorrent = onExportTorrent
        self.onRemove = onRemove
    }
}

public struct TorrentRowView: View, Equatable {
    public let item: TorrentItem
    public let compact: Bool
    public let isSelected: Bool
    public let revealActionsOnHover: Bool
    public let onSelect: ((SelectionModifier) -> Void)?
    public let onDoubleClick: (() -> Void)?
    public let onTogglePause: () -> Void
    public let onReveal: () -> Void
    public let onInspect: () -> Void
    public let onRemove: () -> Void
    public let contextActions: TorrentRowContextActions?

    @State private var isHovered: Bool = false

    public static func == (lhs: TorrentRowView, rhs: TorrentRowView) -> Bool {
        lhs.item == rhs.item
            && lhs.compact == rhs.compact
            && lhs.isSelected == rhs.isSelected
            && lhs.revealActionsOnHover == rhs.revealActionsOnHover
            && lhs.contextActions?.targetCount == rhs.contextActions?.targetCount
            && lhs.contextActions?.queueingEnabled == rhs.contextActions?.queueingEnabled
    }

    public init(
        item: TorrentItem,
        compact: Bool = false,
        isSelected: Bool = false,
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
        self.compact = compact
        self.isSelected = isSelected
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
        return .accentColor
    }

    private var showActionButtons: Bool {
        !revealActionsOnHover || isHovered || isSelected
    }

    private var metadataLine: String {
        if compact {
            if item.state.isError {
                return "\(item.state.displayLabel) · \(TorrentFormatters.formatPercent(item.progress))"
            }
            if item.state.isPaused {
                return "Paused · \(TorrentFormatters.formatBytes(item.effectiveTotalBytes))"
            }
            if item.isCompleted {
                let up = item.upspeed > 0 ? " · ↑ \(TorrentFormatters.formatSpeed(item.upspeed))" : ""
                return "Seeding\(up)"
            }
            var parts: [String] = []
            if item.dlspeed > 0 {
                parts.append("↓ \(TorrentFormatters.formatSpeed(item.dlspeed))")
            } else {
                parts.append(item.state.displayLabel)
            }
            if let eta = TorrentFormatters.formatETA(item.eta) {
                parts.append(eta)
            } else {
                parts.append(TorrentFormatters.formatPercent(item.progress))
            }
            return parts.joined(separator: " · ")
        }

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
            parts.append("\(done) / \(total)")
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
            parts.append("S:\(item.numSeeds) P:\(item.numLeechs)")
        }
        return parts.joined(separator: " · ")
    }

    public var body: some View {
        HStack(alignment: .center, spacing: compact ? 8 : 10) {
            VStack(alignment: .leading, spacing: compact ? 3 : 5) {
                HStack(spacing: 5) {
                    if !compact && item.priority > 0 {
                        Text("#\(item.priority)")
                            .font(.system(size: 10, weight: .medium).monospacedDigit())
                            .foregroundStyle(.tertiary)
                    }
                    Text(item.name)
                        .font(compact ? .caption.weight(.semibold) : .callout.weight(.semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    if !compact && item.forceStart {
                        Image(systemName: "bolt.fill")
                            .font(.system(size: 9))
                            .foregroundStyle(.orange)
                            .help("Force Start active")
                    }
                    if !compact && item.isPrivate == true {
                        Image(systemName: "lock.fill")
                            .font(.system(size: 9))
                            .foregroundStyle(.indigo)
                            .help("Private torrent")
                    }
                }

                Capsule()
                    .fill(Color(nsColor: .separatorColor).opacity(0.45))
                    .overlay(alignment: .leading) {
                        Capsule()
                            .fill(barTint)
                            .scaleEffect(x: max(0, min(1, item.progress)), y: 1, anchor: .leading)
                    }
                    .clipShape(Capsule())
                    .frame(height: compact ? 4 : 5)

                Text(metadataLine)
                    .font((compact ? Font.caption2 : Font.caption).monospacedDigit())
                    .foregroundStyle(item.state.isError ? .red : .secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }

            if showActionButtons {
                HStack(spacing: compact ? 2 : 4) {
                    Button(action: onTogglePause) {
                        Image(systemName: item.state.isPaused ? "play.fill" : "pause.fill")
                            .font(.system(size: compact ? 10 : 11))
                            .frame(width: compact ? 20 : 24, height: compact ? 20 : 24)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .help(item.state.isPaused ? "Resume" : "Pause")
                    .accessibilityLabel(item.state.isPaused ? "Resume \(item.name)" : "Pause \(item.name)")

                    Button(action: onReveal) {
                        Image(systemName: "folder")
                            .font(.system(size: compact ? 10 : 11))
                            .frame(width: compact ? 20 : 24, height: compact ? 20 : 24)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .help("Reveal in Finder")
                    .accessibilityLabel("Reveal \(item.name) in Finder")

                    Button(action: onInspect) {
                        Image(systemName: "sidebar.right")
                            .font(.system(size: compact ? 10 : 11))
                            .frame(width: compact ? 20 : 24, height: compact ? 20 : 24)
                    }
                    .buttonStyle(.borderless)
                    .help("Inspect Torrent Details (⌘I)")
                    .accessibilityLabel("Inspect \(item.name)")

                    if compact {
                        Button(action: onRemove) {
                            Image(systemName: "xmark")
                                .font(.system(size: 9, weight: .semibold))
                                .frame(width: 18, height: 18)
                        }
                        .buttonStyle(.borderless)
                        .foregroundStyle(.secondary)
                        .help("Remove Torrent")
                        .accessibilityLabel("Remove \(item.name)")
                    }
                }
                .transition(.opacity)
            }
        }
        .padding(.horizontal, compact ? 10 : 14)
        .padding(.vertical, compact ? 7 : 9)
        .background(
            isSelected
                ? Color.accentColor.opacity(0.14)
                : (isHovered && !compact ? Color.primary.opacity(0.04) : Color.clear)
        )
        .contentShape(Rectangle())
        .onHover { hovering in
            isHovered = hovering
        }
        .onTapGesture(count: 2) {
            if let onDoubleClick {
                onDoubleClick()
            } else {
                onInspect()
            }
        }
        .onTapGesture(count: 1) {
            if let onSelect {
                let flags = NSEvent.modifierFlags
                if flags.contains(.shift) {
                    onSelect(.range)
                } else if flags.contains(.command) {
                    onSelect(.toggle)
                } else {
                    onSelect(.single)
                }
            }
        }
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
                        Label("Reveal in Finder", systemImage: "folder")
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
                    Label("Force Reannounce\(bulkSuffix)", systemImage: "antenna.radiowaves.left.and.right")
                }
                Button(action: ctx.onRecheck) {
                    Label("Force Recheck\(bulkSuffix)", systemImage: "checkmark.arrow.trianglehead.counterclockwise")
                }
                Menu("Queue\(bulkSuffix)") {
                    Button("Move to Top") { ctx.onQueuePriority(.top) }
                    Button("Move Up") { ctx.onQueuePriority(.increase) }
                    Button("Move Down") { ctx.onQueuePriority(.decrease) }
                    Button("Move to Bottom") { ctx.onQueuePriority(.bottom) }
                }
                .disabled(!ctx.queueingEnabled)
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
        .accessibilityAddTraits(isSelected ? [.isSelected] : [])
        .accessibilityAction(named: item.state.isPaused ? "Resume" : "Pause", onTogglePause)
        .accessibilityAction(named: "Reveal in Finder", onReveal)
        .accessibilityAction(named: "Inspect", onInspect)
        .accessibilityAction(named: "Remove", onRemove)
    }
}

// MARK: - Fail-Closed Queue Banner

public struct QueuedTorrentsBannerView: View {
    public let items: [QueuedTorrentItem]
    public let compact: Bool
    public let startButtonTitle: String
    public let canStartVPN: Bool
    public let onStartAndAdd: () -> Void
    public let onRemoveItem: (UUID) -> Void
    public let onClearAll: () -> Void

    public init(
        items: [QueuedTorrentItem],
        compact: Bool = false,
        startButtonTitle: String,
        canStartVPN: Bool = true,
        onStartAndAdd: @escaping () -> Void,
        onRemoveItem: @escaping (UUID) -> Void,
        onClearAll: @escaping () -> Void
    ) {
        self.items = items
        self.compact = compact
        self.startButtonTitle = startButtonTitle
        self.canStartVPN = canStartVPN
        self.onStartAndAdd = onStartAndAdd
        self.onRemoveItem = onRemoveItem
        self.onClearAll = onClearAll
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: "lock.shield.fill")
                    .font(.system(size: compact ? 14 : 16))
                    .foregroundStyle(.orange)
                VStack(alignment: .leading, spacing: 1) {
                    Text(
                        items.count == 1
                            ? "1 Torrent Queued Safely"
                            : "\(items.count) Torrents Queued Safely"
                    )
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(.primary)
                    Text("Will be added automatically once VPN verifies.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
            }

            VStack(spacing: 4) {
                ForEach(items) { queued in
                    HStack(spacing: 8) {
                        Text("\(queued.source.displayName) (\(queued.source.sourceLabel))")
                            .font(.caption)
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                        Spacer(minLength: 4)
                        Button {
                            onRemoveItem(queued.id)
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 9, weight: .semibold))
                        }
                        .buttonStyle(.borderless)
                        .foregroundStyle(.secondary)
                        .accessibilityLabel("Discard \(queued.source.displayName)")
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(Color(nsColor: .windowBackgroundColor).opacity(0.85))
                    )
                }
            }

            HStack(spacing: 10) {
                Button(action: onStartAndAdd) {
                    Label(startButtonTitle, systemImage: "play.fill")
                }
                .buttonStyle(.borderedProminent)
                .controlSize(compact ? .small : .regular)
                .disabled(!canStartVPN)

                Button("Discard All", action: onClearAll)
                    .buttonStyle(.link)
                    .font(.caption)
                Spacer(minLength: 0)
            }
        }
        .padding(compact ? 10 : 12)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color.orange.opacity(0.11))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color.orange.opacity(0.35), lineWidth: 1)
        )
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
    public let compact: Bool
    public let onSignIn: (String) -> Void

    @StateObject private var model = TorrentConnectCardModel()

    public init(
        reason: String?,
        isSigningIn: Bool,
        compact: Bool = false,
        onSignIn: @escaping (String) -> Void
    ) {
        self.reason = reason
        self.isSigningIn = isSigningIn
        self.compact = compact
        self.onSignIn = onSignIn
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "key.fill")
                    .font(.system(size: compact ? 13 : 15))
                    .foregroundStyle(.secondary)
                    .padding(.top, 2)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Connect Transfer HUD")
                        .font(.callout.weight(.semibold))
                    Text(
                        reason
                            ?? "Enter your qBittorrent admin password (stored mode-600 locally)."
                    )
                    .font(.caption)
                    .foregroundStyle(reason != nil ? .red : .secondary)
                    .fixedSize(horizontal: false, vertical: true)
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
                .controlSize(compact ? .small : .regular)
                .disabled(model.password.isEmpty || isSigningIn)
            }
        }
        .padding(compact ? 10 : 14)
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
private final class AddTorrentSheetModel: ObservableObject {
    @Published var subfolder: String = ""
    @Published var startPaused: Bool = false
    @Published var selectedFileIndices: Set<Int>

    init(source: IncomingTorrentSource) {
        self.selectedFileIndices = Set(source.files.map(\.index))
    }
}

public struct AddTorrentSheetView: View {
    public let source: IncomingTorrentSource
    public let vpnIsReady: Bool
    public let trackerMode: TrackerMode
    public let onCancel: () -> Void
    public let onSubmit: (AddTorrentOptions, Bool) -> Void

    @StateObject private var model: AddTorrentSheetModel

    public init(
        source: IncomingTorrentSource,
        vpnIsReady: Bool,
        trackerMode: TrackerMode = .publicTrackers,
        onCancel: @escaping () -> Void,
        onSubmit: @escaping (AddTorrentOptions, Bool) -> Void
    ) {
        self.source = source
        self.vpnIsReady = vpnIsReady
        self.trackerMode = trackerMode
        self.onCancel = onCancel
        self.onSubmit = onSubmit
        _model = StateObject(wrappedValue: AddTorrentSheetModel(source: source))
    }

    private var trackerMismatchWarning: (title: String, message: String)? {
        if trackerMode == .publicTrackers && source.isPrivate == true {
            return (
                "Private Torrent in Public Tracker Mode",
                "Global DHT, PeX, and public tracker sync are active. Many private trackers require Private Trackers mode."
            )
        }
        if trackerMode == .privateTrackers && (source.isMagnet || source.isPrivate == false) {
            return (
                source.isMagnet
                    ? "Magnet Link in Private Tracker Mode"
                    : "Public Torrent in Private Tracker Mode",
                "DHT, PeX, and automatic public tracker injection are disabled in Private Trackers mode."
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
                    .font(.caption)
                    .foregroundStyle(.secondary)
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

            VStack(alignment: .leading, spacing: 6) {
                Text("Subfolder (optional)")
                    .font(.callout.weight(.medium))
                HStack(spacing: 6) {
                    Text("/downloads/")
                        .font(.callout.monospaced())
                        .foregroundStyle(.secondary)
                    TextField("Linux ISOs", text: $model.subfolder)
                        .textFieldStyle(.roundedBorder)
                }
                if let err = subfolderValidationError {
                    Text(err)
                        .font(.caption)
                        .foregroundStyle(.red)
                }
            }

            Toggle("Start paused", isOn: $model.startPaused)

            if !source.files.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text(
                            "FILES (\(model.selectedFileIndices.count) OF \(source.files.count) SELECTED · \(TorrentFormatters.formatBytes(selectedTotalBytes)))"
                        )
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                        Spacer()
                        Button("All") {
                            model.selectedFileIndices = Set(source.files.map(\.index))
                        }
                        .buttonStyle(.link)
                        .font(.caption)
                        Text("·")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Button("None") {
                            model.selectedFileIndices.removeAll()
                        }
                        .buttonStyle(.link)
                        .font(.caption)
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
                                    }
                                    .toggleStyle(.checkbox)
                                    Spacer(minLength: 8)
                                    Text(TorrentFormatters.formatBytes(file.size))
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(.secondary)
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

            if !vpnIsReady {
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
                Button(vpnIsReady ? "Add Torrent" : "Start VPN & Queue") {
                    let options = AddTorrentOptions(
                        subfolder: model.subfolder,
                        startPaused: model.startPaused,
                        selectedFileIndices: source.files.isEmpty ? nil : model.selectedFileIndices
                    )
                    onSubmit(options, !vpnIsReady)
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(!canSubmit)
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
        item: TorrentItem,
        onCancel: @escaping () -> Void,
        onConfirm: @escaping (Bool) -> Void
    ) {
        self.items = [item]
        self.onCancel = onCancel
        self.onConfirm = onConfirm
    }

    public init(
        items: [TorrentItem],
        onCancel: @escaping () -> Void,
        onConfirm: @escaping (Bool) -> Void
    ) {
        self.items = items
        self.onCancel = onCancel
        self.onConfirm = onConfirm
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(items.count == 1 ? "Remove Torrent?" : "Remove \(items.count) Torrents?")
                .font(.headline)

            if items.count == 1, let first = items.first {
                Text("Remove '\(first.name)' from qBittorrent?")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Remove \(items.count) selected torrents from qBittorrent?")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                    ForEach(items.prefix(5)) { target in
                        Text("• \(target.name)")
                            .font(.caption)
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                    if items.count > 5 {
                        Text("… and \(items.count - 5) more")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Toggle("Also delete downloaded files from disk", isOn: $model.deleteFiles)
            HStack {
                Spacer()
                Button("Cancel", role: .cancel, action: onCancel)
                    .keyboardShortcut(.cancelAction)
                Button(items.count == 1 ? "Remove" : "Remove \(items.count)", role: .destructive) {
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
