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
    private let cookieStorage: HTTPCookieStorage
    private let session: URLSession
    private var cachedUsesV5: Bool?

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

        let storage = HTTPCookieStorage()
        storage.cookieAcceptPolicy = .always
        self.cookieStorage = storage

        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = storage
        config.httpShouldSetCookies = true
        config.httpCookieAcceptPolicy = .always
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
        if let cookies = cookieStorage.cookies {
            for cookie in cookies {
                cookieStorage.deleteCookie(cookie)
            }
        }
        cachedUsesV5 = nil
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
        if response.statusCode == 403 {
            invalidateSession()
            if text.lowercased().contains("banned") {
                throw QbtAPIError.ipBanned
            }
            throw QbtAPIError.invalidCredentials
        }
        guard response.statusCode == 200 else {
            invalidateSession()
            throw QbtAPIError.badResponse(statusCode: response.statusCode, message: text)
        }
        guard text == "Ok." else {
            invalidateSession()
            throw QbtAPIError.invalidCredentials
        }
        cachedUsesV5 = nil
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
            let decoder = JSONDecoder()
            let transfer = try decoder.decode(GlobalTransferInfo.self, from: infoData)
            let items = try decoder.decode([TorrentItem].self, from: torrentsData)
            return (transfer, items)
        } catch {
            throw QbtAPIError.decodingError(error.localizedDescription)
        }
    }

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
        guard response.statusCode == 200, !text.lowercased().contains("fails") else {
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
               let items = try? JSONDecoder().decode([TorrentItem].self, from: data),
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
        try await postForm(path: path, fields: [("hashes", hashes.joined(separator: "|"))])
    }

    public func resume(hashes: [String]) async throws {
        guard !hashes.isEmpty else { return }
        let isV5 = try await usesV5Endpoints()
        let path = isV5 ? "/api/v2/torrents/start" : "/api/v2/torrents/resume"
        try await postForm(path: path, fields: [("hashes", hashes.joined(separator: "|"))])
    }

    public func delete(hashes: [String], deleteFiles: Bool) async throws {
        guard !hashes.isEmpty else { return }
        try await postForm(
            path: "/api/v2/torrents/delete",
            fields: [
                ("hashes", hashes.joined(separator: "|")),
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
            return try JSONDecoder().decode([TorrentFileItem].self, from: data)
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

    public func setDownloadLimit(hash: String, bytesPerSecond: Int) async throws {
        try await postForm(
            path: "/api/v2/torrents/setDownloadLimit",
            fields: [
                ("hashes", hash.lowercased()),
                ("limit", String(max(bytesPerSecond, 0))),
            ]
        )
    }

    public func setUploadLimit(hash: String, bytesPerSecond: Int) async throws {
        try await postForm(
            path: "/api/v2/torrents/setUploadLimit",
            fields: [
                ("hashes", hash.lowercased()),
                ("limit", String(max(bytesPerSecond, 0))),
            ]
        )
    }

    public func toggleSequentialDownload(hash: String) async throws {
        try await postForm(
            path: "/api/v2/torrents/toggleSequentialDownload",
            fields: [("hashes", hash.lowercased())]
        )
    }

    public func toggleFirstLastPiecePrio(hash: String) async throws {
        try await postForm(
            path: "/api/v2/torrents/toggleFirstLastPiecePrio",
            fields: [("hashes", hash.lowercased())]
        )
    }

    // MARK: - Helpers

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
        return request
    }

    private func perform(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        do {
            let (data, rawResponse) = try await session.data(for: request)
            guard let http = rawResponse as? HTTPURLResponse else {
                throw QbtAPIError.transportError("non-HTTP response")
            }
            return (data, http)
        } catch let err as QbtAPIError {
            throw err
        } catch {
            throw QbtAPIError.transportError(error.localizedDescription)
        }
    }

    private func ensureAuthorized(_ response: HTTPURLResponse) throws {
        if response.statusCode == 403 {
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
