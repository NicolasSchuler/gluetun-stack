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
            HStack(spacing: 12) {
                Image(systemName: "folder.badge.questionmark")
                    .font(.system(size: 28, weight: .semibold))
                    .foregroundStyle(.orange)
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

            Text("Current path: \(bundlePath)")
                .font(.caption.monospaced())
                .foregroundStyle(.secondary)
                .textSelection(.enabled)

            HStack {
                Spacer()
                Button("Quit", action: onQuit)
                    .buttonStyle(.borderedProminent)
            }
        }
        .padding(24)
        .frame(width: 480)
    }
}
