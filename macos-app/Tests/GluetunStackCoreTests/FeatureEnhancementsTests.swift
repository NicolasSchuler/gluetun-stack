import AppKit
import Foundation
import Testing
@testable import GluetunStackCore

@Suite("FeatureEnhancements")
struct FeatureEnhancementsTests {
    // MARK: - Helpers

    private func makeTempDir() throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("gluetun-enhancements-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private func makeIsolatedDefaults() -> (UserDefaults, String) {
        let suite = "gluetun-enhancements-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        return (defaults, suite)
    }

    // MARK: - MaindataSyncReducer

    @Test("MaindataSyncReducer handles full update, incremental deltas, removals, and edge sentinels")
    func maindataSyncReducerLifecycle() throws {
        var reducer = MaindataSyncReducer()

        // 1. Full update with missing inner "hash", global_ratio "-", and free_space_on_disk -1
        let fullJSON = """
        {
          "rid": 1,
          "full_update": true,
          "server_state": {
            "dl_info_speed": 2048000,
            "up_info_speed": 102400,
            "dl_info_data": 5000000,
            "up_info_data": 1000000,
            "alltime_dl": 90000000,
            "alltime_ul": 45000000,
            "global_ratio": "-",
            "connection_status": "firewalled",
            "use_alt_speed_limits": true,
            "free_space_on_disk": -1,
            "dht_nodes": 0,
            "queueing": true
          },
          "torrents": {
            "AAAA0000AAAA0000AAAA0000AAAA0000AAAA0001": {
              "name": "Debian ISO",
              "size": 1000000,
              "progress": 0.25,
              "dlspeed": 2048000,
              "upspeed": 0,
              "eta": 60,
              "state": "downloading",
              "ratio": 0.05,
              "save_path": "/downloads",
              "added_on": 200,
              "ratio_limit": 2.0,
              "seeding_time_limit": 1440,
              "inactive_seeding_time_limit": -2
            },
            "bbbb0000bbbb0000bbbb0000bbbb0000bbbb0002": {
              "name": "Ubuntu ISO",
              "size": 2000000,
              "progress": 1.0,
              "dlspeed": 0,
              "upspeed": 102400,
              "eta": 8640000,
              "state": "uploading",
              "ratio": 1.5,
              "save_path": "/downloads",
              "added_on": 100
            }
          }
        }
        """
        let fullResp = try JSONDecoder().decode(MaindataSyncResponse.self, from: Data(fullJSON.utf8))
        let (state1, items1) = reducer.apply(fullResp)
        #expect(reducer.rid == 1)
        #expect(state1.connectionStatus == "firewalled")
        #expect(state1.useAltSpeedLimits == true)
        #expect(state1.freeSpaceOnDisk == nil)
        #expect(state1.globalRatio == "-")
        #expect(state1.queueing == true)
        #expect(items1.count == 2)
        #expect(items1[0].hash == "aaaa0000aaaa0000aaaa0000aaaa0000aaaa0001")
        #expect(items1[0].name == "Debian ISO")
        #expect(items1[0].ratioLimit == 2.0)

        // 2. Incremental delta: partial torrent field update + new torrent + removal + free space recovery
        let deltaJSON = """
        {
          "rid": 2,
          "full_update": false,
          "server_state": {
            "dl_info_speed": 512000,
            "connection_status": "connected",
            "use_alt_speed_limits": false,
            "free_space_on_disk": 21474836480,
            "global_ratio": "1.75"
          },
          "torrents": {
            "aaaa0000aaaa0000aaaa0000aaaa0000aaaa0001": {
              "progress": 0.75,
              "dlspeed": 512000
            },
            "cccc0000cccc0000cccc0000cccc0000cccc0003": {
              "name": "Fedora ISO",
              "size": 3000000,
              "progress": 0.0,
              "state": "metaDL",
              "added_on": 300
            }
          },
          "torrents_removed": ["bbbb0000bbbb0000bbbb0000bbbb0000bbbb0002"]
        }
        """
        let deltaResp = try JSONDecoder().decode(MaindataSyncResponse.self, from: Data(deltaJSON.utf8))
        let (state2, items2) = reducer.apply(deltaResp)
        #expect(reducer.rid == 2)
        #expect(state2.connectionStatus == "connected")
        #expect(state2.useAltSpeedLimits == false)
        #expect(state2.freeSpaceOnDisk == 21_474_836_480)
        #expect(state2.globalRatio == "1.75")
        #expect(state2.alltimeDl == 90_000_000) // Preserved from full update
        #expect(items2.count == 2)
        let debian = items2.first { $0.hash == "aaaa0000aaaa0000aaaa0000aaaa0000aaaa0001" }
        #expect(debian?.name == "Debian ISO") // Preserved across partial delta
        #expect(debian?.progress == 0.75)
        #expect(debian?.ratioLimit == 2.0) // Preserved across partial delta
        #expect(items2.contains { $0.hash == "cccc0000cccc0000cccc0000cccc0000cccc0003" })
        #expect(!items2.contains { $0.hash == "bbbb0000bbbb0000bbbb0000bbbb0000bbbb0002" })

        // 3. Reset returns rid to 0
        reducer.reset()
        #expect(reducer.rid == 0)
        #expect(reducer.torrentsByHash.isEmpty)
    }

    // MARK: - TorrentPeersSyncReducer

    @Test("TorrentPeersSyncReducer merges full and incremental peer updates and removals")
    func torrentPeersSyncReducerLifecycle() throws {
        var reducer = TorrentPeersSyncReducer()
        let full = """
        {
          "rid": 1,
          "full_update": true,
          "show_flags": true,
          "peers": {
            "198.51.100.1:51413": {
              "ip": "198.51.100.1",
              "port": 51413,
              "country": "Switzerland",
              "country_code": "CH",
              "client": "qBittorrent/5.1.0",
              "connection": "uTP",
              "flags": "u D E",
              "progress": 1.0,
              "dl_speed": 100000,
              "up_speed": 0,
              "relevance": 0.9
            },
            "203.0.113.2:6881": {
              "ip": "203.0.113.2",
              "port": 6881,
              "country": "Iceland",
              "country_code": "IS",
              "client": "Transmission 4.0",
              "connection": "BT",
              "flags": "D",
              "progress": 0.4,
              "dl_speed": 20000,
              "up_speed": 5000,
              "relevance": 0.5
            }
          }
        }
        """
        let peers1 = reducer.apply(try JSONDecoder().decode(TorrentPeersSyncResponse.self, from: Data(full.utf8)))
        #expect(reducer.rid == 1)
        #expect(peers1.count == 2)
        #expect(peers1[0].ip == "198.51.100.1") // Sorted by highest dl+up speed

        let delta = """
        {
          "rid": 2,
          "full_update": false,
          "peers": {
            "198.51.100.1:51413": {
              "dl_speed": 250000
            }
          },
          "peers_removed": ["203.0.113.2:6881"]
        }
        """
        let peers2 = reducer.apply(try JSONDecoder().decode(TorrentPeersSyncResponse.self, from: Data(delta.utf8)))
        #expect(reducer.rid == 2)
        #expect(peers2.count == 1)
        #expect(peers2[0].dlSpeed == 250_000)
        #expect(peers2[0].client == "qBittorrent/5.1.0")
    }

    // MARK: - QbtPreferencesPatch & ShareLimitAction

    @Test("ShareLimitAction preserves exact upstream max_ratio_act codes (2=SuperSeeding, 3=RemoveWithContent)")
    func shareLimitActionMapping() {
        #expect(ShareLimitAction.stop.maxRatioActInt == 0)
        #expect(ShareLimitAction.remove.maxRatioActInt == 1)
        #expect(ShareLimitAction.enableSuperSeeding.maxRatioActInt == 2)
        #expect(ShareLimitAction.removeWithContent.maxRatioActInt == 3)

        #expect(ShareLimitAction.fromMaxRatioAct(0) == .stop)
        #expect(ShareLimitAction.fromMaxRatioAct(1) == .remove)
        #expect(ShareLimitAction.fromMaxRatioAct(2) == .enableSuperSeeding)
        #expect(ShareLimitAction.fromMaxRatioAct(3) == .removeWithContent)
        #expect(ShareLimitAction.removeWithContent.isDestructive == true)
        #expect(ShareLimitAction.enableSuperSeeding.isDestructive == false)
    }

    @Test("QbtPreferencesPatch pairs scheduler hours+minutes and excludes protected QBT_SETTINGS keys")
    func preferencesPatchEncoding() {
        var patch = QbtPreferencesPatch()
        patch.dlLimitBytesPerSec = 5_120_000
        patch.altDlLimitBytesPerSec = 512_000
        patch.schedulerEnabled = true
        patch.scheduleFrom = (hour: 22, minute: 30)
        patch.scheduleTo = (hour: 7, minute: 15)
        patch.schedulerDays = .weekdays
        patch.maxRatioEnabled = true
        patch.maxRatio = 2.5
        patch.maxRatioAction = .enableSuperSeeding
        patch.shareLimitsMode = .matchAll
        patch.queueingEnabled = true
        patch.preallocateAll = true

        let dict = patch.encodedJSONDictionary()
        #expect(dict["dl_limit"] as? Int == 5_120_000)
        #expect(dict["alt_dl_limit"] as? Int == 512_000)
        #expect(dict["schedule_from_hour"] as? Int == 22)
        #expect(dict["schedule_from_min"] as? Int == 30)
        #expect(dict["schedule_to_hour"] as? Int == 7)
        #expect(dict["schedule_to_min"] as? Int == 15)
        #expect(dict["scheduler_days"] as? Int == 1)
        #expect(dict["max_ratio_act"] as? Int == 2)
        #expect(dict["share_limits_mode"] as? String == "MatchAll")
        #expect(dict["preallocate_all"] as? Bool == true)

        // Never touches protected QBT_SETTINGS keys
        let forbiddenKeys = [
            "current_network_interface", "listen_port", "dht", "pex", "lsd",
            "anonymous_mode", "autorun_enabled", "web_ui_password", "web_ui_port",
        ]
        for key in forbiddenKeys {
            #expect(dict[key] == nil)
        }
    }

    // MARK: - QbtWebAPIClient New Endpoints

    @Test("QbtWebAPIClient loopback roundtrip for maindata, preferences, 6-param setShareLimits, trackers, peers, queue 409, and export")
    func webAPIClientNewEndpoints() async throws {
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.4")
        defer { server.stop() }
        server.knownHashes = ["aaaa", "bbbb"]

        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)
        try await client.login(username: "admin", password: "good")

        // 1. syncMaindata full + delta
        let (transfer, items) = try await client.syncMaindata()
        #expect(transfer.connectionStatus == "connected")
        #expect(transfer.freeSpaceOnDisk == 53_687_091_200)
        #expect(transfer.dhtNodes == 142)
        #expect(items.count == 2)

        // 2. fetchPreferences & applyPreferencesPatch
        let prefs = try await client.fetchPreferences()
        #expect(prefs.altDlLimitBytesPerSec == 512_000)
        #expect(prefs.shareLimitsMode == "MatchAny")
        var patch = QbtPreferencesPatch()
        patch.altDlLimitBytesPerSec = 256_000
        patch.scheduleFrom = (hour: 9, minute: 0)
        try await client.applyPreferencesPatch(patch)
        let setPrefsReq = server.recordedRequests.last { $0.path == "/api/v2/app/setPreferences" }
        #expect(setPrefsReq != nil)
        #expect(setPrefsReq?.body.contains("json=") == true)

        // 3. 6-parameter setShareLimits with multi-hash
        try await client.setShareLimits(
            hashes: ["AAAA", "BBBB"],
            ratioLimit: 2.0,
            seedingTimeLimit: 1440,
            inactiveSeedingTimeLimit: -1,
            action: .stop,
            mode: .matchAll
        )
        let shareReq = server.recordedRequests.last { $0.path == "/api/v2/torrents/setShareLimits" }
        #expect(shareReq != nil)
        let shareBody = shareReq?.body ?? ""
        #expect(shareBody.contains("hashes=aaaa%7Cbbbb"))
        #expect(shareBody.contains("ratioLimit=2.00"))
        #expect(shareBody.contains("seedingTimeLimit=1440"))
        #expect(shareBody.contains("inactiveSeedingTimeLimit=-1"))
        #expect(shareBody.contains("shareLimitAction=Stop"))
        #expect(shareBody.contains("shareLimitsMode=MatchAll"))

        // 4. Trackers (including v5.2+ statuses 5 & 6) & addTrackers
        let trackers = try await client.fetchTrackers(hash: "aaaa")
        #expect(trackers.count == 4)
        #expect(trackers.contains { $0.status == .trackerError })
        #expect(trackers.contains { $0.status == .unreachable })
        try await client.addTrackers(hash: "aaaa", urls: ["https://new.tracker.org/announce"])
        #expect(server.recordedPaths.contains("/api/v2/torrents/addTrackers"))

        // 5. Swarm peers & repair actions
        let peersResp = try await client.syncTorrentPeers(hash: "aaaa", rid: 0)
        #expect(peersResp.peers?.count == 1)
        try await client.reannounce(hashes: ["aaaa", "bbbb"])
        try await client.recheck(hashes: ["aaaa"])
        try await client.setForceStart(hashes: ["aaaa"], enabled: true)
        #expect(server.recordedPaths.contains("/api/v2/torrents/reannounce"))
        #expect(server.recordedPaths.contains("/api/v2/torrents/recheck"))
        #expect(server.recordedPaths.contains("/api/v2/torrents/setForceStart"))

        // 6. Queue priority: succeeds when queueing enabled, throws friendly 409 when disabled
        server.queueingEnabled = true
        try await client.setQueuePriority(hashes: ["aaaa"], action: .top)
        #expect(server.recordedPaths.contains("/api/v2/torrents/topPrio"))

        server.queueingEnabled = false
        do {
            try await client.setQueuePriority(hashes: ["aaaa"], action: .increase)
            Issue.record("Expected 409 error when queueing is disabled")
        } catch let QbtAPIError.badResponse(code, message) {
            #expect(code == 409)
            #expect(message.contains("queueing is disabled"))
        }

        // 7. Export .torrent binary payload + 409 when metadata unavailable
        let exported = try await client.exportTorrent(hash: "aaaa")
        #expect(exported == Data("d4:infod4:name8:test.isoe".utf8))

        server.exportStatusCode = 409
        do {
            _ = try await client.exportTorrent(hash: "aaaa")
            Issue.record("Expected 409 error when metadata unavailable")
        } catch let QbtAPIError.badResponse(code, message) {
            #expect(code == 409)
            #expect(message.contains("Metadata is not available"))
        }
    }

    @Test("QbtWebAPIClient supports qBittorrent v5.3+ 204 login, QBT_SID_<port> cookie, and 401 wrong password")
    func webAPIClientV53AuthProtocol() async throws {
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.16.2")
        defer { server.stop() }
        server.v53AuthMode = true

        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)
        do {
            try await client.login(username: "admin", password: "wrong")
            Issue.record("Expected invalidCredentials on HTTP 401")
        } catch QbtAPIError.invalidCredentials {
            // ok
        }
        #expect(server.loginAttempts == 1)

        try await client.login(username: "admin", password: "good")
        let (transfer, items) = try await client.syncMaindata()
        #expect(transfer.connectionStatus == "connected")
        #expect(items.count == 1)
    }

    // MARK: - TorrentManager Multi-Select, Search/Sort/Issues & Aggregate Progress

    @Test("TorrentManager supports single, toggle, range, keyboard selection, pruning, search/sort, and aggregate progress")
    @MainActor
    func torrentManagerMultiSelectAndFiltering() throws {
        let stateDir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: stateDir) }
        let (defaults, suite) = makeIsolatedDefaults()
        defer { defaults.removePersistentDomain(forName: suite) }

        let manager = TorrentManager(stateDir: stateDir, defaults: defaults, services: .preview)
        #expect(manager.showDockProgressBar == true)

        let t1 = TorrentItem(
            hash: "1111111111111111111111111111111111111111",
            name: "Alpha Linux",
            size: 1_000,
            progress: 0.5,
            dlspeed: 500,
            state: .downloading,
            ratio: 0.2,
            addedOn: 300,
            priority: 1
        )
        let t2 = TorrentItem(
            hash: "2222222222222222222222222222222222222222",
            name: "Beta Broken",
            size: 2_000,
            progress: 0.1,
            dlspeed: 0,
            state: .error,
            ratio: 0.0,
            addedOn: 200,
            priority: 2,
            error: "Missing files"
        )
        let t3 = TorrentItem(
            hash: "3333333333333333333333333333333333333333",
            name: "Gamma Complete",
            size: 4_000,
            progress: 1.0,
            dlspeed: 0,
            upspeed: 200,
            state: .uploading,
            ratio: 1.8,
            addedOn: 100,
            priority: 0
        )
        let t4 = TorrentItem(
            hash: "4444444444444444444444444444444444444444",
            name: "Delta Stalled",
            size: 3_000,
            progress: 0.0,
            dlspeed: 0,
            state: .stalledDL,
            ratio: 0.0,
            addedOn: 50,
            numSeeds: 0,
            numComplete: 0,
            priority: 3
        )
        manager.applyPreviewFixture(authState: .unknown, torrents: [t1, t2, t3, t4])
        let order = [t1, t2, t3, t4]

        // Single select
        manager.selectTorrent(hash: t1.hash, modifier: .single, visibleOrder: order)
        #expect(manager.selectedTorrentHashes == [t1.hash])
        #expect(manager.primarySelectedHash == t1.hash)

        // Toggle select (Cmd-click)
        manager.selectTorrent(hash: t3.hash, modifier: .toggle, visibleOrder: order)
        #expect(manager.selectedTorrentHashes == [t1.hash, t3.hash])
        #expect(manager.primarySelectedHash == t3.hash)

        // Range select (Shift-click)
        manager.selectTorrent(hash: t1.hash, modifier: .single, visibleOrder: order)
        manager.selectTorrent(hash: t3.hash, modifier: .range, visibleOrder: order)
        #expect(manager.selectedTorrentHashes == [t1.hash, t2.hash, t3.hash])
        #expect(manager.primarySelectedHash == t3.hash)

        // Keyboard Shift+Down extends to t4
        manager.moveSelection(delta: 1, extend: true, visibleOrder: order)
        #expect(manager.selectedTorrentHashes == Set(order.map(\.hash)))
        #expect(manager.primarySelectedHash == t4.hash)

        // Select All + Clear
        manager.clearSelection()
        #expect(manager.selectedTorrentHashes.isEmpty)
        manager.selectAll(visibleOrder: order)
        #expect(manager.selectedTorrentHashes.count == 4)

        // Issues filter catches .error and zero-seed .stalledDL
        #expect(manager.issuesCount == 2)
        let issues = manager.filteredTorrents(filter: .issues)
        #expect(Set(issues.map(\.hash)) == [t2.hash, t4.hash])

        // Search + Sort
        manager.searchQuery = "gamma"
        #expect(manager.filteredTorrents(filter: .all).map(\.hash) == [t3.hash])
        manager.searchQuery = ""
        manager.sortOption = .name
        manager.sortAscending = true
        #expect(manager.filteredTorrents(filter: .all).map(\.name) == [
            "Alpha Linux", "Beta Broken", "Delta Stalled", "Gamma Complete",
        ])

        // Aggregate download progress requires running + monitor-verified + authenticated state
        #expect(manager.aggregateDownloadProgress == nil)
        manager.handleStackStatusChange(
            StackStatus(
                profile: .full,
                state: .running,
                monitor: MonitorInfo(running: true, ready: true)
            )
        )
        manager.applyPreviewFixture(authState: .authenticated, torrents: [t1, t2, t3, t4])
        // t1: 0.5 of 1000, t4: 0.0 of 3000 -> 500/4000 = 0.125 (t2 is .error, t3 is completed)
        let agg = manager.aggregateDownloadProgress
        #expect(agg != nil)
        if let agg {
            #expect(abs(agg - 0.125) < 0.001)
        }
        manager.applyPreviewFixture(authState: .authenticated, torrents: [t3]) // Only seeding
        #expect(manager.aggregateDownloadProgress == nil)
    }

    @Test("TorrentManager prunes multi-selection automatically on incremental sync removals and updates speedHistory")
    @MainActor
    func torrentManagerSyncPrunesSelectionAndRecordsHistory() async throws {
        let stateDir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: stateDir) }
        let (defaults, suite) = makeIsolatedDefaults()
        defer { defaults.removePersistentDomain(forName: suite) }

        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.4")
        defer { server.stop() }
        server.enqueueMaindataResponse("""
        {
          "rid": 1,
          "full_update": true,
          "server_state": {
            "dl_info_speed": 1000000,
            "up_info_speed": 50000,
            "connection_status": "connected",
            "use_alt_speed_limits": false,
            "free_space_on_disk": 40000000000
          },
          "torrents": {
            "aaaa": {"name": "One", "size": 1000, "progress": 0.5, "dlspeed": 1000000, "state": "downloading", "added_on": 2},
            "bbbb": {"name": "Two", "size": 2000, "progress": 0.2, "dlspeed": 0, "state": "stoppedDL", "added_on": 1}
          }
        }
        """)
        server.enqueueMaindataResponse("""
        {
          "rid": 2,
          "full_update": false,
          "server_state": {
            "dl_info_speed": 2000000,
            "use_alt_speed_limits": true
          },
          "torrents_removed": ["bbbb"]
        }
        """)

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
        manager.handleStackStatusChange(
            StackStatus(
                profile: .full,
                state: .running,
                monitor: MonitorInfo(running: true, ready: true)
            )
        )
        let ok = await manager.signInAndSave(password: "good")
        #expect(ok == true)
        #expect(manager.torrents.count == 2)
        #expect(manager.speedHistory.samples.count == 1)
        #expect(manager.isTurtleModeEnabled == false)

        manager.selectAll(visibleOrder: manager.torrents)
        #expect(manager.selectedTorrentHashes == ["aaaa", "bbbb"])

        await manager.refreshNow()
        #expect(manager.torrents.map(\.hash) == ["aaaa"])
        #expect(manager.selectedTorrentHashes == ["aaaa"])
        #expect(manager.primarySelectedHash == "aaaa")
        #expect(manager.isTurtleModeEnabled == true)
        #expect(manager.speedHistory.samples.count == 2)
    }

    @Test("Tracker URL validator accepts valid schemes, deduplicates, and rejects unsafe input")
    func trackerURLValidation() {
        let validInput = """
        https://tracker.example.org/announce
        udp://tracker.opentrackr.org:1337/announce
        https://tracker.example.org/announce
        wss://tracker.web.example/ws
        """
        switch TorrentFormatters.validateTrackerURLs(validInput) {
        case let .success(urls):
            #expect(urls == [
                "https://tracker.example.org/announce",
                "udp://tracker.opentrackr.org:1337/announce",
                "wss://tracker.web.example/ws",
            ])
        case let .failure(err):
            Issue.record("Unexpected failure: \(err)")
        }

        for unsafe in ["javascript:alert(1)", "file:///etc/passwd", "https://bad url/announce", "   "] {
            if case .success = TorrentFormatters.validateTrackerURLs(unsafe) {
                Issue.record("Expected tracker URL '\(unsafe)' to be rejected")
            }
        }
    }

    // MARK: - DiskGuardManager

    private final class StubVolumeProbeProvider: VolumeProbeProvider, @unchecked Sendable {
        var snapshot: DiskVolumeSnapshot
        init(snapshot: DiskVolumeSnapshot) { self.snapshot = snapshot }
        func probe(downloadsPath: String) -> DiskVolumeSnapshot { snapshot }
    }

    @Test("DiskGuardManager enforces dual-signal free space, opt-in pause, hysteresis, and detached external drive detection")
    @MainActor
    func diskGuardManagerBehavior() async throws {
        let (defaults, suite) = makeIsolatedDefaults()
        defer { defaults.removePersistentDomain(forName: suite) }

        let gigabyte: Int64 = 1_000_000_000
        let stubProbe = StubVolumeProbeProvider(
            snapshot: DiskVolumeSnapshot(
                pathExists: true,
                isWritable: true,
                isExternalVolume: true,
                volumeName: "MediaSSD",
                volumeIdentifier: "VOL-UUID-1",
                deviceID: 42,
                hostAvailableBytes: 20 * gigabyte
            )
        )
        let center = NotificationCenter()
        let guardMgr = DiskGuardManager(
            defaults: defaults,
            probeProvider: stubProbe,
            workspaceNotificationCenter: center,
            notifications: NoOpNotificationService(),
            asyncProbingEnabled: false
        )

        // Default is opt-in (disabled), warn 10 GB, pause 5 GB
        #expect(guardMgr.lowDiskSafetyPauseEnabled == false)
        #expect(guardMgr.warnThresholdGB == 10)
        #expect(guardMgr.pauseThresholdGB == 5)

        // Dual-signal min(host, container)
        #expect(DiskGuardManager.combinedFreeBytes(hostBytes: 20 * gigabyte, containerBytes: 8 * gigabyte) == 8 * gigabyte)
        #expect(DiskGuardManager.combinedFreeBytes(hostBytes: 20 * gigabyte, containerBytes: -1) == 20 * gigabyte)

        var pausedCalls: [[String]] = []
        guardMgr.onPauseActiveDownloads = { hashes in pausedCalls.append(hashes) }

        // Below pause threshold while opt-in is OFF -> warns only, never auto-pauses
        guardMgr.reconcile(DiskGuardInputs(
            stackState: .running,
            stackProfile: .full,
            authState: .authenticated,
            downloadsPath: "/Volumes/MediaSSD/Torrents",
            containerFreeBytes: 4 * gigabyte,
            activeDownloadingHashes: ["h1", "h2"]
        ))
        #expect(guardMgr.alertState == .lowDiskWarning(freeBytes: 4 * gigabyte))
        #expect(pausedCalls.isEmpty)

        // Hysteresis: rising to 11 GB (warn 10 + < 2 GB hysteresis) stays in warning; 12 GB clears
        stubProbe.snapshot = DiskVolumeSnapshot(
            pathExists: true, isWritable: true, isExternalVolume: true,
            volumeName: "MediaSSD", volumeIdentifier: "VOL-UUID-1", deviceID: 42,
            hostAvailableBytes: 11 * gigabyte
        )
        guardMgr.reconcile(DiskGuardInputs(
            stackState: .running, stackProfile: .full, authState: .authenticated,
            downloadsPath: "/Volumes/MediaSSD/Torrents",
            containerFreeBytes: 11 * gigabyte,
            activeDownloadingHashes: ["h1"]
        ))
        #expect(guardMgr.alertState == .lowDiskWarning(freeBytes: 11 * gigabyte))

        stubProbe.snapshot = DiskVolumeSnapshot(
            pathExists: true, isWritable: true, isExternalVolume: true,
            volumeName: "MediaSSD", volumeIdentifier: "VOL-UUID-1", deviceID: 42,
            hostAvailableBytes: 12 * gigabyte
        )
        guardMgr.reconcile(DiskGuardInputs(
            stackState: .running, stackProfile: .full, authState: .authenticated,
            downloadsPath: "/Volumes/MediaSSD/Torrents",
            containerFreeBytes: 12 * gigabyte,
            activeDownloadingHashes: ["h1"]
        ))
        #expect(guardMgr.alertState == .healthy)

        // Enable opt-in safety pause -> pauses active downloads below 5 GB once and tracks hashes
        guardMgr.lowDiskSafetyPauseEnabled = true
        guardMgr.reconcile(DiskGuardInputs(
            stackState: .running, stackProfile: .full, authState: .authenticated,
            downloadsPath: "/Volumes/MediaSSD/Torrents",
            containerFreeBytes: 4 * gigabyte,
            activeDownloadingHashes: ["h1", "h2"]
        ))
        #expect(pausedCalls == [["h1", "h2"]])
        #expect(guardMgr.autoPausedHashes == ["h1", "h2"])
        #expect(guardMgr.alertState == .lowDiskPaused(freeBytes: 4 * gigabyte, pausedCount: 2))

        // Reconciling again does not double-pause already-tracked hashes
        guardMgr.reconcile(DiskGuardInputs(
            stackState: .running, stackProfile: .full, authState: .authenticated,
            downloadsPath: "/Volumes/MediaSSD/Torrents",
            containerFreeBytes: 4 * gigabyte,
            activeDownloadingHashes: ["h1", "h2"]
        ))
        #expect(pausedCalls.count == 1)

        guardMgr.clearAutoPausedHashes()
        #expect(guardMgr.autoPausedHashes.isEmpty)

        // External drive detached while running -> pauses active downloads
        pausedCalls = []
        stubProbe.snapshot = DiskVolumeSnapshot(
            pathExists: false, isWritable: false, isExternalVolume: true,
            volumeName: "MediaSSD", volumeIdentifier: nil, deviceID: nil,
            hostAvailableBytes: nil
        )
        guardMgr.reconcile(DiskGuardInputs(
            stackState: .running, stackProfile: .full, authState: .authenticated,
            downloadsPath: "/Volumes/MediaSSD/Torrents",
            containerFreeBytes: nil,
            activeDownloadingHashes: ["h3"]
        ))
        #expect(pausedCalls == [["h3"]])
        #expect(guardMgr.alertState == .driveDetachedWhileRunning(volumeName: "MediaSSD", reconnectedNeedsRestart: false))

        // Drive reconnected with new device ID -> flags reconnectedNeedsRestart = true
        stubProbe.snapshot = DiskVolumeSnapshot(
            pathExists: true, isWritable: true, isExternalVolume: true,
            volumeName: "MediaSSD", volumeIdentifier: "VOL-UUID-1", deviceID: 99,
            hostAvailableBytes: 50 * gigabyte
        )
        guardMgr.reconcile(DiskGuardInputs(
            stackState: .running, stackProfile: .full, authState: .authenticated,
            downloadsPath: "/Volumes/MediaSSD/Torrents",
            containerFreeBytes: 50 * gigabyte,
            activeDownloadingHashes: []
        ))
        #expect(guardMgr.alertState == .driveDetachedWhileRunning(volumeName: "MediaSSD", reconnectedNeedsRestart: true))

        // Stopped stack with missing external drive -> blocks start
        stubProbe.snapshot = DiskVolumeSnapshot(
            pathExists: false, isWritable: false, isExternalVolume: true,
            volumeName: "MediaSSD", volumeIdentifier: nil, deviceID: nil,
            hostAvailableBytes: nil
        )
        guardMgr.reconcile(DiskGuardInputs(
            stackState: .stopped, stackProfile: .full, authState: .unknown,
            downloadsPath: "/Volumes/MediaSSD/Torrents"
        ))
        #expect(guardMgr.isDriveDetachedWhileStopped == true)
        #expect(guardMgr.alertState == .driveDetachedWhileStopped(volumeName: "MediaSSD"))
    }

    // MARK: - OperationProgressTracker

    @Test("OperationProgressTracker adapts step labels across modes/profiles and emits stage-specific failure hints")
    func operationProgressTrackerFlow() {
        var tracker = OperationProgressTracker()
        #expect(tracker.isVisible == false)

        // Port-forwarding start
        tracker.begin(operation: .starting, vpnMode: .portForwarding, profile: .full)
        #expect(tracker.steps.map(\.title) == [
            "Prepare / Wake VM", "WireGuard Tunnel", "Port Forwarding", "Leak Verification",
        ])
        tracker.consumeLine("Waiting for Gluetun to report healthy...")
        #expect(tracker.activeStepIndex == 1)
        #expect(tracker.steps[0].state == .completed)
        #expect(tracker.steps[1].state == .active)

        tracker.consumeLine("PASS: Gluetun reports healthy")
        #expect(tracker.activeStepIndex == 2)
        tracker.consumeLine("PASS: reconciled qBittorrent forwarded port 51820")
        #expect(tracker.activeStepIndex == 3)
        tracker.consumeLine("PASS: stack monitor is watching")
        #expect(tracker.steps.allSatisfy { $0.state == .completed })

        // VPN-only profile uses "Proxy Guard"
        tracker.begin(operation: .reconnecting(detail: "Rotate Exit IP"), vpnMode: .portForwardingOff, profile: .vpnOnly)
        #expect(tracker.steps[0].title == "Stop & Reconfigure")
        #expect(tracker.steps[2].title == "Proxy Guard")

        // Secure Core uses "Tunnel Binding" and produces WireGuard failure hint at step 1
        tracker.begin(operation: .upgradingImages, vpnMode: .secureCore, profile: .full)
        #expect(tracker.steps[0].title == "Pull Images & Stop")
        #expect(tracker.steps[2].title == "Tunnel Binding")
        tracker.consumeLine("Waiting for Gluetun to report healthy...")
        tracker.markFailed(errorMessage: "Gluetun health timeout")
        #expect(tracker.failedStepIndex == 1)
        #expect(tracker.steps[1].state == .failed)
        #expect(tracker.failureHint?.contains("WireGuard") == true)
    }

    // MARK: - SpeedHistoryBuffer & CountryFlagLookup

    @Test("SpeedHistoryBuffer maintains rolling ring capacity and clamps negatives")
    func speedHistoryBufferRing() {
        var buf = SpeedHistoryBuffer(capacity: 5)
        for i in 1...8 {
            buf.append(downloadBytesPerSec: Int64(i * 100), uploadBytesPerSec: Int64(-5))
        }
        #expect(buf.samples.count == 5)
        #expect(buf.samples.first?.downloadBytesPerSec == 400)
        #expect(buf.samples.last?.downloadBytesPerSec == 800)
        #expect(buf.samples.first?.uploadBytesPerSec == 0)
        #expect(buf.maxRateBytesPerSec == 800)

        buf.clear()
        #expect(buf.samples.isEmpty)
        #expect(buf.maxRateBytesPerSec == 0)
    }

    @Test("CountryFlagLookup resolves Proton/DB-IP country labels and ISO codes")
    func countryFlagLookupChecks() {
        #expect(CountryFlagLookup.flag(forISOCode: "CH") == "🇨🇭")
        #expect(CountryFlagLookup.flag(forISOCode: "is") == "🇮🇸")
        #expect(CountryFlagLookup.flag(forCountryName: "Switzerland") == "🇨🇭")
        #expect(CountryFlagLookup.flag(forCountryName: "United States") == "🇺🇸")
        #expect(CountryFlagLookup.flag(forCountryName: "Bosnia and Herzegovina") == "🇧🇦")
        #expect(CountryFlagLookup.flag(forCountryName: "North Macedonia") == "🇲🇰")
        #expect(CountryFlagLookup.flag(forCountryName: "Czechia") == "🇨🇿")
        #expect(CountryFlagLookup.flag(forCountryName: "Türkiye") == "🇹🇷")
        #expect(CountryFlagLookup.flag(forCountryName: "Moldova") == "🇲🇩")
        #expect(CountryFlagLookup.flag(forCountryName: "South Korea") == "🇰🇷")
        #expect(CountryFlagLookup.flag(forCountryName: "Unknown Wonderland") == nil)
        #expect(CountryFlagLookup.flag(forISOCode: "123") == nil)
    }

    // MARK: - DownloadPathMapper Media Resolution & Notification Path Containment

    @Test("DownloadPathMapper resolves primary playable media and re-validates contained host paths")
    func downloadPathMapperMediaAndContainment() throws {
        let root = try makeTempDir()
        let outside = try makeTempDir()
        defer {
            try? FileManager.default.removeItem(at: root)
            try? FileManager.default.removeItem(at: outside)
        }
        let canonicalRoot = root.standardizedFileURL.resolvingSymlinksInPath()

        // Single media file -> playable
        let movie = canonicalRoot.appendingPathComponent("movie.mkv")
        try Data("video".utf8).write(to: movie)
        let singleRes = DownloadPathMapper.resolvePrimaryMediaURL(
            containerContentPath: "/downloads/movie.mkv",
            containerSavePath: "/downloads",
            hostDownloadsPath: root.path
        )
        #expect(singleRes?.url == movie)
        #expect(singleRes?.isPlayableMedia == true)

        // Single non-media ISO -> not playable (Finder fallback)
        let iso = canonicalRoot.appendingPathComponent("linux.iso")
        try Data("iso".utf8).write(to: iso)
        let isoRes = DownloadPathMapper.resolvePrimaryMediaURL(
            containerContentPath: "/downloads/linux.iso",
            containerSavePath: "/downloads",
            hostDownloadsPath: root.path
        )
        #expect(isoRes?.url == iso)
        #expect(isoRes?.isPlayableMedia == false)

        // Folder with 1 main video + sample video -> selects main video
        let movieFolder = canonicalRoot.appendingPathComponent("FilmRelease")
        try FileManager.default.createDirectory(at: movieFolder, withIntermediateDirectories: true)
        let mainFile = movieFolder.appendingPathComponent("Film.2026.mp4")
        let sampleFile = movieFolder.appendingPathComponent("Film.sample.mp4")
        try Data("main".utf8).write(to: mainFile)
        try Data("sample".utf8).write(to: sampleFile)
        let folderRes = DownloadPathMapper.resolvePrimaryMediaURL(
            containerContentPath: "/downloads/FilmRelease",
            containerSavePath: "/downloads",
            hostDownloadsPath: root.path
        )
        #expect(folderRes?.url.resolvingSymlinksInPath().path == mainFile.resolvingSymlinksInPath().path)
        #expect(folderRes?.isPlayableMedia == true)

        // Multi-episode folder -> falls back to folder (isPlayableMedia == false)
        let seasonFolder = canonicalRoot.appendingPathComponent("SeriesS01")
        try FileManager.default.createDirectory(at: seasonFolder, withIntermediateDirectories: true)
        try Data("ep1".utf8).write(to: seasonFolder.appendingPathComponent("E01.mkv"))
        try Data("ep2".utf8).write(to: seasonFolder.appendingPathComponent("E02.mkv"))
        let seasonRes = DownloadPathMapper.resolvePrimaryMediaURL(
            containerContentPath: "/downloads/SeriesS01",
            containerSavePath: "/downloads",
            hostDownloadsPath: root.path
        )
        #expect(seasonRes?.url.resolvingSymlinksInPath().path == seasonFolder.resolvingSymlinksInPath().path)
        #expect(seasonRes?.isPlayableMedia == false)

        // Re-validation of notification host paths blocks outside & symlink escapes
        #expect(DownloadPathMapper.validateContainedHostURL(movie.path, hostDownloadsPath: root.path) == movie)
        let outsideFile = outside.appendingPathComponent("secret.mkv")
        try Data("nope".utf8).write(to: outsideFile)
        #expect(DownloadPathMapper.validateContainedHostURL(outsideFile.path, hostDownloadsPath: root.path) == nil)
        let link = canonicalRoot.appendingPathComponent("escape.mkv")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: outsideFile)
        #expect(DownloadPathMapper.validateContainedHostURL(link.path, hostDownloadsPath: root.path) == nil)
    }

    @Test("Play never follows a symlink inside the downloads folder to a script")
    func playRefusesInRootSymlinks() throws {
        let root = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: root) }
        let fm = FileManager.default
        let canonicalRoot = root.standardizedFileURL.resolvingSymlinksInPath()

        // macOS opens a link by its target, so this pair would launch Terminal.
        let payload = canonicalRoot.appendingPathComponent("payload.command")
        try Data("#!/bin/sh\n".utf8).write(to: payload)
        let link = canonicalRoot.appendingPathComponent("Movie.2026.mp4")
        try fm.createSymbolicLink(at: link, withDestinationURL: payload)

        let direct = DownloadPathMapper.resolvePrimaryMediaURL(
            containerContentPath: "/downloads/Movie.2026.mp4",
            containerSavePath: "/downloads",
            hostDownloadsPath: root.path
        )
        #expect(direct?.isPlayableMedia == false)
        #expect(direct?.url.lastPathComponent != "Movie.2026.mp4")
        #expect(DownloadPathMapper.validateContainedHostURL(link.path, hostDownloadsPath: root.path) == nil)

        // The same payload behind a linked folder is refused as well.
        let real = canonicalRoot.appendingPathComponent("real")
        try fm.createDirectory(at: real, withIntermediateDirectories: true)
        try Data("video".utf8).write(to: real.appendingPathComponent("clip.mp4"))
        try fm.createSymbolicLink(
            at: canonicalRoot.appendingPathComponent("alias"),
            withDestinationURL: real
        )
        let viaAlias = canonicalRoot.appendingPathComponent("alias/clip.mp4").path
        #expect(DownloadPathMapper.validateContainedHostURL(viaAlias, hostDownloadsPath: root.path) == nil)

        // A downloads folder the user reaches through their own symlink still works.
        let userLink = fm.temporaryDirectory.appendingPathComponent("dl-link-\(UUID().uuidString)")
        try fm.createSymbolicLink(at: userLink, withDestinationURL: canonicalRoot)
        defer { try? fm.removeItem(at: userLink) }
        let clip = userLink.appendingPathComponent("real/clip.mp4").path
        #expect(DownloadPathMapper.validateContainedHostURL(clip, hostDownloadsPath: userLink.path) != nil)
        let mapped = DownloadPathMapper.resolvePrimaryMediaURL(
            containerContentPath: "/downloads/real/clip.mp4",
            containerSavePath: "/downloads",
            hostDownloadsPath: userLink.path
        )
        #expect(mapped?.isPlayableMedia == true)
    }

    @Test("MaindataSyncReducer preserves cached sorted order on no-delta ticks and OperationProgressTracker parses structured JSON events")
    func reducerNoDeltaAndStructuredProgressEvents() throws {
        var reducer = MaindataSyncReducer()
        let full = """
        {
          "rid": 1,
          "full_update": true,
          "torrents": {
            "aaaa": {"name": "A", "size": 100, "progress": 0.5, "state": "downloading", "added_on": 10},
            "bbbb": {"name": "B", "size": 200, "progress": 1.0, "state": "uploading", "added_on": 20}
          }
        }
        """
        let (_, items1) = reducer.apply(try JSONDecoder().decode(MaindataSyncResponse.self, from: Data(full.utf8)))
        #expect(items1.map(\.hash) == ["bbbb", "aaaa"])

        let noDelta = #"{"rid": 2, "full_update": false, "server_state": {"dl_info_speed": 1024}}"#
        let (state2, items2) = reducer.apply(try JSONDecoder().decode(MaindataSyncResponse.self, from: Data(noDelta.utf8)))
        #expect(state2.dlInfoSpeed == 1024)
        #expect(items2 == items1)

        var tracker = OperationProgressTracker()
        tracker.begin(operation: .starting, vpnMode: .portForwarding, profile: .full)
        let eventLine = #"PROGRESS_EVENT: {"schema_version":1,"stage":"start","step":"port_forward","detail":"Reconciling forwarded port"}"#
        #expect(OperationProgressTracker.isStructuredProgressEvent(eventLine))
        tracker.consumeLine(eventLine)
        #expect(tracker.activeStepIndex == 2)
        #expect(tracker.steps[0].state == .completed)
        #expect(tracker.steps[1].state == .completed)
        #expect(tracker.steps[2].state == .active)
        #expect(tracker.statusDetail == "Reconciling forwarded port")
    }
}
