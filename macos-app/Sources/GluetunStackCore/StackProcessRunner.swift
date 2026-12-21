import Darwin
import Foundation

public struct ProcessResult: Equatable, Sendable {
    public let exitCode: Int32
    public let stdout: String
    public let stderr: String

    public init(exitCode: Int32, stdout: String, stderr: String) {
        self.exitCode = exitCode
        self.stdout = stdout
        self.stderr = stderr
    }
}

public enum StackProcessError: LocalizedError, Equatable, Sendable {
    case spawnFailed(errno: Int32, message: String)
    case timedOut(seconds: TimeInterval)
    case cancelled

    public var errorDescription: String? {
        switch self {
        case let .spawnFailed(_, message):
            return "Could not launch gluetun-stack CLI: \(message)"
        case let .timedOut(seconds):
            return "CLI command timed out after \(Int(seconds))s."
        case .cancelled:
            return "CLI command was cancelled."
        }
    }
}

/// Strips ANSI escape sequences, resolves carriage-return overwrites to their
/// final rendered segment, and drops non-printable control characters so live
/// Docker/Podman progress output renders cleanly without overlapping glyphs.
public enum LogLineSanitizer {
    private static let ansiEscapePattern = try! NSRegularExpression(
        pattern: #"\u001B\[[0-?]*[ -/]*[@-~]|\u001B\][^\u0007\u001B]*(?:\u0007|\u001B\\)|\u001B(?:[ -/]+[0-~]|[0-Z\\^-~])"#
    )

    public static func sanitize(_ raw: String) -> String {
        guard !raw.isEmpty else { return "" }
        let fullRange = NSRange(raw.startIndex..<raw.endIndex, in: raw)
        let withoutAnsi = ansiEscapePattern.stringByReplacingMatches(
            in: raw,
            range: fullRange,
            withTemplate: ""
        )
        // A carriage return moves the cursor back to column 0, so keep the
        // last non-empty overwrite frame just like a terminal line buffer.
        let resolvedLine: Substring
        if withoutAnsi.contains("\r") {
            let parts = withoutAnsi.split(separator: "\r", omittingEmptySubsequences: true)
            resolvedLine = parts.last ?? ""
        } else {
            resolvedLine = withoutAnsi[...]
        }
        var scalars = String.UnicodeScalarView()
        scalars.reserveCapacity(resolvedLine.unicodeScalars.count)
        for scalar in resolvedLine.unicodeScalars {
            if scalar == "\t" || (scalar.value >= 0x20 && scalar.value != 0x7F && !(scalar.value >= 0x80 && scalar.value <= 0x9F)) {
                scalars.append(scalar)
            }
        }
        let cleaned = String(scalars)
        if let lastNonWS = cleaned.lastIndex(where: { !$0.isWhitespace }) {
            return String(cleaned[...lastNonWS])
        }
        return ""
    }
}

/// Runs bundled CLI commands safely using `posix_spawn` with atomic
/// `POSIX_SPAWN_SETPGROUP` (eliminating the post-exec `setpgid` `EACCES` race),
/// non-blocking GCD I/O and process-exit sources, per-command timeouts,
/// structured-concurrency cancellation, and bounded stdout/stderr buffers.
public final class StackProcessRunner: StackCLIExecuting, @unchecked Sendable {
    public static let defaultMaxOutputBytes = 4 * 1024 * 1024
    public static let defaultQueryTimeoutSeconds: TimeInterval = 60
    public static let defaultLifecycleTimeoutSeconds: TimeInterval = 900

    private let environment: StackEnvironment
    private let maxOutputBytes: Int
    private let ioQueue = DispatchQueue(
        label: "io.github.nicolasschuler.gluetun-stack.process-runner",
        qos: .userInitiated,
        attributes: .concurrent
    )
    private let lock = NSLock()
    private var activeProcessGroup: pid_t = 0

    public init(
        environment: StackEnvironment,
        maxOutputBytes: Int = StackProcessRunner.defaultMaxOutputBytes
    ) {
        self.environment = environment
        self.maxOutputBytes = max(maxOutputBytes, 1024)
    }

    private final class CancellationBox: @unchecked Sendable {
        private let lock = NSLock()
        private var pid: pid_t = 0
        private var cancelled = false

        func setPid(_ pid: pid_t) -> Bool {
            lock.lock()
            defer { lock.unlock() }
            self.pid = pid
            return cancelled
        }

        func cancel() -> pid_t {
            lock.lock()
            defer { lock.unlock() }
            cancelled = true
            return pid
        }
    }

    public func run(
        arguments: [String],
        stdinText: String? = nil,
        extraEnv: [String: String] = [:],
        cancellable: Bool = false,
        timeoutSeconds: TimeInterval? = nil,
        streamStdout: Bool = true,
        onOutputLine: (@Sendable (String) -> Void)? = nil
    ) async throws -> ProcessResult {
        let executablePath = environment.cliPath.path
        let childEnv = environment.childEnvironment(extra: extraEnv)
        var isDir: ObjCBool = false
        let workingDir: String?
        if FileManager.default.fileExists(atPath: environment.stateDir.path, isDirectory: &isDir),
           isDir.boolValue {
            workingDir = environment.stateDir.path
        } else {
            workingDir = nil
        }

        let effectiveTimeout = timeoutSeconds
            ?? (cancellable ? Self.defaultLifecycleTimeoutSeconds : Self.defaultQueryTimeoutSeconds)

        let cancelBox = CancellationBox()

        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                self.launchProcess(
                    executablePath: executablePath,
                    arguments: arguments,
                    environment: childEnv,
                    workingDirectory: workingDir,
                    stdinText: stdinText,
                    cancellable: cancellable,
                    timeoutSeconds: effectiveTimeout,
                    streamStdout: streamStdout,
                    onOutputLine: onOutputLine,
                    cancelBox: cancelBox,
                    continuation: continuation
                )
            }
        } onCancel: {
            let pid = cancelBox.cancel()
            if pid > 0 {
                _ = kill(-pid, SIGTERM)
            }
        }
    }

    /// Requests graceful cancellation via SIGTERM to the entire child process
    /// group (never SIGKILL) so `start-stack.sh`'s rollback trap tears down any
    /// partial containers cleanly.
    public func cancelActive() {
        lock.lock()
        let pgid = activeProcessGroup
        lock.unlock()
        if pgid > 0 {
            _ = kill(-pgid, SIGTERM)
        }
    }

    // MARK: - posix_spawn Implementation

    private func launchProcess(
        executablePath: String,
        arguments: [String],
        environment: [String: String],
        workingDirectory: String?,
        stdinText: String?,
        cancellable: Bool,
        timeoutSeconds: TimeInterval,
        streamStdout: Bool,
        onOutputLine: (@Sendable (String) -> Void)?,
        cancelBox: CancellationBox,
        continuation: CheckedContinuation<ProcessResult, Error>
    ) {
        var stdoutFds: [Int32] = [-1, -1]
        var stderrFds: [Int32] = [-1, -1]
        var stdinFds: [Int32] = [-1, -1]

        func closeIfValid(_ fd: inout Int32) {
            if fd >= 0 {
                close(fd)
                fd = -1
            }
        }

        guard pipe(&stdoutFds) == 0 else {
            let err = errno
            continuation.resume(throwing: StackProcessError.spawnFailed(errno: err, message: String(cString: strerror(err))))
            return
        }
        guard pipe(&stderrFds) == 0 else {
            let err = errno
            closeIfValid(&stdoutFds[0]); closeIfValid(&stdoutFds[1])
            continuation.resume(throwing: StackProcessError.spawnFailed(errno: err, message: String(cString: strerror(err))))
            return
        }
        if stdinText != nil {
            guard pipe(&stdinFds) == 0 else {
                let err = errno
                closeIfValid(&stdoutFds[0]); closeIfValid(&stdoutFds[1])
                closeIfValid(&stderrFds[0]); closeIfValid(&stderrFds[1])
                continuation.resume(throwing: StackProcessError.spawnFailed(errno: err, message: String(cString: strerror(err))))
                return
            }
        }

        // Prevent leaked FDs in unrelated children.
        for fd in [stdoutFds[0], stdoutFds[1], stderrFds[0], stderrFds[1], stdinFds[0], stdinFds[1]] where fd >= 0 {
            _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        }

        var fileActions: posix_spawn_file_actions_t?
        posix_spawn_file_actions_init(&fileActions)
        defer { posix_spawn_file_actions_destroy(&fileActions) }

        if let workingDirectory {
            posix_spawn_file_actions_addchdir_np(&fileActions, workingDirectory)
        }
        if stdinFds[0] >= 0 {
            posix_spawn_file_actions_adddup2(&fileActions, stdinFds[0], STDIN_FILENO)
            posix_spawn_file_actions_addclose(&fileActions, stdinFds[0])
            posix_spawn_file_actions_addclose(&fileActions, stdinFds[1])
        } else {
            posix_spawn_file_actions_addopen(&fileActions, STDIN_FILENO, "/dev/null", O_RDONLY, 0)
        }
        posix_spawn_file_actions_adddup2(&fileActions, stdoutFds[1], STDOUT_FILENO)
        posix_spawn_file_actions_adddup2(&fileActions, stderrFds[1], STDERR_FILENO)
        posix_spawn_file_actions_addclose(&fileActions, stdoutFds[0])
        posix_spawn_file_actions_addclose(&fileActions, stdoutFds[1])
        posix_spawn_file_actions_addclose(&fileActions, stderrFds[0])
        posix_spawn_file_actions_addclose(&fileActions, stderrFds[1])

        var attr: posix_spawnattr_t?
        posix_spawnattr_init(&attr)
        defer { posix_spawnattr_destroy(&attr) }

        // Always create a dedicated process group atomically before exec so
        // cancellation and timeout signals reach the entire subtree cleanly.
        var flags = Int16(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_CLOEXEC_DEFAULT)
        #if os(macOS)
        flags |= Int16(POSIX_SPAWN_SETSIGDEF)
        #endif
        posix_spawnattr_setflags(&attr, flags)
        posix_spawnattr_setpgroup(&attr, 0)
        var sigDefault = sigset_t()
        sigemptyset(&sigDefault)
        sigaddset(&sigDefault, SIGPIPE)
        sigaddset(&sigDefault, SIGTERM)
        sigaddset(&sigDefault, SIGINT)
        posix_spawnattr_setsigdefault(&attr, &sigDefault)

        let argvStrings = [executablePath] + arguments
        let envStrings = environment.map { "\($0.key)=\($0.value)" }
        let cArgv: [UnsafeMutablePointer<CChar>?] = argvStrings.map { strdup($0) } + [nil]
        let cEnvp: [UnsafeMutablePointer<CChar>?] = envStrings.map { strdup($0) } + [nil]
        defer {
            for ptr in cArgv { free(ptr) }
            for ptr in cEnvp { free(ptr) }
        }

        var pid: pid_t = 0
        let spawnStatus = posix_spawn(&pid, executablePath, &fileActions, &attr, cArgv, cEnvp)

        // Parent closes child-side FDs immediately.
        closeIfValid(&stdoutFds[1])
        closeIfValid(&stderrFds[1])
        closeIfValid(&stdinFds[0])

        guard spawnStatus == 0, pid > 0 else {
            closeIfValid(&stdoutFds[0])
            closeIfValid(&stderrFds[0])
            closeIfValid(&stdinFds[1])
            continuation.resume(
                throwing: StackProcessError.spawnFailed(
                    errno: spawnStatus,
                    message: String(cString: strerror(spawnStatus))
                )
            )
            return
        }

        if cancellable {
            self.lock.lock()
            self.activeProcessGroup = pid
            self.lock.unlock()
        }

        if cancelBox.setPid(pid) {
            _ = kill(-pid, SIGTERM)
        }

        // Write stdin asynchronously on ioQueue so large stdin never deadlocks.
        if let stdinText, stdinFds[1] >= 0 {
            let writeFd = stdinFds[1]
            stdinFds[1] = -1
            let payload = Data(stdinText.utf8)
            ioQueue.async {
                defer { close(writeFd) }
                payload.withUnsafeBytes { rawBuf in
                    guard let base = rawBuf.baseAddress else { return }
                    var written = 0
                    while written < rawBuf.count {
                        let n = write(writeFd, base.advanced(by: written), rawBuf.count - written)
                        if n > 0 {
                            written += n
                        } else if n < 0 && errno == EINTR {
                            continue
                        } else {
                            break
                        }
                    }
                }
            }
        }

        let stdoutReadFd = stdoutFds[0]
        let stderrReadFd = stderrFds[0]
        _ = fcntl(stdoutReadFd, F_SETFL, O_NONBLOCK)
        _ = fcntl(stderrReadFd, F_SETFL, O_NONBLOCK)

        let stateQueue = DispatchQueue(label: "io.github.nicolasschuler.gluetun-stack.proc.\(pid)")
        var stdoutData = Data()
        var stderrData = Data()
        var pendingStdout = Data()
        var pendingStderr = Data()
        var stdoutClosed = false
        var stderrClosed = false
        var processExited = false
        var exitStatus: Int32 = -1
        var timedOut = false
        var didResume = false
        let capBytes = self.maxOutputBytes

        var stdoutSource: DispatchSourceRead?
        var stderrSource: DispatchSourceRead?
        var exitSource: DispatchSourceProcess?
        var timeoutTimer: DispatchSourceTimer?
        var killEscalationTimer: DispatchSourceTimer?

        func emitCompletedLines(from buffer: inout Data) -> [String] {
            var lines: [String] = []
            while let nl = buffer.firstIndex(of: 0x0A) {
                let slice = buffer.prefix(upTo: nl)
                buffer.removeSubrange(...nl)
                let line = LogLineSanitizer.sanitize(String(decoding: slice, as: UTF8.self))
                if !line.isEmpty {
                    lines.append(line)
                }
            }
            return lines
        }

        func finishIfReady() {
            guard !didResume, processExited, stdoutClosed, stderrClosed else { return }
            didResume = true
            timeoutTimer?.cancel()
            timeoutTimer = nil
            killEscalationTimer?.cancel()
            killEscalationTimer = nil
            exitSource?.cancel()
            exitSource = nil

            var tailLines: [String] = []
            if onOutputLine != nil {
                for pending in [pendingStdout, pendingStderr] where !pending.isEmpty {
                    let tail = LogLineSanitizer.sanitize(String(decoding: pending, as: UTF8.self))
                    if !tail.isEmpty {
                        tailLines.append(tail)
                    }
                }
                pendingStdout.removeAll()
                pendingStderr.removeAll()
            }

            if cancellable {
                self.lock.lock()
                if self.activeProcessGroup == pid {
                    self.activeProcessGroup = 0
                }
                self.lock.unlock()
            }

            if let onOutputLine, !tailLines.isEmpty {
                for line in tailLines {
                    onOutputLine(line)
                }
            }

            if timedOut {
                continuation.resume(throwing: StackProcessError.timedOut(seconds: timeoutSeconds))
            } else {
                continuation.resume(
                    returning: ProcessResult(
                        exitCode: exitStatus,
                        stdout: String(decoding: stdoutData, as: UTF8.self),
                        stderr: String(decoding: stderrData, as: UTF8.self)
                    )
                )
            }
        }

        func drainPipe(fd: Int32, isStdout: Bool) {
            var buf = [UInt8](repeating: 0, count: 16_384)
            var linesToEmit: [String] = []
            while true {
                let n = read(fd, &buf, buf.count)
                if n > 0 {
                    let chunk = Data(bytes: buf, count: n)
                    if isStdout {
                        if stdoutData.count < capBytes {
                            let take = min(chunk.count, capBytes - stdoutData.count)
                            stdoutData.append(chunk.prefix(take))
                        }
                        if streamStdout && onOutputLine != nil {
                            if pendingStdout.count < 65_536 {
                                pendingStdout.append(chunk)
                                linesToEmit.append(contentsOf: emitCompletedLines(from: &pendingStdout))
                            }
                        }
                    } else {
                        if stderrData.count < capBytes {
                            let take = min(chunk.count, capBytes - stderrData.count)
                            stderrData.append(chunk.prefix(take))
                        }
                        if onOutputLine != nil {
                            if pendingStderr.count < 65_536 {
                                pendingStderr.append(chunk)
                                linesToEmit.append(contentsOf: emitCompletedLines(from: &pendingStderr))
                            }
                        }
                    }
                } else if n == 0 {
                    if isStdout {
                        stdoutSource?.cancel()
                        stdoutSource = nil
                        stdoutClosed = true
                    } else {
                        stderrSource?.cancel()
                        stderrSource = nil
                        stderrClosed = true
                    }
                    break
                } else if errno == EAGAIN || errno == EWOULDBLOCK {
                    break
                } else if errno == EINTR {
                    continue
                } else {
                    if isStdout {
                        stdoutSource?.cancel()
                        stdoutSource = nil
                        stdoutClosed = true
                    } else {
                        stderrSource?.cancel()
                        stderrSource = nil
                        stderrClosed = true
                    }
                    break
                }
            }
            if let onOutputLine, !linesToEmit.isEmpty {
                // Deliver callbacks off the lock/state mutation critical path.
                let delivered = linesToEmit
                ioQueue.async {
                    for line in delivered {
                        onOutputLine(line)
                    }
                }
            }
            finishIfReady()
        }

        let outSrc = DispatchSource.makeReadSource(fileDescriptor: stdoutReadFd, queue: stateQueue)
        outSrc.setEventHandler {
            drainPipe(fd: stdoutReadFd, isStdout: true)
        }
        outSrc.setCancelHandler {
            close(stdoutReadFd)
        }
        stdoutSource = outSrc

        let errSrc = DispatchSource.makeReadSource(fileDescriptor: stderrReadFd, queue: stateQueue)
        errSrc.setEventHandler {
            drainPipe(fd: stderrReadFd, isStdout: false)
        }
        errSrc.setCancelHandler {
            close(stderrReadFd)
        }
        stderrSource = errSrc

        func reapChild() {
            guard !processExited else { return }
            var status: Int32 = 0
            let waited = waitpid(pid, &status, WNOHANG)
            if waited == pid {
                processExited = true
                if (status & 0x7f) == 0 {
                    exitStatus = (status >> 8) & 0xff
                } else {
                    exitStatus = 128 + (status & 0x7f)
                }
                finishIfReady()
            } else if waited == -1 && errno == ECHILD {
                processExited = true
                exitStatus = -1
                finishIfReady()
            }
        }

        let procSrc = DispatchSource.makeProcessSource(identifier: pid, eventMask: .exit, queue: stateQueue)
        procSrc.setEventHandler {
            reapChild()
        }
        exitSource = procSrc

        if timeoutSeconds > 0 {
            let timer = DispatchSource.makeTimerSource(queue: stateQueue)
            timer.schedule(deadline: .now() + timeoutSeconds)
            timer.setEventHandler {
                guard !processExited else { return }
                timedOut = true
                _ = kill(-pid, SIGTERM)
                let escalation = DispatchSource.makeTimerSource(queue: stateQueue)
                escalation.schedule(deadline: .now() + 3.0)
                escalation.setEventHandler {
                    if !processExited {
                        _ = kill(-pid, SIGKILL)
                    }
                }
                escalation.resume()
                killEscalationTimer = escalation
            }
            timer.resume()
            timeoutTimer = timer
        }

        outSrc.resume()
        errSrc.resume()
        procSrc.resume()

        // Handle races where the process exited before procSrc armed, or the Swift
        // Task was already cancelled before spawn completed.
        stateQueue.async {
            if Task.isCancelled {
                _ = kill(-pid, SIGTERM)
            }
            reapChild()
        }
    }
}
