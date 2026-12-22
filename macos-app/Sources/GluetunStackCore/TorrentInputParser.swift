import CryptoKit
import Darwin
import Foundation

public enum TorrentInputError: LocalizedError, Equatable, Sendable {
    case invalidMagnet
    case unreadableFile(String)
    case fileTooLarge
    case symlinkRefused
    case invalidTorrent(String)
    case invalidSubfolder(String)
    /// A category name or tag; the text is the whole sentence.
    case invalidLabel(String)

    public var errorDescription: String? {
        switch self {
        case .invalidMagnet:
            return "The link is not a valid magnet URI with a BitTorrent infohash."
        case let .unreadableFile(reason):
            return "Could not read torrent file: \(reason)"
        case .fileTooLarge:
            return "Torrent file exceeds the 20 MB safety limit."
        case .symlinkRefused:
            return "Symbolic links are not accepted for .torrent files."
        case let .invalidTorrent(reason):
            return "Invalid .torrent file: \(reason)"
        case let .invalidSubfolder(reason):
            return "Invalid subfolder: \(reason)"
        case let .invalidLabel(sentence):
            return sentence
        }
    }
}

/// Validates magnet URIs and decodes `.torrent` bencode payloads with hard bounds.
///
/// Enforces `maxMagnetLength` (16 KiB), `maxTorrentBytes` (20 MiB), `O_NOFOLLOW`
/// regular-file reads (refusing symlinks), and bounded bencode nesting depth (32)
/// and node count (100,000) before computing v1 SHA-1 or v2 SHA-256 infohashes.
public enum TorrentInputParser {
    public static let maxMagnetLength = 16 * 1024
    public static let maxTorrentBytes = 20 * 1024 * 1024
    fileprivate static let maxBencodeDepth = 32
    fileprivate static let maxBencodeNodes = 100_000

    public static func parseMagnetURI(_ raw: String) -> IncomingTorrentSource? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              trimmed.utf8.count <= maxMagnetLength,
              !trimmed.contains(where: { $0.isNewline || ($0.asciiValue.map { $0 < 0x20 || $0 == 0x7f } ?? false) }),
              trimmed.lowercased().hasPrefix("magnet:?") else {
            return nil
        }

        let queryPart = String(trimmed.dropFirst("magnet:?".count))
        var infoHash: String?
        var displayName: String?

        for pair in queryPart.split(separator: "&", omittingEmptySubsequences: true) {
            let parts = pair.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
            guard parts.count == 2 else { continue }
            let key = parts[0].lowercased()
            let rawValue = String(parts[1])
            if key == "xt" {
                let decoded = rawValue.removingPercentEncoding ?? rawValue
                let lower = decoded.lowercased()
                if lower.hasPrefix("urn:btih:") {
                    let candidate = String(lower.dropFirst("urn:btih:".count))
                    if let normalized = normalizeBtihHash(candidate), infoHash == nil {
                        infoHash = normalized
                    }
                } else if lower.hasPrefix("urn:btmh:1220") {
                    let candidate = String(lower.dropFirst("urn:btmh:1220".count))
                    if candidate.count == 64, candidate.allSatisfy(\.isHexDigit), infoHash == nil {
                        infoHash = candidate
                    }
                }
            } else if key == "dn", displayName == nil {
                let spaced = rawValue.replacingOccurrences(of: "+", with: " ")
                let decoded = spaced.removingPercentEncoding ?? spaced
                let cleaned = sanitizeDisplayName(decoded)
                if !cleaned.isEmpty {
                    displayName = cleaned
                }
            }
        }

        guard let hash = infoHash else { return nil }
        let label = displayName ?? "Magnet (\(String(hash.prefix(8))))"
        return .magnet(uri: trimmed, displayName: label, infoHash: hash)
    }

    public static func parseTorrentFile(at url: URL) throws -> IncomingTorrentSource {
        guard url.isFileURL else {
            throw TorrentInputError.unreadableFile("not a local file URL")
        }
        let path = url.path
        let fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
        if fd < 0 {
            if errno == ELOOP {
                throw TorrentInputError.symlinkRefused
            }
            throw TorrentInputError.unreadableFile(String(cString: strerror(errno)))
        }
        defer { close(fd) }

        var info = stat()
        guard fstat(fd, &info) == 0 else {
            throw TorrentInputError.unreadableFile(String(cString: strerror(errno)))
        }
        guard (info.st_mode & S_IFMT) == S_IFREG else {
            throw TorrentInputError.unreadableFile("must be a regular file")
        }
        if info.st_size > maxTorrentBytes {
            throw TorrentInputError.fileTooLarge
        }

        var data = Data()
        data.reserveCapacity(min(Int(info.st_size), maxTorrentBytes))
        var buffer = [UInt8](repeating: 0, count: 65_536)
        while true {
            let count = read(fd, &buffer, buffer.count)
            if count > 0 {
                if data.count + count > maxTorrentBytes {
                    throw TorrentInputError.fileTooLarge
                }
                data.append(contentsOf: buffer[..<count])
            } else if count == 0 {
                break
            } else if errno == EINTR {
                continue
            } else {
                throw TorrentInputError.unreadableFile(String(cString: strerror(errno)))
            }
        }

        return try parseTorrentData(data, filename: url.lastPathComponent)
    }

    public static func parseTorrentData(
        _ data: Data,
        filename: String
    ) throws -> IncomingTorrentSource {
        guard !data.isEmpty else {
            throw TorrentInputError.invalidTorrent("empty file")
        }
        guard data.count <= maxTorrentBytes else {
            throw TorrentInputError.fileTooLarge
        }

        var decoder = BencodeDecoder(data: data)
        let root = try decoder.decodeValue()
        guard decoder.cursor == data.endIndex else {
            throw TorrentInputError.invalidTorrent("unexpected trailing data")
        }
        guard case let .dict(rootDict) = root,
              case let .dict(infoDict)? = rootDict["info"],
              let infoRange = decoder.infoValueRange else {
            throw TorrentInputError.invalidTorrent("missing info dictionary")
        }

        let infoSlice = data[infoRange]
        let infoHash: String?
        if infoDict["pieces"] != nil {
            let digest = Insecure.SHA1.hash(data: infoSlice)
            infoHash = digest.map { String(format: "%02x", $0) }.joined()
        } else if case let .int(metaVersion)? = infoDict["meta version"], metaVersion == 2 {
            let digest = SHA256.hash(data: infoSlice)
            infoHash = digest.prefix(20).map { String(format: "%02x", $0) }.joined()
        } else {
            let digest = Insecure.SHA1.hash(data: infoSlice)
            infoHash = digest.map { String(format: "%02x", $0) }.joined()
        }

        let rawName: String
        if let nameUTF8 = infoDict["name.utf-8"]?.stringValue {
            rawName = nameUTF8
        } else if let name = infoDict["name"]?.stringValue {
            rawName = name
        } else {
            rawName = filename
        }
        let cleanedName = sanitizeDisplayName(rawName)
        let displayName = cleanedName.isEmpty ? filename : cleanedName

        var files: [ParsedTorrentFile] = []
        if case let .list(fileEntries)? = infoDict["files"] {
            for (idx, entry) in fileEntries.enumerated() {
                guard case let .dict(fileDict) = entry,
                      case let .int(length)? = fileDict["length"],
                      length >= 0 else {
                    continue
                }
                let pathItems: [BencodeValue]
                if case let .list(utf8Parts)? = fileDict["path.utf-8"] {
                    pathItems = utf8Parts
                } else if case let .list(parts)? = fileDict["path"] {
                    pathItems = parts
                } else {
                    pathItems = []
                }
                let pathComponents = pathItems.compactMap { $0.stringValue }.map(sanitizeDisplayName)
                let relPath = pathComponents.isEmpty ? "file-\(idx)" : pathComponents.joined(separator: "/")
                files.append(ParsedTorrentFile(index: idx, path: relPath, size: length))
            }
        } else if case let .int(length)? = infoDict["length"], length >= 0 {
            files.append(ParsedTorrentFile(index: 0, path: displayName, size: length))
        }

        let isPrivate: Bool
        if case let .int(flag)? = infoDict["private"] {
            isPrivate = (flag == 1)
        } else {
            isPrivate = false
        }

        return .torrentFile(
            filename: filename,
            data: data,
            displayName: displayName,
            infoHash: infoHash,
            files: files,
            isPrivate: isPrivate
        )
    }

    public static func validateSubfolder(_ raw: String) -> Result<String, TorrentInputError> {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            return .success("")
        }
        if trimmed.utf8.count > 240 {
            return .failure(.invalidSubfolder("must be 240 bytes or shorter"))
        }
        if trimmed.hasPrefix("/") || trimmed.contains("\\") {
            return .failure(.invalidSubfolder("must be a relative path under /downloads"))
        }
        if trimmed.contains(where: { $0.isNewline || ($0.asciiValue.map { $0 < 0x20 || $0 == 0x7f } ?? false) }) {
            return .failure(.invalidSubfolder("must not contain control characters"))
        }
        let segments = trimmed.split(separator: "/", omittingEmptySubsequences: false)
        for seg in segments {
            if seg.isEmpty || seg == "." || seg == ".." {
                return .failure(.invalidSubfolder("must not contain '.', '..', or empty path segments"))
            }
        }
        return .success(segments.map(String.init).joined(separator: "/"))
    }

    /// Names come from strangers. Drops control characters and the invisible and
    /// direction-changing ones that let `…\u{202E}4pm.exe` display as `….exe.mp4`.
    /// Joiners (U+200C/U+200D) stay: emoji and several scripts need them.
    public static func sanitizeDisplayName(_ raw: String) -> String {
        let scalars = raw.unicodeScalars.filter { scalar in
            switch scalar.value {
            case 0x00...0x1F, 0x7F...0x9F, 0x061C, 0x200B, 0x200E, 0x200F,
                 0x2028...0x202E, 0x2060...0x2069, 0xFEFF:
                return false
            default:
                return true
            }
        }
        return String(String.UnicodeScalarView(scalars)).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func normalizeBtihHash(_ raw: String) -> String? {
        if raw.count == 40, raw.allSatisfy(\.isHexDigit) {
            return raw.lowercased()
        }
        if raw.count == 32, let decoded = decodeBase32(raw), decoded.count == 20 {
            return decoded.map { String(format: "%02x", $0) }.joined()
        }
        return nil
    }

    private static func decodeBase32(_ input: String) -> [UInt8]? {
        let alphabet = Array("abcdefghijklmnopqrstuvwxyz234567")
        var lookup: [Character: UInt32] = [:]
        for (i, ch) in alphabet.enumerated() {
            lookup[ch] = UInt32(i)
        }
        var buffer: UInt32 = 0
        var bitsLeft = 0
        var output: [UInt8] = []
        for ch in input.lowercased() {
            guard let value = lookup[ch] else { return nil }
            buffer = (buffer << 5) | value
            bitsLeft += 5
            if bitsLeft >= 8 {
                bitsLeft -= 8
                output.append(UInt8((buffer >> bitsLeft) & 0xff))
            }
        }
        return output
    }
}

private enum BencodeValue {
    case int(Int64)
    case bytes(Data)
    case list([BencodeValue])
    case dict([String: BencodeValue])

    var stringValue: String? {
        guard case let .bytes(data) = self else { return nil }
        return String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1)
    }
}

private struct BencodeDecoder {
    let data: Data
    var cursor: Data.Index
    var nodeCount: Int = 0
    var infoValueRange: Range<Data.Index>?

    init(data: Data) {
        self.data = data
        self.cursor = data.startIndex
    }

    mutating func decodeValue(depth: Int = 0, captureInfoRange: Bool = false) throws -> BencodeValue {
        guard depth <= TorrentInputParser.maxBencodeDepth else {
            throw TorrentInputError.invalidTorrent("nesting depth limit exceeded")
        }
        nodeCount += 1
        guard nodeCount <= TorrentInputParser.maxBencodeNodes else {
            throw TorrentInputError.invalidTorrent("structure exceeds safety limit")
        }
        guard cursor < data.endIndex else {
            throw TorrentInputError.invalidTorrent("unexpected end of data")
        }

        let start = cursor
        let value: BencodeValue
        switch data[cursor] {
        case UInt8(ascii: "i"):
            value = try decodeInt()
        case UInt8(ascii: "l"):
            value = try decodeList(depth: depth + 1)
        case UInt8(ascii: "d"):
            value = try decodeDict(depth: depth + 1, captureTopLevelInfo: depth == 0)
        case UInt8(ascii: "0") ... UInt8(ascii: "9"):
            value = try decodeBytes()
        default:
            throw TorrentInputError.invalidTorrent("unexpected token")
        }
        if captureInfoRange {
            infoValueRange = start..<cursor
        }
        return value
    }

    private mutating func decodeInt() throws -> BencodeValue {
        cursor = data.index(after: cursor) // skip 'i'
        let numStart = cursor
        while cursor < data.endIndex && data[cursor] != UInt8(ascii: "e") {
            cursor = data.index(after: cursor)
        }
        guard cursor < data.endIndex else {
            throw TorrentInputError.invalidTorrent("unterminated integer")
        }
        guard let str = String(bytes: data[numStart..<cursor], encoding: .ascii),
              let number = Int64(str) else {
            throw TorrentInputError.invalidTorrent("invalid integer")
        }
        cursor = data.index(after: cursor) // skip 'e'
        return .int(number)
    }

    private mutating func decodeBytes() throws -> BencodeValue {
        let lenStart = cursor
        while cursor < data.endIndex && data[cursor] != UInt8(ascii: ":") {
            let b = data[cursor]
            guard b >= UInt8(ascii: "0") && b <= UInt8(ascii: "9") else {
                throw TorrentInputError.invalidTorrent("invalid string length")
            }
            cursor = data.index(after: cursor)
        }
        guard cursor < data.endIndex,
              let lenStr = String(bytes: data[lenStart..<cursor], encoding: .ascii),
              let length = Int(lenStr),
              length >= 0 else {
            throw TorrentInputError.invalidTorrent("invalid byte string")
        }
        cursor = data.index(after: cursor) // skip ':'
        let remaining = data.distance(from: cursor, to: data.endIndex)
        guard length <= remaining else {
            throw TorrentInputError.invalidTorrent("truncated byte string")
        }
        let end = data.index(cursor, offsetBy: length)
        let slice = data[cursor..<end]
        cursor = end
        return .bytes(Data(slice))
    }

    private mutating func decodeList(depth: Int) throws -> BencodeValue {
        cursor = data.index(after: cursor) // skip 'l'
        var items: [BencodeValue] = []
        while cursor < data.endIndex && data[cursor] != UInt8(ascii: "e") {
            items.append(try decodeValue(depth: depth))
        }
        guard cursor < data.endIndex else {
            throw TorrentInputError.invalidTorrent("unterminated list")
        }
        cursor = data.index(after: cursor) // skip 'e'
        return .list(items)
    }

    private mutating func decodeDict(depth: Int, captureTopLevelInfo: Bool) throws -> BencodeValue {
        cursor = data.index(after: cursor) // skip 'd'
        var dict: [String: BencodeValue] = [:]
        while cursor < data.endIndex && data[cursor] != UInt8(ascii: "e") {
            guard case let .bytes(keyData) = try decodeBytes() else {
                throw TorrentInputError.invalidTorrent("dictionary key must be bytes")
            }
            let key = String(data: keyData, encoding: .utf8) ?? String(data: keyData, encoding: .isoLatin1) ?? ""
            let isInfo = captureTopLevelInfo && key == "info"
            let val = try decodeValue(depth: depth, captureInfoRange: isInfo)
            dict[key] = val
        }
        guard cursor < data.endIndex else {
            throw TorrentInputError.invalidTorrent("unterminated dictionary")
        }
        cursor = data.index(after: cursor) // skip 'e'
        return .dict(dict)
    }
}
