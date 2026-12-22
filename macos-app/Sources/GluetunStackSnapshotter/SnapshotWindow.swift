import AppKit
import SwiftUI

struct SnapshotError: Error, CustomStringConvertible {
    let description: String

    init(_ description: String) {
        self.description = description
    }
}

/// The packaged app's icon is generated from this artwork. A bare executable
/// has no bundle icon, so the snapshots load it to show what people see.
private let appIconArtwork = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent() // GluetunStackSnapshotter
    .deletingLastPathComponent() // Sources
    .deletingLastPathComponent() // macos-app
    .deletingLastPathComponent() // repository root
    .appendingPathComponent("docs/assets/tunnel-crab.png")

/// Sets the crab icon and keeps the tool out of the Dock. No window is ever
/// ordered onto the screen.
@MainActor
func prepareSnapshotApplication() throws {
    let app = NSApplication.shared
    app.setActivationPolicy(.prohibited)
    guard let icon = NSImage(contentsOf: appIconArtwork) else {
        throw SnapshotError("could not load the app icon from \(appIconArtwork.path)")
    }
    app.applicationIconImage = icon
}

/// An offscreen window that draws like the frontmost one: colored traffic
/// lights, a dark title and blue default buttons.
///
/// AppKit asks the four Objective-C methods below when it draws the title bar.
/// They are private, which is fine in this development tool. If a later macOS
/// drops them, the title bar falls back to its inactive look.
final class FrontmostLookWindow: NSWindow {
    override var isKeyWindow: Bool { true }
    override var isMainWindow: Bool { true }

    @objc func hasKeyAppearance() -> Bool { true }
    @objc func hasMainAppearance() -> Bool { true }
    @objc func _hasActiveAppearance() -> Bool { true }
    @objc func _hasActiveControls() -> Bool { true }
}

/// Renders real app views in real, offscreen AppKit windows, title bar and
/// toolbar included, so the documentation shows the shipped interface.
@MainActor
enum WindowRenderer {
    static let scale: CGFloat = 2

    enum Chrome {
        /// Title bar with the toolbar items that the view declares itself.
        case mainWindow
        /// The tab icons that the `Settings` scene puts in the toolbar.
        case settings(PreferenceToolbar)
        /// The borderless panel of a window-style `MenuBarExtra`.
        case popover
    }

    /// `contentHeight` leaves out the title bar; nil uses the natural height.
    static func render<V: View>(
        _ view: V,
        width: CGFloat,
        contentHeight: CGFloat?,
        chrome: Chrome,
        title: String = "Gluetun Stack",
        dark: Bool,
        prepare: (NSView) -> Void = { _ in }
    ) throws -> CGImage {
        let appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        let content = view
            .environment(\.colorScheme, dark ? .dark : .light)
            .environment(\.controlActiveState, .key)
        let hosting: NSHostingView<AnyView>
        if case .popover = chrome {
            hosting = NSHostingView(rootView: AnyView(
                content
                    .frame(width: width)
                    .background(Color(nsColor: .windowBackgroundColor))
            ))
        } else {
            hosting = NSHostingView(rootView: AnyView(content))
        }
        hosting.appearance = appearance

        let height = contentHeight ?? ceil(hosting.fittingSize.height)
        let isPopover: Bool
        if case .popover = chrome { isPopover = true } else { isPopover = false }
        let window = FrontmostLookWindow(
            contentRect: NSRect(x: 0, y: 0, width: width, height: height),
            styleMask: isPopover ? [.borderless] : [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.isReleasedWhenClosed = false
        window.appearance = appearance
        window.title = title
        switch chrome {
        case .mainWindow:
            hosting.sceneBridgingOptions = [.toolbars]
        case .settings(let toolbar):
            hosting.sceneBridgingOptions = []
            window.toolbarStyle = .preference
            window.toolbar = toolbar.makeToolbar()
        case .popover:
            break
        }
        window.contentView = hosting
        settle(window)
        // The toolbar appears during the first layout pass and takes its height
        // from the content, so give the content its requested height back.
        let titleBarHeight = window.frame.height - window.contentLayoutRect.height
        window.setFrame(
            NSRect(x: 0, y: 0, width: width, height: height + titleBarHeight),
            display: false
        )
        settle(window)
        prepare(hosting)
        settle(window)
        defer { window.contentView = nil }

        let target = isPopover ? hosting : (hosting.superview ?? hosting)
        return try bitmap(of: target)
    }

    /// Lets SwiftUI deliver geometry changes, `onAppear` and `task` work.
    private static func settle(_ window: NSWindow) {
        window.layoutIfNeeded()
        window.contentView?.layoutSubtreeIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.15))
    }

    private static func bitmap(of view: NSView) throws -> CGImage {
        guard let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: Int(view.bounds.width * scale),
            pixelsHigh: Int(view.bounds.height * scale),
            bitsPerSample: 8,
            samplesPerPixel: 4,
            hasAlpha: true,
            isPlanar: false,
            colorSpaceName: .calibratedRGB,
            bytesPerRow: 0,
            bitsPerPixel: 0
        )?.retagging(with: .sRGB) else {
            throw SnapshotError("could not allocate a bitmap")
        }
        rep.size = view.bounds.size
        view.cacheDisplay(in: view.bounds, to: rep)
        guard let image = rep.cgImage else {
            throw SnapshotError("could not read the rendered bitmap")
        }
        return image
    }
}

/// The toolbar that a SwiftUI `Settings` scene builds from its tabs.
@MainActor
final class PreferenceToolbar: NSObject, NSToolbarDelegate {
    struct Item {
        let id: String
        let title: String
        let symbol: String
    }

    private let items: [Item]
    private let selectedID: String

    init(items: [Item], selectedID: String) {
        self.items = items
        self.selectedID = selectedID
    }

    func makeToolbar() -> NSToolbar {
        let toolbar = NSToolbar(identifier: "settings")
        toolbar.delegate = self
        toolbar.displayMode = .iconAndLabel
        toolbar.selectedItemIdentifier = NSToolbarItem.Identifier(selectedID)
        return toolbar
    }

    private var identifiers: [NSToolbarItem.Identifier] {
        items.map { NSToolbarItem.Identifier($0.id) }
    }

    func toolbarAllowedItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] { identifiers }
    func toolbarDefaultItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] { identifiers }
    func toolbarSelectableItemIdentifiers(_ toolbar: NSToolbar) -> [NSToolbarItem.Identifier] { identifiers }

    func toolbar(
        _ toolbar: NSToolbar,
        itemForItemIdentifier itemIdentifier: NSToolbarItem.Identifier,
        willBeInsertedIntoToolbar flag: Bool
    ) -> NSToolbarItem? {
        guard let item = items.first(where: { $0.id == itemIdentifier.rawValue }) else { return nil }
        let toolbarItem = NSToolbarItem(itemIdentifier: itemIdentifier)
        toolbarItem.label = item.title
        toolbarItem.image = NSImage(systemSymbolName: item.symbol, accessibilityDescription: item.title)
        // Without an action AppKit draws the item as disabled.
        toolbarItem.isEnabled = true
        toolbarItem.autovalidates = false
        return toolbarItem
    }
}
