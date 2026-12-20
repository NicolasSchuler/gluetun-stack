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

public enum QbtSecretStore {
    public static let secretFileName = "qbt_webui_password"
    private static let maxSecretBytes = 4096

    public static func secretURL(stateDir: URL) -> URL {
        stateDir.appendingPathComponent("secrets").appendingPathComponent(secretFileName)
    }

    public static func readPassword(stateDir: URL) throws -> String? {
        let secretsDir = stateDir.appendingPathComponent("secrets")
        var dirInfo = stat()
        if lstat(secretsDir.path, &dirInfo) != 0 {
            if errno == ENOENT { return nil }
            throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
        }
        if (dirInfo.st_mode & S_IFMT) == S_IFLNK {
            throw QbtSecretStoreError.unsafePermissions("secrets directory must not be a symlink")
        }

        let path = secretURL(stateDir: stateDir).path
        let fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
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

        let fm = FileManager.default
        let secretsDir = stateDir.appendingPathComponent("secrets")
        var dirInfo = stat()
        if lstat(secretsDir.path, &dirInfo) == 0 {
            if (dirInfo.st_mode & S_IFMT) == S_IFLNK {
                throw QbtSecretStoreError.unsafePermissions("secrets directory must not be a symlink")
            }
            if (dirInfo.st_mode & S_IFMT) != S_IFDIR {
                throw QbtSecretStoreError.unsafePermissions("secrets path must be a directory")
            }
        } else {
            try fm.createDirectory(at: secretsDir, withIntermediateDirectories: true)
        }
        guard chmod(secretsDir.path, 0o700) == 0 else {
            throw QbtSecretStoreError.ioError("could not set mode 0700 on secrets/")
        }

        let tempName = ".\(secretFileName).tmp-\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
        let tempURL = secretsDir.appendingPathComponent(tempName)
        let finalURL = secretURL(stateDir: stateDir)

        let fd = open(tempURL.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
        guard fd >= 0 else {
            throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
        }

        var moved = false
        defer {
            close(fd)
            if !moved {
                unlink(tempURL.path)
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

        guard rename(tempURL.path, finalURL.path) == 0 else {
            throw QbtSecretStoreError.ioError(String(cString: strerror(errno)))
        }
        moved = true
    }
}
