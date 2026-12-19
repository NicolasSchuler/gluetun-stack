import Foundation

public enum UpdateCheckOutcome: Equatable, Sendable {
    case updateAvailable(UpdateRelease)
    case upToDate
    case unavailable(String)
}

private final class NoRedirectSessionDelegate: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

/// App-only opt-in periodic check against the GitHub Releases API.
/// Never auto-installs unsigned binaries; only surfaces an in-app banner.
public struct UpdateChecker: Sendable {
    public static let defaultEndpoint = URL(
        string: "https://api.github.com/repos/NicolasSchuler/gluetun-stack/releases/latest"
    )!

    private let endpoint: URL

    public init(endpoint: URL = Self.defaultEndpoint) {
        self.endpoint = endpoint
    }

    public static func parseVersion(_ raw: String) -> (Int, Int, Int, Bool)? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        let stripped = trimmed.hasPrefix("v") ? String(trimmed.dropFirst()) : trimmed
        let pieces = stripped.split(separator: "-", maxSplits: 1)
        let core = pieces.first.map(String.init) ?? stripped
        let isPrerelease = pieces.count > 1
        let parts = core.split(separator: ".")
        guard parts.count == 3,
              let major = Int(parts[0]),
              let minor = Int(parts[1]),
              let patch = Int(parts[2]) else {
            return nil
        }
        return (major, minor, patch, isPrerelease)
    }

    public static func isNewer(_ candidate: String, than current: String) -> Bool {
        guard let cand = parseVersion(candidate),
              let curr = parseVersion(current) else {
            return false
        }
        let candCore = (cand.0, cand.1, cand.2)
        let currCore = (curr.0, curr.1, curr.2)
        if candCore != currCore {
            return candCore > currCore
        }
        // Stable release (e.g. 1.0.0) is newer than same-core prerelease (e.g. 1.0.0-dev).
        return !cand.3 && curr.3
    }

    private struct GitHubReleasePayload: Decodable {
        let tagName: String
        let htmlUrl: String
        let publishedAt: String?

        enum CodingKeys: String, CodingKey {
            case tagName = "tag_name"
            case htmlUrl = "html_url"
            case publishedAt = "published_at"
        }
    }

    public static func isValidReleaseURL(_ raw: String) -> URL? {
        guard let url = URL(string: raw),
              url.scheme?.lowercased() == "https",
              url.user == nil,
              url.password == nil,
              url.host?.lowercased() == "github.com",
              url.port == nil,
              !url.path.contains(".."),
              url.standardized.path.hasPrefix("/NicolasSchuler/gluetun-stack/releases/") else {
            return nil
        }
        return url.standardized
    }

    public func checkLatest(currentVersion: String) async -> UpdateRelease? {
        if case let .updateAvailable(release) = await checkLatestResult(currentVersion: currentVersion) {
            return release
        }
        return nil
    }

    public func checkLatestResult(currentVersion: String) async -> UpdateCheckOutcome {
        var request = URLRequest(url: endpoint)
        request.timeoutInterval = 8
        request.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        request.setValue("GluetunStack-macOS/\(currentVersion)", forHTTPHeaderField: "User-Agent")

        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 8
        config.timeoutIntervalForResource = 10
        config.connectionProxyDictionary = [:]
        let delegate = NoRedirectSessionDelegate()
        let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        defer { session.invalidateAndCancel() }

        guard let (data, response) = try? await session.data(for: request),
              let http = response as? HTTPURLResponse else {
            return .unavailable("Could not check for updates.")
        }
        if http.statusCode == 404 {
            return .unavailable("No published release found yet.")
        }
        guard http.statusCode == 200,
              data.count <= 262_144,
              let payload = try? JSONDecoder().decode(GitHubReleasePayload.self, from: data),
              let url = Self.isValidReleaseURL(payload.htmlUrl) else {
            return .unavailable("Could not check for updates.")
        }
        guard Self.isNewer(payload.tagName, than: currentVersion) else {
            return .upToDate
        }
        let cleanVersion = payload.tagName.hasPrefix("v")
            ? String(payload.tagName.dropFirst())
            : payload.tagName
        return .updateAvailable(
            UpdateRelease(
                version: cleanVersion,
                releaseURL: url,
                publishedAt: payload.publishedAt
            )
        )
    }
}
