import GluetunStackCore
import SwiftUI

/// The "VPN & Stack" card. It reads the stack status and nothing that changes with
/// every transfer poll, so it is redrawn only when the stack changes.
struct DashboardDetailsSection: View {
    var controller: AppController
    @Bindable var viewModel: DashboardViewModel
    let openSettings: (SettingsTab?) -> Void

    private static let labelWidth: CGFloat = 58

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text("VPN & Stack")
                    .font(.headline)
                Spacer(minLength: 8)
                if controller.status.profile == .full && controller.status.trackerMode == .privateTrackers {
                    PrivateTrackersPill()
                }
            }
            .padding(.horizontal, 14)
            .padding(.top, 10)
            .padding(.bottom, 8)

            Divider()

            detailRow { vpnExitDetailCell } trailing: { vpnModeDetailCell }
            Divider()
            if controller.status.profile == .full {
                detailRow { portDetailCell } trailing: { monitorDetailCell }
                Divider()
                detailRow {
                    compactDetailCell(
                        symbol: "safari",
                        label: "Web UI",
                        value: "\(controller.status.webui.url) · \(controller.status.webui.username)",
                        monospacedDigits: true
                    )
                } trailing: {
                    runtimeDetailCell
                }
                Divider()
                compactDetailCell(
                    symbol: "folder",
                    label: "Downloads",
                    value: controller.status.config.downloadsPath.map {
                        ($0 as NSString).abbreviatingWithTildeInPath
                    } ?? "Not configured"
                )
            } else {
                detailRow { monitorDetailCell } trailing: { runtimeDetailCell }
                Divider()
                compactDetailCell(
                    symbol: "switch.2",
                    label: "Profile",
                    value: "VPN Only (qBittorrent off)"
                )
            }

            if controller.status.proxy.enabled {
                Divider()
                proxyDetailRow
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

    /// Two equal halves whatever they contain, so the column dividers line up.
    private func detailRow(
        @ViewBuilder _ leading: () -> some View,
        @ViewBuilder trailing: () -> some View
    ) -> some View {
        HStack(spacing: 0) {
            leading()
                .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
            Divider()
            trailing()
                .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private var proxyDetailRow: some View {
        let proxy = controller.status.proxy
        return VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                detailIcon("network")
                detailLabel("Proxy")
                let proxyDisplay = proxy.socks5Enabled
                    ? "\(proxy.urlRedacted) · \(proxy.socks5UrlRedacted)"
                    : "\(proxy.urlRedacted) · \(proxy.reachable ? "Reachable" : "Authenticated")"
                Text(proxyDisplay)
                .font(.callout.monospacedDigit())
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .lineLimit(1)
                .truncationMode(.middle)
                .help(proxyDisplay)
                Spacer(minLength: 0)
            }
            HStack(spacing: 12) {
                Button("Copy URL") {
                    Task {
                        if await controller.copyProxyURL() {
                            viewModel.flashProxyBadge("Proxy URL copied")
                        }
                    }
                }
                .help("Copy authenticated HTTP/HTTPS proxy URL")
                if proxy.socks5Enabled {
                    Button("Copy SOCKS5h URL") {
                        Task {
                            if await controller.copySocks5ProxyURL() {
                                viewModel.flashProxyBadge("SOCKS5h URL copied")
                            }
                        }
                    }
                    .help("Copy authenticated SOCKS5h proxy URL")
                }
                Button("Copy Shell Export") {
                    Task {
                        if await controller.copyProxyShellExport() {
                            viewModel.flashProxyBadge("Shell export copied")
                        }
                    }
                }
                .help("Copy HTTP_PROXY, HTTPS_PROXY, and ALL_PROXY shell exports")
                if let badge = viewModel.copiedProxyBadge {
                    Label {
                        Text(badge).foregroundStyle(Color.supportingText)
                    } icon: {
                        Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                    }
                    .transition(.opacity)
                }
                Spacer(minLength: 0)
                if let telemetry = proxy.telemetry {
                    Text(
                        "\(telemetry.activeConnections) active · "
                            + "↑ \(TorrentFormatters.formatBytes(telemetry.bytesSent)) "
                            + "↓ \(TorrentFormatters.formatBytes(telemetry.bytesReceived)) · "
                            + "\(telemetry.ssrfBlocked) blocked"
                    )
                    .font(.subheadline.monospacedDigit())
                    .foregroundStyle(Color.supportingText)
                    .lineLimit(1)
                    .help("Active proxy connections, bytes transferred, and blocked private-network/SSRF requests.")
                }
            }
            // Indent the actions under the value column: icon, gap, label, gap.
            .padding(.leading, 15 + 8 + Self.labelWidth + 8)
            .buttonStyle(.link)
            .font(.subheadline)
            .disabled(!proxy.credentialsConfigured)
            .animation(Motion.feedback, value: viewModel.copiedProxyBadge)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
    }

    private func detailIcon(_ symbol: String) -> some View {
        Image(systemName: symbol)
            .font(.system(size: 12))
            .foregroundStyle(.secondary)
            .frame(width: 15, alignment: .center)
            .accessibilityHidden(true)
    }

    private func detailLabel(_ text: String) -> some View {
        Text(text)
            .font(.subheadline)
            .foregroundStyle(.secondary)
            .lineLimit(1)
            .frame(width: Self.labelWidth, alignment: .leading)
    }

    private var vpnExitDetailCell: some View {
        let flag = controller.countryFlagPrefix(for: controller.status.vpn.country)
        return HStack(alignment: .center, spacing: 8) {
            detailIcon("globe")
            detailLabel("VPN Exit")
            Button {
                viewModel.showCountryPopover.toggle()
                if viewModel.showCountryPopover {
                    Task {
                        async let c1: Void = controller.refreshConfig()
                        async let c2: Void = controller.loadCountries(forMode: nil)
                        _ = await (c1, c2)
                    }
                }
            } label: {
                HStack(spacing: 4) {
                    if let flag {
                        Text(flag).font(.callout)
                    }
                    // Narrow windows drop the IP first and keep the place.
                    ViewThatFits(in: .horizontal) {
                        Text(vpnExitSummary)
                        Text(controller.status.vpn.locationLabel ?? vpnExitSummary)
                    }
                    .font(.callout.monospacedDigit())
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    Image(systemName: "chevron.down")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!controller.canMutateStack)
            .help("\(vpnExitSummary). Click to switch the VPN exit country.")
            .popover(isPresented: $viewModel.showCountryPopover, arrowEdge: .bottom) {
                QuickCountryPickerView(
                    controller: controller,
                    searchText: $viewModel.countryPopoverSearch,
                    maxListHeight: 280,
                    onSelectDone: { viewModel.showCountryPopover = false },
                    onOpenVPNSettings: {
                        viewModel.showCountryPopover = false
                        openSettings(.vpn)
                    }
                )
                .frame(width: 310)
                .padding(8)
            }
            Spacer(minLength: 4)
            if controller.status.vpn.exitIp != nil {
                Button {
                    if controller.copyExitIP() {
                        viewModel.copyExitIPTask?.cancel()
                        viewModel.copiedExitIP = true
                        viewModel.copyExitIPTask = Task { @MainActor in
                            try? await Task.sleep(nanoseconds: 2_000_000_000)
                            guard !Task.isCancelled else { return }
                            viewModel.copiedExitIP = false
                        }
                    }
                } label: {
                    if viewModel.copiedExitIP {
                        HStack(spacing: 3) {
                            Image(systemName: "checkmark.circle.fill")
                                .foregroundStyle(.green)
                            Text("Copied")
                                .foregroundStyle(Color.supportingText)
                        }
                        .font(.subheadline.weight(.medium))
                    } else {
                        Image(systemName: "doc.on.doc")
                            .font(.system(size: 12))
                            .foregroundStyle(.secondary)
                            .frame(width: 22, height: 22)
                            .contentShape(Rectangle())
                    }
                }
                .buttonStyle(.plain)
                .help("Copy Exit IP")
                .accessibilityLabel("Copy Exit IP")
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var vpnModeDetailCell: some View {
        HStack(alignment: .center, spacing: 8) {
            detailIcon("point.3.connected.trianglepath.dotted")
            detailLabel("Mode")
            Menu {
                ForEach(VpnModeOption.allCases) { option in
                    let isCurrent = controller.effectiveVpnMode == option
                    let isDisabled = (controller.status.profile == .vpnOnly && option == .portForwarding)
                    Button {
                        Task { await controller.quickSelectMode(option) }
                    } label: {
                        HStack {
                            if isCurrent { Image(systemName: "checkmark") }
                            Text(
                                isDisabled
                                    ? "\(option.menuBarShortTitle) (Full profile only)"
                                    : option.displayTitle
                            )
                        }
                    }
                    .disabled(isDisabled)
                }
            } label: {
                // Same text and chevron as the VPN Exit cell, so the two
                // switchable values read as one pair.
                HStack(spacing: 5) {
                    Text(vpnModeSummary)
                        .font(.callout)
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Image(systemName: "chevron.down")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                }
                .contentShape(Rectangle())
            }
            .menuStyle(.button)
            .buttonStyle(.plain)
            .menuIndicator(.hidden)
            .fixedSize()
            .disabled(!controller.canMutateStack)
            .help(
                controller.status.state.isActiveOrTransitioning
                    ? "Switch the VPN mode and reconnect"
                    : "Choose the VPN mode for the next start"
            )
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var portDetailCell: some View {
        HStack(alignment: .center, spacing: 8) {
            detailIcon("arrow.left.arrow.right")
            detailLabel("Port")
            Text(forwardedPortSummary)
                .font(.callout.monospacedDigit())
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .lineLimit(1)
                .help("The port Proton forwards to qBittorrent, so other peers can connect to you.")

            Spacer(minLength: 4)

            if controller.status.profile == .full && controller.status.state == .running {
                PortReachability(torrents: controller.torrents, vpnMode: controller.effectiveVpnMode)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var monitorDetailCell: some View {
        let monitor = controller.status.monitor
        let processID = monitor.pid.map { " Process ID \($0)." } ?? ""
        return compactDetailCell(
            symbol: "eye",
            label: "Monitor",
            value: monitorSummary,
            help: "Checks the tunnel from macOS and stops the stack if it leaks.\(processID)"
        )
    }

    private var runtimeDetailCell: some View {
        compactDetailCell(
            symbol: "shippingbox",
            label: "Runtime",
            value: controller.status.runtime.displayName
        )
    }

    private func compactDetailCell(
        symbol: String,
        label: String,
        value: String,
        monospacedDigits: Bool = false,
        help: String? = nil
    ) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            detailIcon(symbol)
            detailLabel(label)
            Text(value)
                .font(monospacedDigits ? .callout.monospacedDigit() : .callout)
                .foregroundStyle(.primary)
                .textSelection(.enabled)
                .lineLimit(1)
                .truncationMode(.middle)
                .help(help ?? value)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Summaries

    private var vpnExitSummary: String {
        let loc = controller.status.vpn.locationLabel
        let ip = controller.status.vpn.exitIp
        switch (loc, ip) {
        case let (l?, i?): return "\(i) · \(l)"
        case let (l?, nil): return l
        case let (nil, i?): return i
        case (nil, nil): return "Not connected"
        }
    }

    /// The mode in use, or the saved one while the stack is down.
    private var currentVpnMode: String? {
        controller.status.vpn.mode ?? controller.status.config.vpnMode
    }

    private var vpnModeSummary: String {
        currentVpnMode.map { VpnModeOption(rawValue: $0)?.menuBarShortTitle ?? $0 } ?? "Not set"
    }

    private var forwardedPortSummary: String {
        if let port = controller.status.vpn.forwardedPort {
            return "\(port)"
        }
        guard currentVpnMode == VpnModeOption.portForwarding.rawValue else {
            return "Not forwarded in this mode"
        }
        return controller.status.state.isActiveOrTransitioning
            ? "Waiting for Proton"
            : "Assigned when connected"
    }

    private var monitorSummary: String {
        guard controller.status.monitor.running else { return "Not running" }
        return controller.status.monitor.ready ? "Watching" : "Running first check…"
    }
}

/// Its own view because `transferInfo` changes with every poll.
private struct PortReachability: View {
    var torrents: TorrentManager
    let vpnMode: VpnModeOption

    var body: some View {
        if torrents.authState == .authenticated {
            ConnectionReachabilityPill(
                connectionStatus: torrents.transferInfo.connectionStatus,
                vpnMode: vpnMode
            )
        }
    }
}

/// Stands in for the transfers while the VPN-only profile keeps qBittorrent off.
struct DashboardVpnOnlySection: View {
    var controller: AppController
    let openSettings: (SettingsTab?) -> Void

    var body: some View {
        let proxyEnabled = controller.status.proxy.enabled
        return VStack(alignment: .leading, spacing: 8) {
            Text("VPN-Only Profile")
                .font(.headline)
            Text(
                proxyEnabled
                    ? "qBittorrent is off in this profile. Apps you point at the shared VPN proxy above send their traffic through the tunnel."
                    : "qBittorrent is off in this profile, and so is the shared VPN proxy. Turn on the proxy to send other apps through the tunnel, or switch to the Full profile for torrents."
            )
            .font(.callout)
            .foregroundStyle(Color.supportingText)
            .fixedSize(horizontal: false, vertical: true)
            Button(proxyEnabled ? "VPN Settings…" : "Set Up Proxy or Profile…") {
                openSettings(.vpn)
            }
            .padding(.top, 2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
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

/// The "Private Trackers" mode tag shown in the Dashboard and menu bar.
struct PrivateTrackersPill: View {
    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: "lock.fill")
                .font(.caption2.weight(.semibold))
                .foregroundStyle(Color.indigo)
            Text("Private Trackers")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.primary)
        }
        .padding(.horizontal, 7)
        .padding(.vertical, 2)
        .background(
            Capsule(style: .continuous)
                .fill(Color.indigo.opacity(0.14))
        )
        .fixedSize()
        .help("Private Trackers mode: DHT, PeX, and automatic public trackers are disabled.")
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Private Trackers mode active")
    }
}
