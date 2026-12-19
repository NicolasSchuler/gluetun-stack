import AppKit
import SwiftUI

public struct TranslocationAlertView: View {
    public let bundlePath: String
    public let onQuit: () -> Void

    public init(bundlePath: String, onQuit: @escaping () -> Void) {
        self.bundlePath = bundlePath
        self.onQuit = onQuit
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 14) {
                StatusIconBadge(
                    symbol: "folder.badge.questionmark",
                    tint: .orange,
                    size: 44
                )
                VStack(alignment: .leading, spacing: 3) {
                    Text("Move Gluetun Stack to Applications")
                        .font(.title3.weight(.semibold))
                    Text("macOS restricts apps opened directly from a disk image or Downloads folder.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            Text("Drag Gluetun Stack.app into your /Applications folder, eject the disk image, and open it from Applications so Login Items and background safety monitoring stay reliable across updates.")
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: 6) {
                Image(systemName: "folder")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text("Current path: \(bundlePath)")
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .lineLimit(2)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(Color(nsColor: .controlBackgroundColor))
            )

            HStack(spacing: 10) {
                Button {
                    NSWorkspace.shared.open(URL(fileURLWithPath: "/Applications"))
                } label: {
                    Label("Open Applications", systemImage: "folder")
                }
                Spacer()
                Button("Quit", action: onQuit)
                    .buttonStyle(.borderedProminent)
            }
        }
        .padding(24)
        .frame(width: 480)
    }
}
