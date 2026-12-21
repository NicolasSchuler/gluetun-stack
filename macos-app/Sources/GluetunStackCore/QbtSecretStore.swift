import Darwin
import Foundation

public enum QbtSecretStoreError: LocalizedError, Equatable, Sendable {
    case invalidPassword
    case unsafePermissions(String)
    case ioError(String)

    public var errorDescription: String? {
        switch self {
        case .invalidPassword:
            return "Password must be non-empty and must not contain newlines or NUL characters."
        case let .unsafePermissions(detail):
            return "Refusing to use qBittorrent password secret: \(detail)."
        case let .ioError(detail):
            return "Could not access qBittorrent password secret: \(detail)."
        }
    }
}

/// Symlink-safe, mode-0600 file store for the qBittorrent `admin` password under
/// `secrets/qbt_webui_password`.
///
/// Uses `O_DIRECTORY | O_NOFOLLOW` + `fstat` ownership/link-count verification and
/// `openat`/`fsync`/`renameat` so ad-hoc app updates never rely on macOS Keychain
/// ACL prompts while remaining immune to symlink swaps or shared-file tampering.
public enum QbtSecretStore {
    public static let secretFileName = "qbt_webui_password"
    private static let maxSecretBytes = 4096

    internal static func secretURL(stateDir: URL) -> URL {
        stateDir.appendingPathComponent("secrets").appendingPathComponent(secretFileName)
    }

    private static func openVerifiedSecretsDir(
        stateDir: URL,
        createIfMissing: Bool
    ) throws -> Int32? {
        let secretsDir = stateDir.appendingPathComponent("secrets")
        var dirFd = open(secretsDir.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
        if dirFd < 0 {
            if errno == ENOENT {
                if !createIfMissing {
                    return nil
                }
                try FileManager.default.createDirectory(
                    at: secretsDir,
                    withIntermediateDirectories: true,
                    attributes: [.posixPermissions: 0o700]
                )
                dirFd = open(secretsDir.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
                if dirFd < 0 {
                    if errno == ELOOP {
                        throw QbtSecretStoreError.unsafePermissions("secrets directory must not be a symlink")
                    }
                    throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
                }
            } else if errno == ELOOP || errno == ENOTDIR {
                throw QbtSecretStoreError.unsafePermissions("secrets path must be a non-symlink directory")
            } else {
                throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
            }
        }

        var dirInfo = stat()
        guard fstat(dirFd, &dirInfo) == 0 else {
            let err = errno
            close(dirFd)
            throw QbtSecretStoreError.ioError(String(cString: strerror(err)))
        }
        guard (dirInfo.st_mode & S_IFMT) == S_IFDIR else {
            close(dirFd)
            throw QbtSecretStoreError.unsafePermissions("secrets path must be a directory")
        }
        guard dirInfo.st_uid == getuid() else {
            close(dirFd)
            throw QbtSecretStoreError.unsafePermissions("secrets directory must be owned by the current user")
        }
        let dirMode = dirInfo.st_mode & 0o777
        if createIfMissing {
            if dirMode != 0o700 {
                guard fchmod(dirFd, 0o700) == 0 else {
                    let err = errno
                    close(dirFd)
                    throw QbtSecretStoreError.ioError("could not set mode 0700 on secrets/: \(String(cString: strerror(err)))")
                }
            }
        } else if dirMode != 0o700 {
            close(dirFd)
            throw QbtSecretStoreError.unsafePermissions("secrets directory must have mode 0700")
        }
        return dirFd
    }

    public static func readPassword(stateDir: URL) throws -> String? {
        guard let dirFd = try openVerifiedSecretsDir(stateDir: stateDir, createIfMissing: false) else {
            return nil
        }
        defer { close(dirFd) }

        let fd = openat(dirFd, secretFileName, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
        if fd < 0 {
            if errno == ENOENT { return nil }
            if errno == ELOOP {
                throw QbtSecretStoreError.unsafePermissions("secret file must not be a symlink")
            }
            throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
        }
        defer { close(fd) }

        var info = stat()
        guard fstat(fd, &info) == 0 else {
            throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
        }
        guard (info.st_mode & S_IFMT) == S_IFREG else {
            throw QbtSecretStoreError.unsafePermissions("secret file must be a regular file")
        }
        guard info.st_uid == getuid() else {
            throw QbtSecretStoreError.unsafePermissions("secret file must be owned by the current user")
        }
        guard info.st_nlink == 1 else {
            throw QbtSecretStoreError.unsafePermissions("secret file must not be hard-linked")
        }
        guard (info.st_mode & 0o777) == 0o600 else {
            throw QbtSecretStoreError.unsafePermissions("secret file must have mode 0600")
        }

        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 1024)
        while true {
            let count = read(fd, &buffer, buffer.count)
            if count > 0 {
                if data.count + count > maxSecretBytes {
                    throw QbtSecretStoreError.ioError("secret file is unexpectedly large")
                }
                data.append(contentsOf: buffer[..<count])
            } else if count == 0 {
                break
            } else if errno == EINTR {
                continue
            } else {
                throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
            }
        }

        guard let raw = String(data: data, encoding: .utf8) else {
            throw QbtSecretStoreError.ioError("secret file is not valid UTF-8")
        }
        var trimmed = raw
        while trimmed.hasSuffix("\n") || trimmed.hasSuffix("\r") {
            trimmed.removeLast()
        }
        guard !trimmed.isEmpty,
              !trimmed.contains(where: { $0 == "\0" || $0 == "\n" || $0 == "\r" }) else {
            return nil
        }
        return trimmed
    }

    public static func writePassword(_ password: String, stateDir: URL) throws {
        guard !password.isEmpty,
              !password.contains(where: { $0 == "\0" || $0 == "\n" || $0 == "\r" }) else {
            throw QbtSecretStoreError.invalidPassword
        }
        let payload = Data(password.utf8)
        guard payload.count <= maxSecretBytes else {
            throw QbtSecretStoreError.invalidPassword
        }

        guard let dirFd = try openVerifiedSecretsDir(stateDir: stateDir, createIfMissing: true) else {
            throw QbtSecretStoreError.ioError("could not open secrets directory")
        }
        defer { close(dirFd) }

        // Refuse to overwrite an existing symlink or foreign/hard-linked target.
        var existingInfo = stat()
        if fstatat(dirFd, secretFileName, &existingInfo, AT_SYMLINK_NOFOLLOW) == 0 {
            if (existingInfo.st_mode & S_IFMT) == S_IFLNK {
                throw QbtSecretStoreError.unsafePermissions("secret file must not be a symlink")
            }
            if (existingInfo.st_mode & S_IFMT) != S_IFREG {
                throw QbtSecretStoreError.unsafePermissions("secret file must be a regular file")
            }
            if existingInfo.st_uid != getuid() {
                throw QbtSecretStoreError.unsafePermissions("secret file must be owned by the current user")
            }
        }

        let tempName = ".\(secretFileName).tmp-\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
        let fd = openat(dirFd, tempName, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
        guard fd >= 0 else {
            throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
        }

        var moved = false
        defer {
            close(fd)
            if !moved {
                unlinkat(dirFd, tempName, 0)
            }
        }

        guard fchmod(fd, 0o600) == 0 else {
            throw QbtSecretStoreError.ioError("could not set mode 0600 on temp secret")
        }
        try payload.withUnsafeBytes { rawBuf in
            var written = 0
            guard let base = rawBuf.baseAddress else { return }
            while written < rawBuf.count {
                let n = write(fd, base.advanced(by: written), rawBuf.count - written)
                if n > 0 {
                    written += n
                } else if n < 0 && errno == EINTR {
                    continue
                } else {
                    throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
                }
            }
        }
        _ = fsync(fd)

        guard renameat(dirFd, tempName, dirFd, secretFileName) == 0 else {
            throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
        }
        moved = true
        _ = fsync(dirFd)
    }
}
