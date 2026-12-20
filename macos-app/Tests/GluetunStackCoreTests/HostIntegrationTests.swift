import Foundation
import Testing
@testable import GluetunStackCore

/// Real macOS host integration tests (zero container VM or VPN required):
/// - Real `kqueue` atomic-rename watching and burst debouncing in `MonitorStatusWatcher`
/// - Real `hdiutil` sparse disk image attach / detach / reattach with `HostVolumeProbeProvider`
///   and `DiskGuardManager`.
@Suite("HostIntegration")
struct HostIntegrationTests {
    private final class AtomicCounter: @unchecked Sendable {
        private let lock = NSLock()
        private var _value = 0

        var value: Int {
            lock.withLock { _value }
        }

        func increment() {
            lock.withLock { _value += 1 }
        }
    }

    @Test("MonitorStatusWatcher detects real kqueue atomic renames and debounces rapid bursts")
    func monitorStatusWatcherRealKqueueAtomicRenameAndDebounce() async throws {
        let fm = FileManager.default
        let tempDir = fm.temporaryDirectory.appendingPathComponent(
            "gluetun-kqueue-test-\(UUID().uuidString)"
        )
        let monitorDir = tempDir.appendingPathComponent(".monitor")
        try fm.createDirectory(at: monitorDir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: tempDir) }

        let hits = AtomicCounter()
        let watcher = MonitorStatusWatcher(
            monitorDir: monitorDir,
            debounceMilliseconds: 120,
            unattachedFallbackSeconds: 60
        ) {
            hits.increment()
        }
        watcher.start()
        defer { watcher.stop() }

        // Give kqueue source a brief moment to attach.
        try await Task.sleep(nanoseconds: 80_000_000)

        // Rapid burst of 5 atomic temp -> status.json renames should debounce into 1-2 callbacks, never 5.
        let statusURL = monitorDir.appendingPathComponent("status.json")
        for i in 1...5 {
            let tmpURL = monitorDir.appendingPathComponent(".status.tmp-\(i)")
            try Data(#"{"state":"running","seq":\#(i)}"#.utf8).write(to: tmpURL)
            _ = try fm.replaceItemAt(statusURL, withItemAt: tmpURL)
            try await Task.sleep(nanoseconds: 15_000_000)
        }

        for _ in 0..<25 where hits.value == 0 {
            try await Task.sleep(nanoseconds: 30_000_000)
        }
        try await Task.sleep(nanoseconds: 200_000_000)
        let burstHits = hits.value
        #expect(burstHits >= 1)
        #expect(burstHits <= 2)

        // Stopping watcher silences subsequent atomic renames.
        watcher.stop()
        let countAfterStop = hits.value
        let tmpAfter = monitorDir.appendingPathComponent(".status.tmp-after")
        try Data(#"{"state":"stopped"}"#.utf8).write(to: tmpAfter)
        _ = try fm.replaceItemAt(statusURL, withItemAt: tmpAfter)
        try await Task.sleep(nanoseconds: 250_000_000)
        #expect(hits.value == countAfterStop)
    }

    private static func runHdiutil(_ arguments: [String]) throws -> (Int32, String) {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/hdiutil")
        proc.arguments = arguments
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        try proc.run()
        proc.waitUntilExit()
        let out = String(data: outPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        let err = String(data: errPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        return (proc.terminationStatus, out + err)
    }

    @Test("DiskGuardManager detects real hdiutil sparse image attach, detach, and reattach")
    @MainActor
    func diskGuardRealSparseImageDetachReattachCycle() throws {
        let fm = FileManager.default
        let tempDir = fm.temporaryDirectory.appendingPathComponent(
            "gluetun-dmg-diskguard-\(UUID().uuidString)"
        )
        try fm.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: tempDir) }

        let imagePath = tempDir.appendingPathComponent("TestVol.sparseimage").path
        let mountPoint = tempDir.appendingPathComponent("MountPoint")
        try fm.createDirectory(at: mountPoint, withIntermediateDirectories: true)
        let downloadsDir = mountPoint.appendingPathComponent("Torrents")

        let (createCode, createOut) = try Self.runHdiutil([
            "create", "-size", "16m", "-fs", "HFS+", "-volname", "GluetunDiskTest",
            "-type", "SPARSE", "-ov", imagePath,
        ])
        #expect(createCode == 0, "hdiutil create failed: \(createOut)")
        guard createCode == 0 else { return }

        var isMounted = false
        defer {
            if isMounted {
                _ = try? Self.runHdiutil(["detach", "-force", mountPoint.path])
            }
        }

        let (attachCode, attachOut) = try Self.runHdiutil([
            "attach", "-nobrowse", "-mountpoint", mountPoint.path, imagePath,
        ])
        #expect(attachCode == 0, "hdiutil attach failed: \(attachOut)")
        guard attachCode == 0 else { return }
        isMounted = true

        try fm.createDirectory(at: downloadsDir, withIntermediateDirectories: true)

        let suiteName = "local.gluetun.diskguard.dmg.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let guardMgr = DiskGuardManager(
            defaults: defaults,
            probeProvider: HostVolumeProbeProvider(),
            workspaceNotificationCenter: NotificationCenter(),
            notifications: NoOpNotificationService(),
            asyncProbingEnabled: false
        )
        var pausedCalls: [[String]] = []
        guardMgr.onPauseActiveDownloads = { pausedCalls.append($0) }

        // 1. Mounted sparse volume is probed via real stat() + URLResourceValues.
        let runningInputs = DiskGuardInputs(
            stackState: .running,
            stackProfile: .full,
            authState: .authenticated,
            downloadsPath: downloadsDir.path,
            containerFreeBytes: 100 * 1_073_741_824,
            activeDownloadingHashes: ["aabbcc"]
        )
        guardMgr.reconcile(runningInputs)
        #expect(guardMgr.volumeSnapshot.pathExists)
        #expect(guardMgr.volumeSnapshot.isWritable)
        #expect((guardMgr.volumeSnapshot.hostAvailableBytes ?? 0) > 0)
        #expect(guardMgr.volumeSnapshot.deviceID != nil)

        // 2. Real unmount -> DiskGuardManager detects detachment & pauses active download.
        let (detachCode, detachOut) = try Self.runHdiutil(["detach", "-force", mountPoint.path])
        #expect(detachCode == 0, "hdiutil detach failed: \(detachOut)")
        isMounted = false

        guardMgr.reconcile(runningInputs)
        #expect(!guardMgr.volumeSnapshot.pathExists)
        #expect(pausedCalls == [["aabbcc"]])
        if case let .driveDetachedWhileRunning(_, reconnected) = guardMgr.alertState {
            #expect(!reconnected)
        } else {
            Issue.record("Expected driveDetachedWhileRunning, got \(guardMgr.alertState)")
        }

        // 3. Reattach sparse volume -> DiskGuardManager flags reconnectedNeedsRestart = true.
        let (reattachCode, reattachOut) = try Self.runHdiutil([
            "attach", "-nobrowse", "-mountpoint", mountPoint.path, imagePath,
        ])
        #expect(reattachCode == 0, "hdiutil reattach failed: \(reattachOut)")
        isMounted = (reattachCode == 0)

        guardMgr.reconcile(
            DiskGuardInputs(
                stackState: .running,
                stackProfile: .full,
                authState: .authenticated,
                downloadsPath: downloadsDir.path,
                containerFreeBytes: 100 * 1_073_741_824,
                activeDownloadingHashes: []
            )
        )
        #expect(guardMgr.volumeSnapshot.pathExists)
        if case let .driveDetachedWhileRunning(_, reconnected) = guardMgr.alertState {
            #expect(reconnected)
        } else {
            Issue.record("Expected driveDetachedWhileRunning(reconnected: true), got \(guardMgr.alertState)")
        }
    }
}
