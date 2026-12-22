import Foundation
@testable import GluetunStackCore
import Testing

@Suite("Speed limits typed in MB/s")
struct SpeedLimitFieldTests {
    private let english = Locale(identifier: "en_US")
    private let german = Locale(identifier: "de_DE")

    @Test("An untouched field returns the exact limit it was loaded from")
    func roundTrip() {
        for bytes in [0, 1, 999, 1_024, 10_240, 256_000, 1_024_000, 5_242_880, 15_000_000, 2_147_483_647] {
            let field = SpeedLimitField(bytesPerSecond: bytes, locale: english)
            #expect(field.bytesPerSecond(locale: english) == bytes)
            #expect(field.text.isEmpty == (bytes == 0), "\(bytes) reads as \(field.text)")
        }
    }

    @Test("Text follows the locale and stays short", arguments: [
        (15_000_000, "15", "15"), (5_242_880, "5.24", "5,24"), (10_240, "0.01", "0,01"), (2_048, "0.002048", "0,002048"),
    ])
    func text(bytes: Int, inEnglish: String, inGerman: String) {
        #expect(SpeedLimitField.text(bytesPerSecond: bytes, locale: english) == inEnglish)
        #expect(SpeedLimitField.text(bytesPerSecond: bytes, locale: german) == inGerman)
    }

    @Test("Typed numbers become whole KiB, the unit qBittorrent stores")
    func parsing() {
        #expect(SpeedLimitField.parse("", locale: english) == 0)
        #expect(SpeedLimitField.parse(" 0 ", locale: english) == 0)
        #expect(SpeedLimitField.parse("5", locale: english) == 4_883 * 1_024)
        for locale in [english, german] {
            #expect(SpeedLimitField.parse("2.5", locale: locale) == 2_441 * 1_024)
            #expect(SpeedLimitField.parse("2,5", locale: locale) == 2_441 * 1_024)
        }
        #expect(SpeedLimitField.parse("1,500", locale: english) == 1_464_844 * 1_024)
        #expect(SpeedLimitField.parse("1,500", locale: german) == 1_465 * 1_024)
        #expect(SpeedLimitField.parse("0,125", locale: english) == 122 * 1_024)
        // Rounding a tiny limit down to 0 would remove it.
        #expect(SpeedLimitField.parse("0.0001", locale: english) == 1_024)
        #expect(SpeedLimitField.parse("99999999999", locale: english) == SpeedLimitField.maximumBytesPerSecond)
        for text in ["fast", "-1", "1.2.3", "5 MB", ".", "1e3"] {
            #expect(SpeedLimitField.parse(text, locale: english) == nil, "\(text)")
        }
    }

    @Test("Share ratios accept decimal points and commas in any locale and reject garbage")
    func ratioParsing() {
        for locale in [english, german] {
            #expect(RatioLimitField.parse("1,5", locale: locale) == 1.5)
            #expect(RatioLimitField.parse("1.5", locale: locale) == 1.5)
            #expect(RatioLimitField.parse("0,5", locale: locale) == 0.5)
            #expect(RatioLimitField.parse("0", locale: locale) == 0.0)
            #expect(RatioLimitField.parse("2,25", locale: locale) == 2.25)
        }
        #expect(RatioLimitField.format(1.5, locale: english) == "1.5")
        #expect(RatioLimitField.format(1.5, locale: german) == "1,5")
        for bad in ["", " ", "abc", "-1", "1.2.3", ".", ","] {
            #expect(RatioLimitField.parse(bad, locale: english) == nil, "\(bad)")
        }
    }
}
