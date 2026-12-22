import Foundation

/// A qBittorrent category. `name` is the API's own spelling; show `displayName`.
public struct TorrentCategory: Equatable, Identifiable, Sendable {
    public let name: String
    /// Where qBittorrent puts new torrents of this category, as a container path.
    public let savePath: String
    /// A separate folder for unfinished downloads, empty when there is none.
    public let downloadPath: String

    public var id: String { name }

    public init(name: String, savePath: String = "", downloadPath: String = "") {
        self.name = name
        self.savePath = savePath
        self.downloadPath = downloadPath
    }

    public var displayName: String { TorrentInputParser.sanitizeDisplayName(name) }

    /// The category's folder below the downloads folder, empty for that folder itself.
    /// `nil` when the category points somewhere else: only `/downloads` is mounted from
    /// the Mac, so files anywhere else would vanish with the container.
    public var subfolder: String? {
        guard Self.relativeFolder(downloadPath) != nil else { return nil }
        return Self.relativeFolder(savePath)
    }

    private static func relativeFolder(_ path: String) -> String? {
        var relative = path
        if relative == "/downloads" || relative.hasPrefix("/downloads/") {
            relative.removeFirst("/downloads".count)
            while relative.hasPrefix("/") { relative.removeFirst() }
        }
        while relative.count > 1, relative.hasSuffix("/") { relative.removeLast() }
        guard case let .success(clean) = TorrentInputParser.validateSubfolder(relative) else { return nil }
        return clean
    }

    func applying(_ delta: TorrentCategoryDelta) -> TorrentCategory {
        TorrentCategory(
            name: name,
            savePath: delta.savePath ?? savePath,
            downloadPath: delta.downloadPath ?? downloadPath
        )
    }
}

/// Every category and tag qBittorrent knows, in Finder order.
public struct TorrentLabels: Equatable, Sendable {
    public let categories: [TorrentCategory]
    public let tags: [String]

    public init(categories: [TorrentCategory] = [], tags: [String] = []) {
        self.categories = categories.sorted {
            $0.name.localizedStandardCompare($1.name) == .orderedAscending
        }
        self.tags = tags.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
    }

    public var isEmpty: Bool { categories.isEmpty && tags.isEmpty }
}

/// Narrows the transfers list to one category or tag.
public enum TorrentLabelFilter: Hashable, Sendable {
    case uncategorized
    case category(String)
    case tag(String)

    public func matches(_ item: TorrentItem) -> Bool {
        switch self {
        case .uncategorized: return item.category.isEmpty
        case let .category(name): return item.category == name
        case let .tag(name): return item.tagList.contains(name)
        }
    }

    public var title: String {
        switch self {
        case .uncategorized: return "No Category"
        case let .category(name), let .tag(name): return TorrentInputParser.sanitizeDisplayName(name)
        }
    }

    func exists(in labels: TorrentLabels) -> Bool {
        switch self {
        case .uncategorized: return true
        case let .category(name): return labels.categories.contains { $0.name == name }
        case let .tag(name): return labels.tags.contains(name)
        }
    }
}

/// The changed fields of a category in `sync/maindata`.
public struct TorrentCategoryDelta: Codable, Equatable, Sendable {
    public let savePath: String?
    public let downloadPath: String?

    enum CodingKeys: String, CodingKey {
        case savePath
        case downloadPath = "download_path"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        savePath = try c.decodeIfPresent(String.self, forKey: .savePath)
        // qBittorrent sends a path, `false`, or `null`; the last two mean "no folder".
        downloadPath = c.contains(.downloadPath)
            ? (try? c.decode(String.self, forKey: .downloadPath)) ?? ""
            : nil
    }
}

/// Collects the category and tag changes of successive sync responses.
struct TorrentLabelsReducer: Equatable, Sendable {
    private(set) var labels = TorrentLabels()

    mutating func apply(_ response: MaindataSyncResponse, isFull: Bool) {
        guard isFull || response.changesLabels else { return }
        var categories = isFull
            ? [:]
            : Dictionary(labels.categories.map { ($0.name, $0) }, uniquingKeysWith: { first, _ in first })
        var tags = isFull ? [] : Set(labels.tags)
        for (name, delta) in response.categories ?? [:] {
            categories[name] = (categories[name] ?? TorrentCategory(name: name)).applying(delta)
        }
        for name in response.categoriesRemoved ?? [] {
            categories.removeValue(forKey: name)
        }
        tags.formUnion(response.tags ?? [])
        tags.subtract(response.tagsRemoved ?? [])
        labels = TorrentLabels(categories: Array(categories.values), tags: Array(tags))
    }
}

public extension TorrentInputParser {
    static let maxLabelLength = 64

    /// Accepts what qBittorrent accepts, so a refusal is explained before it is sent.
    static func validateCategoryName(_ raw: String) -> Result<String, TorrentInputError> {
        validateLabel(raw, kind: "category name") { name in
            if name.contains("\\") { return "must not contain a backslash" }
            let segments = name.split(separator: "/", omittingEmptySubsequences: false)
            if segments.contains(where: { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }) {
                return "can use / only between two names, as in Video/Talks"
            }
            return nil
        }
    }

    static func validateTag(_ raw: String) -> Result<String, TorrentInputError> {
        validateLabel(raw, kind: "tag") { $0.contains(",") ? "must not contain a comma" : nil }
    }

    private static func validateLabel(
        _ raw: String, kind: String, _ problem: (String) -> String?
    ) -> Result<String, TorrentInputError> {
        let name = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        let reason: String?
        if name.isEmpty {
            reason = "must not be empty"
        } else if name.count > maxLabelLength {
            reason = "must be \(maxLabelLength) characters or shorter"
        } else if name != sanitizeDisplayName(name) {
            reason = "must not contain control or invisible characters"
        } else {
            reason = problem(name)
        }
        if let reason {
            return .failure(.invalidLabel("The \(kind) \(reason)."))
        }
        return .success(name)
    }
}

// MARK: - Web API

public extension QbtWebAPIClient {
    /// The new category saves to `/downloads` or a folder below it, never elsewhere.
    func createCategory(name: String, subfolder: String) async throws {
        let cleanName = try TorrentInputParser.validateCategoryName(name).get()
        let folder = try TorrentInputParser.validateSubfolder(subfolder).get()
        try await postForm(
            path: "/api/v2/torrents/createCategory",
            fields: [
                ("category", cleanName),
                ("savePath", folder.isEmpty ? "" : "/downloads/\(folder)"),
            ]
        )
    }

    /// An empty name clears the category.
    func setCategory(hashes: [String], name: String) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/setCategory",
            fields: [("hashes", normalizedHashes(hashes)), ("category", name)]
        )
    }

    /// A tag that doesn't exist yet is created by qBittorrent.
    func addTag(_ tag: String, hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        let clean = try TorrentInputParser.validateTag(tag).get()
        try await postForm(
            path: "/api/v2/torrents/addTags",
            fields: [("hashes", normalizedHashes(hashes)), ("tags", clean)]
        )
    }

    func removeTag(_ tag: String, hashes: [String]) async throws {
        // Without a tag qBittorrent would remove all of them.
        guard !hashes.isEmpty, !tag.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/removeTags",
            fields: [("hashes", normalizedHashes(hashes)), ("tags", tag)]
        )
    }
}

public extension TorrentManager {
    /// Sets the category, or clears it with an empty name. Refuses a category that saves
    /// outside the downloads folder.
    func setCategory(hashes: [String], name: String) async -> Bool {
        if let category = labels.categories.first(where: { $0.name == name }), category.subfolder == nil {
            errorMessage = "“\(category.displayName)” saves outside your downloads folder, so it can’t be used here. Change its folder in the qBittorrent Web UI."
            return false
        }
        return await changeLabels { try await $0.setCategory(hashes: hashes, name: name) }
    }

    /// Creates a category and gives it to `hashes`, which may be empty.
    func createCategory(name: String, subfolder: String, assignTo hashes: [String]) async -> Bool {
        await changeLabels { client in
            try await client.createCategory(name: name, subfolder: subfolder)
            try await client.setCategory(
                hashes: hashes, name: try TorrentInputParser.validateCategoryName(name).get()
            )
        }
    }

    func setTag(_ tag: String, hashes: [String], enabled: Bool) async -> Bool {
        await changeLabels { client in
            if enabled {
                try await client.addTag(tag, hashes: hashes)
            } else {
                try await client.removeTag(tag, hashes: hashes)
            }
        }
    }

    private func changeLabels(_ change: (QbtWebAPIClient) async throws -> Void) async -> Bool {
        guard let client = activeClient, authState == .authenticated else { return false }
        do {
            try await change(client)
            await refreshNow()
            return true
        } catch {
            errorMessage = error.localizedDescription
            await refreshNow()
            return false
        }
    }
}
