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

    public static let playableMediaExtensions: Set<String> = [
        "mkv", "mp4", "m4v", "mov", "avi", "webm", "ts", "m2ts", "flv", "wmv", "ogv",
        "mp3", "flac", "m4a", "aac", "ogg", "opus", "wav", "aiff",
    ]

    /// Resolves a completed torrent's primary playable media file strictly inside
    /// `hostDownloadsPath`, or falls back to the mapped host URL for Finder reveal.
    /// Single-file media returns `isPlayableMedia = true`; a folder containing a
    /// single clear primary media file (excluding trailers/samples) also returns
    /// that file with `isPlayableMedia = true`; multi-episode/non-media bundles
    /// return the folder URL with `isPlayableMedia = false`.
    public static func resolvePrimaryMediaURL(
        containerContentPath: String?,
        containerSavePath: String?,
        hostDownloadsPath: String?,
        fileManager: FileManager = .default
    ) -> (url: URL, isPlayableMedia: Bool)? {
        guard let hostDownloadsPath, !hostDownloadsPath.isEmpty else {
            return nil
        }
        let canonicalRoot = URL(fileURLWithPath: hostDownloadsPath)
            .standardizedFileURL
            .resolvingSymlinksInPath()
        guard let target = resolveHostURL(
            containerContentPath: containerContentPath,
            containerSavePath: containerSavePath,
            hostDownloadsPath: hostDownloadsPath,
            fileManager: fileManager
        ) else {
            return nil
        }

        var isDir: ObjCBool = false
        guard fileManager.fileExists(atPath: target.path, isDirectory: &isDir) else {
            return nil
        }

        if !isDir.boolValue {
            let ext = target.pathExtension.lowercased()
            let playable = playableMediaExtensions.contains(ext) && !target.lastPathComponent.hasSuffix(".!qB")
            return (target, playable)
        }

        // Do not scan the entire downloads root if the torrent fell back to root.
        if target.standardizedFileURL == canonicalRoot {
            return (target, false)
        }

        // Shallow bounded scan (depth <= 2, max 200 entries) for a single clear media file.
        var mediaFiles: [(url: URL, size: Int64)] = []
        if let enumerator = fileManager.enumerator(
            at: target,
            includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey],
            options: [.skipsHiddenFiles]
        ) {
            var scanned = 0
            while let next = enumerator.nextObject() as? URL {
                scanned += 1
                if scanned > 200 { break }
                let relDepth = next.pathComponents.count - target.pathComponents.count
                if relDepth > 2 {
                    enumerator.skipDescendants()
                    continue
                }
                guard let values = try? next.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey]),
                      values.isRegularFile == true,
                      values.isSymbolicLink != true else {
                    continue
                }
                guard isPathContained(next, within: canonicalRoot, fileManager: fileManager) else {
                    continue
                }
                let ext = next.pathExtension.lowercased()
                guard playableMediaExtensions.contains(ext) else { continue }
                let lowerName = next.lastPathComponent.lowercased()
                if lowerName.contains("sample") { continue }
                mediaFiles.append((next, Int64(values.fileSize ?? 0)))
            }
        }

        if mediaFiles.count == 1, let single = mediaFiles.first {
            return (single.url, true)
        }
        return (target, false)
    }

    /// Re-validates an already-resolved host URL (for example from a macOS
    /// notification payload) to ensure it still exists and stays strictly inside
    /// `hostDownloadsPath` without symlink escapes.
    public static func validateContainedHostURL(
        _ rawPath: String,
        hostDownloadsPath: String?,
        fileManager: FileManager = .default
    ) -> URL? {
        guard let hostDownloadsPath, !hostDownloadsPath.isEmpty, !rawPath.isEmpty,
              !rawPath.contains("\0") else {
            return nil
        }
        let canonicalRoot = URL(fileURLWithPath: hostDownloadsPath)
            .standardizedFileURL
            .resolvingSymlinksInPath()
        let candidate = URL(fileURLWithPath: rawPath).standardizedFileURL
        guard fileManager.fileExists(atPath: candidate.path),
              isPathContained(candidate, within: canonicalRoot, fileManager: fileManager) else {
            return nil
        }
        return candidate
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
