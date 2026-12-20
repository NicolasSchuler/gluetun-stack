import GluetunStackCore
import SwiftUI

/// Reusable searchable Proton VPN country picker shared by `MenuBarView` and
/// `DashboardView`'s clickable VPN Exit popover. Uses `LazyVStack`, O(1)
/// dictionary lookups, and leaf hover state so hovering never invalidates the list.
public struct QuickCountryPickerView: View {
    var controller: AppController
    @Binding var searchText: String
    public var maxListHeight: CGFloat
    public var onSelectDone: () -> Void
    public var onOpenVPNSettings: (() -> Void)?

    public init(
        controller: AppController,
        searchText: Binding<String>,
        maxListHeight: CGFloat = 244,
        onSelectDone: @escaping () -> Void,
        onOpenVPNSettings: (() -> Void)? = nil
    ) {
        self.controller = controller
        self._searchText = searchText
        self.maxListHeight = maxListHeight
        self.onSelectDone = onSelectDone
        self.onOpenVPNSettings = onOpenVPNSettings
    }

    public var body: some View {
        let catalog = controller.countryCatalog
        let allEntries = catalog?.countries ?? []
        let query = searchText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filteredEntries = query.isEmpty
            ? allEntries
            : allEntries.filter {
                $0.name.lowercased().contains(query)
                    || ($0.privacyTier?.lowercased().contains(query) ?? false)
            }
        let filteredByName = Dictionary(
            filteredEntries.map { ($0.name, $0) },
            uniquingKeysWith: { first, _ in first }
        )
        let offeredNames = Set(allEntries.map(\.name))
        let favoriteEntries = controller.favoriteCountries.compactMap { name -> CountryEntry? in
            if let found = filteredByName[name] {
                return found
            }
            if !allEntries.isEmpty || (!query.isEmpty && !name.lowercased().contains(query)) {
                return nil
            }
            return CountryEntry(name: name)
        }
        let favoriteSet = Set(controller.favoriteCountries)
        let recentEntries = controller.recentCountries
            .filter { !favoriteSet.contains($0) }
            .compactMap { name -> CountryEntry? in
                if let found = filteredByName[name] {
                    return found
                }
                if !allEntries.isEmpty || (!query.isEmpty && !name.lowercased().contains(query)) {
                    return nil
                }
                return CountryEntry(name: name)
            }
        let excludedNames = favoriteSet.union(recentEntries.map(\.name))
        let otherEntries = filteredEntries.filter { !excludedNames.contains($0.name) }
        let selectedList = controller.effectiveSelectedCountries
        let selectedSet = Set(selectedList)
        let defaults = catalog?.defaults ?? []
        let isDefaultsActive = !defaults.isEmpty && selectedSet == Set(defaults)
        let isSavedPoolActive = controller.hasDistinctSavedPool && selectedSet == Set(controller.savedCountryPool)
        let isRunning = controller.status.state.isActiveOrTransitioning

        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField("Filter countries…", text: $searchText)
                    .textFieldStyle(.plain)
                    .font(.caption)
                if !searchText.isEmpty {
                    Button {
                        searchText = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background(Color(nsColor: .textBackgroundColor))

            Divider()

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 2) {
                    if query.isEmpty && (!defaults.isEmpty || controller.hasDistinctSavedPool) {
                        sectionHeader("PRESETS")
                        if !defaults.isEmpty {
                            PresetPickerRowView(
                                symbol: "globe",
                                title: "Privacy Defaults (\(defaults.count))",
                                isSelected: isDefaultsActive
                            ) {
                                searchText = ""
                                onSelectDone()
                                Task {
                                    await controller.quickSelectCountries(
                                        defaults,
                                        label: "Privacy Defaults"
                                    )
                                }
                            }
                        }
                        if controller.hasDistinctSavedPool {
                            let pool = offeredNames.isEmpty
                                ? controller.savedCountryPool
                                : controller.savedCountryPool.filter { offeredNames.contains($0) }
                            if pool.count > 1 {
                                PresetPickerRowView(
                                    symbol: "line.3.horizontal",
                                    title: "Saved Pool (\(pool.count))",
                                    isSelected: isSavedPoolActive
                                ) {
                                    searchText = ""
                                    onSelectDone()
                                    Task {
                                        await controller.quickSelectCountries(
                                            pool,
                                            label: "Saved Pool"
                                        )
                                    }
                                }
                            }
                        }
                    }

                    if !favoriteEntries.isEmpty {
                        sectionHeader("FAVORITES")
                        ForEach(favoriteEntries) { entry in
                            countryRowView(entry, isPinned: selectedList == [entry.name], isRunning: isRunning)
                        }
                    }

                    if !recentEntries.isEmpty {
                        sectionHeader("RECENT")
                        ForEach(recentEntries) { entry in
                            countryRowView(entry, isPinned: selectedList == [entry.name], isRunning: isRunning)
                        }
                    }

                    if !otherEntries.isEmpty {
                        sectionHeader("ALL COMPATIBLE")
                        ForEach(otherEntries) { entry in
                            countryRowView(entry, isPinned: selectedList == [entry.name], isRunning: isRunning)
                        }
                    } else if catalog?.catalogAvailable == false && favoriteEntries.isEmpty && recentEntries.isEmpty {
                        Text("Start VPN once to load full Proton server list.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 8)
                    } else if favoriteEntries.isEmpty && recentEntries.isEmpty && !query.isEmpty {
                        Text("No matching countries")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 8)
                    }
                }
                .padding(.vertical, 5)
            }
            .frame(maxHeight: maxListHeight)

            if let onOpenVPNSettings {
                Divider()
                HStack {
                    Button("Customize Pool in Settings…") {
                        searchText = ""
                        onSelectDone()
                        onOpenVPNSettings()
                    }
                    .buttonStyle(.plain)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(Color.accentColor)
                    Spacer()
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color(nsColor: .separatorColor), lineWidth: 1)
        )
    }

    private func sectionHeader(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 10)
            .padding(.top, 6)
            .padding(.bottom, 2)
    }

    private func countryRowView(_ entry: CountryEntry, isPinned: Bool, isRunning: Bool) -> some View {
        CountryPickerRowView(
            entry: entry,
            isPinned: isPinned,
            isFavorite: controller.isFavoriteCountry(entry.name),
            flag: controller.countryFlagPrefix(for: entry.name),
            isRunning: isRunning,
            onToggleFavorite: { controller.toggleFavoriteCountry(entry.name) },
            onSelect: {
                searchText = ""
                onSelectDone()
                Task {
                    await controller.quickSelectCountries([entry.name], label: entry.name)
                }
            }
        )
    }
}

private struct PresetPickerRowView: View {
    let symbol: String
    let title: String
    let isSelected: Bool
    let action: () -> Void
    @State private var isHovered: Bool = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: symbol)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .frame(width: 14)
                Text(title)
                    .font(.caption.weight(isSelected ? .semibold : .regular))
                    .foregroundStyle(.primary)
                Spacer(minLength: 4)
                if isSelected {
                    Image(systemName: "checkmark")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(Color.accentColor)
                }
            }
            .contentShape(Rectangle())
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .background(
                RoundedRectangle(cornerRadius: 5, style: .continuous)
                    .fill(isHovered ? Color.primary.opacity(0.06) : Color.clear)
                    .padding(.horizontal, 4)
            )
        }
        .buttonStyle(.plain)
        .onHover { isHovered = $0 }
    }
}

private struct CountryPickerRowView: View {
    let entry: CountryEntry
    let isPinned: Bool
    let isFavorite: Bool
    let flag: String?
    let isRunning: Bool
    let onToggleFavorite: () -> Void
    let onSelect: () -> Void
    @State private var isHovered: Bool = false

    var body: some View {
        HStack(spacing: 6) {
            Button(action: onToggleFavorite) {
                Image(systemName: isFavorite ? "star.fill" : "star")
                    .font(.system(size: 11))
                    .foregroundStyle(isFavorite ? Color.yellow : .secondary)
                    .frame(width: 16, height: 18)
            }
            .buttonStyle(.plain)
            .help(isFavorite ? "Remove from Favorites" : "Pin to Favorites")

            Button(action: onSelect) {
                HStack(spacing: 5) {
                    if let flag {
                        Text(flag)
                            .font(.caption)
                    }
                    Text(entry.name)
                        .font(.caption.weight(isPinned ? .semibold : .regular))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                        .truncationMode(.tail)

                    Spacer(minLength: 2)

                    if isPinned {
                        Image(systemName: "checkmark")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(Color.accentColor)
                    }

                    if entry.isMixedRouting {
                        Text("Mixed")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(.orange)
                            .padding(.horizontal, 4)
                            .padding(.vertical, 1)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(Color.orange.opacity(0.14))
                            )
                    }

                    if let tier = entry.privacyTier {
                        let tierColor = privacyTierColor(tier)
                        Text(tier.uppercased())
                            .font(.system(size: 9, weight: .semibold).monospacedDigit())
                            .foregroundStyle(tierColor)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(tierColor.opacity(0.14))
                            )
                    }

                    if let count = entry.serverCount {
                        Text("\(count)")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(width: 24, alignment: .trailing)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help(
                isRunning
                    ? "Switch to \(entry.name) and reconnect"
                    : "Select \(entry.name) for next start"
            )
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 3.5)
        .background(
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(isHovered ? Color.primary.opacity(0.06) : Color.clear)
                .padding(.horizontal, 4)
        )
        .onHover { isHovered = $0 }
    }
}
