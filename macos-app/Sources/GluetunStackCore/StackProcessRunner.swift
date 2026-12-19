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

/// Runs bundled CLI commands. Cancellable lifecycle commands are tracked
/// separately from background status/config queries so polling never clobbers
/// an active cancellation target.
public final class StackProcessRunner: @unchecked Sendable {
    private let environment: StackEnvironment
    private let lock = NSLock()
    private var activeProcess: Process?
    private var activeProcessGroup: pid_t = 0

    public init(environment: StackEnvironment) {
        self.environment = environment
    }

    public func run(
        arguments: [String],
        stdinText: String? = nil,
        extraEnv: [String: String] = [:],
        cancellable: Bool = false,
        onOutputLine: (@Sendable (String) -> Void)? = nil
    ) async throws -> ProcessResult {
        try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let process = Process()
                process.executableURL = self.environment.cliPath
                process.arguments = arguments
                process.environment = self.environment.childEnvironment(extra: extraEnv)
                var isDir: ObjCBool = false
                if FileManager.default.fileExists(
                    atPath: self.environment.stateDir.path,
                    isDirectory: &isDir
                ), isDir.boolValue {
                    process.currentDirectoryURL = self.environment.stateDir
                }

                let stdoutPipe = Pipe()
                let stderrPipe = Pipe()
                process.standardOutput = stdoutPipe
                process.standardError = stderrPipe

                let stdinPipe: Pipe?
                if stdinText != nil {
                    let pipe = Pipe()
                    process.standardInput = pipe
                    stdinPipe = pipe
                } else {
                    process.standardInput = FileHandle.nullDevice
                    stdinPipe = nil
                }

                let outputLock = NSLock()
                var stdoutData = Data()
                var stderrData = Data()
                var pendingLineBytes = Data()
                let drainGroup = DispatchGroup()
                drainGroup.enter()
                drainGroup.enter()

                func consumeChunk(_ chunk: Data, isStdout: Bool) {
                    outputLock.lock()
                    if isStdout {
                        stdoutData.append(chunk)
                    } else {
                        stderrData.append(chunk)
                    }
                    if let onOutputLine {
                        pendingLineBytes.append(chunk)
                        while let newlineIndex = pendingLineBytes.firstIndex(of: 0x0A) {
                            let lineData = pendingLineBytes.prefix(upTo: newlineIndex)
                            pendingLineBytes.removeSubrange(...newlineIndex)
                            let line = String(decoding: lineData, as: UTF8.self)
                                .trimmingCharacters(in: .newlines)
                            if !line.isEmpty {
                                onOutputLine(line)
                            }
                        }
                    }
                    outputLock.unlock()
                }

                stdoutPipe.fileHandleForReading.readabilityHandler = { handle in
                    let data = handle.availableData
                    if data.isEmpty {
                        handle.readabilityHandler = nil
                        drainGroup.leave()
                    } else {
                        consumeChunk(data, isStdout: true)
                    }
                }
                stderrPipe.fileHandleForReading.readabilityHandler = { handle in
                    let data = handle.availableData
                    if data.isEmpty {
                        handle.readabilityHandler = nil
                        drainGroup.leave()
                    } else {
                        consumeChunk(data, isStdout: false)
                    }
                }

                do {
                    try process.run()
                } catch {
                    stdoutPipe.fileHandleForReading.readabilityHandler = nil
                    stderrPipe.fileHandleForReading.readabilityHandler = nil
                    try? stdoutPipe.fileHandleForReading.close()
                    try? stderrPipe.fileHandleForReading.close()
                    continuation.resume(throwing: error)
                    return
                }

                // Close parent's write ends so EOF arrives cleanly when the child exits.
                try? stdoutPipe.fileHandleForWriting.close()
                try? stderrPipe.fileHandleForWriting.close()

                if cancellable {
                    let pid = process.processIdentifier
                    _ = setpgid(pid, pid)
                    self.lock.lock()
                    self.activeProcess = process
                    self.activeProcessGroup = pid
                    self.lock.unlock()
                }

                if let stdinText, let stdinPipe {
                    if let data = stdinText.data(using: .utf8) {
                        stdinPipe.fileHandleForWriting.write(data)
                    }
                    try? stdinPipe.fileHandleForWriting.close()
                }

                process.waitUntilExit()
                _ = drainGroup.wait(timeout: .now() + 2)
                stdoutPipe.fileHandleForReading.readabilityHandler = nil
                stderrPipe.fileHandleForReading.readabilityHandler = nil

                outputLock.lock()
                if !pendingLineBytes.isEmpty, let onOutputLine {
                    let tail = String(decoding: pendingLineBytes, as: UTF8.self)
                        .trimmingCharacters(in: .whitespacesAndNewlines)
                    if !tail.isEmpty {
                        onOutputLine(tail)
                    }
                    pendingLineBytes.removeAll()
                }
                let finalStdout = String(decoding: stdoutData, as: UTF8.self)
                let finalStderr = String(decoding: stderrData, as: UTF8.self)
                outputLock.unlock()

                if cancellable {
                    self.lock.lock()
                    if self.activeProcess === process {
                        self.activeProcess = nil
                        self.activeProcessGroup = 0
                    }
                    self.lock.unlock()
                }

                continuation.resume(
                    returning: ProcessResult(
                        exitCode: process.terminationStatus,
                        stdout: finalStdout,
                        stderr: finalStderr
                    )
                )
            }
        }
    }

    /// Requests graceful cancellation via SIGTERM (never SIGKILL) so start-stack.sh's
    /// rollback trap tears down any partial containers cleanly.
    public func cancelActive() {
        lock.lock()
        let pgid = activeProcessGroup
        let proc = activeProcess
        lock.unlock()
        if pgid > 0 {
            _ = kill(-pgid, SIGTERM)
        }
        if let proc, proc.isRunning {
            proc.terminate()
        }
    }
}
