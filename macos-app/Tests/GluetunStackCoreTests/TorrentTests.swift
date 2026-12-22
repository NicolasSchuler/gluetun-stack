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

    @Test("Untrusted names lose invisible and direction-changing characters but keep emoji joiners")
    func sanitizesSpoofedNames() throws {
        // Renders as "Holiday.Video.exe.mp4" when U+202E survives.
        let spoofed = "Holiday.Video.\u{202E}4pm.exe"
        #expect(TorrentInputParser.sanitizeDisplayName(spoofed) == "Holiday.Video.4pm.exe")
        #expect(TorrentInputParser.sanitizeDisplayName("a\u{200B}b\u{2066}c\u{2069}\u{009B}d\u{FEFF}\u{0007}") == "abcd")
        #expect(TorrentInputParser.sanitizeDisplayName("Family 👨‍👩‍👧") == "Family 👨‍👩‍👧")

        let magnet = TorrentInputParser.parseMagnetURI(
            "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=Holiday.Video.%E2%80%AE4pm.exe"
        )
        #expect(magnet?.displayName == "Holiday.Video.4pm.exe")

        // Names also arrive straight from the qBittorrent API.
        let json = try JSONSerialization.data(withJSONObject: ["hash": "AA", "name": spoofed])
        #expect(try JSONDecoder().decode(TorrentItem.self, from: json).name == "Holiday.Video.4pm.exe")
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
        let (transfer, items) = try await client.syncMaindata()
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

        let manager = TorrentManager(
            stateDir: stateDir,
            defaults: defaults,
            services: PlatformServices(
                clipboard: NoOpClipboardService(),
                workspace: NoOpWorkspaceLauncher(),
                notifications: NoOpNotificationService(),
                loginItem: NoOpLoginItemService(),
                isLiveEnvironment: true
            )
        )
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
            services: PlatformServices(
                clipboard: NoOpClipboardService(),
                workspace: NoOpWorkspaceLauncher(),
                notifications: NoOpNotificationService(),
                loginItem: NoOpLoginItemService(),
                isLiveEnvironment: true
            )
        )
        let magnet = TorrentInputParser.parseMagnetURI(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Queued+Flush"
        )!

        await manager.submitOrQueue(source: magnet, options: AddTorrentOptions(), startVpnIfNeeded: false)
        #expect(manager.queuedTorrents.count == 1)

        manager.handleStackStatusChange(
            StackStatus(
                profile: .full,
                state: .running,
                monitor: MonitorInfo(running: true, ready: true)
            )
        )
        await waitUntil { manager.authState == .authenticated && manager.queuedTorrents.isEmpty }
        #expect(manager.authState == .authenticated)
        #expect(manager.queuedTorrents.isEmpty)
        #expect(server.recordedPaths.contains("/api/v2/auth/login"))
        #expect(server.recordedPaths.contains("/api/v2/torrents/add"))
    }

    @Test("An expired session signs in again silently; only a refusal asks for the password")
    @MainActor
    func torrentManagerRecoversExpiredSession() async throws {
        let stateDir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: stateDir) }
        try QbtSecretStore.writePassword("good", stateDir: stateDir)
        let suiteName = "gluetun-torrent-relogin-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.4")
        defer { server.stop() }

        // An hour between polls, so every sync below is one this test asked for.
        let manager = TorrentManager(
            stateDir: stateDir,
            client: try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!),
            defaults: defaults,
            services: PlatformServices(
                clipboard: NoOpClipboardService(),
                workspace: NoOpWorkspaceLauncher(),
                notifications: NoOpNotificationService(),
                loginItem: NoOpLoginItemService(),
                isLiveEnvironment: true
            ),
            activePollIntervalNanoseconds: 3_600_000_000_000,
            backgroundPollIntervalNanoseconds: 3_600_000_000_000
        )
        defer { manager.shutdown() }
        manager.handleStackStatusChange(
            StackStatus(profile: .full, state: .running, monitor: MonitorInfo(running: true, ready: true))
        )
        await waitUntil { manager.authState == .authenticated && !manager.torrents.isEmpty }
        #expect(server.loginAttempts == 1)

        server.expireSession()
        await manager.refreshNow()
        #expect(manager.authState == .authenticated)
        #expect(manager.torrents.count == 1)
        #expect(server.loginAttempts == 2)

        // The saved password no longer matches: one attempt, then ask.
        try QbtSecretStore.writePassword("outdated", stateDir: stateDir)
        server.expireSession()
        await manager.refreshNow()
        await manager.refreshNow()
        #expect(server.loginAttempts == 3)
        guard case let .needsPassword(reason) = manager.authState else {
            Issue.record("Expected a password prompt, got \(manager.authState)")
            return
        }
        #expect(reason?.hasPrefix("Session expired.") == true)
        #expect(manager.torrents.isEmpty)
    }

    @Test("Ranked names sort exactly like comparing them in Finder order")
    @MainActor
    func rankedSortMatchesFinderOrder() throws {
        let suiteName = "gluetun-torrent-sort-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let manager = TorrentManager(
            stateDir: FileManager.default.temporaryDirectory,
            defaults: defaults,
            services: .preview
        )
        let names = ["file 10", "file 9", "File 9", "élan", "elan", "zebra", "Alpha", "alpha", "file 9"]

        func item(_ index: Int, _ name: String, speed: Int64) throws -> TorrentItem {
            let json = #"{"hash":"\#(String(format: "%040d", index))","name":"\#(name)","size":100,"progress":0.5,"dlspeed":\#(speed),"upspeed":0,"eta":10,"state":"downloading","ratio":0.1,"save_path":"/downloads"}"#
            return try JSONDecoder().decode(TorrentItem.self, from: Data(json.utf8))
        }

        // The second batch brings a new name, which has to rebuild the ranks.
        for batch in [names, names.reversed() + ["Beta 2"]] {
            let items = try batch.enumerated().map { try item($0.offset, $0.element, speed: Int64($0.offset % 3)) }
            manager.applyPreviewFixture(torrents: items)
            for ascending in [true, false] {
                manager.sortAscending = ascending
                manager.sortOption = .name
                let byName = manager.filteredTorrents(filter: .all)
                for (left, right) in zip(byName, byName.dropFirst()) {
                    let order = left.name.localizedStandardCompare(right.name)
                    #expect(order != (ascending ? .orderedDescending : .orderedAscending))
                }
                manager.sortOption = .dlSpeed
                let bySpeed = manager.filteredTorrents(filter: .all)
                for (left, right) in zip(bySpeed, bySpeed.dropFirst()) {
                    if left.dlspeed == right.dlspeed {
                        #expect(left.name.localizedStandardCompare(right.name) != .orderedDescending)
                    } else {
                        #expect((left.dlspeed < right.dlspeed) == ascending)
                    }
                }
            }
        }
    }

    @Test("Row actions follow the selection at the moment they run")
    @MainActor
    func rowActionTargetsFollowSelection() throws {
        let manager = TorrentManager(stateDir: FileManager.default.temporaryDirectory, services: .preview)
        let items = try ["a", "b", "c"].map { hash in
            try JSONDecoder().decode(
                TorrentItem.self,
                from: Data(#"{"hash":"\#(hash)","name":"\#(hash)","size":1,"progress":1,"dlspeed":0,"upspeed":0,"eta":0,"state":"pausedUP","ratio":0,"save_path":"/downloads"}"#.utf8)
            )
        }
        manager.applyPreviewFixture(torrents: items)
        manager.selectTorrent(hash: "a", modifier: .single, visibleOrder: items)
        manager.selectTorrent(hash: "b", modifier: .toggle, visibleOrder: items)
        #expect(manager.actionTargets(forRow: "a").map(\.hash) == ["a", "b"])

        // Row A looks the same after this change, but its actions must not.
        manager.selectTorrent(hash: "b", modifier: .toggle, visibleOrder: items)
        manager.selectTorrent(hash: "c", modifier: .toggle, visibleOrder: items)
        #expect(manager.actionTargets(forRow: "a").map(\.hash) == ["a", "c"])
        #expect(manager.actionTargets(forRow: "b").map(\.hash) == ["b"])
        #expect(manager.actionTargets(forRow: "gone").isEmpty)
    }

    @Test("Formats speeds, bytes, ETA, and menu bar label cleanly")
    func formatterChecks() {
        // Decimal units, as in Finder.
        let english = Locale(identifier: "en_US")
        #expect(TorrentFormatters.formatBytes(512, locale: english) == "512 bytes")
        #expect(TorrentFormatters.formatBytes(4_700_000_000, locale: english) == "4.7 GB")
        // German puts a no-break space between the number and the unit.
        #expect(TorrentFormatters.formatBytes(4_700_000_000, locale: Locale(identifier: "de_DE")) == "4,7\u{00A0}GB")
        #expect(TorrentFormatters.formatSpeed(0, locale: english) == "0 kB/s")
        #expect(TorrentFormatters.formatSpeed(-1, locale: english) == "0 kB/s")
        #expect(TorrentFormatters.formatSpeed(999, locale: english) == "999 B/s")
        #expect(TorrentFormatters.formatSpeed(5_120_000, locale: english) == "5.1 MB/s")
        #expect(TorrentFormatters.formatMenuBarSpeed(512, locale: english) == "↓ 512B")
        #expect(TorrentFormatters.formatMenuBarSpeed(999_499, locale: english) == "↓ 999K")
        #expect(TorrentFormatters.formatMenuBarSpeed(999_500, locale: english) == "↓ 1.0M")
        #expect(TorrentFormatters.formatMenuBarSpeed(12_400_000, locale: english) == "↓ 12.4M")
        #expect(TorrentFormatters.formatMenuBarSpeed(120_400_000, locale: english) == "↓ 120M")
        #expect(TorrentFormatters.formatETA(134) == "2m 14s")
        #expect(TorrentFormatters.formatETA(8_640_000) == nil)
        #expect(TorrentFormatters.formatPercent(0.642, locale: english) == "64.2%")
        #expect(TorrentFormatters.formatPercent(0.9999, locale: english) == "99.9%")
        #expect(TorrentFormatters.formatPercent(1.0, locale: english) == "100%")
        #expect(TorrentFormatters.formatPercent(0, locale: english) == "0%")
        #expect(TorrentFormatters.formatRatio(1.4, locale: english) == "1.40")
        #expect(TorrentFormatters.formatRatio(1.4, locale: Locale(identifier: "de_DE")) == "1,40")
    }

    @Test("QbtSecretStore rejects symlinked or loose-mode secrets directory")
    func secretStoreHardensParentDirectory() throws {
        let stateDir = try makeTempDir()
        let outsideDir = try makeTempDir()
        defer {
            try? FileManager.default.removeItem(at: stateDir)
            try? FileManager.default.removeItem(at: outsideDir)
        }

        // Symlinked secrets/ directory must fail closed on read and write
        let secretsDir = stateDir.appendingPathComponent("secrets")
        try FileManager.default.createSymbolicLink(at: secretsDir, withDestinationURL: outsideDir)
        #expect(throws: QbtSecretStoreError.self) {
            try QbtSecretStore.writePassword("secret", stateDir: stateDir)
        }
        #expect(throws: QbtSecretStoreError.self) {
            _ = try QbtSecretStore.readPassword(stateDir: stateDir)
        }

        // Loose mode (0755) on secrets/ directory is tightened to 0700 on write, and rejected fail-closed on read
        try FileManager.default.removeItem(at: secretsDir)
        try FileManager.default.createDirectory(at: secretsDir, withIntermediateDirectories: true)
        chmod(secretsDir.path, 0o755)
        try QbtSecretStore.writePassword("hardened-pass", stateDir: stateDir)
        var st = stat()
        #expect(stat(secretsDir.path, &st) == 0)
        #expect((st.st_mode & 0o777) == 0o700)
        #expect(try QbtSecretStore.readPassword(stateDir: stateDir) == "hardened-pass")

        chmod(secretsDir.path, 0o755)
        #expect(throws: QbtSecretStoreError.self) {
            _ = try QbtSecretStore.readPassword(stateDir: stateDir)
        }
        chmod(secretsDir.path, 0o700)
        #expect(try QbtSecretStore.readPassword(stateDir: stateDir) == "hardened-pass")
    }

    @Test("QbtWebAPIClient rejects oversized responses before buffering and invalidates cleanly")
    func webAPIClientRejectsOversizedResponses() async throws {
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.4")
        defer { server.stop() }
        // Exceed 20 MiB export cap via Content-Length
        server.exportPayload = Data(repeating: 0x41, count: 21 * 1024 * 1024)

        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)
        try await client.login(username: "admin", password: "good")
        do {
            _ = try await client.exportTorrent(hash: "abc")
            Issue.record("Expected oversized response to throw")
        } catch let QbtAPIError.badResponse(_, message) {
            #expect(message.contains("safety limit"))
        }
        await client.invalidate()
    }

    @Test("TorrentManager stays fail-closed when monitor is unverified and avoids polling churn")
    @MainActor
    func torrentManagerFailClosedMonitorAndNoPollChurn() async throws {
        let stateDir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: stateDir) }
        try QbtSecretStore.writePassword("good", stateDir: stateDir)

        let suiteName = "gluetun-failclosed-poll-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.4")
        defer { server.stop() }
        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)

        let liveTestServices = PlatformServices(
            clipboard: NoOpClipboardService(),
            workspace: NoOpWorkspaceLauncher(),
            notifications: NoOpNotificationService(),
            loginItem: NoOpLoginItemService(),
            isLiveEnvironment: true
        )
        let manager = TorrentManager(
            stateDir: stateDir,
            client: client,
            defaults: defaults,
            services: liveTestServices
        )
        defer { manager.shutdown() }

        let magnet = TorrentInputParser.parseMagnetURI(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=FailClosed"
        )!
        await manager.submitOrQueue(source: magnet, options: AddTorrentOptions(), startVpnIfNeeded: false)

        // Running container with monitor.running == false MUST NOT authenticate or flush queue
        manager.handleStackStatusChange(
            StackStatus(
                profile: .full,
                state: .running,
                monitor: MonitorInfo(running: false, ready: false)
            )
        )
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(!manager.isVPNReadyForTorrents)
        #expect(manager.authState == .unknown)
        #expect(manager.queuedTorrents.count == 1)
        #expect(server.loginAttempts == 0)

        // Running container with monitor.running == true but monitor.ready == false MUST stay fail-closed
        manager.handleStackStatusChange(
            StackStatus(
                profile: .full,
                state: .running,
                monitor: MonitorInfo(running: true, ready: false)
            )
        )
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(!manager.isVPNReadyForTorrents)
        #expect(server.loginAttempts == 0)

        // Once monitor is both running AND ready, authentication and queue flush proceed
        manager.handleStackStatusChange(
            StackStatus(
                profile: .full,
                state: .running,
                monitor: MonitorInfo(running: true, ready: true)
            )
        )
        await waitUntil { manager.authState == .authenticated }
        #expect(manager.isVPNReadyForTorrents)
        #expect(manager.authState == .authenticated)

        // Repeated reschedulePolling() with unchanged cadence must NOT cancel/restart pollTask
        manager.setDashboardVisible(true)
        let countAfterVisible = manager.pollScheduleRestartCount
        #expect(countAfterVisible >= 1)
        manager.updatePollingSchedule()
        manager.updatePollingSchedule()
        manager.updatePollingSchedule()
        #expect(manager.pollScheduleRestartCount == countAfterVisible)
    }

    @Test("TorrentItem.isIssue matches Python stalledDL zero-seed semantics")
    func torrentItemIsIssueMatchesPythonSemantics() {
        let stalledWithSeeds = TorrentItem(
            hash: "aaaa", name: "Has Seeds", size: 100, progress: 0.2,
            state: .stalledDL, numSeeds: 2, numComplete: 5
        )
        let stalledZeroSeeds = TorrentItem(
            hash: "bbbb", name: "Dead Swarm", size: 100, progress: 0.2,
            state: .stalledDL, numSeeds: 0, numComplete: 0
        )
        let missingFiles = TorrentItem(
            hash: "cccc", name: "Missing", size: 100, progress: 0.5,
            state: .missingFiles
        )
        #expect(!stalledWithSeeds.isIssue)
        #expect(stalledZeroSeeds.isIssue)
        #expect(missingFiles.isIssue)
    }

    @MainActor
    @Test("Clipboard magnet detection caches by changeCount, honors skipAddConfirmation, clears after add, and ignores self-copy")
    func clipboardMagnetDetectionAndQuickAddFlow() async throws {
        let stateDir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: stateDir) }
        let defaults = UserDefaults(suiteName: "clipboard-test-\(UUID().uuidString)")!
        let clipboard = FakeClipboardService()
        let services = PlatformServices(
            clipboard: clipboard,
            workspace: NoOpWorkspaceLauncher(),
            notifications: NoOpNotificationService(),
            loginItem: NoOpLoginItemService(),
            isLiveEnvironment: true
        )
        let manager = TorrentManager(
            stateDir: stateDir,
            defaults: defaults,
            services: services
        )
        defer { manager.shutdown() }

        var openDashboardCount = 0
        manager.onOpenDashboard = { openDashboardCount += 1 }

        let magnetA = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Debian+ISO"
        clipboard.set(magnetA)
        manager.checkClipboardForMagnet()
        #expect(manager.clipboardMagnet?.displayName == "Debian ISO")

        // Dismissing clears the prompt and does not reappear while changeCount is unchanged.
        manager.clearClipboardMagnet()
        #expect(manager.clipboardMagnet == nil)
        manager.checkClipboardForMagnet()
        #expect(manager.clipboardMagnet == nil)

        // A new clipboard write re-triggers detection.
        let magnetB = "magnet:?xt=urn:btih:fedcba9876543210fedcba9876543210fedcba98&dn=Ubuntu+ISO"
        clipboard.set(magnetB)
        manager.checkClipboardForMagnet()
        #expect(manager.clipboardMagnet?.displayName == "Ubuntu ISO")

        // Default confirmation flow opens Dashboard with pendingAddDraft.
        manager.addClipboardMagnet()
        #expect(manager.pendingAddDraft?.displayName == "Ubuntu ISO")
        #expect(openDashboardCount == 1)

        // Submitting clears both the draft and the matching clipboard prompt.
        let draft = try #require(manager.pendingAddDraft)
        manager.dismissPendingAddDraft()
        await manager.submitOrQueue(source: draft, options: AddTorrentOptions(), startVpnIfNeeded: false)
        #expect(manager.pendingAddDraft == nil)
        #expect(manager.clipboardMagnet == nil)
        #expect(manager.queuedTorrents.count == 1)

        // With skipAddConfirmation enabled, addClipboardMagnet queues directly without opening a draft.
        let magnetC = "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=Fedora+ISO"
        clipboard.set(magnetC)
        manager.checkClipboardForMagnet()
        #expect(manager.clipboardMagnet?.displayName == "Fedora ISO")
        manager.skipAddConfirmation = true
        manager.addClipboardMagnet()
        await waitUntil { manager.queuedTorrents.count >= 2 }
        #expect(manager.pendingAddDraft == nil)
        #expect(manager.clipboardMagnet == nil)
        #expect(manager.queuedTorrents.count == 2)

        // Copying a magnet link out of the app does not re-trigger the clipboard prompt.
        let existing = TorrentItem(
            hash: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            name: "Existing ISO",
            size: 1024,
            progress: 1.0,
            state: .uploading,
            magnetUri: "magnet:?xt=urn:btih:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb&dn=Existing+ISO"
        )
        #expect(manager.copyMagnetLink(item: existing))
        #expect(clipboard.copyStringCount == 1)
        #expect(clipboard.copySecretCount == 0)
        manager.checkClipboardForMagnet()
        #expect(manager.clipboardMagnet == nil)

        // Private-tracker magnet links use copySecret() so clipboard managers ignore passkeys.
        let privateItem = TorrentItem(
            hash: "cccccccccccccccccccccccccccccccccccccccc",
            name: "Private ISO",
            size: 1024,
            progress: 1.0,
            state: .uploading,
            magnetUri: "magnet:?xt=urn:btih:cccccccccccccccccccccccccccccccccccccccc&tr=https%3A%2F%2Fprivate.example%2Fsecretpasskey%2Fannounce",
            isPrivate: true
        )
        #expect(manager.copyMagnetLink(item: privateItem))
        #expect(clipboard.copySecretCount == 1)
        #expect(clipboard.copyStringCount == 1)
        manager.checkClipboardForMagnet()
        #expect(manager.clipboardMagnet == nil)

        // Non-magnet clipboard text clears any previously detected magnet.
        clipboard.set(magnetA)
        manager.checkClipboardForMagnet()
        #expect(manager.clipboardMagnet != nil)
        clipboard.set("https://example.com/not-a-magnet")
        manager.checkClipboardForMagnet()
        #expect(manager.clipboardMagnet == nil)

        // VPN-only profile refuses addClipboardMagnet() fail-closed.
        clipboard.set(magnetA)
        manager.checkClipboardForMagnet()
        manager.handleStackStatusChange(StackStatus(profile: .vpnOnly, state: .stopped))
        manager.addClipboardMagnet()
        #expect(manager.errorMessage?.contains("VPN-only") == true)
        #expect(manager.pendingAddDraft == nil)

        // Pasteboard resolution prefers a magnet URI in `.URL` even when browsers
        // put anchor text in `.string`, and falls back past whitespace `.string`.
        #expect(
            PasteboardClipboardService.resolveClipboardString(
                plain: "Download Debian ISO",
                url: "  \(magnetA)\n"
            ) == magnetA
        )
        #expect(
            PasteboardClipboardService.resolveClipboardString(
                plain: "   \n",
                url: "https://example.com/file"
            ) == "https://example.com/file"
        )
        #expect(
            PasteboardClipboardService.resolveClipboardString(
                plain: "  hello  ",
                url: "https://example.com"
            ) == "hello"
        )
        #expect(
            PasteboardClipboardService.resolveClipboardString(plain: "  ", url: " ") == nil
        )
    }
}

final class FakeClipboardService: ClipboardService, @unchecked Sendable {
    private let lock = NSLock()
    private var _string: String?
    private var _changeCount: Int = 0
    private var _copyStringCount: Int = 0
    private var _copySecretCount: Int = 0

    var copyStringCount: Int { lock.withLock { _copyStringCount } }
    var copySecretCount: Int { lock.withLock { _copySecretCount } }

    func set(_ value: String?) {
        lock.lock()
        _string = value
        _changeCount += 1
        lock.unlock()
    }

    @MainActor
    func copyString(_ value: String) {
        lock.withLock { _copyStringCount += 1 }
        set(value)
    }

    @MainActor
    func copySecret(_ value: String) {
        lock.withLock { _copySecretCount += 1 }
        set(value)
    }

    @MainActor
    func readString() -> String? {
        lock.lock()
        defer { lock.unlock() }
        return _string
    }

    @MainActor
    func changeCount() -> Int {
        lock.lock()
        defer { lock.unlock() }
        return _changeCount
    }
}

// MARK: - Ephemeral Loopback Fake qBittorrent Server

struct RecordedQbtRequest: Sendable {
    let path: String
    let body: String
}

final class FakeQbtLoopbackServer: @unchecked Sendable {
    let port: UInt16
    private let listenFD: Int32
    private let webapiVersion: String
    private let lock = NSLock()
    private var running = true

    private var _loginAttempts = 0
    private var _recordedPaths: [String] = []
    private var _recordedRequests: [RecordedQbtRequest] = []
    private var _sawOriginHeader = false
    private var _sawRefererHeader = false
    private var _turtleModeEnabled = false
    private var _queueingEnabled = true
    private var _maindataRid = 0
    private var _peersRid = 0
    private var _queuedMaindataResponses: [String] = []
    private var _queuedPeersResponses: [String] = []
    private var _preferencesJSON: String = """
    {
      "dl_limit": 0,
      "up_limit": 0,
      "alt_dl_limit": 512000,
      "alt_up_limit": 102400,
      "scheduler_enabled": false,
      "schedule_from_hour": 8,
      "schedule_from_min": 0,
      "schedule_to_hour": 20,
      "schedule_to_min": 0,
      "scheduler_days": 0,
      "max_ratio_enabled": false,
      "max_ratio": 2.0,
      "max_seeding_time_enabled": false,
      "max_seeding_time": 1440,
      "max_inactive_seeding_time_enabled": false,
      "max_inactive_seeding_time": 10080,
      "max_ratio_act": 0,
      "share_limits_mode": "MatchAny",
      "queueing_enabled": true,
      "max_active_downloads": 3,
      "max_active_uploads": 3,
      "max_active_torrents": 5,
      "dont_count_slow_torrents": false,
      "preallocate_all": false
    }
    """
    private var _exportPayload: Data? = Data("d4:infod4:name8:test.isoe".utf8)
    private var _exportStatusCode: Int = 200
    private var _v53AuthMode: Bool = false
    private var _sessionGeneration = 0
    var knownHashes: Set<String> = ["abc"]

    var loginAttempts: Int {
        lock.lock(); defer { lock.unlock() }
        return _loginAttempts
    }
    var recordedPaths: [String] {
        lock.lock(); defer { lock.unlock() }
        return _recordedPaths
    }
    var recordedRequests: [RecordedQbtRequest] {
        lock.lock(); defer { lock.unlock() }
        return _recordedRequests
    }
    var sawOriginHeader: Bool {
        lock.lock(); defer { lock.unlock() }
        return _sawOriginHeader
    }
    var sawRefererHeader: Bool {
        lock.lock(); defer { lock.unlock() }
        return _sawRefererHeader
    }
    var queueingEnabled: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _queueingEnabled }
        set { lock.lock(); defer { lock.unlock() }; _queueingEnabled = newValue }
    }
    var exportStatusCode: Int {
        get { lock.lock(); defer { lock.unlock() }; return _exportStatusCode }
        set { lock.lock(); defer { lock.unlock() }; _exportStatusCode = newValue }
    }
    var exportPayload: Data? {
        get { lock.lock(); defer { lock.unlock() }; return _exportPayload }
        set { lock.lock(); defer { lock.unlock() }; _exportPayload = newValue }
    }
    var v53AuthMode: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _v53AuthMode }
        set { lock.lock(); defer { lock.unlock() }; _v53AuthMode = newValue }
    }

    /// Makes every issued cookie invalid, as a qBittorrent restart or timeout does.
    func expireSession() {
        lock.lock(); defer { lock.unlock() }
        _sessionGeneration += 1
    }

    func enqueueMaindataResponse(_ json: String) {
        lock.lock(); defer { lock.unlock() }
        _queuedMaindataResponses.append(json)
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
        var noSigPipe: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, socklen_t(MemoryLayout<Int32>.size))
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
        let targetSplit = fullTarget.split(separator: "?", maxSplits: 1)
        let pathOnly = String(targetSplit[0])

        var contentLength = 0
        var cookieHeader = ""
        for line in lines.dropFirst() {
            let lower = line.lowercased()
            if lower.hasPrefix("content-length:") {
                contentLength = Int(lower.dropFirst("content-length:".count).trimmingCharacters(in: .whitespaces)) ?? 0
            } else if lower.hasPrefix("origin: http://127.0.0.1:\(port)") {
                lock.lock(); _sawOriginHeader = true; lock.unlock()
            } else if lower.hasPrefix("referer: http://127.0.0.1:\(port)/") {
                lock.lock(); _sawRefererHeader = true; lock.unlock()
            } else if lower.hasPrefix("cookie:") {
                cookieHeader = String(line.dropFirst("cookie:".count)).trimmingCharacters(in: .whitespaces)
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
        _recordedRequests.append(
            RecordedQbtRequest(path: pathOnly, body: bodyString)
        )
        lock.unlock()

        lock.lock()
        let useV53 = _v53AuthMode
        let sid = "test-sid-\(_sessionGeneration)"
        lock.unlock()
        let expectedCookie = useV53 ? "QBT_SID_\(port)=\(sid)" : "SID=\(sid)"

        let response: (Int, Data, String, [String])
        if pathOnly != "/api/v2/auth/login" && !cookieHeader.contains(expectedCookie) {
            response = (403, Data("Forbidden".utf8), "text/plain", [])
        } else {
        switch pathOnly {
        case "/api/v2/auth/login":
            lock.lock(); _loginAttempts += 1; lock.unlock()
            if bodyString.contains("password=good") {
                if useV53 {
                    response = (
                        204,
                        Data(),
                        "text/plain",
                        ["Set-Cookie: \(expectedCookie); HttpOnly; SameSite=Lax; path=/"]
                    )
                } else {
                    response = (200, Data("Ok.".utf8), "text/plain", ["Set-Cookie: \(expectedCookie); HttpOnly; Path=/"])
                }
            } else if useV53 {
                response = (401, Data("Unauthorized".utf8), "text/plain", [])
            } else {
                response = (200, Data("Fails.".utf8), "text/plain", [])
            }
        case "/api/v2/app/webapiVersion":
            response = (200, Data(webapiVersion.utf8), "text/plain", [])
        case "/api/v2/app/preferences":
            lock.lock()
            let prefs = _preferencesJSON
            lock.unlock()
            response = (200, Data(prefs.utf8), "application/json", [])
        case "/api/v2/app/setPreferences":
            response = (200, Data(), "text/plain", [])
        case "/api/v2/transfer/info":
            response = (
                200,
                Data(#"{"dl_info_speed":1234,"up_info_speed":56,"dl_info_data":0,"up_info_data":0,"connection_status":"connected"}"#.utf8),
                "application/json",
                []
            )
        case "/api/v2/transfer/speedLimitsMode":
            lock.lock()
            let enabled = _turtleModeEnabled
            lock.unlock()
            response = (200, Data((enabled ? "1" : "0").utf8), "text/plain", [])
        case "/api/v2/transfer/toggleSpeedLimitsMode":
            lock.lock()
            _turtleModeEnabled.toggle()
            lock.unlock()
            response = (200, Data(), "text/plain", [])
        case "/api/v2/sync/maindata":
            lock.lock()
            let scripted = _queuedMaindataResponses.isEmpty ? nil : _queuedMaindataResponses.removeFirst()
            _maindataRid += 1
            let rid = _maindataRid
            let turtle = _turtleModeEnabled
            let queueing = _queueingEnabled
            let hashes = knownHashes
            lock.unlock()
            if let scripted {
                response = (200, Data(scripted.utf8), "application/json", [])
            } else {
                // Note: upstream synccontroller.cpp omits "hash" inside torrent values.
                let entries = hashes.sorted().map { hash in
                    #"\"\#(hash)\":{\"name\":\"Sample\",\"size\":100,\"progress\":0.5,\"dlspeed\":100,\"upspeed\":0,\"eta\":10,\"state\":\"downloading\",\"ratio\":0.1,\"save_path\":\"/downloads\",\"num_seeds\":5,\"num_leechs\":2,\"num_complete\":20,\"num_incomplete\":10,\"priority\":1,\"force_start\":false,\"ratio_limit\":-2,\"seeding_time_limit\":-2,\"inactive_seeding_time_limit\":-2}"#
                        .replacingOccurrences(of: "\\\"", with: "\"")
                }.joined(separator: ",")
                let payload = """
                {"rid":\(rid),"full_update":true,"server_state":{"dl_info_speed":1234,"up_info_speed":56,"dl_info_data":4096,"up_info_data":1024,"alltime_dl":40960,"alltime_ul":51200,"global_ratio":"1.25","connection_status":"connected","use_alt_speed_limits":\(turtle ? "true" : "false"),"free_space_on_disk":53687091200,"dht_nodes":142,"queueing":\(queueing ? "true" : "false"),"dl_rate_limit":0,"up_rate_limit":0},"torrents":{\(entries)}}
                """
                response = (200, Data(payload.utf8), "application/json", [])
            }
        case "/api/v2/torrents/info":
            let hashesJSON = knownHashes.map { hash in
                #"{"hash":"\#(hash)","name":"Sample","size":100,"progress":0.5,"dlspeed":100,"upspeed":0,"eta":10,"state":"downloading","ratio":0.1,"save_path":"/downloads"}"#
            }.joined(separator: ",")
            response = (200, Data("[\(hashesJSON)]".utf8), "application/json", [])
        case "/api/v2/torrents/trackers":
            let trackersJSON = """
            [
              {"url":"** [DHT] **","status":0,"tier":-1,"num_peers":0,"num_seeds":0,"num_leeches":0,"num_downloaded":0,"msg":"DHT is disabled","updating":false},
              {"url":"https://tracker.example.org/announce","status":2,"tier":0,"num_peers":12,"num_seeds":8,"num_leeches":4,"num_downloaded":40,"msg":"","updating":false},
              {"url":"https://tracker-err.example.org/announce","status":5,"tier":1,"num_peers":0,"num_seeds":0,"num_leeches":0,"num_downloaded":0,"msg":"Unregistered torrent","updating":false},
              {"url":"udp://down.example.org:6969","status":6,"tier":2,"num_peers":0,"num_seeds":0,"num_leeches":0,"num_downloaded":0,"msg":"Timed out","updating":false}
            ]
            """
            response = (200, Data(trackersJSON.utf8), "application/json", [])
        case "/api/v2/sync/torrentPeers":
            lock.lock()
            let scripted = _queuedPeersResponses.isEmpty ? nil : _queuedPeersResponses.removeFirst()
            _peersRid += 1
            let rid = _peersRid
            lock.unlock()
            if let scripted {
                response = (200, Data(scripted.utf8), "application/json", [])
            } else {
                let peersJSON = """
                {"rid":\(rid),"full_update":true,"show_flags":true,"peers":{"198.51.100.10:51413":{"ip":"198.51.100.10","port":51413,"country":"Switzerland","country_code":"CH","client":"qBittorrent/5.1.0","connection":"uTP","flags":"u D E","flags_desc":"uTP, Downloading, Encrypted","progress":0.95,"dl_speed":524288,"up_speed":0,"downloaded":1048576,"uploaded":0,"relevance":0.8}}}
                """
                response = (200, Data(peersJSON.utf8), "application/json", [])
            }
        case "/api/v2/torrents/topPrio",
             "/api/v2/torrents/increasePrio",
             "/api/v2/torrents/decreasePrio",
             "/api/v2/torrents/bottomPrio":
            lock.lock()
            let enabled = _queueingEnabled
            lock.unlock()
            if enabled {
                response = (200, Data(), "text/plain", [])
            } else {
                response = (409, Data("Torrent queueing is not enabled".utf8), "text/plain", [])
            }
        case "/api/v2/torrents/export":
            lock.lock()
            let code = _exportStatusCode
            let payload = _exportPayload ?? Data()
            lock.unlock()
            if code == 200 {
                response = (200, payload, "application/x-bittorrent", [])
            } else {
                response = (code, Data("Metadata not available".utf8), "text/plain", [])
            }
        default:
            response = (200, Data("Ok.".utf8), "text/plain", [])
        }
        }

        let statusText: String
        switch response.0 {
        case 204: statusText = "No Content"
        case 401: statusText = "Unauthorized"
        case 403: statusText = "Forbidden"
        case 409: statusText = "Conflict"
        default: statusText = "OK"
        }
        var respHeader = "HTTP/1.1 \(response.0) \(statusText)\r\n"
        respHeader += "Content-Type: \(response.2)\r\n"
        respHeader += "Content-Length: \(response.1.count)\r\n"
        for h in response.3 {
            respHeader += "\(h)\r\n"
        }
        respHeader += "Connection: close\r\n\r\n"
        var bytes = Data(respHeader.utf8)
        bytes.append(response.1)
        bytes.withUnsafeBytes { rawBuf in
            var sent = 0
            while sent < rawBuf.count {
                let n = send(fd, rawBuf.baseAddress!.advanced(by: sent), rawBuf.count - sent, 0)
                if n <= 0 { break }
                sent += n
            }
        }
    }
}
