import Darwin
import Foundation

public struct StackEnvironment: Equatable, Sendable {
    public let codeDir: URL
    public let stateDir: URL
    public let pythonExecutable: String
    public let bundlePath: String
    public let runtimePath: String
    public let podmanComposeProvider: String?
    public let defaultsSuiteName: String?
    public let isRunningFromDiskImageOrTranslocation: Bool

    private static let allowedInheritedEnvKeys: Set<String> = [
        "HOME",
        "USER",
        "LOGNAME",
        "TMPDIR",
        "LANG",
        "TERM",
    ]

    public init(
        codeDir: URL,
        stateDir: URL,
        pythonExecutable: String,
        bundlePath: String,
        runtimePath: String,
        podmanComposeProvider: String? = nil,
        defaultsSuiteName: String? = nil,
        isRunningFromDiskImageOrTranslocation: Bool? = nil
    ) {
        self.codeDir = codeDir
        self.stateDir = stateDir
        self.pythonExecutable = pythonExecutable
        self.bundlePath = bundlePath
        self.runtimePath = runtimePath
        self.podmanComposeProvider = podmanComposeProvider
        self.defaultsSuiteName = defaultsSuiteName
        let cliURL = codeDir.appendingPathComponent("gluetun-stack")
        if let explicit = isRunningFromDiskImageOrTranslocation {
            self.isRunningFromDiskImageOrTranslocation = explicit
        } else {
            let untrustedBundle = Self.isUntrustedBundlePath(bundlePath)
            let isAppBundle = URL(fileURLWithPath: bundlePath).pathExtension == "app"
            if untrustedBundle {
                self.isRunningFromDiskImageOrTranslocation = true
            } else if isAppBundle {
                self.isRunningFromDiskImageOrTranslocation =
                    Self.hasUnsafeExecutable(at: cliURL.path)
                    || Self.hasUnsafeExecutable(at: pythonExecutable)
            } else {
                self.isRunningFromDiskImageOrTranslocation = false
            }
        }
    }

    public var cliPath: URL {
        codeDir.appendingPathComponent("gluetun-stack")
    }

    public var monitorDir: URL {
        stateDir.appendingPathComponent(".monitor")
    }

    public var monitorLogPath: URL {
        monitorDir.appendingPathComponent("monitor.log")
    }

    public func resolvedUserDefaults() -> UserDefaults {
        if let suite = defaultsSuiteName, !suite.isEmpty, let custom = UserDefaults(suiteName: suite) {
            return custom
        }
        return .standard
    }

    /// Checks whether a candidate `.app` bundle or install path lives on a DMG,
    /// under AppTranslocation, in a shared/temporary/download folder, behind a
    /// symlinked ancestor, or with group/world-writable or foreign ownership.
    public static func isUntrustedBundlePath(
        _ path: String,
        home: URL = FileManager.default.homeDirectoryForCurrentUser
    ) -> Bool {
        let standardized = URL(fileURLWithPath: path).standardized.path
        let untrustedPrefixes = [
            "/Volumes/",
            "/tmp/",
            "/private/tmp/",
            "/Users/Shared/",
        ]
        for prefix in untrustedPrefixes {
            if path.hasPrefix(prefix) || standardized.hasPrefix(prefix)
                || path == String(prefix.dropLast()) || standardized == String(prefix.dropLast()) {
                return true
            }
        }
        if path.contains("/AppTranslocation/") || standardized.contains("/AppTranslocation/") {
            return true
        }
        for folder in ["Downloads", ".Trash"] {
            let candidate = home.appendingPathComponent(folder).standardized.path
            if standardized == candidate || standardized.hasPrefix(candidate + "/") {
                return true
            }
        }
        if standardized.hasPrefix("/Users/")
            && (standardized.contains("/Downloads/") || standardized.contains("/.Trash/")) {
            return true
        }

        let currentUID = getuid()
        var info = stat()
        if lstat(path, &info) == 0 {
            if (info.st_mode & S_IFMT) == S_IFLNK {
                return true
            }
            if info.st_uid != 0 && info.st_uid != currentUID {
                return true
            }
            if (info.st_mode & 0o022) != 0 {
                return true
            }
        }

        // Verify symlink-free, non-world/group-writable ancestors up to `/` or `home`
        // for actual `.app` bundle paths (skipping system `/var` -> `/private/var` temp roots
        // unless the bundle itself is an `.app`).
        if URL(fileURLWithPath: standardized).pathExtension == "app" {
            let homePath = home.standardized.path
            var cursor = URL(fileURLWithPath: standardized).deletingLastPathComponent()
            while true {
                let cursorPath = cursor.path
                if cursorPath == "/" || cursorPath == homePath || cursorPath == "/Applications" || cursorPath == "/Users" {
                    break
                }
                var ancestorInfo = stat()
                if lstat(cursorPath, &ancestorInfo) == 0 {
                    if (ancestorInfo.st_mode & S_IFMT) == S_IFLNK {
                        return true
                    }
                    if ancestorInfo.st_uid != 0 && ancestorInfo.st_uid != currentUID {
                        return true
                    }
                    if (ancestorInfo.st_mode & 0o022) != 0 {
                        return true
                    }
                }
                let parent = cursor.deletingLastPathComponent()
                if parent.path == cursorPath {
                    break
                }
                cursor = parent
            }
        }
        return false
    }

    public static func hasUnsafeExecutable(at path: String) -> Bool {
        var info = stat()
        guard lstat(path, &info) == 0 else {
            return false
        }
        if (info.st_mode & S_IFMT) == S_IFLNK {
            return true
        }
        let currentUID = getuid()
        if info.st_uid != 0 && info.st_uid != currentUID {
            return true
        }
        if (info.st_mode & 0o022) != 0 {
            return true
        }
        return false
    }

    public static func defaultRuntimePath(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> String {
        let entries = [
            "/opt/homebrew/bin",
            "/opt/podman/bin",
            "/usr/local/bin",
            "/Applications/Docker.app/Contents/Resources/bin",
            home.appendingPathComponent(".docker/bin").path,
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
        return entries.joined(separator: ":")
    }

    public static func detectPodmanComposeProvider(in searchPath: String) -> String? {
        let fm = FileManager.default
        for dir in searchPath.split(separator: ":") {
            let candidate = URL(fileURLWithPath: String(dir))
                .appendingPathComponent("docker-compose").path
            if fm.isExecutableFile(atPath: candidate) {
                return candidate
            }
        }
        return nil
    }

    public static func resolve(
        bundle: Bundle = .main,
        processEnvironment: [String: String] = ProcessInfo.processInfo.environment
    ) -> StackEnvironment {
        resolve(
            bundleURL: bundle.bundleURL,
            resourceURL: bundle.resourceURL,
            processEnvironment: processEnvironment
        )
    }

    public static func resolve(
        bundleURL: URL,
        resourceURL: URL?,
        processEnvironment: [String: String] = ProcessInfo.processInfo.environment
    ) -> StackEnvironment {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser
        let runtimePath = defaultRuntimePath(home: home)
        let isAppBundle = bundleURL.pathExtension == "app"

        let codeDir: URL
        if isAppBundle {
            // Inside a packaged .app bundle, fail closed to the bundled stack
            // resources; never fall back to GLUETUN_STACK_CODE_DIR or CWD.
            if let resURL = resourceURL {
                codeDir = resURL.appendingPathComponent("stack")
            } else {
                codeDir = bundleURL.appendingPathComponent("Contents/Resources/stack")
            }
        } else if let resURL = resourceURL,
                  fm.isExecutableFile(
                      atPath: resURL.appendingPathComponent("stack/gluetun-stack").path
                  ) {
            codeDir = resURL.appendingPathComponent("stack")
        } else if let override = processEnvironment["GLUETUN_STACK_CODE_DIR"], !override.isEmpty {
            codeDir = URL(fileURLWithPath: override)
        } else {
            // Development fallback when launched via `swift run` or XCTest.
            codeDir = URL(fileURLWithPath: fm.currentDirectoryPath)
        }

        let stateDir: URL
        if let homeOverride = processEnvironment["GLUETUN_STACK_HOME"], !homeOverride.isEmpty {
            stateDir = URL(fileURLWithPath: homeOverride)
        } else {
            stateDir = home.appendingPathComponent(".local/share/gluetun-stack")
        }

        let pythonExecutable: String
        if let resURL = resourceURL {
            let bundledPy3 = resURL.appendingPathComponent("python/bin/python3").path
            let bundledPy313 = resURL.appendingPathComponent("python/bin/python3.13").path
            if fm.isExecutableFile(atPath: bundledPy3) {
                pythonExecutable = bundledPy3
            } else if fm.isExecutableFile(atPath: bundledPy313) {
                pythonExecutable = bundledPy313
            } else if !isAppBundle, let envPy = processEnvironment["GLUETUN_STACK_PYTHON"], !envPy.isEmpty {
                pythonExecutable = envPy
            } else {
                pythonExecutable = Self.findFallbackPython(in: runtimePath)
            }
        } else if !isAppBundle, let envPy = processEnvironment["GLUETUN_STACK_PYTHON"], !envPy.isEmpty {
            pythonExecutable = envPy
        } else {
            pythonExecutable = Self.findFallbackPython(in: runtimePath)
        }

        let composeProvider = processEnvironment["PODMAN_COMPOSE_PROVIDER"]
        let defaultsSuite = processEnvironment["GLUETUN_STACK_DEFAULTS_SUITE"]

        return StackEnvironment(
            codeDir: codeDir,
            stateDir: stateDir,
            pythonExecutable: pythonExecutable,
            bundlePath: bundleURL.path,
            runtimePath: runtimePath,
            podmanComposeProvider: composeProvider,
            defaultsSuiteName: (defaultsSuite?.isEmpty == false) ? defaultsSuite : nil
        )
    }

    private static func findFallbackPython(in searchPath: String) -> String {
        let fm = FileManager.default
        let names = ["python3", "python3.15", "python3.14", "python3.13", "python3.12", "python3.11"]
        for dir in searchPath.split(separator: ":") {
            for name in names {
                let candidate = URL(fileURLWithPath: String(dir)).appendingPathComponent(name).path
                if fm.isExecutableFile(atPath: candidate) {
                    return candidate
                }
            }
        }
        return "/usr/bin/python3"
    }

    /// Strict allowlisted child environment so ambient shell/launchd variables
    /// (`MONITOR_DISABLE`, `CHECK_ONLY`, `VPN_MODE`, `PYTHONPATH`, `SHOW_IPS`,
    /// proxy variables, etc.) can never override `.env` or hijack Python.
    public func childEnvironment(
        extra: [String: String] = [:],
        baseEnvironment: [String: String] = ProcessInfo.processInfo.environment
    ) -> [String: String] {
        var env: [String: String] = [:]
        for (key, value) in baseEnvironment {
            if Self.allowedInheritedEnvKeys.contains(key) || key.hasPrefix("LC_") {
                env[key] = value
            }
        }
        env["PATH"] = runtimePath
        env["GLUETUN_STACK_HOME"] = stateDir.path
        env["GLUETUN_STACK_PYTHON"] = pythonExecutable
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONSAFEPATH"] = "1"
        env["GLUETUN_PROGRESS_EVENTS"] = "1"
        if let podmanComposeProvider, !podmanComposeProvider.isEmpty {
            env["PODMAN_COMPOSE_PROVIDER"] = podmanComposeProvider
        }
        for (k, v) in extra {
            env[k] = v
        }
        return env
    }
}
