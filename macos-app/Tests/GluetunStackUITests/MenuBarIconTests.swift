import AppKit
import GluetunStackCore
import GluetunStackUI
import Testing

@Suite("GluetunStackUI Menu Bar Icons")
struct MenuBarIconTests {
    @Test("All six monochrome Tunnel Crab menu bar icons load as multi-scale pure template images")
    func bundledMonochromeMenuBarIconsLoadAtAllScales() throws {
        let expectedPixelSizes: Set<String> = ["18x18", "36x36", "54x54"]

        for icon in MenuBarIcon.allCases {
            let image = try #require(
                MenuBarIconLoader.loadBundledImage(for: icon, style: .monochrome),
                "Missing bundled monochrome PNG assets for \(icon.resourceName(for: .monochrome))"
            )
            #expect(image.isTemplate)
            #expect(image.size == MenuBarIconLoader.pointSize)

            let bitmapReps = image.representations.compactMap { $0 as? NSBitmapImageRep }
            let actualPixelSizes = Set(bitmapReps.map { "\($0.pixelsWide)x\($0.pixelsHigh)" })
            #expect(actualPixelSizes == expectedPixelSizes)

            for rep in bitmapReps {
                #expect(rep.size == MenuBarIconLoader.pointSize)
                var opaquePixels = 0
                for y in 0..<rep.pixelsHigh {
                    for x in 0..<rep.pixelsWide {
                        guard let color = rep.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB) else {
                            continue
                        }
                        if color.alphaComponent > 0.05 {
                            opaquePixels += 1
                            // Template glyphs should use pure black RGB with shape encoded in alpha.
                            #expect(color.redComponent < 0.02)
                            #expect(color.greenComponent < 0.02)
                            #expect(color.blueComponent < 0.02)
                        }
                    }
                }
                #expect(opaquePixels > 20, "Icon \(icon.resourceName) at \(rep.pixelsWide)px appears blank")
            }
        }
    }

    @Test("All six colorized Tunnel Crab menu bar icons load as non-template multi-scale images with semantic color accents")
    func bundledColorizedMenuBarIconsLoadAtAllScales() throws {
        let expectedPixelSizes: Set<String> = ["18x18", "36x36", "54x54"]
        let chromaticIcons: Set<MenuBarIcon> = [
            .connected, .transitioning, .warning, .leak, .unknown,
        ]

        for icon in MenuBarIcon.allCases {
            let image = try #require(
                MenuBarIconLoader.loadBundledImage(for: icon, style: .colorized),
                "Missing bundled colorized PNG assets for \(icon.resourceName(for: .colorized))"
            )
            #expect(!image.isTemplate)
            #expect(image.size == MenuBarIconLoader.pointSize)

            let bitmapReps = image.representations.compactMap { $0 as? NSBitmapImageRep }
            let actualPixelSizes = Set(bitmapReps.map { "\($0.pixelsWide)x\($0.pixelsHigh)" })
            #expect(actualPixelSizes == expectedPixelSizes)

            for rep in bitmapReps {
                #expect(rep.size == MenuBarIconLoader.pointSize)
                var opaquePixels = 0
                var saturatedPixels = 0
                for y in 0..<rep.pixelsHigh {
                    for x in 0..<rep.pixelsWide {
                        guard let color = rep.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB) else {
                            continue
                        }
                        if color.alphaComponent > 0.5 {
                            opaquePixels += 1
                            let spread = max(color.redComponent, color.greenComponent, color.blueComponent)
                                - min(color.redComponent, color.greenComponent, color.blueComponent)
                            if spread > 0.25 {
                                saturatedPixels += 1
                            }
                        }
                    }
                }
                #expect(opaquePixels > 20, "Color icon \(icon.rawValue) at \(rep.pixelsWide)px appears blank")
                if chromaticIcons.contains(icon) {
                    #expect(
                        saturatedPixels > 10,
                        "Expected semantic color accent pixels in \(icon.rawValue) at \(rep.pixelsWide)px"
                    )
                } else {
                    #expect(
                        saturatedPixels == 0,
                        "Expected muted neutral slate for stopped icon at \(rep.pixelsWide)px"
                    )
                }
            }
        }
    }

    @Test("StatusAppearance maps every stack state and busy operation for both monochrome and colorized styles")
    func statusAppearanceMenuBarIconMapping() {
        let stateCases: [(StackState, MenuBarIcon)] = [
            (.running, .connected),
            (.starting, .transitioning),
            (.notReady, .transitioning),
            (.stopping, .transitioning),
            (.stopped, .stopped),
            (.runningUnmonitored, .warning),
            (.degraded, .warning),
            (.leak, .leak),
            (.unknown, .unknown),
        ]

        for (state, expectedIcon) in stateCases {
            let appearance = StatusAppearance.forStatus(StackStatus(state: state), busy: nil)
            #expect(appearance.menuBarIcon == expectedIcon)

            // A leak keeps the colorized crimson glyph even in monochrome
            // mode, so an emergency stop stands out in the menu bar.
            let mono = appearance.makeMenuBarImage(style: .monochrome)
            #expect(mono.isTemplate == (expectedIcon != .leak))
            #expect(mono.size == MenuBarIconLoader.pointSize)
            #expect(mono.accessibilityDescription == appearance.menuBarAccessibilityLabel)

            let colorized = appearance.makeMenuBarImage(style: .colorized)
            #expect(!colorized.isTemplate)
            #expect(colorized.size == MenuBarIconLoader.pointSize)
            #expect(colorized.accessibilityDescription == appearance.menuBarAccessibilityLabel)
        }

        let busyCases: [BusyOperation] = [
            .starting, .stopping, .checking, .initializing, .updatingSettings,
        ]
        for busy in busyCases {
            let appearance = StatusAppearance.forStatus(StackStatus(state: .stopped), busy: busy)
            #expect(appearance.menuBarIcon == .transitioning)
        }
    }

    @Test("Cached menu bar images preserve template flags and isolate accessibility descriptions")
    func cachedMenuBarImagesIsolateAccessibilityDescription() {
        #expect(MenuBarIcon.transitioning.previewLabel == "Transitioning")

        let baseMono = MenuBarIconLoader.image(for: .connected, style: .monochrome)
        let labeledMono = MenuBarIconLoader.image(
            for: .connected,
            style: .monochrome,
            accessibilityDescription: "Gluetun Stack: Connected & Verified"
        )
        #expect(baseMono.isTemplate)
        #expect(labeledMono.isTemplate)
        #expect(baseMono.accessibilityDescription == nil)
        #expect(labeledMono.accessibilityDescription == "Gluetun Stack: Connected & Verified")

        let baseColor = MenuBarIconLoader.image(for: .leak, style: .colorized)
        let labeledColor = MenuBarIconLoader.image(
            for: .leak,
            style: .colorized,
            accessibilityDescription: "Gluetun Stack: Leak Detected"
        )
        #expect(!baseColor.isTemplate)
        #expect(!labeledColor.isTemplate)
        #expect(baseColor.accessibilityDescription == nil)
        #expect(labeledColor.accessibilityDescription == "Gluetun Stack: Leak Detected")
    }
}
