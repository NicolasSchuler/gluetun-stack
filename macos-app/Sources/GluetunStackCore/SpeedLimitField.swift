import Foundation

/// A speed limit as people type it, in decimal MB/s like every other speed the
/// app shows. qBittorrent's bytes per second stay at the boundary.
///
/// A limit set elsewhere may not have a short MB/s form, so the field remembers
/// the value it was loaded from and returns that exact number until the text
/// changes. Opening and saving a pane therefore never nudges a limit.
public struct SpeedLimitField: Equatable, Sendable {
    /// qBittorrent stores its global limits in whole KiB and reads them as a
    /// 32-bit number, so anything below 1 KiB/s would silently mean "unlimited".
    private static let kibibyte = 1_024
    static let maximumBytesPerSecond = Int(Int32.max) / kibibyte * kibibyte

    public var text: String
    private let loadedText: String
    private let loadedBytesPerSecond: Int

    public init(bytesPerSecond: Int = 0, locale: Locale = .autoupdatingCurrent) {
        let bytes = max(bytesPerSecond, 0)
        let text = Self.text(bytesPerSecond: bytes, locale: locale)
        self.text = text
        self.loadedText = text
        self.loadedBytesPerSecond = bytes
    }

    /// 0 means unlimited; `nil` means the text isn't a speed.
    public var bytesPerSecond: Int? {
        bytesPerSecond(locale: .autoupdatingCurrent)
    }

    public func bytesPerSecond(locale: Locale) -> Int? {
        text == loadedText ? loadedBytesPerSecond : Self.parse(text, locale: locale)
    }

    public var isValid: Bool { bytesPerSecond != nil }

    /// Two fields match when they would send the same limit.
    public static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.bytesPerSecond == rhs.bytesPerSecond && (lhs.isValid || lhs.text == rhs.text)
    }

    /// Up to two decimals, or as many as a very low limit needs to not read as 0.
    static func text(bytesPerSecond: Int, locale: Locale) -> String {
        guard bytesPerSecond > 0 else { return "" }
        let megabytes = Double(bytesPerSecond) / 1_000_000
        let digits = megabytes >= 0.01 ? 2 : 6
        return megabytes.formatted(
            .number.precision(.fractionLength(0...digits)).grouping(.never).locale(locale)
        )
    }

    /// Accepts a point or a comma as the decimal separator, whatever the locale. Only
    /// the locale's own grouping ("1,500" in English) is read as thousands.
    static func parse(_ text: String, locale: Locale) -> Int? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return 0 }
        guard trimmed.allSatisfy({ ("0"..."9").contains($0) || $0 == "." || $0 == "," }) else { return nil }

        let parts = trimmed.split(omittingEmptySubsequences: false) { $0 == "." || $0 == "," }
        guard parts.count <= 2 else { return nil }
        let separator = trimmed.first { $0 == "." || $0 == "," }.map(String.init)
        let isGrouping = parts.count == 2 && parts[1].count == 3 && parts[0].count <= 3
            && (Int(parts[0]) ?? 0) > 0
            && separator == locale.groupingSeparator && separator != locale.decimalSeparator
        let normalized = isGrouping ? parts.joined() : parts.joined(separator: ".")
        guard let megabytes = Double(normalized) else { return nil }
        guard megabytes > 0 else { return 0 }

        let kibibytes = (megabytes * 1_000_000 / Double(kibibyte)).rounded()
        guard kibibytes < Double(maximumBytesPerSecond / kibibyte) else { return maximumBytesPerSecond }
        return max(Int(kibibytes), 1) * kibibyte
    }
}

/// Share-ratio parsing and formatting that accepts both ASCII decimal points
/// and locale decimal commas (e.g. `1,5` and `1.5`), never falling back silently.
public enum RatioLimitField {
    /// Parses a non-negative share ratio, accepting `.` or `,` as the decimal
    /// separator regardless of locale. Returns `nil` when empty or invalid.
    public static func parse(_ text: String, locale: Locale = .autoupdatingCurrent) -> Double? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        guard trimmed.allSatisfy({ ("0"..."9").contains($0) || $0 == "." || $0 == "," }) else {
            return nil
        }
        let parts = trimmed.split(omittingEmptySubsequences: false) { $0 == "." || $0 == "," }
        guard parts.count <= 2 else { return nil }
        if parts.count == 2 && parts[0].isEmpty && parts[1].isEmpty { return nil }
        let separator = trimmed.first { $0 == "." || $0 == "," }.map(String.init)
        let isGrouping = parts.count == 2 && parts[1].count == 3 && parts[0].count <= 3
            && (Int(parts[0]) ?? 0) > 0
            && separator == locale.groupingSeparator && separator != locale.decimalSeparator
        let normalized = isGrouping ? parts.joined() : parts.joined(separator: ".")
        guard let value = Double(normalized), value.isFinite, value >= 0 else { return nil }
        return value
    }

    /// Formats a non-negative share ratio for display in the user's locale.
    public static func format(_ ratio: Double, locale: Locale = .autoupdatingCurrent) -> String {
        max(ratio, 0).formatted(
            .number.precision(.fractionLength(1...2)).grouping(.never).locale(locale)
        )
    }
}
