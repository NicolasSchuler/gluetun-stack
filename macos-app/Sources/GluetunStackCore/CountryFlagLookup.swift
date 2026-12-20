import Foundation

/// Converts Proton VPN / DB-IP country labels or 2-letter ISO codes into regional
/// indicator flag emojis without hardcoding a full 250-country table.
public enum CountryFlagLookup {
    private static let posixLocale = Locale(identifier: "en_US_POSIX")
    private static let cacheLock = NSLock()
    private static var nameCache: [String: String?] = [:]
    private static var isoCache: [String: String?] = [:]

    private static let explicitAliases: [String: String] = [
        "korea": "KR",
        "south korea": "KR",
        "republic of korea": "KR",
        "united states": "US",
        "usa": "US",
        "united kingdom": "GB",
        "uk": "GB",
        "czechia": "CZ",
        "czech republic": "CZ",
        "turkiye": "TR",
        "türkiye": "TR",
        "turkey": "TR",
        "moldova": "MD",
        "taiwan": "TW",
        "vietnam": "VN",
        "viet nam": "VN",
        "hong kong": "HK",
        "bosnia and herzegovina": "BA",
        "north macedonia": "MK",
        "ivory coast": "CI",
        "côte d'ivoire": "CI",
        "united arab emirates": "AE",
        "uae": "AE",
        "russia": "RU",
        "laos": "LA",
        "bolivia": "BO",
        "venezuela": "VE",
        "tanzania": "TZ",
        "brunei": "BN",
    ]

    private static let normalizedNameToCode: [String: String] = {
        let english = Locale(identifier: "en_US")
        var map: [String: String] = [:]
        for region in Locale.Region.isoRegions {
            let code = region.identifier.uppercased()
            guard code.count == 2, code.allSatisfy(\.isASCII), code.allSatisfy(\.isLetter) else {
                continue
            }
            if let localized = english.localizedString(forRegionCode: code) {
                map[normalize(localized)] = code
            }
        }
        for (alias, code) in explicitAliases {
            map[normalize(alias)] = code
        }
        return map
    }()

    public static func flag(forCountryName name: String?) -> String? {
        guard let name else { return nil }
        cacheLock.lock()
        if let cached = nameCache[name] {
            cacheLock.unlock()
            return cached
        }
        cacheLock.unlock()

        let resolved: String?
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            resolved = nil
        } else if trimmed.count == 2, trimmed.allSatisfy(\.isASCII), trimmed.allSatisfy(\.isLetter) {
            resolved = flag(forISOCode: trimmed)
        } else if let code = normalizedNameToCode[normalize(trimmed)] {
            resolved = flag(forISOCode: code)
        } else {
            resolved = nil
        }

        cacheLock.lock()
        if nameCache.count < 512 {
            nameCache[name] = resolved
        }
        cacheLock.unlock()
        return resolved
    }

    public static func flag(forISOCode rawCode: String?) -> String? {
        guard let rawCode else { return nil }
        cacheLock.lock()
        if let cached = isoCache[rawCode] {
            cacheLock.unlock()
            return cached
        }
        cacheLock.unlock()

        let code = rawCode.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        var resolved: String?
        if code.count == 2 {
            var scalars = String.UnicodeScalarView()
            var valid = true
            for scalar in code.unicodeScalars {
                guard scalar.value >= 0x41 && scalar.value <= 0x5A,
                      let regional = UnicodeScalar(0x1F1E6 + (scalar.value - 0x41)) else {
                    valid = false
                    break
                }
                scalars.append(regional)
            }
            if valid {
                resolved = String(scalars)
            }
        }

        cacheLock.lock()
        if isoCache.count < 512 {
            isoCache[rawCode] = resolved
        }
        cacheLock.unlock()
        return resolved
    }

    private static func normalize(_ raw: String) -> String {
        raw.folding(options: [.diacriticInsensitive, .caseInsensitive], locale: posixLocale)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
