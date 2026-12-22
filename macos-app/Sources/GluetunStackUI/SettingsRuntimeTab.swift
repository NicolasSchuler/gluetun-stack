import GluetunStackCore
import SwiftUI

struct SettingsRuntimeTab: View {
    var controller: AppController
    @Bindable var model: SettingsViewModel

    private var stackIsRunning: Bool {
        controller.status.mayHaveRunningContainers
    }

    var body: some View {
        let savedProvider = controller.configSnapshot?.value(for: .podmanComposeProvider) ?? ""
        let providerChanged = model.podmanComposeProvider.trimmingCharacters(in: .whitespaces) != savedProvider
        let providerLocked = stackIsRunning
            && (controller.configSnapshot?.requiresStop(for: .podmanComposeProvider) ?? true)
        let isPodmanSaved = controller.status.runtime.engine == "podman"
            || controller.detectedRuntimes.contains(where: { $0.saved && $0.engine == "podman" })

        return Form {
            Section("Pinned Container Runtime") {
                if controller.detectedRuntimes.isEmpty {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("No local Docker or Podman runtimes detected.")
                                .font(.callout.weight(.medium))
                            Text("Start Docker Desktop, Colima, or a rootless Podman machine, then click Re-check.")
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                        }
                        Spacer()
                        Button("Open Docker Desktop") {
                            controller.openDockerDesktop()
                        }
                    }
                } else {
                    ForEach(controller.detectedRuntimes) { rt in
                        HStack(spacing: 10) {
                            // A machine, not a radio button: the row itself isn't clickable.
                            Image(systemName: rt.saved ? "shippingbox.fill" : "shippingbox")
                                .font(.title3)
                                .foregroundStyle(rt.saved ? Color.green : Color.secondary)
                                .frame(width: 24)
                                .accessibilityHidden(true)

                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text(rt.label)
                                        .font(.callout.weight(.medium))
                                    if rt.saved {
                                        Text("In Use")
                                            .font(.subheadline.weight(.semibold))
                                            .foregroundStyle(.primary)
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 1.5)
                                            .background(
                                                Capsule(style: .continuous)
                                                    .fill(Color.green.opacity(0.14))
                                            )
                                    }
                                }
                                Text(
                                    rt.running
                                        ? "Running · \(rt.engine): \(rt.name)"
                                        : "Stopped · \(rt.engine): \(rt.name)"
                                )
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                            }

                            Spacer()

                            if rt.saved {
                                EmptyView()
                            } else if rt.running {
                                Button("Switch") {
                                    model.runtimeSavedMessage = nil
                                    Task {
                                        if await controller.selectRuntime(rt) {
                                            model.runtimeSavedMessage = "Switched runtime to \(rt.label)."
                                        }
                                    }
                                }
                                .disabled(stackIsRunning || !controller.canMutateStack)
                            } else if rt.name == "desktop-linux" {
                                Button("Open Docker Desktop") {
                                    controller.openDockerDesktop()
                                }
                                .controlSize(.small)
                            }
                        }
                    }
                }

                HStack {
                    Button {
                        Task { await controller.detectRuntimes(force: true) }
                    } label: {
                        Label("Re-check Runtimes", systemImage: "arrow.clockwise")
                    }
                    .disabled(controller.busyOperation != nil)

                    Spacer()

                    if let msg = model.runtimeSavedMessage {
                        SettingsFeedbackLabel(msg)
                    }
                }
            }

            Section("Startup Behavior") {
                Toggle(
                    isOn: Binding(
                        get: { model.autoStartVm },
                        set: { newValue in
                            let previous = model.autoStartVm
                            model.autoStartVm = newValue
                            model.runtimeSavedMessage = nil
                            Task {
                                var update = StackConfigUpdate()
                                update.setOnOff(.autoStartVm, newValue)
                                if await controller.updateConfig(update) != nil {
                                    model.runtimeSavedMessage = newValue
                                        ? "Auto-Start VM enabled."
                                        : "Auto-Start VM disabled."
                                } else {
                                    model.autoStartVm = previous
                                }
                            }
                        }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Start the Container VM When Needed")
                        Text("Start VPN wakes the pinned Colima, Docker Desktop or rootless Podman machine if it’s stopped. It never switches runtimes or changes global defaults.")
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                    }
                }
                .disabled(!controller.canMutateStack)
            }

            Section("Container Images") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Updates Gluetun, qBittorrent, and proxy images through the pinned runtime. Running stacks restart with live verification and automatic rollback on failure.")
                        .font(.subheadline)
                        .foregroundStyle(Color.supportingText)

                    HStack(spacing: 8) {
                        if controller.busyOperation == .upgradingImages {
                            ProgressView()
                                .controlSize(.small)
                            Text("Updating images & verifying…")
                                .font(.subheadline)
                                .foregroundStyle(Color.supportingText)
                        }
                        Spacer()
                        if stackIsRunning {
                            Button("Pull Only") {
                                runImageUpgrade(pullOnly: true)
                            }
                            .disabled(
                                !controller.canMutateStack
                                    || !controller.status.configured.runtimeSaved
                                    || controller.status.runtime.available == false
                            )
                            .help("Download newer container images without restarting the running VPN.")
                            Button("Update & Restart") {
                                model.showUpgradeRestartConfirmation = true
                            }
                            .buttonStyle(.borderedProminent)
                            .disabled(
                                !controller.canMutateStack
                                    || !controller.status.configured.runtimeSaved
                                    || controller.status.runtime.available == false
                            )
                            .help("Download newer images, restart the stack, and verify the tunnel (rolls back on failure).")
                        } else {
                            Button("Update Images") {
                                runImageUpgrade(pullOnly: false)
                            }
                            .disabled(
                                !controller.canMutateStack
                                    || !controller.status.configured.runtimeSaved
                                    || controller.status.runtime.available == false
                            )
                            .help("Pull the latest container images for the next VPN start.")
                        }
                    }

                    if let msg = model.imageUpgradeMessage {
                        SettingsFeedbackLabel(
                            msg,
                            kind: msg.contains("rolled back") || msg.contains("failed") ? .warning : .success
                        )
                    }

                    if let res = model.lastImageUpgradeResult {
                        VStack(alignment: .leading, spacing: 3) {
                            ForEach(res.images, id: \.image) { img in
                                let shortName = img.image.components(separatedBy: "/").last ?? img.image
                                if img.changed {
                                    Text(
                                        "\(shortName): \(shortDigest(img.beforeDigest ?? img.beforeId)) → \(shortDigest(img.afterDigest ?? img.afterId))"
                                    )
                                    .font(.subheadline.monospaced())
                                    .foregroundStyle(.primary)
                                    .textSelection(.enabled)
                                    .fixedSize(horizontal: false, vertical: true)
                                } else {
                                    Text("\(shortName): unchanged (\(shortDigest(img.afterDigest ?? img.afterId)))")
                                        .font(.subheadline.monospaced())
                                        .foregroundStyle(Color.supportingText)
                                        .textSelection(.enabled)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                            }
                            if let hint = res.failure?.hint, !hint.isEmpty {
                                SettingsFeedbackLabel(hint, kind: .warning)
                            }
                        }
                        .padding(.top, 2)
                    }
                }
                .confirmationDialog(
                    "Update Container Images & Restart VPN?",
                    isPresented: $model.showUpgradeRestartConfirmation,
                    titleVisibility: .visible
                ) {
                    Button("Update & Restart") {
                        runImageUpgrade(pullOnly: false)
                    }
                    Button("Cancel", role: .cancel) {}
                } message: {
                    Text(
                        controller.status.profile == .full && controller.status.trackerMode == .privateTrackers
                            ? "If newer images are pulled, active transfers and shared proxy connections will briefly stop while the stack restarts and re-verifies. Previous images and qBittorrent config are restored automatically if verification fails.\n\nPrivate tracker reminder: some trackers take days or weeks to whitelist a newly released qBittorrent version."
                            : "If newer images are pulled, active transfers and shared proxy connections will briefly stop while the stack restarts and re-verifies. Previous images and qBittorrent config are restored automatically if verification fails."
                    )
                }
            }

            if isPodmanSaved || !savedProvider.isEmpty {
                Section("Podman Compose Provider") {
                    VStack(alignment: .leading, spacing: 6) {
                        LabeledContent("Compose Binary") {
                            HStack(spacing: 8) {
                                TextField(
                                    "",
                                    text: $model.podmanComposeProvider,
                                    prompt: Text("Auto-detect (leave blank)")
                                )
                                .labelsHidden()
                                .textFieldStyle(.roundedBorder)
                                .multilineTextAlignment(.leading)
                                .frame(width: 280)
                                .disabled(providerLocked || !controller.canMutateStack)
                                Button("Save") {
                                    model.runtimeSavedMessage = nil
                                    Task {
                                        let update = StackConfigUpdate([
                                            (
                                                .podmanComposeProvider,
                                                model.podmanComposeProvider.trimmingCharacters(in: .whitespaces)
                                            ),
                                        ])
                                        if await controller.updateConfig(update) != nil {
                                            model.runtimeSavedMessage = "Podman Compose provider updated."
                                        }
                                    }
                                }
                                .frame(width: 54)
                                .disabled(providerLocked || !controller.canMutateStack || !providerChanged)
                            }
                        }
                        Text("Optional absolute path to a Compose binary when using rootless Podman. Leave blank for auto-detection.")
                            .font(.subheadline)
                            .foregroundStyle(Color.supportingText)
                    }
                }
            }
        }
        .formStyle(.grouped)
    }

    private func runImageUpgrade(pullOnly: Bool) {
        model.imageUpgradeMessage = nil
        model.lastImageUpgradeResult = nil
        Task {
            if let res = await controller.upgradeImages(pullOnly: pullOnly) {
                model.lastImageUpgradeResult = res
                let changedCount = res.images.filter(\.changed).count
                let images = changedCount == 1 ? "image" : "images"
                switch res.status {
                case "upgraded":
                    model.imageUpgradeMessage = "Updated \(changedCount) \(images) and verified tunnel."
                case "pulled":
                    model.imageUpgradeMessage = res.wasRunning
                        ? "Pulled \(changedCount) updated \(images). Restart VPN to apply."
                        : "Pulled \(changedCount) updated \(images). Start VPN to apply."
                case "up_to_date":
                    model.imageUpgradeMessage = "All container images are already up to date."
                case "rolled_back":
                    model.imageUpgradeMessage = "Update rolled back to previous verified images."
                case "failed":
                    model.imageUpgradeMessage = "Image update failed."
                default:
                    model.imageUpgradeMessage = "Image update status: \(res.status)."
                }
            }
        }
    }

    private func shortDigest(_ raw: String?) -> String {
        guard let raw, !raw.isEmpty else { return "none" }
        let stripped = raw.hasPrefix("sha256:") ? String(raw.dropFirst(7)) : raw
        return String(stripped.prefix(12))
    }
}
