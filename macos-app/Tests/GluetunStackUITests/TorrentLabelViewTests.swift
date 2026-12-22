import GluetunStackCore
@testable import GluetunStackUI
import Testing

@MainActor
@Suite("Category and tag controls")
struct TorrentLabelViewTests {
    private func item(_ hash: String, category: String = "", tags: String = "") -> TorrentItem {
        TorrentItem(hash: hash, name: hash, size: 1, progress: 0, state: .downloading, category: category, tags: tags)
    }

    @Test("Several transfers show what they share, not the first one’s values")
    func sharedLabels() {
        let same = SharedTorrentLabels(items: [
            item("a", category: "Linux", tags: "x, y"), item("b", category: "Linux", tags: "y, x"),
        ])
        #expect(same.categoryTitle == "Linux")
        #expect(same.tagsTitle == "x, y")

        let mixed = SharedTorrentLabels(items: [
            item("a", category: "Linux", tags: "x"), item("b", tags: "x, y"),
        ])
        #expect(mixed.category == nil)
        #expect(mixed.categoryTitle == "Mixed")
        #expect(mixed.tagsTitle == "x + others")

        let none = SharedTorrentLabels(items: [item("a")])
        #expect(none.categoryTitle == "None")
        #expect(none.tagsTitle == "None")
    }

    @Test("Choosing a category fills in its folder but never replaces a typed one")
    func addSheetFolder() throws {
        let source = try #require(TorrentInputParser.parseMagnetURI(
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=x"
        ))
        let categories = [
            TorrentCategory(name: "Linux", savePath: "/downloads/linux"),
            TorrentCategory(name: "Talks"),
        ]
        let model = AddTorrentSheetModel(source: source)
        model.chooseCategory("Linux", from: categories)
        #expect(model.subfolder == "linux")
        model.chooseCategory("Talks", from: categories)
        #expect(model.subfolder == "")
        model.subfolder = "mine"
        model.chooseCategory("Linux", from: categories)
        #expect(model.subfolder == "mine")
        #expect(model.category == "Linux")
    }
}
