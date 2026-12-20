import Foundation

public enum QbtAPIError: LocalizedError, Equatable, Sendable {
    case invalidBaseURL
    case authenticationRequired
    case invalidCredentials
    case ipBanned
    case badResponse(statusCode: Int, message: String)
    case transportError(String)
    case decodingError(String)
    case invalidInput(String)

    public var errorDescription: String? {
        switch self {
        case .invalidBaseURL:
            return "Refusing to connect to a non-loopback qBittorrent Web UI address."
        case .authenticationRequired:
            return "Sign in to qBittorrent to view and manage transfers."
        case .invalidCredentials:
            return "Invalid qBittorrent password for user admin."
        case .ipBanned:
            return "qBittorrent temporarily blocked login attempts (try again after the ban window)."
        case let .badResponse(statusCode, message):
            return message.isEmpty ? "qBittorrent returned HTTP \(statusCode)." : "qBittorrent error (\(statusCode)): \(message)"
        case let .transportError(detail):
            return "Could not reach qBittorrent on 127.0.0.1: \(detail)"
        case let .decodingError(detail):
            return "Unexpected response from qBittorrent: \(detail)"
        case let .invalidInput(detail):
            return detail
        }
    }
}

private final class QbtNoRedirectDelegate: NSObject, URLSessionTaskDelegate, Sendable {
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

public actor QbtWebAPIClient {
    private let baseURL: URL
    private let originValue: String
    private let refererValue: String
    private let session: URLSession
    private let decoder = JSONDecoder()
    private var sessionCookieHeader: String?
    private var cachedUsesV5: Bool?
    private var syncReducer = MaindataSyncReducer()

    public static let maxJSONResponseBytes = 4 * 1024 * 1024
    public static let maxExportTorrentBytes = TorrentInputParser.maxTorrentBytes

    public init(baseURL: URL = URL(string: "http://127.0.0.1:8080")!) throws {
        guard let components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false),
              components.scheme?.lowercased() == "http",
              components.host == "127.0.0.1",
              components.user == nil,
              components.password == nil else {
            throw QbtAPIError.invalidBaseURL
        }
        let port = components.port ?? 80
        let normalizedString = "http://127.0.0.1:\(port)"
        guard let normalizedURL = URL(string: normalizedString) else {
            throw QbtAPIError.invalidBaseURL
        }
        self.baseURL = normalizedURL
        self.originValue = normalizedString
        self.refererValue = "\(normalizedString)/"

        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.httpCookieAcceptPolicy = .never
        config.connectionProxyDictionary = [:]
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.urlCache = nil
        config.timeoutIntervalForRequest = 8
        config.timeoutIntervalForResource = 15

        self.session = URLSession(
            configuration: config,
            delegate: QbtNoRedirectDelegate(),
            delegateQueue: nil
        )
    }

    public func invalidateSession() {
        sessionCookieHeader = nil
        cachedUsesV5 = nil
        syncReducer.reset()
    }

    /// Cancels any active requests and releases the `URLSession` delegate
    /// strong reference when the client is being torn down or replaced.
    public func invalidate() {
        invalidateSession()
        session.invalidateAndCancel()
    }

    public func resetSyncState() {
        syncReducer.reset()
    }

    public func login(username: String = "admin", password: String) async throws {
        invalidateSession()
        let body = formEncode([
            ("username", username),
            ("password", password),
        ])
        var request = makeRequest(path: "/api/v2/auth/login", method: "POST")
        request.setValue("application/x-www-form-urlencoded; charset=utf-8", forHTTPHeaderField: "Content-Type")
        request.httpBody = Data(body.utf8)

        let (data, response) = try await perform(request)
        let text = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if response.statusCode == 401 {
            invalidateSession()
            throw QbtAPIError.invalidCredentials
        }
        if response.statusCode == 403 {
            invalidateSession()
            if text.lowercased().contains("banned") {
                throw QbtAPIError.ipBanned
            }
            throw QbtAPIError.invalidCredentials
        }
        if response.statusCode == 204 {
            // qBittorrent 5.3+ (Web API 2.13+) returns 204 No Content with QBT_SID_<port>.
        } else if response.statusCode == 200 {
            guard text == "Ok." else {
                invalidateSession()
                throw QbtAPIError.invalidCredentials
            }
        } else {
            invalidateSession()
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: text)
        }
        sessionCookieHeader = extractSessionCookie(from: response)
        cachedUsesV5 = nil
        syncReducer.reset()
    }

    private func extractSessionCookie(from response: HTTPURLResponse) -> String? {
        if let headers = response.allHeaderFields as? [String: String] {
            let cookies = HTTPCookie.cookies(withResponseHeaderFields: headers, for: baseURL)
            if let match = cookies.first(where: { $0.name == "SID" || $0.name.hasPrefix("QBT_SID_") }) {
                return "\(match.name)=\(match.value)"
            }
        }
        if let rawHeader = response.value(forHTTPHeaderField: "Set-Cookie") {
            let firstSegment = rawHeader.split(separator: ";", maxSplits: 1).first
                .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines) } ?? ""
            if let eq = firstSegment.firstIndex(of: "=") {
                let name = String(firstSegment[..<eq])
                if name == "SID" || name.hasPrefix("QBT_SID_") {
                    return firstSegment
                }
            }
        }
        return nil
    }

    public func usesV5Endpoints() async throws -> Bool {
        if let cached = cachedUsesV5 {
            return cached
        }
        let request = makeRequest(path: "/api/v2/app/webapiVersion", method: "GET")
        let (data, response) = try await perform(request)
        try ensureAuthorized(response)
        guard response.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
        let versionString = responseText(data)
        let isV5 = Self.isWebAPIVersionAtLeastV5(versionString)
        cachedUsesV5 = isV5
        return isV5
    }

    public static func isWebAPIVersionAtLeastV5(_ raw: String) -> Bool {
        let parts = raw.trimmingCharacters(in: .whitespacesAndNewlines).split(separator: ".")
        guard parts.count >= 2,
              let major = Int(parts[0]),
              let minor = Int(parts[1]) else {
            return false
        }
        if major != 2 {
            return major > 2
        }
        return minor >= 11
    }

    /// Incremental polling via `/api/v2/sync/maindata?rid=N`, reducing polling
    /// from 3 separate requests to 1 delta response while surfacing disk free
    /// space, DHT count, Turtle Mode state, active speed caps, and queueing.
    public func syncMaindata() async throws -> (GlobalTransferInfo, [TorrentItem]) {
        let currentRid = syncReducer.rid
        let req = makeRequest(path: "/api/v2/sync/maindata?rid=\(currentRid)", method: "GET")
        let (data, response) = try await perform(req)
        try ensureAuthorized(response)
        guard response.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
        do {
            let decoded = try decoder.decode(MaindataSyncResponse.self, from: data)
            return syncReducer.apply(decoded)
        } catch {
            syncReducer.reset()
            throw QbtAPIError.decodingError(error.localizedDescription)
        }
    }

    public func fetchSnapshot() async throws -> (GlobalTransferInfo, [TorrentItem]) {
        let infoReq = makeRequest(path: "/api/v2/transfer/info", method: "GET")
        let torrentsReq = makeRequest(path: "/api/v2/torrents/info?sort=added_on&reverse=true", method: "GET")

        let (infoData, infoResp) = try await perform(infoReq)
        try ensureAuthorized(infoResp)
        guard infoResp.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: infoResp.statusCode, message: responseText(infoData))
        }

        let (torrentsData, torrentsResp) = try await perform(torrentsReq)
        try ensureAuthorized(torrentsResp)
        guard torrentsResp.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: torrentsResp.statusCode, message: responseText(torrentsData))
        }

        do {
            let transfer = try decoder.decode(GlobalTransferInfo.self, from: infoData)
            let items = try decoder.decode([TorrentItem].self, from: torrentsData)
            return (transfer, items)
        } catch {
            throw QbtAPIError.decodingError(error.localizedDescription)
        }
    }

    // MARK: - Preferences (Allowlisted Minimal Delta Only)

    public func fetchPreferences() async throws -> QbtPreferencesSnapshot {
        let req = makeRequest(path: "/api/v2/app/preferences", method: "GET")
        let (data, response) = try await perform(req)
        try ensureAuthorized(response)
        guard response.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
        do {
            return try decoder.decode(QbtPreferencesSnapshot.self, from: data)
        } catch {
            throw QbtAPIError.decodingError(error.localizedDescription)
        }
    }

    public func applyPreferencesPatch(_ patch: QbtPreferencesPatch) async throws {
        let dict = patch.encodedJSONDictionary()
        guard !dict.isEmpty else { return }
        guard JSONSerialization.isValidJSONObject(dict),
              let jsonData = try? JSONSerialization.data(withJSONObject: dict, options: [.sortedKeys]),
              let jsonString = String(data: jsonData, encoding: .utf8) else {
            throw QbtAPIError.invalidInput("Could not serialize qBittorrent preferences patch.")
        }
        try await postForm(path: "/api/v2/app/setPreferences", fields: [("json", jsonString)])
    }

    // MARK: - Add & Core Lifecycle

    public func addTorrent(
        source: IncomingTorrentSource,
        options: AddTorrentOptions
    ) async throws {
        let subfolder: String
        switch TorrentInputParser.validateSubfolder(options.subfolder) {
        case let .success(clean):
            subfolder = clean
        case let .failure(err):
            throw QbtAPIError.invalidInput(err.localizedDescription)
        }

        let isV5 = (try? await usesV5Endpoints()) ?? false
        let savePath = subfolder.isEmpty ? "/downloads" : "/downloads/\(subfolder)"

        let deselectedFileIds: [Int]
        if case let .torrentFile(_, _, _, _, files, _) = source,
           let selected = options.selectedFileIndices {
            deselectedFileIds = files.map(\.index).filter { !selected.contains($0) }
        } else {
            deselectedFileIds = []
        }

        // If files are deselected on a .torrent upload, add stopped first so zero
        // unwanted bytes are written before file priorities are applied.
        let shouldAddStopped = options.startPaused || !deselectedFileIds.isEmpty

        let boundary = "GluetunStackBoundary-\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
        var body = Data()

        func appendField(_ name: String, _ value: String) {
            body.append(Data("--\(boundary)\r\n".utf8))
            body.append(Data("Content-Disposition: form-data; name=\"\(name)\"\r\n\r\n".utf8))
            body.append(Data("\(value)\r\n".utf8))
        }

        appendField("savepath", savePath)
        appendField(isV5 ? "stopped" : "paused", shouldAddStopped ? "true" : "false")
        if isV5 {
            appendField("paused", shouldAddStopped ? "true" : "false")
        }

        switch source {
        case let .magnet(uri, _, _):
            appendField("urls", uri)
        case let .torrentFile(filename, data, _, _, _, _):
            let safeName = filename
                .replacingOccurrences(of: "\"", with: "_")
                .replacingOccurrences(of: "\r", with: "")
                .replacingOccurrences(of: "\n", with: "")
            body.append(Data("--\(boundary)\r\n".utf8))
            body.append(
                Data(
                    "Content-Disposition: form-data; name=\"torrents\"; filename=\"\(safeName)\"\r\n"
                        .utf8
                )
            )
            body.append(Data("Content-Type: application/x-bittorrent\r\n\r\n".utf8))
            body.append(data)
            body.append(Data("\r\n".utf8))
        }
        body.append(Data("--\(boundary)--\r\n".utf8))

        var request = makeRequest(path: "/api/v2/torrents/add", method: "POST")
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        request.httpBody = body

        let (data, response) = try await perform(request)
        try ensureAuthorized(response)
        let text = responseText(data)
        guard (200..<300).contains(response.statusCode), !text.lowercased().contains("fails") else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: text)
        }

        if !deselectedFileIds.isEmpty, let infoHash = source.infoHash {
            let appeared = await waitForTorrent(hash: infoHash, maxAttempts: 10, delayNanoseconds: 150_000_000)
            guard appeared else {
                throw QbtAPIError.transportError(
                    "Torrent was added paused, but timed out before deselected file priorities could be applied."
                )
            }
            try await setFilePriority(hash: infoHash, fileIds: deselectedFileIds, priority: 0)
            if !options.startPaused {
                try await resume(hashes: [infoHash])
            }
        }
    }

    private func waitForTorrent(
        hash: String,
        maxAttempts: Int,
        delayNanoseconds: UInt64
    ) async -> Bool {
        let lower = hash.lowercased()
        for _ in 0..<maxAttempts {
            let req = makeRequest(path: "/api/v2/torrents/info?hashes=\(lower)", method: "GET")
            if let (data, resp) = try? await perform(req),
               resp.statusCode == 200,
               let items = try? decoder.decode([TorrentItem].self, from: data),
               items.contains(where: { $0.hash == lower }) {
                return true
            }
            try? await Task.sleep(nanoseconds: delayNanoseconds)
        }
        return false
    }

    public func pause(hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        let isV5 = try await usesV5Endpoints()
        let path = isV5 ? "/api/v2/torrents/stop" : "/api/v2/torrents/pause"
        try await postForm(path: path, fields: [("hashes", normalizedHashes(hashes))])
    }

    public func resume(hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        let isV5 = try await usesV5Endpoints()
        let path = isV5 ? "/api/v2/torrents/start" : "/api/v2/torrents/resume"
        try await postForm(path: path, fields: [("hashes", normalizedHashes(hashes))])
    }

    public func delete(hashes: [String], deleteFiles: Bool) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/delete",
            fields: [
                ("hashes", normalizedHashes(hashes)),
                ("deleteFiles", deleteFiles ? "true" : "false"),
            ]
        )
    }

    public func fetchFiles(hash: String) async throws -> [TorrentFileItem] {
        let lower = hash.lowercased()
        let req = makeRequest(path: "/api/v2/torrents/files?hash=\(lower)", method: "GET")
        let (data, response) = try await perform(req)
        try ensureAuthorized(response)
        guard response.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
        do {
            return try decoder.decode([TorrentFileItem].self, from: data)
        } catch {
            throw QbtAPIError.decodingError(error.localizedDescription)
        }
    }

    public func setFilePriority(hash: String, fileIds: [Int], priority: Int) async throws {
        guard !fileIds.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/filePrio",
            fields: [
                ("hash", hash.lowercased()),
                ("id", fileIds.map(String.init).joined(separator: "|")),
                ("priority", String(priority)),
            ]
        )
    }

    // MARK: - Per-Torrent & Multi-Torrent Limits, Order & Share Limits

    public func setDownloadLimit(hashes: [String], bytesPerSecond: Int) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/setDownloadLimit",
            fields: [
                ("hashes", normalizedHashes(hashes)),
                ("limit", String(max(bytesPerSecond, 0))),
            ]
        )
    }

    public func setDownloadLimit(hash: String, bytesPerSecond: Int) async throws {
        try await setDownloadLimit(hashes: [hash], bytesPerSecond: bytesPerSecond)
    }

    public func setUploadLimit(hashes: [String], bytesPerSecond: Int) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/setUploadLimit",
            fields: [
                ("hashes", normalizedHashes(hashes)),
                ("limit", String(max(bytesPerSecond, 0))),
            ]
        )
    }

    public func setUploadLimit(hash: String, bytesPerSecond: Int) async throws {
        try await setUploadLimit(hashes: [hash], bytesPerSecond: bytesPerSecond)
    }

    public func toggleSequentialDownload(hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/toggleSequentialDownload",
            fields: [("hashes", normalizedHashes(hashes))]
        )
    }

    public func toggleSequentialDownload(hash: String) async throws {
        try await toggleSequentialDownload(hashes: [hash])
    }

    public func toggleFirstLastPiecePrio(hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/toggleFirstLastPiecePrio",
            fields: [("hashes", normalizedHashes(hashes))]
        )
    }

    public func toggleFirstLastPiecePrio(hash: String) async throws {
        try await toggleFirstLastPiecePrio(hashes: [hash])
    }

    /// Always sends all six parameters (`hashes`, `ratioLimit`, `seedingTimeLimit`,
    /// `inactiveSeedingTimeLimit`, `shareLimitAction`, `shareLimitsMode`) so requests
    /// succeed on both qBittorrent v4/v5.0-5.1 and v5.2+ (which rejects missing keys with 400).
    public func setShareLimits(
        hashes: [String],
        ratioLimit: Double,
        seedingTimeLimit: Int,
        inactiveSeedingTimeLimit: Int,
        action: ShareLimitAction = .defaultAction,
        mode: ShareLimitsMode = .defaultMode
    ) async throws {
        guard !hashes.isEmpty else { return }
        let formattedRatio = ratioLimit < 0
            ? String(Int(ratioLimit))
            : String(format: "%.2f", ratioLimit)
        try await postForm(
            path: "/api/v2/torrents/setShareLimits",
            fields: [
                ("hashes", normalizedHashes(hashes)),
                ("ratioLimit", formattedRatio),
                ("seedingTimeLimit", String(seedingTimeLimit)),
                ("inactiveSeedingTimeLimit", String(inactiveSeedingTimeLimit)),
                ("shareLimitAction", action.rawValue),
                ("shareLimitsMode", mode.rawValue),
            ]
        )
    }

    // MARK: - Trackers, Swarm Peers, Repair, Queue & Export

    public func fetchTrackers(hash: String) async throws -> [TorrentTrackerItem] {
        let lower = hash.lowercased()
        let req = makeRequest(path: "/api/v2/torrents/trackers?hash=\(lower)", method: "GET")
        let (data, response) = try await perform(req)
        try ensureAuthorized(response)
        guard response.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
        do {
            return try decoder.decode([TorrentTrackerItem].self, from: data)
        } catch {
            throw QbtAPIError.decodingError(error.localizedDescription)
        }
    }

    public func addTrackers(hash: String, urls: [String]) async throws {
        guard !urls.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/addTrackers",
            fields: [
                ("hash", hash.lowercased()),
                ("urls", urls.joined(separator: "\n")),
            ]
        )
    }

    public func syncTorrentPeers(hash: String, rid: Int) async throws -> TorrentPeersSyncResponse {
        let lower = hash.lowercased()
        let req = makeRequest(
            path: "/api/v2/sync/torrentPeers?hash=\(lower)&rid=\(max(rid, 0))",
            method: "GET"
        )
        let (data, response) = try await perform(req)
        try ensureAuthorized(response)
        guard response.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
        do {
            return try decoder.decode(TorrentPeersSyncResponse.self, from: data)
        } catch {
            throw QbtAPIError.decodingError(error.localizedDescription)
        }
    }

    public func reannounce(hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/reannounce",
            fields: [("hashes", normalizedHashes(hashes))]
        )
    }

    public func recheck(hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/recheck",
            fields: [("hashes", normalizedHashes(hashes))]
        )
    }

    public func setForceStart(hashes: [String], enabled: Bool) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/setForceStart",
            fields: [
                ("hashes", normalizedHashes(hashes)),
                ("value", enabled ? "true" : "false"),
            ]
        )
    }

    public func setQueuePriority(hashes: [String], action: QueuePriorityAction) async throws {
        guard !hashes.isEmpty else { return }
        var request = makeRequest(path: "/api/v2/torrents/\(action.rawValue)", method: "POST")
        request.setValue("application/x-www-form-urlencoded; charset=utf-8", forHTTPHeaderField: "Content-Type")
        request.httpBody = Data(formEncode([("hashes", normalizedHashes(hashes))]).utf8)
        let (data, response) = try await perform(request)
        try ensureAuthorized(response)
        if response.statusCode == 409 {
            throw QbtAPIError.badResponse(
                statusCode: 409,
                message: "Torrent queueing is disabled. Enable it in Settings → Transfers to reorder queue priority."
            )
        }
        guard (200..<300).contains(response.statusCode) else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
    }

    public func exportTorrent(hash: String) async throws -> Data {
        let lower = hash.lowercased()
        let req = makeRequest(path: "/api/v2/torrents/export?hash=\(lower)", method: "GET")
        let (data, response) = try await perform(req, maxBytes: Self.maxExportTorrentBytes)
        try ensureAuthorized(response)
        if response.statusCode == 409 {
            throw QbtAPIError.badResponse(
                statusCode: 409,
                message: "Metadata is not available yet for this torrent; wait until metadata finishes downloading."
            )
        }
        guard response.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
        guard !data.isEmpty, data.count <= Self.maxExportTorrentBytes else {
            throw QbtAPIError.badResponse(
                statusCode: 200,
                message: "Exported .torrent payload is empty or exceeds the 20 MB safety limit."
            )
        }
        return data
    }

    // MARK: - Global Speed Limits Mode (Turtle Mode)

    public func fetchSpeedLimitsMode() async throws -> Bool {
        let req = makeRequest(path: "/api/v2/transfer/speedLimitsMode", method: "GET")
        let (data, response) = try await perform(req)
        try ensureAuthorized(response)
        guard response.statusCode == 200 else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
        return responseText(data) == "1"
    }

    public func toggleSpeedLimitsMode() async throws {
        try await postForm(path: "/api/v2/transfer/toggleSpeedLimitsMode", fields: [])
    }

    // MARK: - Helpers

    private func normalizedHashes(_ hashes: [String]) -> String {
        hashes.map { $0 == "all" ? "all" : $0.lowercased() }.joined(separator: "|")
    }

    private func postForm(path: String, fields: [(String, String)]) async throws {
        var request = makeRequest(path: path, method: "POST")
        request.setValue("application/x-www-form-urlencoded; charset=utf-8", forHTTPHeaderField: "Content-Type")
        request.httpBody = Data(formEncode(fields).utf8)
        let (data, response) = try await perform(request)
        try ensureAuthorized(response)
        guard (200..<300).contains(response.statusCode) else {
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: responseText(data))
        }
    }

    private func makeRequest(path: String, method: String) -> URLRequest {
        let url = URL(string: path, relativeTo: baseURL)?.absoluteURL ?? baseURL
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue(originValue, forHTTPHeaderField: "Origin")
        request.setValue(refererValue, forHTTPHeaderField: "Referer")
        if let sessionCookieHeader {
            request.setValue(sessionCookieHeader, forHTTPHeaderField: "Cookie")
        }
        return request
    }

    private func perform(
        _ request: URLRequest,
        maxBytes: Int = QbtWebAPIClient.maxJSONResponseBytes
    ) async throws -> (Data, HTTPURLResponse) {
        do {
            let (bytes, rawResponse) = try await session.bytes(for: request)
            guard let http = rawResponse as? HTTPURLResponse else {
                throw QbtAPIError.transportError("non-HTTP response")
            }
            if http.expectedContentLength > Int64(maxBytes) {
                throw QbtAPIError.badResponse(
                    statusCode: http.statusCode,
                    message: "Response exceeds the \(maxBytes) byte safety limit."
                )
            }
            var data = Data()
            if http.expectedContentLength > 0 {
                data.reserveCapacity(min(Int(http.expectedContentLength), maxBytes))
            }
            var chunk: [UInt8] = []
            chunk.reserveCapacity(8_192)
            for try await byte in bytes {
                chunk.append(byte)
                if chunk.count >= 8_192 {
                    if data.count + chunk.count > maxBytes {
                        throw QbtAPIError.badResponse(
                            statusCode: http.statusCode,
                            message: "Response exceeds the \(maxBytes) byte safety limit."
                        )
                    }
                    data.append(contentsOf: chunk)
                    chunk.removeAll(keepingCapacity: true)
                }
            }
            if !chunk.isEmpty {
                if data.count + chunk.count > maxBytes {
                    throw QbtAPIError.badResponse(
                        statusCode: http.statusCode,
                        message: "Response exceeds the \(maxBytes) byte safety limit."
                    )
                }
                data.append(contentsOf: chunk)
            }
            return (data, http)
        } catch let err as QbtAPIError {
            throw err
        } catch {
            throw QbtAPIError.transportError(error.localizedDescription)
        }
    }

    private func ensureAuthorized(_ response: HTTPURLResponse) throws {
        if response.statusCode == 401 || response.statusCode == 403 {
            invalidateSession()
            throw QbtAPIError.authenticationRequired
        }
    }

    private func responseText(_ data: Data) -> String {
        String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    private func formEncode(_ fields: [(String, String)]) -> String {
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "+&=?/;:#")
        return fields.map { key, value in
            let k = key.addingPercentEncoding(withAllowedCharacters: allowed) ?? key
            let v = value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
            return "\(k)=\(v)"
        }.joined(separator: "&")
    }
}
