import Foundation

/// Watches ~/.local/share/gluetun-stack/.monitor via kqueue for atomic
/// status.json replacements, with a slow fallback timer if the directory does
/// not exist yet.
public final class MonitorStatusWatcher: @unchecked Sendable {
    private let monitorDir: URL
    private let onChange: @Sendable () -> Void
    private let queue = DispatchQueue(label: "io.github.nicolasschuler.gluetun-stack.watcher")
    private var source: DispatchSourceFileSystemObject?
    private var fallbackTimer: DispatchSourceTimer?

    public init(monitorDir: URL, onChange: @escaping @Sendable () -> Void) {
        self.monitorDir = monitorDir
        self.onChange = onChange
    }

    deinit {
        stop()
    }

    public func start() {
        queue.async { [weak self] in
            guard let self else { return }
            self.attachDirectoryWatchIfPossible()
            let timer = DispatchSource.makeTimerSource(queue: self.queue)
            timer.schedule(deadline: .now() + 5, repeating: 5)
            timer.setEventHandler { [weak self] in
                guard let self else { return }
                if self.source == nil {
                    self.attachDirectoryWatchIfPossible()
                }
                self.onChange()
            }
            timer.resume()
            self.fallbackTimer = timer
        }
    }

    public func stop() {
        queue.sync {
            fallbackTimer?.cancel()
            fallbackTimer = nil
            // File descriptor ownership lives strictly with the DispatchSource
            // cancel handler so libdispatch closes it only after disarming kqueue.
            source?.cancel()
            source = nil
        }
    }

    private func attachDirectoryWatchIfPossible() {
        guard source == nil else { return }
        let watchedFd = open(monitorDir.path, O_EVTONLY)
        guard watchedFd >= 0 else { return }
        let src = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: watchedFd,
            eventMask: [.write, .rename, .extend, .delete],
            queue: queue
        )
        src.setEventHandler { [weak self] in
            self?.onChange()
        }
        src.setCancelHandler {
            close(watchedFd)
        }
        src.resume()
        source = src
    }
}
