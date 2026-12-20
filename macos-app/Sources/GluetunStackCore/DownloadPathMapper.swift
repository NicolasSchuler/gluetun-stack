import Foundation

public enum DownloadPathMapper {
    public static let containerDownloadsRoot = "/downloads"

    /// Maps a qBittorrent container path under `/downloads` to a safe host URL
    /// strictly contained inside `hostDownloadsPath` (including symlink checks).
    public static func resolveHostURL(
        containerContentPath: String?,
        containerSavePath: String?,
        hostDownloadsPath: String?,
        fileManager: FileManager = .default
    ) -> URL? {
        guard let hostDownloadsPath, !hostDownloadsPath.isEmpty else {
            return nil
        }
        let canonicalRoot = URL(fileURLWithPath: hostDownloadsPath)
            .standardizedFileURL
            .resolvingSymlinksInPath()
        let rootPath = canonicalRoot.path
        guard fileManager.fileExists(atPath: rootPath) else {
            return nil
        }

        let candidates = [containerContentPath, containerSavePath].compactMap { $0 }.filter { !$0.isEmpty }
        for containerPath in candidates {
            guard let mapped = mapContainerPath(
                containerPath,
                canonicalRoot: canonicalRoot,
                fileManager: fileManager
            ) else {
                continue
            }
            if fileManager.fileExists(atPath: mapped.path) {
                return mapped
            }
            // qBittorrent appends `.!qB` when incomplete files extension is enabled.
            let incomplete = URL(fileURLWithPath: mapped.path + ".!qB")
            if fileManager.fileExists(atPath: incomplete.path),
               isPathContained(incomplete, within: canonicalRoot, fileManager: fileManager) {
                return incomplete
            }
        }

        return canonicalRoot
    }

    public static func mapContainerPath(
        _ containerPath: String,
        canonicalRoot: URL,
        fileManager: FileManager = .default
    ) -> URL? {
        guard containerPath == containerDownloadsRoot
            || containerPath.hasPrefix(containerDownloadsRoot + "/") else {
            return nil
        }
        if containerPath.contains("\0") || containerPath.contains("\\") {
            return nil
        }

        let suffix = containerPath == containerDownloadsRoot
            ? ""
            : String(containerPath.dropFirst(containerDownloadsRoot.count + 1))

        let segments = suffix.split(separator: "/", omittingEmptySubsequences: false)
        var candidate = canonicalRoot
        if !suffix.isEmpty {
            for seg in segments {
                if seg.isEmpty || seg == "." || seg == ".." {
                    return nil
                }
                candidate.appendPathComponent(String(seg))
            }
        }

        guard isPathContained(candidate, within: canonicalRoot, fileManager: fileManager) else {
            return nil
        }
        return candidate.standardizedFileURL
    }

    private static func isPathContained(
        _ candidate: URL,
        within canonicalRoot: URL,
        fileManager: FileManager
    ) -> Bool {
        let rootPath = canonicalRoot.path
        let prefix = rootPath.hasSuffix("/") ? rootPath : rootPath + "/"

        // Walk up to the nearest existing ancestor to catch symlink escapes even
        // when the leaf path has not been created yet.
        var probe = candidate.standardizedFileURL
        while true {
            if fileManager.fileExists(atPath: probe.path) || isSymlink(probe.path) {
                let resolved = probe.resolvingSymlinksInPath().standardizedFileURL.path
                return resolved == rootPath || resolved.hasPrefix(prefix)
            }
            let parent = probe.deletingLastPathComponent()
            if parent.path == probe.path {
                return false
            }
            probe = parent
        }
    }

    private static func isSymlink(_ path: String) -> Bool {
        var info = stat()
        guard lstat(path, &info) == 0 else { return false }
        return (info.st_mode & S_IFMT) == S_IFLNK
    }
}
