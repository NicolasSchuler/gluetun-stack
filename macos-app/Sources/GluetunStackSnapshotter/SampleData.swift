import Foundation
import GluetunStackCore

// Sample data for the snapshots and the documentation images. Everything here
// may be published: example addresses (RFC 5737), a made-up user, Linux ISOs,
// and only messages that the stack scripts really print.

func makeSampleConfigSnapshot(
    mode: String = "port-forwarding",
    trackerMode: String = "public"
) -> ConfigSnapshot {
    ConfigSnapshot(
        schemaVersion: 1,
        stateDir: "/Users/alex/.local/share/gluetun-stack",
        localTz: "Europe/Berlin",
        geoip: GeoIPStatus(exists: true, ageDays: 6, fresh: true),
        settings: [
            "DOWNLOADS_PATH": ConfigSettingEntry(value: "/Users/alex/Torrents", defaultValue: "", source: "env", requiresStop: true),
            "TZ": ConfigSettingEntry(value: "Europe/Berlin", defaultValue: "UTC", source: "env", requiresRestart: true),
            "VPN_MODE": ConfigSettingEntry(value: mode, defaultValue: "port-forwarding", source: "env", requiresRestart: true),
            "SERVER_COUNTRIES": ConfigSettingEntry(
                value: sampleDefaultCountries.joined(separator: ","),
                defaultValue: "",
                source: "env",
                requiresRestart: true
            ),
            "IP_CHECK_URL": ConfigSettingEntry(value: "https://api.ipify.org", defaultValue: "https://api.ipify.org"),
            "HOST_IP_CHECK_URL": ConfigSettingEntry(value: "", defaultValue: ""),
            "QBT_UNFORWARDED_PORT": ConfigSettingEntry(value: "6881", defaultValue: "6881", requiresRestart: true),
            "STARTUP_TIMEOUT_SECONDS": ConfigSettingEntry(value: "180", defaultValue: "180"),
            "LISTEN_RECHECK_SECONDS": ConfigSettingEntry(value: "2", defaultValue: "2"),
            "GEOIP_DB_MAX_AGE_DAYS": ConfigSettingEntry(value: "35", defaultValue: "35"),
            "MONITOR_TICK_SECONDS": ConfigSettingEntry(value: "20", defaultValue: "20", requiresRestart: true),
            "MONITOR_MIN_CHECK_INTERVAL_SECONDS": ConfigSettingEntry(value: "60", defaultValue: "60", requiresRestart: true),
            "MONITOR_BACKSTOP_SECONDS": ConfigSettingEntry(value: "86400", defaultValue: "86400", requiresRestart: true),
            "MONITOR_BACKSTOP_JITTER_SECONDS": ConfigSettingEntry(value: "1800", defaultValue: "1800", requiresRestart: true),
            "MONITOR_UNHEALTHY_GRACE_SECONDS": ConfigSettingEntry(value: "180", defaultValue: "180", requiresRestart: true),
            "MONITOR_MAX_CONSECUTIVE_UNKNOWN": ConfigSettingEntry(value: "4", defaultValue: "4", requiresRestart: true),
            "MONITOR_ALERT_COMMAND": ConfigSettingEntry(value: "", defaultValue: "", requiresRestart: true),
            "PODMAN_COMPOSE_PROVIDER": ConfigSettingEntry(value: "", defaultValue: "", requiresStop: true),
            "AUTO_START_VM": ConfigSettingEntry(value: "0", defaultValue: "0"),
            "SAFETY_ALERT_WEBHOOK_ENABLED": ConfigSettingEntry(value: "0", defaultValue: "0"),
            "TRACKER_MODE": ConfigSettingEntry(value: trackerMode, defaultValue: "public", requiresStop: true),
        ]
    )
}

/// Mirrors `lib/gluetun_stack/country_ranking.py`; tests/test_documentation.py fails on drift.
let sampleDefaultCountries = [
    "Switzerland", "Chile", "Japan", "Costa Rica", "Mauritius", "Argentina", "Mongolia",
    "Taiwan", "Panama", "South Africa", "Korea", "Brazil", "Ghana",
]
/// Documentation address (RFC 5737), never a real provider exit.
let sampleExitIP = "203.0.113.24"
let sampleForwardedPort = 47213

func makeSampleCountryCatalog(secureCore: Bool = false) -> CountryCatalogResponse {
    if secureCore {
        return CountryCatalogResponse(
            schemaVersion: 1,
            mode: "secure-core",
            catalogAvailable: true,
            catalogTimestamp: 1_765_900_000,
            selected: sampleDefaultCountries,
            incompatibleSelected: [
                "Costa Rica", "Ghana", "Mauritius", "Mongolia", "Panama", "Switzerland",
            ],
            defaults: [
                "Chile", "Japan", "Argentina", "Taiwan", "South Africa", "Korea", "Brazil",
            ],
            countries: [
                CountryEntry(name: "Chile", compatible: true, selected: true, recommended: true, serverCount: 5, privacyRank: 2, privacyScore: 93, privacyTier: "A"),
                CountryEntry(name: "Japan", compatible: true, selected: true, recommended: true, serverCount: 16, privacyRank: 3, privacyScore: 91, privacyTier: "A"),
                CountryEntry(name: "Argentina", compatible: true, selected: true, recommended: true, serverCount: 6, privacyRank: 8, privacyScore: 86, privacyTier: "A"),
                CountryEntry(name: "Taiwan", compatible: true, selected: true, recommended: true, serverCount: 8, privacyRank: 10, privacyScore: 84, privacyTier: "B"),
                CountryEntry(name: "South Africa", compatible: true, selected: true, recommended: true, serverCount: 4, privacyRank: 13, privacyScore: 79, privacyTier: "B"),
                CountryEntry(name: "Korea", compatible: true, selected: true, recommended: true, serverCount: 7, privacyRank: 15, privacyScore: 78, privacyTier: "B"),
                CountryEntry(name: "Brazil", compatible: true, selected: true, recommended: true, serverCount: 9, privacyRank: 16, privacyScore: 76, privacyTier: "B"),
                CountryEntry(name: "Canada", compatible: true, selected: false, recommended: false, serverCount: 12, privacyRank: 6, privacyScore: 88, privacyTier: "A"),
                CountryEntry(name: "Mexico", compatible: true, selected: false, recommended: false, serverCount: 7, privacyRank: 31, privacyScore: 59, privacyTier: "C"),
            ]
        )
    }
    return CountryCatalogResponse(
        schemaVersion: 1,
        mode: "port-forwarding",
        catalogAvailable: true,
        catalogTimestamp: 1_765_900_000,
        selected: sampleDefaultCountries,
        incompatibleSelected: [],
        defaults: sampleDefaultCountries,
        countries: [
            CountryEntry(name: "Switzerland", compatible: true, selected: true, recommended: true, serverCount: 42, privacyRank: 1, privacyScore: 100, privacyTier: "A"),
            CountryEntry(name: "Chile", compatible: true, selected: true, recommended: true, serverCount: 10, privacyRank: 2, privacyScore: 93, privacyTier: "A"),
            CountryEntry(name: "Japan", compatible: true, selected: true, recommended: true, serverCount: 38, privacyRank: 3, privacyScore: 91, privacyTier: "A"),
            CountryEntry(name: "Costa Rica", compatible: true, selected: true, recommended: true, serverCount: 6, privacyRank: 5, privacyScore: 90, privacyTier: "A"),
            CountryEntry(name: "Mauritius", compatible: true, selected: true, recommended: true, serverCount: 4, privacyRank: 7, privacyScore: 87, privacyTier: "A"),
            CountryEntry(name: "Argentina", compatible: true, selected: true, recommended: true, serverCount: 12, privacyRank: 8, privacyScore: 86, privacyTier: "A"),
            CountryEntry(name: "Mongolia", compatible: true, selected: true, recommended: true, serverCount: 3, privacyRank: 9, privacyScore: 84, privacyTier: "B"),
            CountryEntry(name: "Taiwan", compatible: true, selected: true, recommended: true, serverCount: 16, privacyRank: 10, privacyScore: 84, privacyTier: "B"),
            CountryEntry(name: "Panama", compatible: true, selected: true, recommended: true, serverCount: 5, privacyRank: 12, privacyScore: 82, privacyTier: "B"),
            CountryEntry(name: "South Africa", compatible: true, selected: true, recommended: true, serverCount: 11, privacyRank: 13, privacyScore: 79, privacyTier: "B"),
            CountryEntry(name: "Korea", compatible: true, selected: true, recommended: true, serverCount: 14, privacyRank: 15, privacyScore: 78, privacyTier: "B"),
            CountryEntry(name: "Brazil", compatible: true, selected: true, recommended: true, serverCount: 22, privacyRank: 16, privacyScore: 76, privacyTier: "B"),
            CountryEntry(name: "Ghana", compatible: true, selected: true, recommended: true, serverCount: 3, privacyRank: 17, privacyScore: 75, privacyTier: "B"),
            CountryEntry(name: "Canada", compatible: true, selected: false, recommended: false, serverCount: 61, privacyRank: 6, privacyScore: 88, privacyTier: "A"),
            CountryEntry(name: "Netherlands", compatible: true, selected: false, recommended: false, serverCount: 95, privacyRank: nil, privacyScore: nil, privacyTier: nil),
        ]
    )
}

/// Two days of history around a check that found a leak.
func sampleHistoryEntries(now: Date = Date()) -> [HistoryEntry] {
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime]
    let startOfToday = Calendar.current.startOfDay(for: now)
    func time(_ hoursFromMidnight: Double) -> String {
        formatter.string(from: startOfToday.addingTimeInterval(hoursFromMidnight * 3_600))
    }
    let checks = #"[["PASS","DNS is resolved inside the tunnel"],["PASS","the VPN exit differs from this Mac's address"]]"#
    let records = [
        #"{"time":"\#(time(-15))","event":"start","exit":0}"#,
        #"{"time":"\#(time(-14.99))","event":"monitor-start"}"#,
        #"{"time":"\#(time(-9))","event":"check","exit":2,"trigger":"the system woke from sleep","reason":"the exit address service didn't answer"}"#,
        #"{"time":"\#(time(-2))","event":"check","exit":3,"trigger":"the backstop check is due","reason":"the exit address belongs to this Mac's own connection","checks":\#(checks)}"#,
        #"{"time":"\#(time(-1.99))","event":"stop","exit":0,"by":"monitor"}"#,
        #"{"time":"\#(time(0.4))","event":"start","exit":0}"#,
        #"{"time":"\#(time(0.41))","event":"check","exit":0,"trigger":"startup","server":"CH#42","checks":\#(checks)}"#,
    ].joined(separator: ",")
    let json = #"{"schema_version":1,"records":[\#(records)]}"#
    let response = try? JSONDecoder().decode(HistoryResponse.self, from: Data(json.utf8))
    return HistoryEntry.entries(from: response?.records ?? [])
}

func sampleKillSwitchChecks(status: String) -> [KillSwitchTestCheck] {
    [
        KillSwitchTestCheck(id: "tunnel", status: "pass", message: "ordinary traffic leaves through the VPN tunnel"),
        KillSwitchTestCheck(
            id: "kill_switch", status: status,
            message: status == "pass"
                ? "every packet sent around the tunnel was refused"
                : "a packet sent around the tunnel left the container network"
        ),
    ]
}
