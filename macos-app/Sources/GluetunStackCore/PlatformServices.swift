import AppKit
import Foundation
import ServiceManagement
import UniformTypeIdentifiers
import UserNotifications

public protocol StackCLIExecuting: Sendable {
    func run(
        arguments: [String],
        stdinText: String?,
        extraEnv: [String: String],
        cancellable: Bool,
        timeoutSeconds: TimeInterval?,
        streamStdout: Bool,
        onOutputLine: (@Sendable (String) -> Void)?
    ) async throws -> ProcessResult

    func cancelActive()
}

public extension StackCLIExecuting {
    func run(
        arguments: [String],
        stdinText: String? = nil,
        extraEnv: [String: String] = [:],
        cancellable: Bool = false,
        timeoutSeconds: TimeInterval? = nil,
        streamStdout: Bool = true,
        onOutputLine: (@Sendable (String) -> Void)? = nil
    ) async throws -> ProcessResult {
        try await run(
            arguments: arguments,
            stdinText: stdinText,
            extraEnv: extraEnv,
            cancellable: cancellable,
            timeoutSeconds: timeoutSeconds,
            streamStdout: streamStdout,
            onOutputLine: onOutputLine
        )
    }
}

@MainActor
public protocol DockProgressPresenting: AnyObject {
    func update(progress: Double?, enabled: Bool)
    func clear()
}

@MainActor
public final class NoOpDockProgressPresenter: DockProgressPresenting {
    public init() {}
    public func update(progress: Double?, enabled: Bool) {}
    public func clear() {}
}

public protocol ClipboardService: Sendable {
    @MainActor func copyString(_ value: String)
    /// Copies a value that contains credentials: this Mac only, and marked so that
    /// clipboard managers skip it.
    @MainActor func copySecret(_ value: String)
    @MainActor func readString() -> String?
    @MainActor func changeCount() -> Int
}

public final class PasteboardClipboardService: ClipboardService {
    public init() {}

    @MainActor
    public func copyString(_ value: String) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(value, forType: .string)
    }

    @MainActor
    public func copySecret(_ value: String) {
        let pb = NSPasteboard.general
        pb.prepareForNewContents(with: .currentHostOnly)
        pb.setString(value, forType: .string)
        // Convention from nspasteboard.org that clipboard managers honour.
        for marker in ["org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType"] {
            pb.setString("", forType: NSPasteboard.PasteboardType(marker))
        }
    }

    @MainActor
    public func readString() -> String? {
        let pb = NSPasteboard.general
        return Self.resolveClipboardString(
            plain: pb.string(forType: .string),
            url: pb.string(forType: .URL)
        )
    }

    /// Prefers a `magnet:` target from `.URL` when browsers place link text in
    /// `.string` alongside the actual magnet URI in `.URL`.
    internal static func resolveClipboardString(plain: String?, url: String?) -> String? {
        let trimmedURL = url?.trimmingCharacters(in: .whitespacesAndNewlines)
        if let trimmedURL, trimmedURL.lowercased().hasPrefix("magnet:") {
            return trimmedURL
        }
        let trimmedPlain = plain?.trimmingCharacters(in: .whitespacesAndNewlines)
        if let trimmedPlain, !trimmedPlain.isEmpty {
            return trimmedPlain
        }
        if let trimmedURL, !trimmedURL.isEmpty {
            return trimmedURL
        }
        return nil
    }

    @MainActor
    public func changeCount() -> Int {
        NSPasteboard.general.changeCount
    }
}

public final class NoOpClipboardService: ClipboardService {
    public init() {}
    @MainActor public func copyString(_ value: String) {}
    @MainActor public func copySecret(_ value: String) {}
    @MainActor public func readString() -> String? { nil }
    @MainActor public func changeCount() -> Int { 0 }
}

public protocol WorkspaceLauncher: Sendable {
    @MainActor func openURL(_ url: URL)
    /// Opens a downloaded media file in a media player, never by what it contains.
    @MainActor func openMedia(_ url: URL)
    @MainActor func openApplication(at url: URL)
    @MainActor func activateFileViewerSelecting(_ urls: [URL])
}

public final class SystemWorkspaceLauncher: WorkspaceLauncher {
    public init() {}

    @MainActor
    public func openURL(_ url: URL) {
        NSWorkspace.shared.open(url)
    }

    /// Picks the player from the file extension and hands it the file explicitly.
    /// `NSWorkspace.open(url)` would let the file itself choose the app, so content
    /// swapped for a script or link after validation could still be executed.
    @MainActor
    public func openMedia(_ url: URL) {
        guard let type = UTType(filenameExtension: url.pathExtension),
              let player = NSWorkspace.shared.urlForApplication(toOpen: type) else {
            activateFileViewerSelecting([url])
            return
        }
        NSWorkspace.shared.open(
            [url],
            withApplicationAt: player,
            configuration: NSWorkspace.OpenConfiguration()
        )
    }

    @MainActor
    public func openApplication(at url: URL) {
        NSWorkspace.shared.openApplication(at: url, configuration: .init())
    }

    @MainActor
    public func activateFileViewerSelecting(_ urls: [URL]) {
        NSWorkspace.shared.activateFileViewerSelecting(urls)
    }
}

public final class NoOpWorkspaceLauncher: WorkspaceLauncher {
    public init() {}
    @MainActor public func openURL(_ url: URL) {}
    @MainActor public func openMedia(_ url: URL) {}
    @MainActor public func openApplication(at url: URL) {}
    @MainActor public func activateFileViewerSelecting(_ urls: [URL]) {}
}

public protocol NotificationService: Sendable {
    func requestAuthorizationIfBundled()
    /// `isTimeSensitive` is for leaks only: it asks macOS to deliver through a Focus.
    func postNotification(
        identifier: String,
        title: String,
        body: String,
        isTimeSensitive: Bool,
        categoryIdentifier: String?,
        userInfo: [String: String]
    )
}

public extension NotificationService {
    func postNotification(
        identifier: String,
        title: String,
        body: String,
        isTimeSensitive: Bool = false
    ) {
        postNotification(
            identifier: identifier,
            title: title,
            body: body,
            isTimeSensitive: isTimeSensitive,
            categoryIdentifier: nil,
            userInfo: [:]
        )
    }
}

public final class SystemNotificationService: NotificationService {
    public init() {}

    private var isAppBundle: Bool {
        Bundle.main.bundleURL.pathExtension == "app"
    }

    public func requestAuthorizationIfBundled() {
        guard isAppBundle else { return }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    public func postNotification(
        identifier: String,
        title: String,
        body: String,
        isTimeSensitive: Bool,
        categoryIdentifier: String?,
        userInfo: [String: String]
    ) {
        guard isAppBundle else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        if isTimeSensitive {
            // Breaking through a Focus needs the Time Sensitive Notifications
            // entitlement, which an ad-hoc signed build can't carry. Without it macOS
            // delivers an ordinary notification.
            content.interruptionLevel = .timeSensitive
        }
        if let categoryIdentifier {
            content.categoryIdentifier = categoryIdentifier
        }
        if !userInfo.isEmpty {
            content.userInfo = userInfo
        }
        let req = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req)
    }
}

public final class NoOpNotificationService: NotificationService {
    public init() {}
    public func requestAuthorizationIfBundled() {}
    public func postNotification(
        identifier: String,
        title: String,
        body: String,
        isTimeSensitive: Bool,
        categoryIdentifier: String?,
        userInfo: [String: String]
    ) {}
}

public protocol LoginItemService: Sendable {
    var isEnabled: Bool { get }
    func setEnabled(_ enabled: Bool) throws
}

public final class SystemLoginItemService: LoginItemService {
    public init() {}

    public var isEnabled: Bool {
        SMAppService.mainApp.status == .enabled
    }

    public func setEnabled(_ enabled: Bool) throws {
        if enabled {
            try SMAppService.mainApp.register()
        } else {
            try SMAppService.mainApp.unregister()
        }
    }
}

public final class NoOpLoginItemService: LoginItemService {
    public init() {}
    public var isEnabled: Bool { false }
    public func setEnabled(_ enabled: Bool) throws {}
}

/// Dependency-injection boundary isolating AppKit/UserNotifications/SMAppService
/// side effects from unit tests and `GluetunStackSnapshotter` previews.
///
/// Pass `.live` in the app bundle and `.preview` (or test fakes) everywhere else so
/// background timers, pasteboard reads, and system notifications stay deterministic.
public struct PlatformServices: Sendable {
    public let clipboard: any ClipboardService
    public let workspace: any WorkspaceLauncher
    public let notifications: any NotificationService
    public let loginItem: any LoginItemService
    public let isLiveEnvironment: Bool

    public init(
        clipboard: any ClipboardService,
        workspace: any WorkspaceLauncher,
        notifications: any NotificationService,
        loginItem: any LoginItemService,
        isLiveEnvironment: Bool
    ) {
        self.clipboard = clipboard
        self.workspace = workspace
        self.notifications = notifications
        self.loginItem = loginItem
        self.isLiveEnvironment = isLiveEnvironment
    }

    public static let live = PlatformServices(
        clipboard: PasteboardClipboardService(),
        workspace: SystemWorkspaceLauncher(),
        notifications: SystemNotificationService(),
        loginItem: SystemLoginItemService(),
        isLiveEnvironment: true
    )

    public static let preview = PlatformServices(
        clipboard: NoOpClipboardService(),
        workspace: NoOpWorkspaceLauncher(),
        notifications: NoOpNotificationService(),
        loginItem: NoOpLoginItemService(),
        isLiveEnvironment: false
    )
}
