# ProtonVPN non-EU/EEA/US country privacy ranking

Generated on 2026-07-29 for the Gluetun and qBittorrent Podman stack.

## Scope

This list uses the exact country-filter names reported by the installed
`docker.io/qmcgaw/gluetun:latest` image using:

```sh
format-servers -protonvpn
```

It retains locations that support both WireGuard and Proton port forwarding,
then excludes:

- the 27 European Union member states;
- the additional EEA states Iceland, Liechtenstein, and Norway;
- the United States and Puerto Rico.

The resulting set contains 94 locations. The
[Gluetun server-list guide](https://github.com/qdm12/gluetun-wiki/blob/main/setup/servers.md#list-of-vpn-servers),
[Proton server catalog](https://protonvpn.com/vpn-servers),
[EU membership summary](https://european-union.europa.eu/principles-countries-history/facts-and-figures-european-union_en),
and [EEA membership summary](https://www.efta.int/eea-relations-eu/eea-institutions-two-pillar-structure/eea-efta-states)
are the primary sources for this scope.

## Ranking method

There is no authoritative worldwide "VPN server privacy" index. The score below
is a reproducible proxy, not a legal opinion or guarantee:

1. Start with 70% of the
   [Freedom in the World 2026](https://freedomhouse.org/country/scores?sort=desc)
   score.
2. Add 30% of the
   [Freedom on the Net 2025](https://freedomhouse.org/sites/default/files/2025-12/Freedom_on_the_Net_2025_DigitalFinal.pdf)
   score. Where that report does not cover a country, its Freedom in the World
   score is substituted so missing coverage is not treated as zero.
3. Add five points when the European Commission currently recognizes adequate
   data protection, then cap at 100. Adequacy is only a legal-data-protection
   signal; it does not certify a VPN endpoint. See the
   [current adequacy decisions](https://commission.europa.eu/law/law-topic/data-protection/international-dimension-data-protection/adequacy-decisions_en).
4. Subtract five points for Australia, Canada, New Zealand, and the United
   Kingdom because they participate with the US in the Five Eyes intelligence
   partnership. This is a conservative preference adjustment, not a finding
   that their domestic privacy laws are inadequate. See the
   [New Zealand GCSB description](https://www.gcsb.govt.nz/about-us/annual-reports/annual-report-2024/view/3137).
5. Subtract 25 points from Japan and Israel as an explicit operator preference
   adjustment. This is not derived from the source indices and should not be
   interpreted as an objective reassessment of either country.

Tiers are A (85–100), B (70–84), C (50–69), D (30–49), and E (0–29).
Small score differences should not be treated as meaningful precision.

The ranking does not measure latency, live server load, data-center ownership,
whether Proton uses Smart Routing for a location, or the laws governing the
user. HTTPS still protects application payloads, and the VPN provider remains a
trust boundary regardless of exit country.

## Configured subset

The Compose configuration uses the 13 highest-scoring locations after also
excluding Five Eyes members and the operator-excluded Japan and Israel:

```text
Switzerland,Chile,Costa Rica,Taiwan,Mauritius,Argentina,Mongolia,Korea,Panama,South Africa,Brazil,Ghana,Senegal
```

This is privacy-prioritized rather than latency-prioritized. All 13 had at least
one WireGuard, port-forward-capable entry in the generated Gluetun catalog.

## Complete ranked list

`FIW` is Freedom in the World 2026. `FOTN` is Freedom on the Net 2025. A dash
means FOTN did not cover that location.

| Rank | Gluetun country value | Score | Tier | FIW | FOTN | EC adequacy | Five Eyes | Operator adjustment |
| ---: | --- | ---: | :---: | ---: | ---: | :---: | :---: | ---: |
| 1 | Switzerland | 100 | A | 96 | — | Yes | No | — |
| 2 | New Zealand | 99 | A | 99 | — | Yes | Yes | — |
| 3 | Canada | 93 | A | 97 | 85 | Yes | Yes | — |
| 4 | Chile | 93 | A | 95 | 87 | No | No | — |
| 5 | Costa Rica | 90 | A | 91 | 86 | No | No | — |
| 6 | Taiwan | 89 | A | 93 | 79 | No | No | — |
| 7 | Mauritius | 87 | A | 87 | — | No | No | — |
| 8 | United Kingdom | 87 | A | 92 | 76 | Yes | Yes | — |
| 9 | Argentina | 86 | A | 85 | 71 | Yes | No | — |
| 10 | Mongolia | 84 | B | 84 | — | No | No | — |
| 11 | Australia | 83 | B | 94 | 75 | No | Yes | — |
| 12 | Korea | 83 | B | 83 | 65 | Yes | No | — |
| 13 | Panama | 82 | B | 82 | — | No | No | — |
| 14 | South Africa | 79 | B | 81 | 73 | No | No | — |
| 15 | Brazil | 76 | B | 73 | 65 | Yes | No | — |
| 16 | Ghana | 75 | B | 80 | 64 | No | No | — |
| 17 | Japan | 71 | B | 96 | 78 | Yes | No | -25 |
| 18 | Senegal | 70 | B | 70 | — | No | No | — |
| 19 | Albania | 69 | C | 69 | — | No | No | — |
| 20 | Bhutan | 69 | C | 69 | — | No | No | — |
| 21 | Colombia | 68 | C | 69 | 64 | No | No | — |
| 22 | Montenegro | 68 | C | 68 | — | No | No | — |
| 23 | Dominican Republic | 67 | C | 67 | — | No | No | — |
| 24 | Peru | 66 | C | 66 | — | No | No | — |
| 25 | Ecuador | 64 | C | 64 | 63 | No | No | — |
| 26 | Moldova | 60 | C | 60 | — | No | No | — |
| 27 | Sri Lanka | 60 | C | 63 | 53 | No | No | — |
| 28 | Armenia | 59 | C | 54 | 72 | No | No | — |
| 29 | India | 59 | C | 62 | 51 | No | No | — |
| 30 | Mexico | 59 | C | 58 | 61 | No | No | — |
| 31 | Nepal | 59 | C | 59 | — | No | No | — |
| 32 | Philippines | 59 | C | 58 | 61 | No | No | — |
| 33 | Georgia | 57 | C | 51 | 70 | No | No | — |
| 34 | Serbia | 57 | C | 53 | 67 | No | No | — |
| 35 | Malaysia | 55 | C | 53 | 60 | No | No | — |
| 36 | Bosnia and Herzegovina | 54 | C | 54 | — | No | No | — |
| 37 | Indonesia | 54 | C | 56 | 48 | No | No | — |
| 38 | Ukraine | 54 | C | 51 | 62 | No | No | — |
| 39 | Israel | 53 | C | 73 | — | Yes | No | -25 |
| 40 | Kenya | 52 | C | 49 | 58 | No | No | — |
| 41 | Nigeria | 49 | D | 44 | 59 | No | No | — |
| 42 | Singapore | 49 | D | 48 | 53 | No | No | — |
| 43 | Guatemala | 48 | D | 48 | — | No | No | — |
| 44 | Honduras | 47 | D | 47 | — | No | No | — |
| 45 | Tunisia | 47 | D | 42 | 59 | No | No | — |
| 46 | Cote d'Ivoire | 46 | D | 46 | — | No | No | — |
| 47 | Bangladesh | 44 | D | 44 | 45 | No | No | — |
| 48 | El Salvador | 42 | D | 42 | — | No | No | — |
| 49 | Morocco | 42 | D | 37 | 54 | No | No | — |
| 50 | Mozambique | 42 | D | 42 | — | No | No | — |
| 51 | Comoros | 41 | D | 41 | — | No | No | — |
| 52 | Hong Kong | 41 | D | 41 | — | No | No | — |
| 53 | Angola | 38 | D | 28 | 60 | No | No | — |
| 54 | Jordan | 38 | D | 34 | 47 | No | No | — |
| 55 | Mauritania | 38 | D | 38 | — | No | No | — |
| 56 | Togo | 37 | D | 37 | — | No | No | — |
| 57 | Thailand | 35 | D | 33 | 39 | No | No | — |
| 58 | Iraq | 34 | D | 31 | 41 | No | No | — |
| 59 | Turkey | 32 | D | 32 | 31 | No | No | — |
| 60 | Algeria | 31 | D | 31 | — | No | No | — |
| 61 | Pakistan | 31 | D | 32 | 27 | No | No | — |
| 62 | Kuwait | 30 | D | 30 | — | No | No | — |
| 63 | Cambodia | 28 | E | 22 | 42 | No | No | — |
| 64 | Tanzania | 28 | E | 28 | — | No | No | — |
| 65 | Brunei Darussalam | 27 | E | 27 | — | No | No | — |
| 66 | Kazakhstan | 27 | E | 23 | 37 | No | No | — |
| 67 | Qatar | 25 | E | 25 | — | No | No | — |
| 68 | Rwanda | 25 | E | 21 | 34 | No | No | — |
| 69 | Oman | 24 | E | 24 | — | No | No | — |
| 70 | Ethiopia | 22 | E | 18 | 30 | No | No | — |
| 71 | Egypt | 21 | E | 18 | 28 | No | No | — |
| 72 | United Arab Emirates | 21 | E | 18 | 28 | No | No | — |
| 73 | Vietnam | 21 | E | 20 | 22 | No | No | — |
| 74 | Libya | 20 | E | 10 | 43 | No | No | — |
| 75 | Bahrain | 17 | E | 12 | 30 | No | No | — |
| 76 | Uzbekistan | 17 | E | 12 | 29 | No | No | — |
| 77 | Venezuela | 17 | E | 13 | 26 | No | No | — |
| 78 | Cameroon | 15 | E | 15 | — | No | No | — |
| 79 | Chad | 15 | E | 15 | — | No | No | — |
| 80 | Azerbaijan | 14 | E | 6 | 34 | No | No | — |
| 81 | Saudi Arabia | 14 | E | 9 | 25 | No | No | — |
| 82 | Cuba | 13 | E | 9 | 21 | No | No | — |
| 83 | Lao People's Democratic Republic | 13 | E | 13 | — | No | No | — |
| 84 | Russian Federation | 13 | E | 12 | 17 | No | No | — |
| 85 | Belarus | 11 | E | 7 | 20 | No | No | — |
| 86 | Syrian Arab Republic | 10 | E | 10 | — | No | No | — |
| 87 | Yemen | 10 | E | 10 | — | No | No | — |
| 88 | Sudan | 9 | E | 1 | 27 | No | No | — |
| 89 | Afghanistan | 8 | E | 8 | — | No | No | — |
| 90 | Somalia | 8 | E | 8 | — | No | No | — |
| 91 | Tajikistan | 5 | E | 5 | — | No | No | — |
| 92 | Eritrea | 3 | E | 3 | — | No | No | — |
| 93 | Turkmenistan | 1 | E | 1 | — | No | No | — |
| 94 | South Sudan | 0 | E | 0 | — | No | No | — |
