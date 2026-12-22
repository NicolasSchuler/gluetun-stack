import GluetunStackCore
import SwiftUI

/// A new category or tag to create, and the transfers that get it.
struct LabelEditorRequest: Identifiable, Equatable {
    enum Kind: Equatable {
        case category
        case tag
    }

    let kind: Kind
    let hashes: [String]

    var id: String { "\(kind)" }
}

/// What the selected transfers have in common, for the inspector's two menus.
struct SharedTorrentLabels: Equatable {
    /// `nil` when the transfers are in different categories.
    let category: String?
    /// Tags that every transfer has.
    let commonTags: [String]
    let tagsDiffer: Bool

    init(items: [TorrentItem]) {
        let categories = Set(items.map(\.category))
        category = categories.count == 1 ? categories.first : nil
        let tagSets = items.map { Set($0.tagList) }
        let common = tagSets.dropFirst().reduce(tagSets.first ?? []) { $0.intersection($1) }
        commonTags = common.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        tagsDiffer = tagSets.contains { $0 != common }
    }

    var categoryTitle: String {
        guard let category else { return "Mixed" }
        return category.isEmpty ? "None" : TorrentInputParser.sanitizeDisplayName(category)
    }

    var tagsTitle: String {
        let names = commonTags.map(TorrentInputParser.sanitizeDisplayName).joined(separator: ", ")
        if tagsDiffer { return names.isEmpty ? "Mixed" : "\(names) + others" }
        return names.isEmpty ? "None" : names
    }
}

/// The entries of a Category menu, with a checkmark at the current one.
struct CategoryMenuItems: View {
    let categories: [TorrentCategory]
    let current: String?
    let onSet: (String) -> Void
    let onNew: () -> Void

    var body: some View {
        entry("None", isOn: current?.isEmpty == true, name: "")
        ForEach(categories) { category in
            if category.subfolder != nil {
                entry(category.displayName, isOn: current == category.name, name: category.name)
            } else {
                entry("\(category.displayName) (outside Downloads)", isOn: current == category.name, name: category.name)
                    .disabled(true)
            }
        }
        Divider()
        Button("New Category…", action: onNew)
    }

    private func entry(_ title: String, isOn: Bool, name: String) -> some View {
        Toggle(title, isOn: Binding(get: { isOn }, set: { _ in onSet(name) }))
    }
}

/// The entries of a Tags menu; each one switches a tag on or off.
struct TagMenuItems: View {
    let tags: [String]
    let current: [String]
    let onSet: (String, Bool) -> Void
    let onNew: () -> Void

    var body: some View {
        ForEach(tags, id: \.self) { tag in
            Toggle(
                TorrentInputParser.sanitizeDisplayName(tag),
                isOn: Binding(get: { current.contains(tag) }, set: { onSet(tag, $0) })
            )
        }
        if !tags.isEmpty {
            Divider()
        }
        Button("New Tag…", action: onNew)
    }
}

/// Category and tags of one or several transfers. Changes apply at once.
struct TorrentLabelsSection: View {
    var torrents: TorrentManager
    let items: [TorrentItem]

    @State private var editor: LabelEditorRequest?

    var body: some View {
        let shared = SharedTorrentLabels(items: items)
        let hashes = items.map(\.hash)
        VStack(alignment: .leading, spacing: 6) {
            Text("Category & Tags")
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            menuRow("Category", value: shared.categoryTitle) {
                CategoryMenuItems(
                    categories: torrents.labels.categories,
                    current: shared.category,
                    onSet: { name in Task { _ = await torrents.setCategory(hashes: hashes, name: name) } },
                    onNew: { editor = LabelEditorRequest(kind: .category, hashes: hashes) }
                )
            }
            menuRow("Tags", value: shared.tagsTitle) {
                TagMenuItems(
                    tags: torrents.labels.tags,
                    current: shared.commonTags,
                    onSet: { tag, enabled in
                        Task { _ = await torrents.setTag(tag, hashes: hashes, enabled: enabled) }
                    },
                    onNew: { editor = LabelEditorRequest(kind: .tag, hashes: hashes) }
                )
            }
        }
        .sheet(item: $editor) { request in
            LabelEditorSheet(torrents: torrents, request: request)
        }
    }

    private func menuRow<Items: View>(
        _ label: String, value: String, @ViewBuilder items: () -> Items
    ) -> some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.subheadline)
                .frame(width: 62, alignment: .leading)
                .accessibilityHidden(true)
            Menu(content: items) {
                Text(value)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            .controlSize(.small)
            .help(value)
            .accessibilityLabel(label)
            .accessibilityValue(value)
        }
    }
}

/// Names a new category or tag. Stays open with the reason when it can't be created.
struct LabelEditorSheet: View {
    var torrents: TorrentManager
    let request: LabelEditorRequest

    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var subfolder = ""
    @State private var failure: String?
    @State private var isSaving = false

    private var isCategory: Bool { request.kind == .category }

    private var nameProblem: String? {
        let result = isCategory
            ? TorrentInputParser.validateCategoryName(name)
            : TorrentInputParser.validateTag(name)
        if case let .failure(error) = result { return error.localizedDescription }
        return nil
    }

    private var folderProblem: String? {
        guard isCategory, case let .failure(error) = TorrentInputParser.validateSubfolder(subfolder) else {
            return nil
        }
        return error.localizedDescription
    }

    /// An empty name disables the button; it isn't a mistake to point out yet.
    private var visibleProblem: String? {
        failure ?? folderProblem ?? (name.isEmpty ? nil : nameProblem)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(isCategory ? "New Category" : "New Tag")
                .font(.headline)
            TextField("Name", text: $name, prompt: Text(isCategory ? "Linux ISOs" : "to watch"))
                .textFieldStyle(.roundedBorder)
            if isCategory {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Folder (optional)")
                        .font(.callout.weight(.medium))
                    HStack(spacing: 6) {
                        Text(AddTorrentSheetView.downloadsPrefix(hostPath: torrents.downloadsPath))
                            .foregroundStyle(Color.supportingText)
                            .lineLimit(1)
                            .truncationMode(.head)
                        TextField("Folder", text: $subfolder, prompt: Text("same folder"))
                            .textFieldStyle(.roundedBorder)
                    }
                    .font(.callout)
                    Text("Torrents you add to this category later go there. Files you already have stay where they are, unless qBittorrent manages their folder automatically.")
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if let visibleProblem {
                Label {
                    Text(visibleProblem)
                        .foregroundStyle(.primary)
                        .fixedSize(horizontal: false, vertical: true)
                } icon: {
                    Image(systemName: "exclamationmark.circle.fill")
                        .foregroundStyle(.red)
                }
                .font(.subheadline)
            }
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button("Create") { Task { await save() } }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
                    .disabled(isSaving || nameProblem != nil || folderProblem != nil)
            }
        }
        .padding(20)
        .frame(width: 380)
        .onChange(of: name) { failure = nil }
        .onChange(of: subfolder) { failure = nil }
    }

    private func save() async {
        isSaving = true
        defer { isSaving = false }
        let created = isCategory
            ? await torrents.createCategory(name: name, subfolder: subfolder, assignTo: request.hashes)
            : await torrents.setTag(name, hashes: request.hashes, enabled: true)
        if created {
            dismiss()
        } else {
            // Shown here; the banner behind the sheet would only repeat it.
            failure = torrents.errorMessage ?? "qBittorrent isn’t reachable right now."
            torrents.errorMessage = nil
        }
    }
}

/// Narrows the list to one category or tag. Hidden while qBittorrent has neither.
struct TransfersLabelFilterMenu: View {
    var torrents: TorrentManager

    private static let longestTitle = 18

    private var title: String {
        guard let filter = torrents.labelFilter else {
            return torrents.labels.categories.isEmpty ? "Tag: All" : "Category: All"
        }
        let name = filter.title.count > Self.longestTitle
            ? filter.title.prefix(Self.longestTitle - 1) + "…"
            : filter.title[...]
        switch filter {
        case .uncategorized: return "Category: None"
        case .category: return "Category: \(name)"
        case .tag: return "Tag: \(name)"
        }
    }

    var body: some View {
        let labels = torrents.labels
        if !labels.isEmpty || torrents.labelFilter != nil {
            Menu {
                Picker("Show", selection: Binding(
                    get: { torrents.labelFilter },
                    set: { torrents.setLabelFilter($0) }
                )) {
                    Text("All Transfers").tag(TorrentLabelFilter?.none)
                    if !labels.categories.isEmpty {
                        Section("Categories") {
                            ForEach(labels.categories) { category in
                                Text(category.displayName)
                                    .tag(Optional(TorrentLabelFilter.category(category.name)))
                            }
                            Text("No Category").tag(Optional(TorrentLabelFilter.uncategorized))
                        }
                    }
                    if !labels.tags.isEmpty {
                        Section("Tags") {
                            ForEach(labels.tags, id: \.self) { tag in
                                Text(TorrentInputParser.sanitizeDisplayName(tag))
                                    .tag(Optional(TorrentLabelFilter.tag(tag)))
                            }
                        }
                    }
                }
                .pickerStyle(.inline)
                .labelsHidden()
            } label: {
                Label(title, systemImage: torrents.labelFilter == nil ? "tag" : "tag.fill")
                    .font(.callout)
            }
            .menuStyle(.borderedButton)
            .controlSize(.small)
            .fixedSize()
            .help("Show only transfers with one category or tag")
        }
    }
}
