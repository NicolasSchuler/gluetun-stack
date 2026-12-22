import GluetunStackCore
import SwiftUI

public enum CountryFilterMode: String, CaseIterable, Identifiable, Sendable {
    case all = "All"
    case recommended = "Recommended"
    case selected = "Selected"

    public var id: String { rawValue }
}

public struct CountryPickerSection: View {
    var controller: AppController
    @Bindable var model: SettingsViewModel

    private var catalog: CountryCatalogResponse {
        controller.countryCatalog ?? CountryCatalogResponse(
            mode: model.selectedVpnMode.rawValue,
            catalogAvailable: false,
            selected: Array(model.selectedCountries).sorted(),
            incompatibleSelected: [],
            defaults: [],
            countries: []
        )
    }

    private var offeredNames: Set<String> {
        Set(catalog.countries.map(\.name))
    }

    private var incompatibleSelected: [String] {
        guard !offeredNames.isEmpty else { return [] }
        return model.selectedCountries.filter { !offeredNames.contains($0) }.sorted()
    }

    private var compatibleSelectedCount: Int {
        guard !offeredNames.isEmpty else { return model.selectedCountries.count }
        return model.selectedCountries.filter { offeredNames.contains($0) }.count
    }

    private var filteredCountries: [CountryEntry] {
        let query = model.countrySearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return catalog.countries.filter { entry in
            switch model.countryFilter {
            case .all:
                break
            case .recommended:
                if !entry.recommended { return false }
            case .selected:
                if !model.selectedCountries.contains(entry.name) { return false }
            }
            if !query.isEmpty {
                return entry.name.lowercased().contains(query)
                    || (entry.privacyTier?.lowercased().contains(query) ?? false)
                    || (entry.routing?.lowercased().contains(query) ?? false)
            }
            return true
        }
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                Text("Exit Countries")
                    .font(.callout.weight(.semibold))
                Spacer()
                Text("\(compatibleSelectedCount) compatible selected")
                    .font(.subheadline.monospacedDigit())
                    .foregroundStyle(Color.supportingText)
            }

            if !catalog.catalogAvailable {
                NoticeBanner(
                    symbol: "globe",
                    tint: StatusPalette.inProgress,
                    title: "Showing Built-In Privacy Defaults",
                    message: "Start the VPN once to download Proton’s live server catalog and browse all available countries with server counts."
                )
            }

            if compatibleSelectedCount == 0 {
                NoticeBanner(
                    symbol: "exclamationmark.octagon.fill",
                    tint: .red,
                    title: "No Compatible Countries Selected",
                    message: "Select at least one country supported by \(model.selectedVpnMode.title), or apply this mode’s privacy defaults.",
                    actionTitle: "Use Mode Defaults",
                    onAction: {
                        model.selectedCountries = Set(catalog.defaults)
                        model.vpnSavedMessage = nil
                    }
                )
            } else if !incompatibleSelected.isEmpty {
                let preview = incompatibleSelected.prefix(5).joined(separator: ", ")
                let overflow = incompatibleSelected.count > 5
                    ? " (+\(incompatibleSelected.count - 5) more)"
                    : ""
                let smartSet = Set(catalog.smartRoutingSelected ?? [])
                let smartCount = incompatibleSelected.filter { smartSet.contains($0) }.count
                let allSmartOnly = smartCount == incompatibleSelected.count && smartCount > 0
                let bannerTitle = allSmartOnly
                    ? "\(incompatibleSelected.count) Smart-Routing-Only Countries Selected"
                    : smartCount > 0
                        ? "\(incompatibleSelected.count) Selected Countries Excluded"
                        : "\(incompatibleSelected.count) Countries Unsupported in \(model.selectedVpnMode.shortTitle)"
                let bannerMessage = allSmartOnly
                    ? "Virtual-only locations with no physical in-country servers: \(preview)\(overflow)."
                    : smartCount > 0
                        ? "Smart-Routing-only or unsupported in \(model.selectedVpnMode.shortTitle): \(preview)\(overflow)."
                        : "Not offered for this mode: \(preview)\(overflow)."
                NoticeBanner(
                    symbol: "exclamationmark.triangle.fill",
                    tint: .orange,
                    title: bannerTitle,
                    message: bannerMessage,
                    actionTitle: smartCount > 0 ? "Keep Physical & Mixed" : "Keep Compatible",
                    onAction: {
                        model.selectedCountries = model.selectedCountries.intersection(offeredNames)
                        model.vpnSavedMessage = nil
                    }
                )
            }

            // Search + filter bar
            HStack(spacing: 8) {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(.secondary)
                        .font(.callout)
                    TextField("Filter countries…", text: $model.countrySearch)
                        .textFieldStyle(.plain)
                        .font(.callout)
                    if !model.countrySearch.isEmpty {
                        Button {
                            model.countrySearch = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                                .frame(width: 24, height: 24)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.borderless)
                        .help("Clear Filter")
                        .accessibilityLabel("Clear Filter")
                    }
                }
                // A fixed minimum height and trimmed padding keep the field the
                // same size whether or not the 24 pt clear button shows.
                .frame(minHeight: 24)
                .padding(.leading, 8)
                .padding(.trailing, 2)
                .padding(.vertical, 1)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color(nsColor: .textBackgroundColor))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
                )

                Picker("Filter", selection: $model.countryFilter) {
                    ForEach(CountryFilterMode.allCases) { mode in
                        Text(mode.rawValue).tag(mode)
                    }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .frame(width: 225)
            }

            // Quick preset buttons
            HStack(spacing: 8) {
                Button("Privacy Defaults (\(catalog.defaults.count))") {
                    model.selectedCountries = Set(catalog.defaults)
                    model.vpnSavedMessage = nil
                }
                .controlSize(.small)
                .disabled(catalog.defaults.isEmpty)
                .help(
                    catalog.defaults.isEmpty
                        ? "Start the VPN once to load mode defaults"
                        : "Select defaults: \(catalog.defaults.joined(separator: ", "))"
                )

                Button("Select All (\(catalog.countries.count))") {
                    model.selectedCountries = offeredNames
                    model.vpnSavedMessage = nil
                }
                .controlSize(.small)
                .disabled(catalog.countries.isEmpty)

                Button("Clear") {
                    model.selectedCountries = []
                    model.vpnSavedMessage = nil
                }
                .controlSize(.small)
                .disabled(model.selectedCountries.isEmpty)

                Spacer()

                Text("Mixed = physical + Smart Routing")
                    .font(.subheadline)
                    .foregroundStyle(Color.supportingText)
            }

            // Country list container
            VStack(spacing: 0) {
                if filteredCountries.isEmpty {
                    VStack(spacing: 6) {
                        Image(systemName: "magnifyingglass")
                            .font(.title3)
                            .foregroundStyle(.secondary)
                        Text("No matching countries")
                            .font(.callout)
                            .foregroundStyle(Color.supportingText)
                    }
                    .frame(maxWidth: .infinity, minHeight: 140)
                } else {
                    ScrollView {
                        LazyVStack(spacing: 0) {
                            ForEach(Array(filteredCountries.enumerated()), id: \.element.id) { idx, entry in
                                countryRow(entry)
                                if idx < filteredCountries.count - 1 {
                                    Divider().padding(.leading, 34)
                                }
                            }
                        }
                    }
                    .frame(height: 196)
                }
            }
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color(nsColor: .controlBackgroundColor))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
            )
        }
    }

    private func countryRow(_ entry: CountryEntry) -> some View {
        let isChecked = model.selectedCountries.contains(entry.name)
        return Button {
            if isChecked {
                model.selectedCountries.remove(entry.name)
            } else {
                model.selectedCountries.insert(entry.name)
            }
            model.vpnSavedMessage = nil
        } label: {
            HStack(spacing: 10) {
                Image(systemName: isChecked ? "checkmark.square.fill" : "square")
                    .font(.system(size: 15))
                    .foregroundStyle(isChecked ? Color.accentColor : .secondary)

                Text(entry.name)
                    .font(.callout.weight(isChecked ? .medium : .regular))
                    .foregroundStyle(.primary)
                    .lineLimit(1)

                if entry.recommended {
                    Text("Default")
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(Color.supportingText)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1.5)
                        .background(
                            Capsule(style: .continuous)
                                .fill(Color.secondary.opacity(0.14))
                        )
                        .help("Included in this VPN mode’s privacy-first default country pool.")
                }

                // Badge tints stay on the fills; their text stays primary for
                // contrast.
                if entry.isMixedRouting {
                    Text("Mixed")
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(.primary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1.5)
                        .background(
                            Capsule(style: .continuous)
                                .fill(Color.orange.opacity(0.14))
                        )
                        .help(
                            entry.smartRoutingVia.map {
                                "Includes both physical servers and Smart Routing servers hosted in \($0)."
                            } ?? "Includes both physical and Smart Routing servers."
                        )
                }

                Spacer(minLength: 8)

                if let tier = entry.privacyTier {
                    let tierColor = privacyTierColor(tier)
                    let scorePart = entry.privacyScore.map { " · \($0)" } ?? ""
                    Text("Tier \(tier)\(scorePart)")
                        .font(.caption2.weight(.semibold).monospacedDigit())
                        .foregroundStyle(.primary)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(
                            Capsule(style: .continuous)
                                .fill(tierColor.opacity(0.14))
                        )
                        .help(
                            "Privacy jurisdiction tier \(tier.uppercased())"
                                + (entry.privacyScore.map { " (score \($0))" } ?? "")
                        )
                }

                if let count = entry.serverCount {
                    Text("\(count) \(count == 1 ? "server" : "servers")")
                        .font(.subheadline.monospacedDigit())
                        .foregroundStyle(Color.supportingText)
                        .frame(width: 72, alignment: .trailing)
                }
            }
            .contentShape(Rectangle())
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(isChecked ? [.isSelected] : [])
    }
}


