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
