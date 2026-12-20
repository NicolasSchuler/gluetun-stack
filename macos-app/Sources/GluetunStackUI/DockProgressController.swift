import AppKit
import Foundation
import GluetunStackCore

/// Lightweight AppKit Dock progress overlay view rendered inside `NSApp.dockTile`.
private final class DockProgressBadgeView: NSView {
    private let iconImageView = NSImageView()
    private let trackLayer = CALayer()
    private let fillLayer = CALayer()
    private var progressValue: Double = 0

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true

        iconImageView.frame = bounds
        iconImageView.imageScaling = .scaleProportionallyUpOrDown
        iconImageView.image = NSApp.applicationIconImage
        addSubview(iconImageView)

        trackLayer.backgroundColor = NSColor.black.withAlphaComponent(0.72).cgColor
        trackLayer.borderColor = NSColor.white.withAlphaComponent(0.35).cgColor
        trackLayer.borderWidth = 1.5
        trackLayer.cornerRadius = 7
        layer?.addSublayer(trackLayer)

        fillLayer.backgroundColor = NSColor.controlAccentColor.cgColor
        fillLayer.cornerRadius = 5
        trackLayer.addSublayer(fillLayer)
        layoutBars()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    func update(progress: Double) {
        progressValue = min(max(progress, 0), 1)
        layoutBars()
    }

    override func layout() {
        super.layout()
        iconImageView.frame = bounds
        layoutBars()
    }

    private func layoutBars() {
        let margin: CGFloat = 10
        let barHeight: CGFloat = 14
        let trackWidth = max(bounds.width - margin * 2, 20)
        trackLayer.frame = CGRect(x: margin, y: 12, width: trackWidth, height: barHeight)

        let inset: CGFloat = 2
        let innerMaxWidth = max(trackWidth - inset * 2, 0)
        let fillWidth = max(innerMaxWidth * CGFloat(progressValue), progressValue > 0 ? 6 : 0)
        fillLayer.frame = CGRect(
            x: inset,
            y: inset,
            width: min(fillWidth, innerMaxWidth),
            height: max(barHeight - inset * 2, 2)
        )
    }
}

/// Updates the macOS Dock icon with aggregate download progress while downloads
/// are active, throttling redraws to `>= 0.5%` deltas and clearing cleanly when idle.
@MainActor
public final class DockProgressController: DockProgressPresenting {
    private var badgeView: DockProgressBadgeView?
    private var lastRenderedProgress: Double?

    public init() {}

    public func update(progress: Double?, enabled: Bool) {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        guard enabled, let rawProgress = progress else {
            clear()
            return
        }
        let clamped = min(max(rawProgress, 0), 1)
        if let last = lastRenderedProgress, abs(clamped - last) < 0.005 {
            return
        }
        lastRenderedProgress = clamped

        let dockTile = NSApp.dockTile
        let view: DockProgressBadgeView
        if let existing = badgeView {
            view = existing
        } else {
            let size = dockTile.size.width > 0 ? dockTile.size : NSSize(width: 128, height: 128)
            let created = DockProgressBadgeView(frame: NSRect(origin: .zero, size: size))
            dockTile.contentView = created
            badgeView = created
            view = created
        }
        view.update(progress: clamped)
        dockTile.display()
    }

    public func clear() {
        guard badgeView != nil || lastRenderedProgress != nil else { return }
        lastRenderedProgress = nil
        badgeView = nil
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        NSApp.dockTile.contentView = nil
        NSApp.dockTile.display()
    }
}
