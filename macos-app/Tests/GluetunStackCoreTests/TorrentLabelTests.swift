import Foundation
@testable import GluetunStackCore
import Testing

@Suite("Categories and tags")
struct TorrentLabelTests {
    private static func response(_ json: String) throws -> MaindataSyncResponse {
        try JSONDecoder().decode(MaindataSyncResponse.self, from: Data(json.utf8))
    }

    @Test("Successive syncs add, change and remove categories and tags")
    func syncedLabels() throws {
        var reducer = MaindataSyncReducer()
        _ = reducer.apply(try Self.response("""
        {"rid":1,"full_update":true,
         "categories":{"Linux":{"name":"Linux","savePath":"/downloads/linux","download_path":false},
                       "Talks":{"name":"Talks","savePath":""}},
         "tags":["b","a"],
         "torrents":{"AA":{"name":"x","category":"Linux","tags":"a, b"}}}
        """))
        #expect(reducer.labels.categories.map(\.name) == ["Linux", "Talks"])
        #expect(reducer.labels.tags == ["a", "b"])
        #expect(reducer.torrentsByHash["aa"]?.category == "Linux")
        #expect(reducer.torrentsByHash["aa"]?.tagList == ["a", "b"])

        _ = reducer.apply(try Self.response("""
        {"rid":2,"categories":{"Linux":{"savePath":"/elsewhere"},"New":{"name":"New","savePath":""}},
         "categories_removed":["Talks"],"tags":["c"],"tags_removed":["a"],
         "torrents":{"aa":{"category":"","tags":""}}}
        """))
        #expect(reducer.labels.categories.map(\.savePath) == ["/elsewhere", ""])
        #expect(reducer.labels.tags == ["b", "c"])
        #expect(reducer.torrentsByHash["aa"]?.category == "")

        // A sync that says nothing about them keeps them; a full one starts over.
        _ = reducer.apply(try Self.response(#"{"rid":3}"#))
        #expect(reducer.labels.tags == ["b", "c"])
        _ = reducer.apply(try Self.response(#"{"rid":4,"full_update":true}"#))
        #expect(reducer.labels.isEmpty)
    }

    @Test("A category is usable only while all its files stay in the downloads folder", arguments: [
        ("", "", String?.some("")),
        ("/downloads", "", ""),
        ("/downloads/", "", ""),
        ("/downloads/linux/", "", "linux"),
        ("linux/isos", "", "linux/isos"),
        ("/downloads/ok", "/downloads/unfinished", "ok"),
        ("/downloads-old", "", nil),
        ("/config", "", nil),
        ("/downloads/../config", "", nil),
        ("../config", "", nil),
        ("/downloads/ok", "/tmp", nil),
    ])
    func confinement(savePath: String, downloadPath: String, expected: String?) {
        let category = TorrentCategory(name: "x", savePath: savePath, downloadPath: downloadPath)
        #expect(category.subfolder == expected)
    }

    @Test("Names qBittorrent would refuse are explained before they are sent")
    func nameValidation() {
        func accepts(_ result: Result<String, TorrentInputError>) -> Bool {
            if case .success = result { return true }
            return false
        }
        #expect(accepts(TorrentInputParser.validateCategoryName(" Video/Talks ")))
        for bad in ["", "  ", "/a", "a/", "a//b", "a/ /b", "a\\b", "a\nb", String(repeating: "x", count: 65)] {
            #expect(!accepts(TorrentInputParser.validateCategoryName(bad)), "\(bad)")
        }
        #expect(accepts(TorrentInputParser.validateTag("a/b")))
        for bad in ["", "a,b", "a\u{202E}b"] {
            #expect(!accepts(TorrentInputParser.validateTag(bad)), "\(bad)")
        }
    }

    @Test("The Web API gets confined folders and never an empty tag to remove")
    func webAPICalls() async throws {
        let server = try FakeQbtLoopbackServer(webapiVersion: "2.11.4")
        defer { server.stop() }
        let client = try QbtWebAPIClient(baseURL: URL(string: "http://127.0.0.1:\(server.port)")!)
        try await client.login(username: "admin", password: "good")

        try await client.createCategory(name: "Linux ISOs", subfolder: "linux")
        try await client.setCategory(hashes: ["AA", "BB"], name: "Linux ISOs")
        try await client.setCategory(hashes: ["AA"], name: "")
        try await client.addTag("to watch", hashes: ["AA"])
        try await client.removeTag("to watch", hashes: ["AA"])
        try await client.removeTag("", hashes: ["AA"])
        await #expect(throws: TorrentInputError.self) {
            try await client.createCategory(name: "x", subfolder: "../config")
        }

        let magnet = try #require(TorrentInputParser.parseMagnetURI(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=x"
        ))
        try await client.addTorrent(source: magnet, options: AddTorrentOptions(category: "Linux ISOs"))
        await #expect(throws: TorrentInputError.self) {
            try await client.addTorrent(source: magnet, options: AddTorrentOptions(category: "a\r\nb"))
        }

        func bodies(_ path: String) -> [String] {
            server.recordedRequests.filter { $0.path == "/api/v2/torrents/\(path)" }.map(\.body)
        }
        #expect(bodies("createCategory") == ["category=Linux%20ISOs&savePath=%2Fdownloads%2Flinux"])
        #expect(bodies("setCategory") == ["hashes=aa%7Cbb&category=Linux%20ISOs", "hashes=aa&category="])
        #expect(bodies("addTags") == ["hashes=aa&tags=to%20watch"])
        #expect(bodies("removeTags") == ["hashes=aa&tags=to%20watch"])
        #expect(bodies("add").count == 1)
        #expect(bodies("add").first?.contains("name=\"autoTMM\"\r\n\r\nfalse\r\n") == true)
        #expect(bodies("add").first?.contains("name=\"category\"\r\n\r\nLinux ISOs\r\n") == true)
    }

    @Test("The list can be narrowed to a category or tag, and search finds both")
    @MainActor
    func listFilter() throws {
        let suiteName = "gluetun-labels-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let manager = TorrentManager(
            stateDir: FileManager.default.temporaryDirectory, defaults: defaults, services: .preview
        )
        manager.applyPreviewFixture(
            torrents: [
                TorrentItem(hash: "a", name: "one", size: 1, progress: 0, state: .downloading, category: "Linux", tags: "x, y"),
                TorrentItem(hash: "b", name: "two", size: 1, progress: 0, state: .downloading, tags: "y"),
            ],
            labels: TorrentLabels(categories: [TorrentCategory(name: "Linux")], tags: ["x", "y"])
        )
        func shown(_ filter: TorrentLabelFilter?) -> [String] {
            manager.setLabelFilter(filter)
            return manager.filteredTorrents(filter: .all).map(\.hash).sorted()
        }
        #expect(shown(nil) == ["a", "b"])
        #expect(shown(.category("Linux")) == ["a"])
        #expect(shown(.uncategorized) == ["b"])
        #expect(shown(.tag("y")) == ["a", "b"])
        #expect(shown(.tag("x")) == ["a"])
        manager.setLabelFilter(nil)
        manager.searchQuery = "linux"
        #expect(manager.filteredTorrents(filter: .all).map(\.hash) == ["a"])
    }

    @Test("A category that saves elsewhere is refused with a reason")
    @MainActor
    func refusesUnconfinedCategory() async throws {
        let suiteName = "gluetun-labels-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }
        let manager = TorrentManager(
            stateDir: FileManager.default.temporaryDirectory, defaults: defaults, services: .preview
        )
        manager.applyPreviewFixture(
            labels: TorrentLabels(categories: [TorrentCategory(name: "Old", savePath: "/data")])
        )
        let accepted = await manager.setCategory(hashes: ["a"], name: "Old")
        #expect(!accepted)
        #expect(manager.errorMessage?.contains("outside your downloads folder") == true)
    }
}
