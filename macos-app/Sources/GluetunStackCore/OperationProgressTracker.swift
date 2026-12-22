import Foundation

public enum OperationStepState: Equatable, Sendable {
    case pending
    case active
    case completed
    case failed
}

public struct OperationStep: Identifiable, Equatable, Sendable {
    public let id: Int
    public let title: String
    public let state: OperationStepState

    public init(id: Int, title: String, state: OperationStepState) {
        self.id = id
        self.title = title
        self.state = state
    }
}

private struct StructuredProgressEvent: Decodable {
    let schemaVersion: Int?
    let stage: String
    let step: String
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case stage
        case step
        case detail
    }
}

/// Pure 4-step progress tracker preferring structured `PROGRESS_EVENT: {...}`
/// JSON events emitted by the backend when `GLUETUN_PROGRESS_EVENTS=1`, with
/// fallback matching for human log lines.
public struct OperationProgressTracker: Equatable, Sendable {
    public static let eventPrefix = "PROGRESS_EVENT:"

    public private(set) var operation: BusyOperation?
    public private(set) var startedAt: Date?
    public private(set) var steps: [OperationStep] = []
    public private(set) var activeStepIndex: Int = 0
    public private(set) var statusDetail: String = ""
    public private(set) var failureHint: String?
    public private(set) var failedStepIndex: Int?

    public init() {}

    public var isVisible: Bool {
        operation != nil && !steps.isEmpty
    }

    public static func isStructuredProgressEvent(_ rawLine: String) -> Bool {
        rawLine.trimmingCharacters(in: .whitespacesAndNewlines).hasPrefix(eventPrefix)
    }

    public mutating func begin(
        operation: BusyOperation,
        vpnMode: VpnModeOption,
        profile: StackProfile,
        now: Date = Date()
    ) {
        guard Self.supportsStepper(operation) else {
            reset()
            return
        }
        self.operation = operation
        self.startedAt = now
        self.failedStepIndex = nil
        self.failureHint = nil
        self.activeStepIndex = 0

        let step1Title: String
        switch operation {
        case .starting:
            step1Title = "Prepare / Wake VM"
        case .reconnecting:
            step1Title = "Stop & Reconfigure"
        case .upgradingImages:
            step1Title = "Pull Images & Stop"
        default:
            step1Title = "Prepare"
        }

        let step3Title: String
        if profile == .vpnOnly {
            step3Title = "Proxy Guard"
        } else if vpnMode == .portForwarding {
            step3Title = "Port Forwarding"
        } else {
            step3Title = "Tunnel Binding"
        }

        self.steps = [
            OperationStep(id: 0, title: step1Title, state: .active),
            OperationStep(id: 1, title: "WireGuard Tunnel", state: .pending),
            OperationStep(id: 2, title: step3Title, state: .pending),
            OperationStep(id: 3, title: "Leak Verification", state: .pending),
        ]
        self.statusDetail = operation.label
    }

    public mutating func consumeLine(_ rawLine: String) {
        guard operation != nil, steps.count == 4 else { return }
        let line = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !line.isEmpty else { return }

        if line.hasPrefix(Self.eventPrefix) {
            let jsonPayload = String(line.dropFirst(Self.eventPrefix.count))
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if let data = jsonPayload.data(using: .utf8),
               let event = try? JSONDecoder().decode(StructuredProgressEvent.self, from: data) {
                consumeStructuredEvent(event)
                return
            }
        }

        if line.contains("attempting automatic VM wake-up") {
            advance(to: 0, detail: "Waking container runtime VM…")
        } else if line.contains("Pulling latest container images") {
            advance(to: 0, detail: "Pulling latest container images…")
        } else if line.contains("Stopping running stack") {
            advance(to: 0, detail: "Stopping current containers cleanly…")
        } else if line.contains("Waiting for Gluetun to report healthy") {
            advance(to: 1, detail: "Establishing Proton WireGuard handshake…")
        } else if line.contains("PASS: Gluetun reports healthy") {
            advance(to: 2, detail: "WireGuard healthy; configuring \(steps[2].title.lowercased())…")
        } else if line.contains("Waiting for vpn-proxy to report healthy") {
            advance(to: 2, detail: "Starting isolated VPN proxy guard…")
        } else if line.contains("Waiting for qBittorrent to apply") {
            advance(to: 2, detail: "Binding qBittorrent listener to tun0…")
        } else if line.contains("PASS: reconciled qBittorrent forwarded port")
            || line.contains("PASS: qBittorrent is configured on tun0")
            || line.contains("PASS: vpn-proxy reports healthy") {
            advance(to: 3, detail: "Running live kill-switch & leak verification…")
        } else if line.contains("Running the live connection check") {
            advance(to: 3, detail: "Verifying exit IP, DNS-over-TLS, firewall & bindings…")
        } else if line.contains("PASS: stack started and passed the live connection check") {
            advance(to: 3, detail: "Handing off to continuous host safety monitor…")
        } else if line.contains("PASS: stack monitor is watching")
            || line.contains("PASS: reconnected")
            || line.contains("PASS: all running container images are already up to date") {
            completeAll(detail: "Verified and protected.")
        }
    }

    private mutating func consumeStructuredEvent(_ event: StructuredProgressEvent) {
        let detail = (event.detail?.isEmpty == false) ? event.detail! : statusDetail
        switch event.step {
        case "prepare", "pull", "stop", "wake_vm", "reconfigure":
            advance(to: 0, detail: detail)
        case "gluetun_health", "wireguard":
            advance(to: 1, detail: detail)
        case "proxy_health", "port_forward", "qbt_bind", "tunnel_binding":
            advance(to: 2, detail: detail)
        case "verify", "live_check", "monitor_handoff", "rollback":
            advance(to: 3, detail: detail)
        case "complete", "up_to_date":
            completeAll(detail: detail.isEmpty ? "Verified and protected." : detail)
        default:
            if !detail.isEmpty {
                statusDetail = detail
            }
        }
    }

    public mutating func markFailed(errorMessage: String? = nil) {
        guard operation != nil, steps.count == 4 else { return }
        let idx = min(max(activeStepIndex, 0), 3)
        failedStepIndex = idx
        steps[idx] = OperationStep(id: idx, title: steps[idx].title, state: .failed)
        failureHint = Self.hintForStage(idx, stepTitle: steps[idx].title, error: errorMessage)
        if let errorMessage, !errorMessage.isEmpty {
            statusDetail = errorMessage
        }
    }

    public mutating func completeAll(detail: String = "Verified.") {
        guard steps.count == 4 else { return }
        for idx in steps.indices {
            steps[idx] = OperationStep(id: idx, title: steps[idx].title, state: .completed)
        }
        activeStepIndex = 3
        failedStepIndex = nil
        failureHint = nil
        statusDetail = detail
    }

    public mutating func reset() {
        operation = nil
        startedAt = nil
        steps = []
        activeStepIndex = 0
        statusDetail = ""
        failureHint = nil
        failedStepIndex = nil
    }

    public static func supportsStepper(_ op: BusyOperation) -> Bool {
        switch op {
        case .starting, .reconnecting, .upgradingImages:
            return true
        default:
            return false
        }
    }

    private mutating func advance(to index: Int, detail: String) {
        guard index >= activeStepIndex, index < steps.count else {
            statusDetail = detail
            return
        }
        for i in 0..<index {
            steps[i] = OperationStep(id: i, title: steps[i].title, state: .completed)
        }
        steps[index] = OperationStep(id: index, title: steps[index].title, state: .active)
        activeStepIndex = index
        statusDetail = detail
    }

    private static func hintForStage(_ index: Int, stepTitle: String, error: String?) -> String {
        let lowerErr = (error ?? "").lowercased()
        if lowerErr.contains("leak") {
            return "Leak protection stopped the stack automatically. Review Activity Log before restarting."
        }
        switch index {
        case 0:
            return "Verify your container runtime VM is running and your downloads folder is mounted."
        case 1:
            return "WireGuard handshake failed or timed out — check your Proton private key, UDP 51820 reachability, or lower WireGuard MTU in Settings → VPN."
        case 2:
            if stepTitle == "Port Forwarding" {
                return "Port forwarding did not settle — ensure NAT-PMP is enabled in your Proton WireGuard configuration."
            }
            return "Check Activity Log for qBittorrent or proxy-guard startup diagnostics."
        default:
            return "Live verification failed — expand Activity Log (⌘L) to inspect DNS, firewall, or IP checks."
        }
    }
}
