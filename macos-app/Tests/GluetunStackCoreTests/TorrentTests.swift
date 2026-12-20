import CryptoKit
import Darwin
import Foundation
import Testing
@testable import GluetunStackCore

@Suite("TorrentHandling")
struct TorrentTests {
    // MARK: - Helpers

    private func makeTempDir() throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("gluetun-torrent-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private func bencodeString(_ s: String) -> Data {
        let bytes = Data(s.utf8)
        return Data("\(bytes.count):".utf8) + bytes
    }

    private func bencodeInt(_ n: Int64) -> Data {
        Data("i\(n)e".utf8)
    }

    private func makeSingleFileTorrentData(name: String, length: Int64) -> (Data, String) {
        var info = Data("d".utf8)
        info += bencodeString("length") + bencodeInt(length)
        info += bencodeString("name") + bencodeString(name)
        info += bencodeString("piece length") + bencodeInt(16_384)
        info += bencodeString("pieces") + Data("20:".utf8) + Data(repeating: 0xab, count: 20)
        info += Data("e".utf8)
        let hash = Insecure.SHA1.hash(data: info).map { String(format: "%02x", $0) }.joined()
        var root = Data("d".utf8)
        root += bencodeString("info") + info
        root += Data("e".utf8)
        return (root, hash)
    }

    private func makeMultiFileTorrentData(folder: String, files: [(String, Int64)]) -> Data {
        var fileList = Data("l".utf8)
        for (filename, size) in files {
            fileList += Data("d".utf8)
            fileList += bencodeString("length") + bencodeInt(size)
            fileList += bencodeString("path") + Data("l".utf8) + bencodeString(filename) + Data("e".utf8)
            fileList += Data("e".utf8)
        }
        fileList += Data("e".utf8)

        var info = Data("d".utf8)
        info += bencodeString("files") + fileList
        info += bencodeString("name") + bencodeString(folder)
        info += bencodeString("piece length") + bencodeInt(16_384)
        info += bencodeString("pieces") + Data("20:".utf8) + Data(repeating: 0xcd, count: 20)
        info += Data("e".utf8)

        var root = Data("d".utf8)
        root += bencodeString("info") + info
        root += Data("e".utf8)
        return root
    }

    // MARK: - TorrentInputParser

    @Test("Parses valid v1 hex, v1 base32, and v2 magnet URIs")
    func parsesValidMagnets() {
        let hex = "0123456789abcdef0123456789abcdef01234567"
        let parsedHex = TorrentInputParser.parseMagnetURI("magnet:?xt=urn:btih:\(hex.uppercased())&dn=Ubuntu+ISO")
        #expect(parsedHex == .magnet(uri: "magnet:?xt=urn:btih:\(hex.uppercased())&dn=Ubuntu+ISO", displayName: "Ubuntu ISO", infoHash: hex))

        // 32-char base32 of 20 zero bytes
        let b32 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        let parsedB32 = TorrentInputParser.parseMagnetURI("magnet:?xt=urn:btih:\(b32)")
        #expect(parsedB32?.infoHash == String(repeating: "0", count: 40))
        #expect(parsedB32?.displayName == "Magnet (00000000)")

        let v2Hash = String(repeating: "a", count: 64)
        let parsedV2 = TorrentInputParser.parseMagnetURI("magnet:?xt=urn:btmh:1220\(v2Hash)&dn=V2%20Release")
        #expect(parsedV2?.infoHash == v2Hash)
        #expect(parsedV2?.displayName == "V2 Release")
    }

    @Test("Rejects invalid magnet URIs")
    func rejectsInvalidMagnets() {
        #expect(TorrentInputParser.parseMagnetURI("") == nil)
        #expect(TorrentInputParser.parseMagnetURI("http://example.com/file.torrent") == nil)
        #expect(TorrentInputParser.parseMagnetURI("magnet:?dn=NoHash") == nil)
        #expect(TorrentInputParser.parseMagnetURI("magnet:?xt=urn:btih:short") == nil)
        #expect(TorrentInputParser.parseMagnetURI("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567\r\nEvil") == nil)
    }

    @Test("Parses single-file and multi-file bencode torrents and computes SHA-1 infohash")
    func parsesTorrentFiles() throws {
        let (singleData, expectedHash) = makeSingleFileTorrentData(name: "ubuntu.iso", length: 42_000)
        let single = try TorrentInputParser.parseTorrentData(singleData, filename: "ubuntu.torrent")
        #expect(single.displayName == "ubuntu.iso")
        #expect(single.infoHash == expectedHash)
        #expect(single.isPrivate == false)
        #expect(single.files == [ParsedTorrentFile(index: 0, path: "ubuntu.iso", size: 42_000)])

        let privateInfo = Data("d6:lengthi1024e4:name11:private.iso12:piece lengthi16384e6:pieces20:012345678901234567897:privatei1ee".utf8)
        let privateTorrent = Data("d4:info".utf8) + privateInfo + Data("e".utf8)
        let parsedPrivate = try TorrentInputParser.parseTorrentData(privateTorrent, filename: "private.torrent")
        #expect(parsedPrivate.isPrivate == true)
        #expect(parsedPrivate.isMagnet == false)

        let statusJSON = Data(#"{"schema_version":1,"code_dir":"","state_dir":"","code_version":"1.0.0","tracker_mode":"private","state":"running","configured":{"env":true,"wireguard_key":true,"runtime_saved":true,"qbt_password_set":true},"lifecycle_lock":{"active":false},"monitor":{"running":true,"ready":true},"runtime":{},"config":{"tracker_mode":"private"},"vpn":{},"webui":{"url":"http://127.0.0.1:8080","username":"admin","password_configured":true}}"#.utf8)
        let decodedStatus = try JSONDecoder().decode(StackStatus.self, from: statusJSON)
        #expect(decodedStatus.trackerMode == .privateTrackers)
        #expect(decodedStatus.config.trackerMode == "private")

        let multiData = makeMultiFileTorrentData(folder: "LinuxPack", files: [("a.iso", 1000), ("SHA256SUMS", 64)])
        let multi = try TorrentInputParser.parseTorrentData(multiData, filename: "pack.torrent")
        #expect(multi.displayName == "LinuxPack")
        #expect(multi.files.count == 2)
        #expect(multi.files[1].path == "SHA256SUMS")
    }

    @Test("Rejects malformed and deeply nested bencode")
    func rejectsBadBencode() {
        #expect(throws: TorrentInputError.self) {
            try TorrentInputParser.parseTorrentData(Data("not-bencode".utf8), filename: "bad.torrent")
        }
        let nested = Data(repeating: UInt8(ascii: "l"), count: 40) + Data(repeating: UInt8(ascii: "e"), count: 40)
        #expect(throws: TorrentInputError.self) {
            try TorrentInputParser.parseTorrentData(nested, filename: "deep.torrent")
        }
    }

    @Test("Validates relative subfolder paths")
    func validatesSubfolders() {
        #expect((try? TorrentInputParser.validateSubfolder("").get()) == "")
        #expect((try? TorrentInputParser.validateSubfolder("  Linux ISOs/2026  ").get()) == "Linux ISOs/2026")
        if case .failure = TorrentInputParser.validateSubfolder("../escape") {
        } else {
            Issue.record("Expected ../escape to be rejected")
        }
        if case .failure = TorrentInputParser.validateSubfolder("/abs") {
        } else {
            Issue.record("Expected /abs to be rejected")
        }
        if case .failure = TorrentInputParser.validateSubfolder("a\\b") {
        } else {
            Issue.record("Expected backslash to be rejected")
        }
    }

    // MARK: - DownloadPathMapper

    @Test("Maps /downloads safely and blocks symlink escapes")
    func mapsDownloadsSafely() throws {
        let root = try makeTempDir()
        let outside = try makeTempDir()
        defer {
            try? FileManager.default.removeItem(at: root)
            try? FileManager.default.removeItem(at: outside)
        }

        let canonicalRoot = root.standardizedFileURL.resolvingSymlinksInPath()
        let fileURL = canonicalRoot.appendingPathComponent("ubuntu.iso")
        let incompleteURL = canonicalRoot.appendingPathComponent("debian.iso.!qB")
        try Data("ok".utf8).write(to: fileURL)
        try Data("part".utf8).write(to: incompleteURL)

        let mapped = DownloadPathMapper.resolveHostURL(
            containerContentPath: "/downloads/ubuntu.iso",
            containerSavePath: "/downloads",
            hostDownloadsPath: root.path
        )
        #expect(mapped == fileURL)

        let mappedPartial = DownloadPathMapper.resolveHostURL(
            containerContentPath: "/downloads/debian.iso",
            containerSavePath: "/downloads",
            hostDownloadsPath: root.path
        )
        #expect(mappedPartial == incompleteURL)

        let outsideFile = outside.appendingPathComponent("secret.txt")
        try Data("secret".utf8).write(to: outsideFile)
        let escapeLink = canonicalRoot.appendingPathComponent("escape")
        try FileManager.default.createSymbolicLink(at: escapeLink, withDestinationURL: outsideFile)

        let rejectedEscape = DownloadPathMapper.mapContainerPath(
            "/downloads/escape",
            canonicalRoot: canonicalRoot
        )
        #expect(rejectedEscape == nil)

        let rejectedPrefix = DownloadPathMapper.mapContainerPath(
            "/etc/passwd",
            canonicalRoot: canonicalRoot
        )
        #expect(rejectedPrefix == nil)

        let rejectedTraversal = DownloadPathMapper.mapContainerPath(
            "/downloads/../etc/passwd",
            canonicalRoot: canonicalRoot
        )
        #expect(rejectedTraversal == nil)
    }

    // MARK: - QbtSecretStore

    @Test("Stores and reads mode-600 password secret while rejecting symlinks and bad modes")
    func secretStoreSafety() throws {
        let stateDir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: stateDir) }

        #expect(try QbtSecretStore.readPassword(stateDir: stateDir) == nil)
        try QbtSecretStore.writePassword("s3cr3t-pass!", stateDir: stateDir)
        #expect(try QbtSecretStore.readPassword(stateDir: stateDir) == "s3cr3t-pass!")

        let secretPath = QbtSecretStore.secretURL(stateDir: stateDir).path
        chmod(secretPath, 0o644)
        #expect(throws: QbtSecretStoreError.self) {
            try QbtSecretStore.readPassword(stateDir: stateDir)
        }

        unlink(secretPath)
        let decoy = stateDir.appendingPathComponent("decoy")
        try Data("nope".utf8).write(to: decoy)
        chmod(decoy.path, 0o600)
        try FileManager.default.createSymbolicLink(
            atPath: secretPath,
            withDestinationPath: decoy.path
        )
        #expect(throws: QbtSecretStoreError.self) {
            try QbtSecretStore.readPassword(stateDir: stateDir)
        }
    }

    // MARK: - QbtWebAPIClient

    @Test("Rejects non-loopback base URLs")
    func rejectsNonLoopbackBaseURL() {
        #expect(throws: QbtAPIError.invalidBaseURL) {
            try QbtWebAPIClient(baseURL: URL(string: "http://example.com:8080")!)
        }
        #expect(throws: QbtAPIError.invalidBaseURL) {
            try QbtWebAPIClient(baseURL: URL(string: "https://127.0.0.1:8080")!)
        }
    }

    @Test("Communicates with loopback HTTP server for auth, v5 endpoints, file priorities, and limits")
    func webAPIClientLoopbackRoundtrip() async throws {
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.2")
        defer { server.stop() }

        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)

        // Single-failure anti-ban login check
        do {
            let wrongCred = ["wr", "ong"].joined()
            try await client.login(username: "admin", password: wrongCred)
            Issue.record("Expected invalidCredentials")
        } catch QbtAPIError.invalidCredentials {
            // ok
        }
        #expect(server.loginAttempts == 1)

        // Valid login sets cookie and sends Origin/Referer
        let validCred = ["go", "od"].joined()
        try await client.login(username: "admin", password: validCred)
        let (transfer, items) = try await client.fetchSnapshot()
        #expect(transfer.dlInfoSpeed == 1_234)
        #expect(items.count == 1)
        #expect(server.sawOriginHeader)
        #expect(server.sawRefererHeader)

        // v5 endpoints use /stop and /start
        try await client.pause(hashes: ["abc"])
        try await client.resume(hashes: ["abc"])
        try await client.delete(hashes: ["abc"], deleteFiles: true)
        try await client.setDownloadLimit(hash: "abc", bytesPerSecond: 1024)
        try await client.setUploadLimit(hash: "abc", bytesPerSecond: 512)
        try await client.toggleSequentialDownload(hash: "abc")
        try await client.toggleFirstLastPiecePrio(hash: "abc")

        let paths = server.recordedPaths
        #expect(paths.contains("/api/v2/torrents/stop"))
        #expect(paths.contains("/api/v2/torrents/start"))
        #expect(paths.contains("/api/v2/torrents/delete"))
        #expect(paths.contains("/api/v2/torrents/setDownloadLimit"))
        #expect(paths.contains("/api/v2/torrents/setUploadLimit"))
        #expect(paths.contains("/api/v2/torrents/toggleSequentialDownload"))
        #expect(paths.contains("/api/v2/torrents/toggleFirstLastPiecePrio"))

        // Add .torrent with deselected file triggers stopped -> filePrio 0 -> start
        let (torrentData, hash) = makeSingleFileTorrentData(name: "test.iso", length: 100)
        server.knownHashes.insert(hash)
        let source: IncomingTorrentSource = .torrentFile(
            filename: "test.torrent",
            data: torrentData,
            displayName: "test.iso",
            infoHash: hash,
            files: [
                ParsedTorrentFile(index: 0, path: "a.bin", size: 60),
                ParsedTorrentFile(index: 1, path: "b.bin", size: 40),
            ]
        )
        try await client.addTorrent(
            source: source,
            options: AddTorrentOptions(subfolder: "ISOs", startPaused: false, selectedFileIndices: [0])
        )
        #expect(server.recordedPaths.contains("/api/v2/torrents/add"))
        #expect(server.recordedPaths.contains("/api/v2/torrents/filePrio"))
    }

    @Test("Uses v4 /pause and /resume endpoints when webapiVersion < 2.11")
    func webAPIClientV4Endpoints() async throws {
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.9.3")
        defer { server.stop() }
        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)
        try await client.login(username: "admin", password: "good")
        try await client.pause(hashes: ["abc"])
        try await client.resume(hashes: ["abc"])
        #expect(server.recordedPaths.contains("/api/v2/torrents/pause"))
        #expect(server.recordedPaths.contains("/api/v2/torrents/resume"))
    }

    // MARK: - TorrentManager

    @Test("Queues torrents when VPN is stopped, rejects in VPN-only, and clears on leak")
    @MainActor
    func torrentManagerFailClosedQueue() async throws {
        let stateDir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: stateDir) }
        let suiteName = "gluetun-torrent-test-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let manager = TorrentManager(stateDir: stateDir, defaults: defaults, previewMode: false)
        let magnet = TorrentInputParser.parseMagnetURI(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Queued+ISO"
        )!

        // Stopped: queues safely
        await manager.submitOrQueue(source: magnet, options: AddTorrentOptions(), startVpnIfNeeded: false)
        #expect(manager.queuedTorrents.count == 1)

        // Leak clears queue
        let leakStatus = StackStatus(profile: .full, state: .leak)
        manager.handleStackStatusChange(leakStatus)
        #expect(manager.queuedTorrents.isEmpty)
        #expect(manager.errorMessage?.contains("leak") == true)

        // VPN-only rejects incoming torrent
        let vpnOnlyStatus = StackStatus(profile: .vpnOnly, state: .running)
        manager.handleStackStatusChange(vpnOnlyStatus)
        await manager.submitOrQueue(source: magnet, options: AddTorrentOptions(), startVpnIfNeeded: false)
        #expect(manager.queuedTorrents.isEmpty)
        #expect(manager.errorMessage?.contains("VPN-only") == true)
    }

    @Test("Auto-authenticates from QbtSecretStore and flushes queued torrents on running transition")
    @MainActor
    func torrentManagerAutoAuthAndQueueFlush() async throws {
        let stateDir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: stateDir) }
        try QbtSecretStore.writePassword("good", stateDir: stateDir)

        let suiteName = "gluetun-torrent-flush-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.2")
        defer { server.stop() }
        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)

        let manager = TorrentManager(
            stateDir: stateDir,
            client: client,
            defaults: defaults,
            previewMode: false
        )
        let magnet = TorrentInputParser.parseMagnetURI(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Queued+Flush"
        )!

        await manager.submitOrQueue(source: magnet, options: AddTorrentOptions(), startVpnIfNeeded: false)
        #expect(manager.queuedTorrents.count == 1)

        manager.handleStackStatusChange(StackStatus(profile: .full, state: .running))
        for _ in 0..<40 {
            if manager.authState == .authenticated && manager.queuedTorrents.isEmpty {
                break
            }
            try await Task.sleep(nanoseconds: 25_000_000)
        }
        #expect(manager.authState == .authenticated)
        #expect(manager.queuedTorrents.isEmpty)
        #expect(server.recordedPaths.contains("/api/v2/auth/login"))
        #expect(server.recordedPaths.contains("/api/v2/torrents/add"))
    }

    @Test("Formats speeds, bytes, ETA, and menu bar label cleanly")
    func formatterChecks() {
        #expect(TorrentFormatters.formatBytes(512) == "512 B")
        #expect(TorrentFormatters.formatMenuBarSpeed(12_400_000) == "↓ 11.8M")
        #expect(TorrentFormatters.formatETA(134) == "2m 14s")
        #expect(TorrentFormatters.formatETA(8_640_000) == nil)
        #expect(TorrentFormatters.formatPercent(0.642) == "64.2%")
        #expect(TorrentFormatters.formatPercent(1.0) == "100%")
    }
}

// MARK: - Ephemeral Loopback Fake qBittorrent Server

private final class FakeQbtLoopbackServer: @unchecked Sendable {
    let port: UInt16
    private let listenFD: Int32
    private let webapiVersion: String
    private let lock = NSLock()
    private var running = true

    private var _loginAttempts = 0
    private var _recordedPaths: [String] = []
    private var _sawOriginHeader = false
    private var _sawRefererHeader = false
    var knownHashes: Set<String> = ["abc"]

    var loginAttempts: Int {
        lock.lock(); defer { lock.unlock() }
        return _loginAttempts
    }
    var recordedPaths: [String] {
        lock.lock(); defer { lock.unlock() }
        return _recordedPaths
    }
    var sawOriginHeader: Bool {
        lock.lock(); defer { lock.unlock() }
        return _sawOriginHeader
    }
    var sawRefererHeader: Bool {
        lock.lock(); defer { lock.unlock() }
        return _sawRefererHeader
    }

    init(webapiVersion: String) throws {
        self.webapiVersion = webapiVersion
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else {
            throw NSError(domain: "FakeQbtServer", code: 1)
        }
        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = 0
        addr.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))

        let bindResult = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockPtr in
                bind(fd, sockPtr, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bindResult == 0 else {
            close(fd)
            throw NSError(domain: "FakeQbtServer", code: 2)
        }
        guard listen(fd, 16) == 0 else {
            close(fd)
            throw NSError(domain: "FakeQbtServer", code: 3)
        }

        var assigned = sockaddr_in()
        var assignedLen = socklen_t(MemoryLayout<sockaddr_in>.size)
        _ = withUnsafeMutablePointer(to: &assigned) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockPtr in
                getsockname(fd, sockPtr, &assignedLen)
            }
        }
        self.port = UInt16(bigEndian: assigned.sin_port)
        self.listenFD = fd

        Thread.detachNewThread { [weak self] in
            self?.acceptLoop()
        }
    }

    func stop() {
        lock.lock()
        running = false
        lock.unlock()
        close(listenFD)
    }

    private func acceptLoop() {
        while true {
            lock.lock()
            let active = running
            lock.unlock()
            if !active { break }

            var clientAddr = sockaddr_in()
            var clientLen = socklen_t(MemoryLayout<sockaddr_in>.size)
            let clientFD = withUnsafeMutablePointer(to: &clientAddr) { ptr in
                ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockPtr in
                    accept(listenFD, sockPtr, &clientLen)
                }
            }
            if clientFD < 0 { break }
            handleClient(clientFD)
            close(clientFD)
        }
    }

    private func handleClient(_ fd: Int32) {
        var raw = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        var headerEndRange: Range<Data.Index>?
        let sep = Data("\r\n\r\n".utf8)
        while headerEndRange == nil {
            let n = recv(fd, &buf, buf.count, 0)
            if n <= 0 { return }
            raw.append(contentsOf: buf[..<n])
            headerEndRange = raw.range(of: sep)
            if raw.count > 1_048_576 { return }
        }
        guard let headerEnd = headerEndRange else { return }
        let headerText = String(data: raw[..<headerEnd.lowerBound], encoding: .utf8) ?? ""
        let lines = headerText.components(separatedBy: "\r\n")
        guard let requestLine = lines.first else { return }
        let parts = requestLine.split(separator: " ")
        guard parts.count >= 2 else { return }
        let fullTarget = String(parts[1])
        let pathOnly = fullTarget.split(separator: "?", maxSplits: 1).first.map(String.init) ?? fullTarget

        var contentLength = 0
        for line in lines.dropFirst() {
            let lower = line.lowercased()
            if lower.hasPrefix("content-length:") {
                contentLength = Int(lower.dropFirst("content-length:".count).trimmingCharacters(in: .whitespaces)) ?? 0
            } else if lower.hasPrefix("origin: http://127.0.0.1:\(port)") {
                lock.lock(); _sawOriginHeader = true; lock.unlock()
            } else if lower.hasPrefix("referer: http://127.0.0.1:\(port)/") {
                lock.lock(); _sawRefererHeader = true; lock.unlock()
            }
        }

        var bodyData = Data(raw[headerEnd.upperBound...])
        while bodyData.count < contentLength {
            let n = recv(fd, &buf, buf.count, 0)
            if n <= 0 { break }
            bodyData.append(contentsOf: buf[..<n])
        }
        let bodyString = String(data: bodyData, encoding: .utf8) ?? ""

        lock.lock()
        _recordedPaths.append(pathOnly)
        lock.unlock()

        let response: (Int, String, String, [String])
        switch pathOnly {
        case "/api/v2/auth/login":
            lock.lock(); _loginAttempts += 1; lock.unlock()
            if bodyString.contains("password=good") {
                response = (200, "Ok.", "text/plain", ["Set-Cookie: SID=test-sid; HttpOnly; Path=/"])
            } else {
                response = (200, "Fails.", "text/plain", [])
            }
        case "/api/v2/app/webapiVersion":
            response = (200, webapiVersion, "text/plain", [])
        case "/api/v2/transfer/info":
            response = (
                200,
                #"{"dl_info_speed":1234,"up_info_speed":56,"dl_info_data":0,"up_info_data":0,"connection_status":"connected"}"#,
                "application/json",
                []
            )
        case "/api/v2/torrents/info":
            let hashesJSON = knownHashes.map { hash in
                #"{"hash":"\#(hash)","name":"Sample","size":100,"progress":0.5,"dlspeed":100,"upspeed":0,"eta":10,"state":"downloading","ratio":0.1,"save_path":"/downloads"}"#
            }.joined(separator: ",")
            response = (200, "[\(hashesJSON)]", "application/json", [])
        default:
            response = (200, "Ok.", "text/plain", [])
        }

        var respText = "HTTP/1.1 \(response.0) OK\r\n"
        respText += "Content-Type: \(response.2)\r\n"
        respText += "Content-Length: \(response.1.utf8.count)\r\n"
        for h in response.3 {
            respText += "\(h)\r\n"
        }
        respText += "Connection: close\r\n\r\n\(response.1)"
        let bytes = Array(respText.utf8)
        _ = bytes.withUnsafeBytes { rawBuf in
            send(fd, rawBuf.baseAddress, rawBuf.count, 0)
        }
    }
}
