# ProtonVPN non-EU/EEA/US country privacy ranking

This page explains why the stack uses its 13 default exit countries and how
every Proton location outside the EU/EEA and the US scores.

Read this if you care about the legal setting of your VPN exit or want to
change the default countries. Looking for how to change them? See
[Change exit countries](vpn-modes.md#change-exit-countries).

Generated on 2026-07-29 for this stack, and rescored on 2026-10-07 with the
intelligence-sharing adjustment described below.

## In short

- The 13 default exit countries are the highest-scoring Proton locations
  outside the EU/EEA and the United States, with the Five Eyes members left
  out.
- The score combines Freedom House ratings, EU data-protection adequacy and
  formal intelligence-sharing ties with the United States. The same rule
  applies to every country.
- It is a reproducible proxy, not legal advice, and it ignores speed. If your
  priorities differ, pick other countries with the
  [country picker](vpn-modes.md#the-picker).

## Scope

This list uses the exact country-filter names reported by this command inside
the Gluetun image:

```sh
format-servers -protonvpn
```

It retains locations that support both WireGuard and Proton port forwarding,
then excludes:

- the 27 European Union member states;
- the additional EEA states Iceland, Liechtenstein, and Norway;
- the United States and Puerto Rico.

The exclusions are the point of the list: it ranks exits *outside* both the
EU/EEA legal area and the United States. If you are not choosing between
exits on that basis, re-scope it before reusing the ranking.

The resulting set contains 94 locations. The
[Gluetun server-list guide](https://github.com/qdm12/gluetun-wiki/blob/main/setup/servers.md#list-of-vpn-servers),
[Proton server catalog](https://protonvpn.com/vpn-servers),
[EU membership summary](https://european-union.europa.eu/principles-countries-history/facts-and-figures-european-union_en),
and [EEA membership summary](https://www.efta.int/eea-relations-eu/eea-institutions-two-pillar-structure/eea-efta-states)
are the primary sources for this scope.

## Ranking method

There is no authoritative worldwide "VPN server privacy" index. The score below
is a reproducible proxy, not a legal opinion. Every step applies the same rule
to every country; there are no per-country adjustments.

1. Start with 70% of the
   [Freedom in the World 2026](https://freedomhouse.org/country/scores?sort=desc)
   score.
2. Add 30% of the
   [Freedom on the Net 2025](https://freedomhouse.org/sites/default/files/2025-12/Freedom_on_the_Net_2025_DigitalFinal.pdf)
   score. Where that report does not cover a country, its Freedom in the World
   score is substituted so missing coverage is not treated as zero.
3. Add five points when the European Commission recognizes the country's data
   protection as adequate, then cap at 100. Adequacy is only a
   legal-data-protection signal; it does not certify a VPN endpoint. See the
   [current adequacy decisions](https://commission.europa.eu/law/law-topic/data-protection/international-dimension-data-protection/adequacy-decisions_en).
4. Subtract points for formal signals-intelligence sharing with the United
   States, because traffic observed at an exit can reach US intelligence
   through that channel regardless of the exit country's domestic law:
   - **−10** for Five Eyes ("second party") members: Australia, Canada, New
     Zealand, and the United Kingdom. See the
     [New Zealand GCSB description](https://www.gcsb.govt.nz/about-us/annual-reports/annual-report-2024/view/3137).
   - **−5** for NSA "third party" partners named in the agency's FY2013
     *Foreign Partner Review*, as published from the Snowden documents and
     compiled by [Electrospaces](https://www.electrospaces.net/2014/09/nsas-foreign-partnerships.html).
     In scope: Algeria, Ethiopia, India, Israel, Japan, Jordan, Korea,
     Pakistan, Saudi Arabia, Singapore, Taiwan, Thailand, Tunisia, Turkey, and
     the United Arab Emirates.

   Membership is a documented relationship, not a measured level of
   cooperation, and the third-party list is a 2013 snapshot. It is used
   because it is the only public, source-documented list that treats every
   country by the same rule.
5. Round half up to a whole number.

Tiers are A (85–100), B (70–84), C (50–69), D (30–49), and E (0–29).
Small score differences should not be treated as meaningful precision.

The ranking does not measure latency, live server load, data-center ownership,
whether Proton uses Smart Routing for a location, or the laws that apply to
you. HTTPS still protects application payloads, and Proton remains a
[trust boundary](verification.md#trust-boundaries) whatever the exit country.

## Configured subset

The Compose configuration uses the 13 highest-scoring locations after also
excluding the Five Eyes members outright:

```text
Switzerland,Chile,Japan,Costa Rica,Mauritius,Argentina,Mongolia,Taiwan,Panama,South Africa,Korea,Brazil,Ghana
```

This is privacy-prioritized rather than latency-prioritized. All 13 have at
least one WireGuard, port-forward-capable entry in the Proton server catalog of
the pinned Gluetun image. Seven of them (Chile, Japan, Argentina, Taiwan, South
Africa, Korea, Brazil) also offer a Secure Core exit; the other six do not.

## Complete ranked list

`FIW` is Freedom in the World 2026. `FOTN` is Freedom on the Net 2025. A dash
means FOTN did not cover that location. Equal scores are ordered by the
unrounded score.

<details>
<summary>Full ranked list (94 locations)</summary>

| Rank | Gluetun country value | Score | Tier | FIW | FOTN | EC adequacy | Intelligence sharing |
| ---: | --- | ---: | :---: | ---: | ---: | :---: | :---: |
| 1 | Switzerland | 100 | A | 96 | — | Yes | — |
| 2 | Chile | 93 | A | 95 | 87 | No | — |
| 3 | Japan | 91 | A | 96 | 78 | Yes | Third party |
| 4 | New Zealand | 90 | A | 99 | — | Yes | Five Eyes |
| 5 | Costa Rica | 90 | A | 91 | 86 | No | — |
| 6 | Canada | 88 | A | 97 | 85 | Yes | Five Eyes |
| 7 | Mauritius | 87 | A | 87 | — | No | — |
| 8 | Argentina | 86 | A | 85 | 71 | Yes | — |
| 9 | Mongolia | 84 | B | 84 | — | No | — |
| 10 | Taiwan | 84 | B | 93 | 79 | No | Third party |
| 11 | United Kingdom | 82 | B | 92 | 76 | Yes | Five Eyes |
| 12 | Panama | 82 | B | 82 | — | No | — |
| 13 | South Africa | 79 | B | 81 | 73 | No | — |
| 14 | Australia | 78 | B | 94 | 75 | No | Five Eyes |
| 15 | Korea | 78 | B | 83 | 65 | Yes | Third party |
| 16 | Brazil | 76 | B | 73 | 65 | Yes | — |
| 17 | Ghana | 75 | B | 80 | 64 | No | — |
| 18 | Israel | 73 | B | 73 | — | Yes | Third party |
| 19 | Senegal | 70 | B | 70 | — | No | — |
| 20 | Albania | 69 | C | 69 | — | No | — |
| 21 | Bhutan | 69 | C | 69 | — | No | — |
| 22 | Montenegro | 68 | C | 68 | — | No | — |
| 23 | Colombia | 68 | C | 69 | 64 | No | — |
| 24 | Dominican Republic | 67 | C | 67 | — | No | — |
| 25 | Peru | 66 | C | 66 | — | No | — |
| 26 | Ecuador | 64 | C | 64 | 63 | No | — |
| 27 | Moldova | 60 | C | 60 | — | No | — |
| 28 | Sri Lanka | 60 | C | 63 | 53 | No | — |
| 29 | Armenia | 59 | C | 54 | 72 | No | — |
| 30 | Nepal | 59 | C | 59 | — | No | — |
| 31 | Mexico | 59 | C | 58 | 61 | No | — |
| 32 | Philippines | 59 | C | 58 | 61 | No | — |
| 33 | Serbia | 57 | C | 53 | 67 | No | — |
| 34 | Georgia | 57 | C | 51 | 70 | No | — |
| 35 | Malaysia | 55 | C | 53 | 60 | No | — |
| 36 | Ukraine | 54 | C | 51 | 62 | No | — |
| 37 | Bosnia and Herzegovina | 54 | C | 54 | — | No | — |
| 38 | India | 54 | C | 62 | 51 | No | Third party |
| 39 | Indonesia | 54 | C | 56 | 48 | No | — |
| 40 | Kenya | 52 | C | 49 | 58 | No | — |
| 41 | Nigeria | 49 | D | 44 | 59 | No | — |
| 42 | Guatemala | 48 | D | 48 | — | No | — |
| 43 | Honduras | 47 | D | 47 | — | No | — |
| 44 | Cote d'Ivoire | 46 | D | 46 | — | No | — |
| 45 | Singapore | 45 | D | 48 | 53 | No | Third party |
| 46 | Bangladesh | 44 | D | 44 | 45 | No | — |
| 47 | Morocco | 42 | D | 37 | 54 | No | — |
| 48 | Tunisia | 42 | D | 42 | 59 | No | Third party |
| 49 | El Salvador | 42 | D | 42 | — | No | — |
| 50 | Mozambique | 42 | D | 42 | — | No | — |
| 51 | Comoros | 41 | D | 41 | — | No | — |
| 52 | Hong Kong | 41 | D | 41 | — | No | — |
| 53 | Mauritania | 38 | D | 38 | — | No | — |
| 54 | Angola | 38 | D | 28 | 60 | No | — |
| 55 | Togo | 37 | D | 37 | — | No | — |
| 56 | Iraq | 34 | D | 31 | 41 | No | — |
| 57 | Jordan | 33 | D | 34 | 47 | No | Third party |
| 58 | Kuwait | 30 | D | 30 | — | No | — |
| 59 | Thailand | 30 | D | 33 | 39 | No | Third party |
| 60 | Cambodia | 28 | E | 22 | 42 | No | — |
| 61 | Tanzania | 28 | E | 28 | — | No | — |
| 62 | Kazakhstan | 27 | E | 23 | 37 | No | — |
| 63 | Brunei Darussalam | 27 | E | 27 | — | No | — |
| 64 | Turkey | 27 | E | 32 | 31 | No | Third party |
| 65 | Algeria | 26 | E | 31 | — | No | Third party |
| 66 | Pakistan | 26 | E | 32 | 27 | No | Third party |
| 67 | Qatar | 25 | E | 25 | — | No | — |
| 68 | Rwanda | 25 | E | 21 | 34 | No | — |
| 69 | Oman | 24 | E | 24 | — | No | — |
| 70 | Egypt | 21 | E | 18 | 28 | No | — |
| 71 | Vietnam | 21 | E | 20 | 22 | No | — |
| 72 | Libya | 20 | E | 10 | 43 | No | — |
| 73 | Bahrain | 17 | E | 12 | 30 | No | — |
| 74 | Uzbekistan | 17 | E | 12 | 29 | No | — |
| 75 | Venezuela | 17 | E | 13 | 26 | No | — |
| 76 | Ethiopia | 17 | E | 18 | 30 | No | Third party |
| 77 | United Arab Emirates | 16 | E | 18 | 28 | No | Third party |
| 78 | Cameroon | 15 | E | 15 | — | No | — |
| 79 | Chad | 15 | E | 15 | — | No | — |
| 80 | Azerbaijan | 14 | E | 6 | 34 | No | — |
| 81 | Russian Federation | 14 | E | 12 | 17 | No | — |
| 82 | Lao People's Democratic Republic | 13 | E | 13 | — | No | — |
| 83 | Cuba | 13 | E | 9 | 21 | No | — |
| 84 | Belarus | 11 | E | 7 | 20 | No | — |
| 85 | Syrian Arab Republic | 10 | E | 10 | — | No | — |
| 86 | Yemen | 10 | E | 10 | — | No | — |
| 87 | Saudi Arabia | 9 | E | 9 | 25 | No | Third party |
| 88 | Sudan | 9 | E | 1 | 27 | No | — |
| 89 | Afghanistan | 8 | E | 8 | — | No | — |
| 90 | Somalia | 8 | E | 8 | — | No | — |
| 91 | Tajikistan | 5 | E | 5 | — | No | — |
| 92 | Eritrea | 3 | E | 3 | — | No | — |
| 93 | Turkmenistan | 1 | E | 1 | — | No | — |
| 94 | South Sudan | 0 | E | 0 | — | No | — |

</details>

## Updating this ranking

Freedom House publishes both reports once a year, and the adequacy decisions
and partner lists can change. To refresh the ranking:

1. Update the FIW, FOTN, EC adequacy and intelligence-sharing columns from the
   sources linked under [Ranking method](#ranking-method), and name any new
   report edition there.
2. Recompute every score with that method, rounding half up, and re-sort the
   table by the unrounded score.
3. After a Gluetun image update, re-check the scope against the image's
   `format-servers -protonvpn` output.
4. If the 13 highest-scoring locations outside the Five Eyes change, update the
   `SERVER_COUNTRIES` default in `compose.yaml` and the list under
   [Configured subset](#configured-subset) together. `tests/test_compose.py`
   checks that the default has 13 names and appears on this page.
5. Re-check which of the 13 offer a Secure Core exit, and update the dates at
   the top of this page.

Run the checks in [Contributing](../CONTRIBUTING.md#run-the-checks) before you
open a pull request. After the change, installs without a recorded selection
use the new defaults on their next start. Installs with a selection in `.env`
keep it, and `D` in the picker offers the new set.
