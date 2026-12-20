import Darwin
import Foundation

/// Watches `~/.local/share/gluetun-stack/.monitor` via kqueue for atomic
/// `status.json` replacements, debouncing rapid bursts and only running a slow
/// reattach timer when the directory does not exist yet (zero idle polling when
/// kqueue is attached, preserving macOS App Nap).
public final class MonitorStatusWatcher: @unchecked Sendable {
    private let monitorDir: URL
    private let onChange: @Sendable () -> Void
    private let debounceInterval: DispatchTimeInterval
    private let unattachedFallbackInterval: DispatchTimeInterval
    private let queue = DispatchQueue(label: "io.github.nicolasschuler.gluetun-stack.watcher")
    private var source: DispatchSourceFileSystemObject?
    private var fallbackTimer: DispatchSourceTimer?
    private var debounceWorkItem: DispatchWorkItem?
    private var isStarted = false

    public init(
        monitorDir: URL,
        debounceMilliseconds: Int = 200,
        unattachedFallbackSeconds: Int = 60,
        onChange: @escaping @Sendable () -> Void
    ) {
        self.monitorDir = monitorDir
        self.debounceInterval = .milliseconds(max(debounceMilliseconds, 10))
        self.unattachedFallbackInterval = .seconds(max(unattachedFallbackSeconds, 1))
        self.onChange = onChange
    }

    deinit {
        stop()
    }

    public func start() {
        queue.async { [weak self] in
            guard let self, !self.isStarted else { return }
            self.isStarted = true
            self.attachDirectoryWatchIfPossible()
            if self.source == nil {
                self.startUnattachedFallbackTimer()
            }
        }
    }

    public func stop() {
        queue.sync {
            isStarted = false
            debounceWorkItem?.cancel()
            debounceWorkItem = nil
            fallbackTimer?.cancel()
            fallbackTimer = nil
            // File descriptor ownership lives strictly with the DispatchSource
            // cancel handler so libdispatch closes it only after disarming kqueue.
            source?.cancel()
            source = nil
        }
    }

    private func scheduleDebouncedChange() {
        debounceWorkItem?.cancel()
        let item = DispatchWorkItem { [weak self] in
            guard let self, self.isStarted else { return }
            self.onChange()
        }
        debounceWorkItem = item
        queue.asyncAfter(deadline: .now() + debounceInterval, execute: item)
    }

    private func startUnattachedFallbackTimer() {
        guard fallbackTimer == nil, isStarted else { return }
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + unattachedFallbackInterval, repeating: unattachedFallbackInterval)
        timer.setEventHandler { [weak self] in
            guard let self, self.isStarted else { return }
            if self.source == nil {
                self.attachDirectoryWatchIfPossible()
                if self.source != nil {
                    self.stopUnattachedFallbackTimer()
                    self.scheduleDebouncedChange()
                }
            } else {
                self.stopUnattachedFallbackTimer()
            }
        }
        timer.resume()
        fallbackTimer = timer
    }

    private func stopUnattachedFallbackTimer() {
        fallbackTimer?.cancel()
        fallbackTimer = nil
    }

    private func attachDirectoryWatchIfPossible() {
        guard source == nil else { return }
        let watchedFd = open(monitorDir.path, O_EVTONLY)
        guard watchedFd >= 0 else { return }
        let src = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: watchedFd,
            eventMask: [.write, .rename, .extend, .delete, .revoke],
            queue: queue
        )
        src.setEventHandler { [weak self, weak src] in
            guard let self, let src, self.isStarted else { return }
            let flags = src.data
            if flags.contains(.delete) || flags.contains(.rename) || flags.contains(.revoke) {
                self.source?.cancel()
                self.source = nil
                self.attachDirectoryWatchIfPossible()
                if self.source == nil {
                    self.startUnattachedFallbackTimer()
                }
            }
            self.scheduleDebouncedChange()
        }
        src.setCancelHandler {
            close(watchedFd)
        }
        src.resume()
        source = src
        stopUnattachedFallbackTimer()
    }
}
