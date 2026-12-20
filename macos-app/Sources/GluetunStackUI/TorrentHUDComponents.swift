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

public struct TorrentRowView: View {
    public let item: TorrentItem
    public let compact: Bool
    public let onTogglePause: () -> Void
    public let onReveal: () -> Void
    public let onInspect: () -> Void
    public let onRemove: () -> Void

    public init(
        item: TorrentItem,
        compact: Bool = false,
        onTogglePause: @escaping () -> Void,
        onReveal: @escaping () -> Void,
        onInspect: @escaping () -> Void,
        onRemove: @escaping () -> Void
    ) {
        self.item = item
        self.compact = compact
        self.onTogglePause = onTogglePause
        self.onReveal = onReveal
        self.onInspect = onInspect
        self.onRemove = onRemove
    }

    private var barTint: Color {
        if item.state.isError { return .red }
        if item.state.isPaused { return Color.secondary.opacity(0.6) }
        if item.isCompleted { return .green }
        return .accentColor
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
        return parts.joined(separator: " · ")
    }

    public var body: some View {
        HStack(alignment: .center, spacing: compact ? 8 : 12) {
            VStack(alignment: .leading, spacing: compact ? 3 : 5) {
                Text(item.name)
                    .font(compact ? .caption.weight(.semibold) : .callout.weight(.semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    .truncationMode(.middle)

                GeometryReader { geo in
                    ZStack(alignment: .leading) {
                        Capsule()
                            .fill(Color(nsColor: .separatorColor).opacity(0.45))
                        Capsule()
                            .fill(barTint)
                            .frame(width: max(0, min(1, item.progress)) * geo.size.width)
                    }
                }
                .frame(height: compact ? 4 : 6)

                Text(metadataLine)
                    .font((compact ? Font.caption2 : Font.caption).monospacedDigit())
                    .foregroundStyle(item.state.isError ? .red : .secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }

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
                    Image(systemName: "ellipsis.circle")
                        .font(.system(size: compact ? 10 : 11))
                        .frame(width: compact ? 20 : 24, height: compact ? 20 : 24)
                }
                .buttonStyle(.borderless)
                .help("Torrent Details & Options")
                .accessibilityLabel("Inspect \(item.name)")

                Button(action: onRemove) {
                    Image(systemName: "xmark")
                        .font(.system(size: compact ? 9 : 10, weight: .semibold))
                        .frame(width: compact ? 18 : 22, height: compact ? 18 : 22)
                }
                .buttonStyle(.borderless)
                .foregroundStyle(.secondary)
                .help("Remove Torrent")
                .accessibilityLabel("Remove \(item.name)")
            }
        }
        .padding(.horizontal, compact ? 10 : 14)
        .padding(.vertical, compact ? 7 : 9)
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
                        VStack(spacing: 0) {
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

// MARK: - Torrent Details Inspector Sheet

@MainActor
private final class TorrentDetailsSheetModel: ObservableObject {
    @Published var downloadLimitKiB: String
    @Published var uploadLimitKiB: String
    @Published var seqDl: Bool
    @Published var firstLastPrio: Bool
    @Published var files: [TorrentFileItem]
    @Published var loadingFiles: Bool
    @Published var savedBanner: String?

    init(item: TorrentItem, initialFiles: [TorrentFileItem]?) {
        self.downloadLimitKiB = String(item.dlLimit / 1_024)
        self.uploadLimitKiB = String(item.upLimit / 1_024)
        self.seqDl = item.seqDl
        self.firstLastPrio = item.firstLastPiecePrio
        self.files = initialFiles ?? []
        self.loadingFiles = initialFiles == nil
    }
}

public struct TorrentDetailsSheetView: View {
    public let item: TorrentItem
    public let torrents: TorrentManager
    public let initialFiles: [TorrentFileItem]?
    public let onDismiss: () -> Void

    @StateObject private var model: TorrentDetailsSheetModel

    public init(
        item: TorrentItem,
        torrents: TorrentManager,
        initialFiles: [TorrentFileItem]? = nil,
        onDismiss: @escaping () -> Void
    ) {
        self.item = item
        self.torrents = torrents
        self.initialFiles = initialFiles
        self.onDismiss = onDismiss
        _model = StateObject(
            wrappedValue: TorrentDetailsSheetModel(item: item, initialFiles: initialFiles)
        )
    }

    private var selectedCount: Int {
        model.files.filter(\.isSelected).count
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 2) {
                Text(item.name)
                    .font(.headline)
                    .lineLimit(2)
                Text(
                    "\(TorrentFormatters.formatBytes(item.downloadedBytes)) / \(TorrentFormatters.formatBytes(item.effectiveTotalBytes)) · \(TorrentFormatters.formatPercent(item.progress)) · \(item.state.displayLabel)"
                )
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
            }

            Divider()

            VStack(alignment: .leading, spacing: 6) {
                Text("SPEED LIMITS (0 = UNLIMITED)")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                HStack(spacing: 10) {
                    Text("Download:")
                        .font(.callout)
                        .frame(width: 72, alignment: .leading)
                    TextField("0", text: $model.downloadLimitKiB)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 84)
                    Text("KiB/s")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                }
                HStack(spacing: 10) {
                    Text("Upload:")
                        .font(.callout)
                        .frame(width: 72, alignment: .leading)
                    TextField("0", text: $model.uploadLimitKiB)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 84)
                    Text("KiB/s")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Button("Apply") {
                        let dl = Int(model.downloadLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
                        let ul = Int(model.uploadLimitKiB.trimmingCharacters(in: .whitespaces)) ?? 0
                        Task {
                            if await torrents.setSpeedLimits(
                                hash: item.hash,
                                downloadKiBps: max(dl, 0),
                                uploadKiBps: max(ul, 0)
                            ) {
                                model.savedBanner = "Speed limits updated."
                            }
                        }
                    }
                    .controlSize(.small)
                    Spacer()
                }
                if let savedBanner = model.savedBanner {
                    Text(savedBanner)
                        .font(.caption)
                        .foregroundStyle(.green)
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("DOWNLOAD ORDER")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                Toggle(
                    "Sequential download",
                    isOn: Binding(
                        get: { model.seqDl },
                        set: { newVal in
                            model.seqDl = newVal
                            Task {
                                if !(await torrents.toggleSequentialDownload(hash: item.hash)) {
                                    model.seqDl = !newVal
                                }
                            }
                        }
                    )
                )
                Toggle(
                    "Prioritize first & last pieces",
                    isOn: Binding(
                        get: { model.firstLastPrio },
                        set: { newVal in
                            model.firstLastPrio = newVal
                            Task {
                                if !(await torrents.toggleFirstLastPiecePrio(hash: item.hash)) {
                                    model.firstLastPrio = !newVal
                                }
                            }
                        }
                    )
                )
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Files (\(selectedCount) of \(model.files.count))")
                        .font(.callout.weight(.semibold))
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
                    Text("·")
                        .font(.caption)
                        .foregroundStyle(.secondary)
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

                Group {
                    if model.loadingFiles {
                        HStack {
                            Spacer()
                            ProgressView().controlSize(.small)
                            Text("Loading files…")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Spacer()
                        }
                        .padding(.vertical, 16)
                    } else if model.files.isEmpty {
                        Text("No file metadata available yet (waiting for peers/metadata).")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .padding(10)
                    } else {
                        ScrollView {
                            VStack(spacing: 0) {
                                ForEach(Array(model.files.enumerated()), id: \.element.id) { idx, file in
                                    if idx > 0 { Divider() }
                                    HStack(spacing: 8) {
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
                                                .font(.callout)
                                                .lineLimit(1)
                                                .truncationMode(.middle)
                                        }
                                        .toggleStyle(.checkbox)
                                        Spacer(minLength: 8)
                                        Text(
                                            "\(TorrentFormatters.formatBytes(file.size)) · \(TorrentFormatters.formatPercent(file.progress))"
                                        )
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                    }
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 6)
                                }
                            }
                        }
                        .frame(minHeight: 80, maxHeight: 165)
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

            HStack {
                Spacer()
                Button("Done", action: onDismiss)
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 460)
        .task {
            guard initialFiles == nil else { return }
            model.loadingFiles = true
            model.files = await torrents.fetchFiles(hash: item.hash)
            model.loadingFiles = false
        }
    }
}

// MARK: - Safe Remove Confirmation Sheet

@MainActor
private final class RemoveTorrentConfirmationModel: ObservableObject {
    @Published var deleteFiles: Bool = false
}

public struct RemoveTorrentConfirmationSheet: View {
    public let item: TorrentItem
    public let onCancel: () -> Void
    public let onConfirm: (Bool) -> Void

    @StateObject private var model = RemoveTorrentConfirmationModel()

    public init(
        item: TorrentItem,
        onCancel: @escaping () -> Void,
        onConfirm: @escaping (Bool) -> Void
    ) {
        self.item = item
        self.onCancel = onCancel
        self.onConfirm = onConfirm
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Remove Torrent?")
                .font(.headline)
            Text("Remove '\(item.name)' from qBittorrent?")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Toggle("Also delete downloaded files from disk", isOn: $model.deleteFiles)
            HStack {
                Spacer()
                Button("Cancel", role: .cancel, action: onCancel)
                    .keyboardShortcut(.cancelAction)
                Button("Remove", role: .destructive) {
                    onConfirm(model.deleteFiles)
                }
                .buttonStyle(.borderedProminent)
                .tint(.red)
            }
        }
        .padding(20)
        .frame(width: 390)
    }
}
