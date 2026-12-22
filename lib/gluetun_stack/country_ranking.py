"""Privacy ranking metadata for non-EU/EEA/US Proton VPN WireGuard exits.

Mirrors docs/proton-country-privacy-ranking.md so packaged installs (which omit
docs/) can annotate live catalog countries with privacy tier, score, and
intelligence-sharing context without parsing markdown at runtime.
"""

from __future__ import annotations

from typing import NamedTuple


class CountryPrivacyInfo(NamedTuple):
    """One exit country's privacy rank, score, tier, EU adequacy, and intel alliance."""
    rank: int
    name: str
    score: int
    tier: str
    ec_adequacy: bool
    intelligence_sharing: str | None


DEFAULT_COUNTRIES: tuple[str, ...] = (
    "Switzerland",
    "Chile",
    "Japan",
    "Costa Rica",
    "Mauritius",
    "Argentina",
    "Mongolia",
    "Taiwan",
    "Panama",
    "South Africa",
    "Korea",
    "Brazil",
    "Ghana",
)

# Subset of the 13 default countries that offer a Secure Core exit.
SECURE_CORE_DEFAULT_COUNTRIES: tuple[str, ...] = (
    "Chile",
    "Japan",
    "Argentina",
    "Taiwan",
    "South Africa",
    "Korea",
    "Brazil",
)

RANKED_COUNTRIES: tuple[CountryPrivacyInfo, ...] = (
    CountryPrivacyInfo(1, "Switzerland", 100, "A", True, None),
    CountryPrivacyInfo(2, "Chile", 93, "A", False, None),
    CountryPrivacyInfo(3, "Japan", 91, "A", True, "Third party"),
    CountryPrivacyInfo(4, "New Zealand", 90, "A", True, "Five Eyes"),
    CountryPrivacyInfo(5, "Costa Rica", 90, "A", False, None),
    CountryPrivacyInfo(6, "Canada", 88, "A", True, "Five Eyes"),
    CountryPrivacyInfo(7, "Mauritius", 87, "A", False, None),
    CountryPrivacyInfo(8, "Argentina", 86, "A", True, None),
    CountryPrivacyInfo(9, "Mongolia", 84, "B", False, None),
    CountryPrivacyInfo(10, "Taiwan", 84, "B", False, "Third party"),
    CountryPrivacyInfo(11, "United Kingdom", 82, "B", True, "Five Eyes"),
    CountryPrivacyInfo(12, "Panama", 82, "B", False, None),
    CountryPrivacyInfo(13, "South Africa", 79, "B", False, None),
    CountryPrivacyInfo(14, "Australia", 78, "B", False, "Five Eyes"),
    CountryPrivacyInfo(15, "Korea", 78, "B", True, "Third party"),
    CountryPrivacyInfo(16, "Brazil", 76, "B", True, None),
    CountryPrivacyInfo(17, "Ghana", 75, "B", False, None),
    CountryPrivacyInfo(18, "Israel", 73, "B", True, "Third party"),
    CountryPrivacyInfo(19, "Senegal", 70, "B", False, None),
    CountryPrivacyInfo(20, "Albania", 69, "C", False, None),
    CountryPrivacyInfo(21, "Bhutan", 69, "C", False, None),
    CountryPrivacyInfo(22, "Montenegro", 68, "C", False, None),
    CountryPrivacyInfo(23, "Colombia", 68, "C", False, None),
    CountryPrivacyInfo(24, "Dominican Republic", 67, "C", False, None),
    CountryPrivacyInfo(25, "Peru", 66, "C", False, None),
    CountryPrivacyInfo(26, "Ecuador", 64, "C", False, None),
    CountryPrivacyInfo(27, "Moldova", 60, "C", False, None),
    CountryPrivacyInfo(28, "Sri Lanka", 60, "C", False, None),
    CountryPrivacyInfo(29, "Armenia", 59, "C", False, None),
    CountryPrivacyInfo(30, "Nepal", 59, "C", False, None),
    CountryPrivacyInfo(31, "Mexico", 59, "C", False, None),
    CountryPrivacyInfo(32, "Philippines", 59, "C", False, None),
    CountryPrivacyInfo(33, "Serbia", 57, "C", False, None),
    CountryPrivacyInfo(34, "Georgia", 57, "C", False, None),
    CountryPrivacyInfo(35, "Malaysia", 55, "C", False, None),
    CountryPrivacyInfo(36, "Ukraine", 54, "C", False, None),
    CountryPrivacyInfo(37, "Bosnia and Herzegovina", 54, "C", False, None),
    CountryPrivacyInfo(38, "India", 54, "C", False, "Third party"),
    CountryPrivacyInfo(39, "Indonesia", 54, "C", False, None),
    CountryPrivacyInfo(40, "Kenya", 52, "C", False, None),
    CountryPrivacyInfo(41, "Nigeria", 49, "D", False, None),
    CountryPrivacyInfo(42, "Guatemala", 48, "D", False, None),
    CountryPrivacyInfo(43, "Honduras", 47, "D", False, None),
    CountryPrivacyInfo(44, "Cote d'Ivoire", 46, "D", False, None),
    CountryPrivacyInfo(45, "Singapore", 45, "D", False, "Third party"),
    CountryPrivacyInfo(46, "Bangladesh", 44, "D", False, None),
    CountryPrivacyInfo(47, "Morocco", 42, "D", False, None),
    CountryPrivacyInfo(48, "Tunisia", 42, "D", False, "Third party"),
    CountryPrivacyInfo(49, "El Salvador", 42, "D", False, None),
    CountryPrivacyInfo(50, "Mozambique", 42, "D", False, None),
    CountryPrivacyInfo(51, "Comoros", 41, "D", False, None),
    CountryPrivacyInfo(52, "Hong Kong", 41, "D", False, None),
    CountryPrivacyInfo(53, "Mauritania", 38, "D", False, None),
    CountryPrivacyInfo(54, "Angola", 38, "D", False, None),
    CountryPrivacyInfo(55, "Togo", 37, "D", False, None),
    CountryPrivacyInfo(56, "Iraq", 34, "D", False, None),
    CountryPrivacyInfo(57, "Jordan", 33, "D", False, "Third party"),
    CountryPrivacyInfo(58, "Kuwait", 30, "D", False, None),
    CountryPrivacyInfo(59, "Thailand", 30, "D", False, "Third party"),
    CountryPrivacyInfo(60, "Cambodia", 28, "E", False, None),
    CountryPrivacyInfo(61, "Tanzania", 28, "E", False, None),
    CountryPrivacyInfo(62, "Kazakhstan", 27, "E", False, None),
    CountryPrivacyInfo(63, "Brunei Darussalam", 27, "E", False, None),
    CountryPrivacyInfo(64, "Turkey", 27, "E", False, "Third party"),
    CountryPrivacyInfo(65, "Algeria", 26, "E", False, "Third party"),
    CountryPrivacyInfo(66, "Pakistan", 26, "E", False, "Third party"),
    CountryPrivacyInfo(67, "Qatar", 25, "E", False, None),
    CountryPrivacyInfo(68, "Rwanda", 25, "E", False, None),
    CountryPrivacyInfo(69, "Oman", 24, "E", False, None),
    CountryPrivacyInfo(70, "Egypt", 21, "E", False, None),
    CountryPrivacyInfo(71, "Vietnam", 21, "E", False, None),
    CountryPrivacyInfo(72, "Libya", 20, "E", False, None),
    CountryPrivacyInfo(73, "Bahrain", 17, "E", False, None),
    CountryPrivacyInfo(74, "Uzbekistan", 17, "E", False, None),
    CountryPrivacyInfo(75, "Venezuela", 17, "E", False, None),
    CountryPrivacyInfo(76, "Ethiopia", 17, "E", False, "Third party"),
    CountryPrivacyInfo(77, "United Arab Emirates", 16, "E", False, "Third party"),
    CountryPrivacyInfo(78, "Cameroon", 15, "E", False, None),
    CountryPrivacyInfo(79, "Chad", 15, "E", False, None),
    CountryPrivacyInfo(80, "Azerbaijan", 14, "E", False, None),
    CountryPrivacyInfo(81, "Russian Federation", 14, "E", False, None),
    CountryPrivacyInfo(82, "Lao People's Democratic Republic", 13, "E", False, None),
    CountryPrivacyInfo(83, "Cuba", 13, "E", False, None),
    CountryPrivacyInfo(84, "Belarus", 11, "E", False, None),
    CountryPrivacyInfo(85, "Syrian Arab Republic", 10, "E", False, None),
    CountryPrivacyInfo(86, "Yemen", 10, "E", False, None),
    CountryPrivacyInfo(87, "Saudi Arabia", 9, "E", False, "Third party"),
    CountryPrivacyInfo(88, "Sudan", 9, "E", False, None),
    CountryPrivacyInfo(89, "Afghanistan", 8, "E", False, None),
    CountryPrivacyInfo(90, "Somalia", 8, "E", False, None),
    CountryPrivacyInfo(91, "Tajikistan", 5, "E", False, None),
    CountryPrivacyInfo(92, "Eritrea", 3, "E", False, None),
    CountryPrivacyInfo(93, "Turkmenistan", 1, "E", False, None),
    CountryPrivacyInfo(94, "South Sudan", 0, "E", False, None),
)

RANKING_BY_COUNTRY: dict[str, CountryPrivacyInfo] = {
    item.name: item for item in RANKED_COUNTRIES
}
DEFAULT_COUNTRY_SET: frozenset[str] = frozenset(DEFAULT_COUNTRIES)

# Proton VPN Smart Routing classification, using Gluetun's exact country labels.
# Source: https://protonvpn.com/support/how-smart-routing-works
#
# Smart-Routing-only countries have no physical servers inside the country; all
# connections are routed through servers physically hosted elsewhere.
SMART_ROUTING_ONLY_COUNTRIES: frozenset[str] = frozenset(
    {
        "Afghanistan",
        "Algeria",
        "Andorra",
        "Angola",
        "Armenia",
        "Azerbaijan",
        "Bahrain",
        "Bangladesh",
        "Belarus",
        "Bhutan",
        "Bolivia",
        "Brunei Darussalam",
        "Cambodia",
        "Cameroon",
        "Chad",
        "China",
        "Comoros",
        "Congo",
        "Costa Rica",
        "Cote d'Ivoire",
        "Cuba",
        "Democratic Republic of the Congo",
        "Dominican Republic",
        "Ecuador",
        "Egypt",
        "El Salvador",
        "Eritrea",
        "Ethiopia",
        "Gabon",
        "Georgia",
        "Ghana",
        "Greenland",
        "Guatemala",
        "Guinea",
        "Haiti",
        "Honduras",
        "India",
        "Iraq",
        "Jamaica",
        "Jordan",
        "Kazakhstan",
        "Kenya",
        "Kosovo",
        "Kuwait",
        "Kyrgyzstan",
        "Lao People's Democratic Republic",
        "Lebanon",
        "Libya",
        "Liechtenstein",
        "Macao",
        "Malta",
        "Mauritania",
        "Mauritius",
        "Monaco",
        "Mongolia",
        "Montenegro",
        "Morocco",
        "Mozambique",
        "Myanmar",
        "Nepal",
        "Nicaragua",
        "Oman",
        "Pakistan",
        "Panama",
        "Papua New Guinea",
        "Paraguay",
        "Philippines",
        "Puerto Rico",
        "Qatar",
        "Russian Federation",
        "Rwanda",
        "Saudi Arabia",
        "Senegal",
        "Somalia",
        "South Sudan",
        "Sri Lanka",
        "Sudan",
        "Syrian Arab Republic",
        "Tajikistan",
        "Tanzania",
        "Thailand",
        "Togo",
        "Tunisia",
        "Turkmenistan",
        "Uganda",
        "Uruguay",
        "Uzbekistan",
        "Venezuela",
        "Vietnam",
        "Yemen",
        "Zimbabwe",
    }
)

# Mixed countries have both physical servers inside the country and Smart
# Routing servers hosted elsewhere. Values record Proton's Smart Routing host
# locations so pickers can warn operators cleanly.
MIXED_ROUTING_COUNTRIES: dict[str, str] = {
    "Albania": "France (Marseille), United Kingdom (London)",
    "Argentina": "United States (Miami)",
    "Bosnia and Herzegovina": "Croatia (Zagreb)",
    "Brazil": "United States (Miami)",
    "Chile": "United States (Miami)",
    "Colombia": "United States (Miami)",
    "Cyprus": "France (Marseille)",
    "Greece": "Romania (Bucharest)",
    "Indonesia": "Singapore",
    "Korea": "Japan (Tokyo)",
    "Lithuania": "Poland (Warsaw)",
    "Luxembourg": "Belgium (Brussels)",
    "Malaysia": "Singapore",
    "Mexico": "United States (Miami)",
    "Moldova": "Romania (Bucharest)",
    "Nigeria": "Spain (Madrid)",
    "Palestine, State of": "France (Marseille)",
    "Peru": "United States (Miami)",
    "Slovenia": "Austria (Vienna)",
    "South Africa": "Singapore",
    "Taiwan": "Singapore",
    "Turkey": "Romania (Bucharest)",
    "Ukraine": "Romania (Bucharest)",
    "United Arab Emirates": "France (Marseille)",
}


def routing_info(country: str) -> tuple[str, str | None]:
    """Return (routing_type, smart_routing_via) for a Proton country label."""
    if country in SMART_ROUTING_ONLY_COUNTRIES:
        return "smart_routing", None
    if country in MIXED_ROUTING_COUNTRIES:
        return "mixed", MIXED_ROUTING_COUNTRIES[country]
    return "physical", None
