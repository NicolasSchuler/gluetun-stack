import GluetunStackCore
import SwiftUI

struct SettingsVpnTab: View {
    var controller: AppController
    @Bindable var model: SettingsViewModel

    private var stackIsRunning: Bool {
        controller.status.state.isActiveOrTransitioning
    }

    var body: some View {
        let snap = controller.configSnapshot
        let savedMode = snap?.value(for: .vpnMode, fallback: "port-forwarding")
            ?? controller.status.config.vpnMode ?? "port-forwarding"
        let savedCities = snap?.value(for: .serverCities)
            ?? controller.status.config.serverCities ?? ""
        let savedHostnames = snap?.value(for: .serverHostnames)
            ?? controller.status.config.serverHostnames ?? ""
        let savedMtu = snap?.value(for: .wireguardMtu)
            ?? controller.status.config.wireguardMtu ?? ""
        let savedCountries = Set(controller.countryCatalog?.selected ?? [])
        let offeredSet = Set((controller.countryCatalog?.countries ?? []).map(\.name))
        let compatibleSelected = offeredSet.isEmpty
            ? Array(model.selectedCountries).sorted()
            : model.selectedCountries.filter { offeredSet.contains($0) }.sorted()
        let isDirty = model.selectedVpnMode.rawValue != savedMode
            || model.selectedCountries != savedCountries
            || model.serverCities.trimmingCharacters(in: .whitespacesAndNewlines) != savedCities
            || model.serverHostnames.trimmingCharacters(in: .whitespacesAndNewlines) != savedHostnames
            || model.wireguardMtu.trimmingCharacters(in: .whitespacesAndNewlines) != savedMtu

        return VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("VPN Mode")
                            .font(.callout.weight(.semibold))

                        VpnModePickerList(selection: $model.selectedVpnMode) { option in
                            model.vpnSavedMessage = nil
                            Task {
                                await controller.loadCountries(forMode: option.rawValue)
                            }
                        }
                    }

                    CountryPickerSection(controller: controller, model: model)

                    Divider()

                    VStack(alignment: .leading, spacing: 10) {
                        Text("Optional City, Hostname & WireGuard MTU Tuning")
                            .font(.callout.weight(.semibold))

                        LabeledContent("Cities (comma-separated, optional)") {
                            HStack(spacing: 6) {
                                TextField(
                                    "",
                                    text: $model.serverCities,
                                    prompt: Text("All cities (e.g. Zurich, Tokyo)")
                                )
                                .labelsHidden()
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 260)
                                if !model.serverCities.isEmpty {
                                    Button("Clear") { model.serverCities = "" }
                                }
                            }
                        }

                        LabeledContent("Pinned Hostnames (optional)") {
                            HStack(spacing: 6) {
                                TextField(
                                    "",
                                    text: $model.serverHostnames,
                                    prompt: Text("All compatible servers (e.g. ch-01.protonvpn.net)")
                                )
                                .labelsHidden()
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 260)
                                if !model.serverHostnames.isEmpty {
                                    Button("Clear") { model.serverHostnames = "" }
                                }
                            }
                        }

                        LabeledContent("WireGuard MTU (1280–1420)") {
                            HStack(spacing: 6) {
                                TextField(
                                    "",
                                    text: $model.wireguardMtu,
                                    prompt: Text("Default (Gluetun)")
                                )
                                .labelsHidden()
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 120)
                                ForEach(["1420", "1380", "1320", "1280"], id: \.self) { preset in
                                    Button(preset) { model.wireguardMtu = preset }
                                        .buttonStyle(.bordered)
                                        .controlSize(.small)
                                }
                                if !model.wireguardMtu.isEmpty {
                                    Button("Default") { model.wireguardMtu = "" }
                                        .controlSize(.small)
                                }
                            }
                        }
                        Text("Lower MTU (e.g. 1320 or 1280) can fix stalled TLS handshakes over PPPoE, cellular hotspots, or hotel Wi-Fi. Verified against live tun0 on every check.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 14)
            }

            Divider()

            HStack(spacing: 10) {
                if let msg = model.vpnSavedMessage {
                    Text(msg)
                        .font(.caption)
                        .foregroundStyle(.green)
                } else if isDirty && stackIsRunning {
                    Text("Changes save now and apply after restarting VPN.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else if isDirty {
                    Text("Unsaved VPN changes.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    Text("VPN mode and country list match saved config.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer()

                if isDirty {
                    Button("Revert") {
                        model.syncFromController(controller, force: true)
                        model.vpnSavedMessage = nil
                    }
                }

                Button("Save VPN Settings") {
                    Task {
                        let csv = compatibleSelected.joined(separator: ",")
                        let citiesVal = model.serverCities.trimmingCharacters(in: .whitespacesAndNewlines)
                        let hostsVal = model.serverHostnames.trimmingCharacters(in: .whitespacesAndNewlines)
                        let mtuVal = model.wireguardMtu.trimmingCharacters(in: .whitespacesAndNewlines)
                        var update = StackConfigUpdate()
                        update.set(.vpnMode, model.selectedVpnMode.rawValue)
                        update.set(.serverCountries, csv)
                        update.set(.serverCities, citiesVal.isEmpty ? "none" : citiesVal)
                        update.set(.serverHostnames, hostsVal.isEmpty ? "none" : hostsVal)
                        update.set(.wireguardMtu, mtuVal.isEmpty ? "default" : mtuVal)
                        if let res = await controller.updateConfig(update) {
                            model.selectedCountries = Set(compatibleSelected)
                            if res.requiresRestart && stackIsRunning {
                                model.vpnSavedMessage = "Saved — restart VPN to apply."
                            } else {
                                model.vpnSavedMessage = "VPN settings saved."
                            }
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(
                    !controller.canMutateStack
                        || !isDirty
                        || compatibleSelected.isEmpty
                        || (controller.countryCatalog != nil
                            && controller.countryCatalog?.mode != model.selectedVpnMode.rawValue)
                )
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            .background(Color(nsColor: .windowBackgroundColor))
        }
    }
}
