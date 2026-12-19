import Darwin
import Foundation

public struct StackEnvironment: Equatable, Sendable {
    public let codeDir: URL
    public let stateDir: URL
    public let pythonExecutable: String
    public let bundlePath: String
    public let runtimePath: String
    public let podmanComposeProvider: String?

    public init(
        codeDir: URL,
        stateDir: URL,
        pythonExecutable: String,
        bundlePath: String,
        runtimePath: String,
        podmanComposeProvider: String? = nil
    ) {
        self.codeDir = codeDir
        self.stateDir = stateDir
        self.pythonExecutable = pythonExecutable
        self.bundlePath = bundlePath
        self.runtimePath = runtimePath
        self.podmanComposeProvider = podmanComposeProvider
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

    public var isRunningFromDiskImageOrTranslocation: Bool {
        Self.isUntrustedBundlePath(bundlePath)
    }

    public static func isUntrustedBundlePath(
        _ path: String,
        home: URL = FileManager.default.homeDirectoryForCurrentUser
    ) -> Bool {
        let standardized = URL(fileURLWithPath: path).standardized.path
        if path.hasPrefix("/Volumes/") || path.contains("/AppTranslocation/")
            || standardized.hasPrefix("/Volumes/") || standardized.contains("/AppTranslocation/") {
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
        var info = stat()
        if lstat(path, &info) == 0 {
            if (info.st_mode & S_IFMT) == S_IFLNK {
                return true
            }
            if info.st_uid != 0 && info.st_uid != getuid() {
                return true
            }
            if (info.st_mode & 0o022) != 0 {
                return true
            }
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
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser
        let runtimePath = defaultRuntimePath(home: home)

        let codeDir: URL
        if let resURL = bundle.resourceURL {
            let bundledStack = resURL.appendingPathComponent("stack")
            if fm.isExecutableFile(atPath: bundledStack.appendingPathComponent("gluetun-stack").path) {
                codeDir = bundledStack
            } else if let override = processEnvironment["GLUETUN_STACK_CODE_DIR"], !override.isEmpty {
                codeDir = URL(fileURLWithPath: override)
            } else {
                // Development fallback: repo root next to macos-app/.
                codeDir = URL(fileURLWithPath: fm.currentDirectoryPath)
            }
        } else if let override = processEnvironment["GLUETUN_STACK_CODE_DIR"], !override.isEmpty {
            codeDir = URL(fileURLWithPath: override)
        } else {
            codeDir = URL(fileURLWithPath: fm.currentDirectoryPath)
        }

        let stateDir: URL
        if let homeOverride = processEnvironment["GLUETUN_STACK_HOME"], !homeOverride.isEmpty {
            stateDir = URL(fileURLWithPath: homeOverride)
        } else {
            stateDir = home.appendingPathComponent(".local/share/gluetun-stack")
        }

        let pythonExecutable: String
        if let resURL = bundle.resourceURL {
            let bundledPy3 = resURL.appendingPathComponent("python/bin/python3").path
            let bundledPy313 = resURL.appendingPathComponent("python/bin/python3.13").path
            if fm.isExecutableFile(atPath: bundledPy3) {
                pythonExecutable = bundledPy3
            } else if fm.isExecutableFile(atPath: bundledPy313) {
                pythonExecutable = bundledPy313
            } else if let envPy = processEnvironment["GLUETUN_STACK_PYTHON"], !envPy.isEmpty {
                pythonExecutable = envPy
            } else {
                pythonExecutable = Self.findFallbackPython(in: runtimePath)
            }
        } else if let envPy = processEnvironment["GLUETUN_STACK_PYTHON"], !envPy.isEmpty {
            pythonExecutable = envPy
        } else {
            pythonExecutable = Self.findFallbackPython(in: runtimePath)
        }

        let composeProvider = processEnvironment["PODMAN_COMPOSE_PROVIDER"]

        return StackEnvironment(
            codeDir: codeDir,
            stateDir: stateDir,
            pythonExecutable: pythonExecutable,
            bundlePath: bundle.bundlePath,
            runtimePath: runtimePath,
            podmanComposeProvider: composeProvider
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

    public func childEnvironment(extra: [String: String] = [:]) -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        for scrubbed in [
            "SHOW_IPS",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            "http_proxy", "https_proxy", "all_proxy", "no_proxy",
        ] {
            env.removeValue(forKey: scrubbed)
        }
        env["PATH"] = runtimePath
        env["GLUETUN_STACK_HOME"] = stateDir.path
        env["GLUETUN_STACK_PYTHON"] = pythonExecutable
        if let podmanComposeProvider, !podmanComposeProvider.isEmpty {
            env["PODMAN_COMPOSE_PROVIDER"] = podmanComposeProvider
        }
        for (k, v) in extra {
            env[k] = v
        }
        return env
    }
}
