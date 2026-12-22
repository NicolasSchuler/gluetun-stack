import AppKit
import GluetunStackCore
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Shared Export & Window Visibility Helpers

public enum TorrentExportCoordinator {
    @MainActor
    public static func exportTorrentWithSavePanel(
        item: TorrentItem,
        torrents: TorrentManager,
        onSuccess: (() -> Void)? = nil
    ) {
        let panel = NSSavePanel()
        if let uti = UTType("org.bittorrent.torrent") {
            panel.allowedContentTypes = [uti]
        }
        let cleanBase = item.name
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: ":", with: "_")
        panel.nameFieldStringValue = "\(cleanBase.isEmpty ? item.hash : cleanBase).torrent"
        panel.canCreateDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            Task {
                if await torrents.exportTorrent(item: item, to: url) {
                    onSuccess?()
                }
            }
        }
    }
}

public enum DiagnosticsExportHelper {
    private static let dateFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd"
        formatter.locale = Locale(identifier: "en_US_POSIX")
        return formatter
    }()

    public static func defaultFilename(now: Date = Date()) -> String {
        "gluetun-stack-diagnostics-\(dateFormatter.string(from: now)).txt"
    }

    @MainActor
    public static func presentSavePanel(
        controller: AppController,
        includeCheck: Bool = false,
        onSaved: @escaping (URL) -> Void
    ) {
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.plainText]
        panel.nameFieldStringValue = defaultFilename()
        panel.canCreateDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            Task {
                if await controller.exportDiagnostics(to: url, includeCheck: includeCheck) {
                    onSaved(url)
                }
            }
        }
    }
}

/// Presents the `.torrent` open panel and hands the chosen files to the
/// fail-closed add flow. Shared by the Dashboard's Add menu and File ▸ Add
/// Torrent File… so ⌘O is defined once.
public enum TorrentFilePicker {
    @MainActor
    public static func present(into torrents: TorrentManager) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        if let torrentType = UTType("org.bittorrent.torrent") {
            panel.allowedContentTypes = [torrentType]
        }
        if panel.runModal() == .OK {
            torrents.handleIncomingURLs(panel.urls)
        }
    }
}

/// Public documentation linked from the Help menu.
public enum ProjectLinks {
    public static let documentation = URL(
        string: "https://github.com/NicolasSchuler/gluetun-stack/blob/main/docs/README.md"
    )!
    public static let troubleshooting = URL(
        string: "https://github.com/NicolasSchuler/gluetun-stack/blob/main/docs/troubleshooting.md"
    )!
}

/// Window-level shortcuts reuse text-editing keys (⌘V pastes a magnet, ⌘A
/// selects all torrents, ⌘⌫ removes them). When a text field has focus, the
/// key belongs to the field, so the shortcut forwards the standard editing
/// action instead of acting on torrents.
public enum TextInputFocus {
    /// True when `responder` is an editable text view, including the shared
    /// field editor AppKit installs for a focused `TextField` or `SecureField`.
    @MainActor
    public static func isEditingText(_ responder: NSResponder?) -> Bool {
        guard let textView = responder as? NSTextView else {
            return false
        }
        return textView.isFieldEditor || textView.isEditable
    }

    @MainActor
    public static var isEditingTextInKeyWindow: Bool {
        isEditingText(NSApp.keyWindow?.firstResponder)
    }

    /// Runs `torrentAction` unless a text field has focus, in which case the
    /// standard editing `selector` (for example `paste(_:)`) goes to it.
    @MainActor
    public static func perform(_ torrentAction: () -> Void, orForward selector: Selector) {
        if isEditingTextInKeyWindow {
            NSApp.sendAction(selector, to: nil, from: nil)
        } else {
            torrentAction()
        }
    }
}

/// How an Activity Log line from the CLI is emphasized.
public enum ActivityLogLineKind: Equatable, Sendable {
    case pass
    case warning
    case failure
    case plain

    /// Classifies by the verdict prefix the stack scripts print.
    public static func classify(_ line: String) -> ActivityLogLineKind {
        let trimmed = line.drop(while: { $0 == " " || $0 == "\t" })
        if trimmed.hasPrefix("FAIL:") || trimmed.hasPrefix("LEAK:") {
            return .failure
        }
        if trimmed.hasPrefix("WARN:")
            || trimmed.hasPrefix("WARNING:")
            || trimmed.hasPrefix("UNKNOWN:")
            || trimmed.hasPrefix("NOT READY:") {
            return .warning
        }
        if trimmed.hasPrefix("PASS:") {
            return .pass
        }
        return .plain
    }
}

public extension Color {
    /// Text that explains something or reports status. `.secondary` measures 3.4 to
    /// 3.9:1 at 10–11 pt in light mode, below the 4.5:1 that small text needs, so it
    /// stays for labels, separators and symbols whose meaning is repeated elsewhere.
    static let supportingText = Color(nsColor: .supportingText)
}

extension NSColor {
    static let supportingText = NSColor(name: "supportingText") { appearance in
        let match = appearance.bestMatch(from: [
            .aqua, .darkAqua, .accessibilityHighContrastAqua, .accessibilityHighContrastDarkAqua,
        ])
        switch match {
        case .darkAqua: return NSColor(white: 1, alpha: 0.68)
        case .accessibilityHighContrastDarkAqua: return NSColor(white: 1, alpha: 0.86)
        case .accessibilityHighContrastAqua: return NSColor(white: 0, alpha: 0.82)
        default: return NSColor(white: 0, alpha: 0.62)
        }
    }
}

/// Timing for routine state changes. Exits run faster than entrances, and
/// Reduce Motion swaps spatial moves for crossfades.
public enum Motion {
    /// Hover and press acknowledgement.
    public static let feedback = Animation.easeOut(duration: 0.12)
    /// Banners, cards, and sections appearing or changing state.
    public static let stateChange = Animation.easeOut(duration: 0.22)

    public static func banner(reduceMotion: Bool) -> AnyTransition {
        guard !reduceMotion else {
            return .opacity
        }
        return .asymmetric(
            insertion: .move(edge: .top).combined(with: .opacity),
            removal: .opacity
        )
    }
}

/// Bridges AppKit window miniaturization, occlusion, and app hide/unhide
/// notifications into SwiftUI so 2s/3s/4s polling loops pause automatically
/// whenever a window is not visibly on screen.
public struct WindowVisibilityObserverView: NSViewRepresentable {
    public let onVisibilityChanged: (Bool) -> Void

    public init(onVisibilityChanged: @escaping (Bool) -> Void) {
        self.onVisibilityChanged = onVisibilityChanged
    }

    public func makeCoordinator() -> Coordinator {
        Coordinator(onVisibilityChanged: onVisibilityChanged)
    }

    public func makeNSView(context: Context) -> ObserverNSView {
        let view = ObserverNSView()
        view.onWindowChanged = { [weak coordinator = context.coordinator] window in
            coordinator?.attach(to: window)
        }
        return view
    }

    public func updateNSView(_ nsView: ObserverNSView, context: Context) {
        context.coordinator.onVisibilityChanged = onVisibilityChanged
        context.coordinator.attach(to: nsView.window)
    }

    public final class ObserverNSView: NSView {
        var onWindowChanged: ((NSWindow?) -> Void)?

        public override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            onWindowChanged?(window)
        }
    }

    @MainActor
    public final class Coordinator {
        var onVisibilityChanged: (Bool) -> Void
        private weak var observedWindow: NSWindow?
        private var observers: [NSObjectProtocol] = []
        private var lastReported: Bool?

        init(onVisibilityChanged: @escaping (Bool) -> Void) {
            self.onVisibilityChanged = onVisibilityChanged
        }

        deinit {
            for obs in observers {
                NotificationCenter.default.removeObserver(obs)
            }
        }

        func attach(to window: NSWindow?) {
            guard window !== observedWindow else { return }
            for obs in observers {
                NotificationCenter.default.removeObserver(obs)
            }
            observers.removeAll()
            observedWindow = window

            guard let window else {
                report(false)
                return
            }

            let center = NotificationCenter.default
            let windowNames: [Notification.Name] = [
                NSWindow.didMiniaturizeNotification,
                NSWindow.didDeminiaturizeNotification,
                NSWindow.didChangeOcclusionStateNotification,
                NSWindow.willCloseNotification,
            ]
            for name in windowNames {
                observers.append(
                    center.addObserver(forName: name, object: window, queue: .main) { [weak self] _ in
                        Task { @MainActor [weak self] in
                            self?.evaluate()
                        }
                    }
                )
            }
            let appNames: [Notification.Name] = [
                NSApplication.didHideNotification,
                NSApplication.didUnhideNotification,
            ]
            for name in appNames {
                observers.append(
                    center.addObserver(forName: name, object: NSApp, queue: .main) { [weak self] _ in
                        Task { @MainActor [weak self] in
                            self?.evaluate()
                        }
                    }
                )
            }
            evaluate()
        }

        private func evaluate() {
            guard let window = observedWindow else {
                report(false)
                return
            }
            let visible = !NSApp.isHidden
                && !window.isMiniaturized
                && window.isVisible
                && window.occlusionState.contains(.visible)
            report(visible)
        }

        private func report(_ visible: Bool) {
            guard lastReported != visible else { return }
            lastReported = visible
            onVisibilityChanged(visible)
        }
    }
}
