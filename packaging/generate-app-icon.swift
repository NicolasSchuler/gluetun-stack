#!/usr/bin/env swift

import AppKit
import CoreGraphics
import Foundation
import SwiftUI

struct Options {
    var inputPath = "docs/assets/tunnel-crab.png"
    var outputPath = "AppIcon.icns"
}

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data("FAIL: \(message)\n".utf8))
    exit(1)
}

func parseArgs() -> Options {
    var options = Options()
    var index = 1
    let args = CommandLine.arguments
    while index < args.count {
        switch args[index] {
        case "--input":
            index += 1
            guard index < args.count else { fail("--input requires a path") }
            options.inputPath = args[index]
        case "--output":
            index += 1
            guard index < args.count else { fail("--output requires a path") }
            options.outputPath = args[index]
        case "-h", "--help":
            print("Usage: generate-app-icon.swift [--input PNG] [--output ICNS]")
            exit(0)
        default:
            fail("unknown argument: \(args[index])")
        }
        index += 1
    }
    return options
}

func loadCGImage(at url: URL) -> CGImage {
    guard let image = NSImage(contentsOf: url),
          let tiff = image.tiffRepresentation,
          let rep = NSBitmapImageRep(data: tiff),
          let cgImage = rep.cgImage else {
        fail("could not load image at \(url.path)")
    }
    return cgImage
}

func trimTransparentBounds(_ image: CGImage) -> CGImage {
    let width = image.width
    let height = image.height
    let bytesPerRow = width * 4
    var pixels = [UInt8](repeating: 0, count: bytesPerRow * height)
    guard let space = CGColorSpace(name: CGColorSpace.sRGB),
          let ctx = CGContext(
              data: &pixels,
              width: width,
              height: height,
              bitsPerComponent: 8,
              bytesPerRow: bytesPerRow,
              space: space,
              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
          ) else {
        return image
    }
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))

    var minX = width
    var minY = height
    var maxX = -1
    var maxY = -1
    for y in 0..<height {
        let rowStart = y * bytesPerRow
        for x in 0..<width where pixels[rowStart + x * 4 + 3] > 8 {
            if x < minX { minX = x }
            if x > maxX { maxX = x }
            if y < minY { minY = y }
            if y > maxY { maxY = y }
        }
    }
    guard maxX >= minX, maxY >= minY else { return image }
    let cropRect = CGRect(x: minX, y: minY, width: maxX - minX + 1, height: maxY - minY + 1)
    return image.cropping(to: cropRect) ?? image
}

func renderMasterIcon(artwork: CGImage) -> CGImage {
    let canvasSize = 1024
    let inset: CGFloat = 100
    let tileSize: CGFloat = CGFloat(canvasSize) - 2 * inset
    let cornerRadius: CGFloat = tileSize * 0.225
    let tileRect = CGRect(x: inset, y: inset, width: tileSize, height: tileSize)
    let squirclePath = RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        .path(in: tileRect)
        .cgPath

    guard let space = CGColorSpace(name: CGColorSpace.sRGB),
          let ctx = CGContext(
              data: nil,
              width: canvasSize,
              height: canvasSize,
              bitsPerComponent: 8,
              bytesPerRow: 0,
              space: space,
              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
          ) else {
        fail("could not create master graphics context")
    }
    ctx.interpolationQuality = .high
    ctx.setAllowsAntialiasing(true)
    ctx.setShouldAntialias(true)

    // Soft macOS icon drop shadow (CoreGraphics y points upward).
    ctx.saveGState()
    ctx.setShadow(
        offset: CGSize(width: 0, height: -12),
        blur: 24,
        color: CGColor(srgbRed: 0, green: 0, blue: 0, alpha: 0.30)
    )
    ctx.addPath(squirclePath)
    ctx.setFillColor(CGColor(srgbRed: 254.0 / 255.0, green: 244.0 / 255.0, blue: 220.0 / 255.0, alpha: 1))
    ctx.fillPath()
    ctx.restoreGState()

    // Clip to the continuous squircle and draw the warm cream tile matching docs/assets/tunnel-crab-cream.webp.
    ctx.saveGState()
    ctx.addPath(squirclePath)
    ctx.clip()
    ctx.setFillColor(CGColor(srgbRed: 254.0 / 255.0, green: 244.0 / 255.0, blue: 220.0 / 255.0, alpha: 1))
    ctx.fill(tileRect)

    let maxArtworkDim = tileSize * 0.86
    let scale = min(maxArtworkDim / CGFloat(artwork.width), maxArtworkDim / CGFloat(artwork.height))
    let drawWidth = CGFloat(artwork.width) * scale
    let drawHeight = CGFloat(artwork.height) * scale
    let drawRect = CGRect(
        x: tileRect.midX - drawWidth / 2,
        y: tileRect.midY - drawHeight / 2,
        width: drawWidth,
        height: drawHeight
    )
    ctx.draw(artwork, in: drawRect)
    ctx.restoreGState()

    // Subtle hairline so the cream tile stays crisp on light backgrounds.
    ctx.saveGState()
    ctx.addPath(squirclePath)
    ctx.setStrokeColor(CGColor(srgbRed: 0.08, green: 0.08, blue: 0.14, alpha: 0.08))
    ctx.setLineWidth(2)
    ctx.strokePath()
    ctx.restoreGState()

    guard let result = ctx.makeImage() else {
        fail("could not finalize master icon image")
    }
    return result
}

func writePNG(_ image: CGImage, size: Int, to url: URL) {
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: size,
        pixelsHigh: size,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ), let graphics = NSGraphicsContext(bitmapImageRep: rep) else {
        fail("could not allocate \(size)x\(size) bitmap")
    }
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = graphics
    let ctx = graphics.cgContext
    ctx.interpolationQuality = .high
    ctx.clear(CGRect(x: 0, y: 0, width: size, height: size))
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: size, height: size))
    NSGraphicsContext.restoreGraphicsState()

    guard let png = rep.representation(using: .png, properties: [:]) else {
        fail("could not encode PNG for \(url.lastPathComponent)")
    }
    do {
        try png.write(to: url, options: .atomic)
    } catch {
        fail("could not write \(url.path): \(error.localizedDescription)")
    }
}

let options = parseArgs()
let inputURL = URL(fileURLWithPath: options.inputPath)
let outputURL = URL(fileURLWithPath: options.outputPath)
let fm = FileManager.default

let trimmed = trimTransparentBounds(loadCGImage(at: inputURL))
let master = renderMasterIcon(artwork: trimmed)

let iconsetURL = fm.temporaryDirectory.appendingPathComponent(
    "gluetun-appicon-\(UUID().uuidString).iconset",
    isDirectory: true
)
do {
    try fm.createDirectory(at: iconsetURL, withIntermediateDirectories: true)
} catch {
    fail("could not create temp iconset dir: \(error.localizedDescription)")
}
defer {
    try? fm.removeItem(at: iconsetURL)
}

let entries: [(String, Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

for (filename, size) in entries {
    writePNG(master, size: size, to: iconsetURL.appendingPathComponent(filename))
}

let parentDir = outputURL.deletingLastPathComponent()
try? fm.createDirectory(at: parentDir, withIntermediateDirectories: true)

let iconutil = Process()
iconutil.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
iconutil.arguments = ["-c", "icns", iconsetURL.path, "-o", outputURL.path]
do {
    try iconutil.run()
} catch {
    fail("could not invoke iconutil: \(error.localizedDescription)")
}
iconutil.waitUntilExit()
guard iconutil.terminationStatus == 0 else {
    fail("iconutil exited with status \(iconutil.terminationStatus)")
}
