# Project artwork

[Docs](README.md) / **Project artwork**

## Tunnel crab

The [project README](../README.md) uses the [small transparent icon](assets/tunnel-crab-icon.webp)
on both light and dark pages. For a solid background, choose cream or midnight blue.

<p align="center">
  <img src="assets/tunnel-crab-icon.webp" width="27%" alt="A red crab peers toward the far end of an indigo tunnel."> &nbsp;
  <img src="assets/tunnel-crab-cream.webp" width="27%" alt="Tunnel crab on cream"> &nbsp;
  <img src="assets/tunnel-crab-midnight.webp" width="27%" alt="Tunnel crab on midnight blue">
</p>
<p align="center">
  <a href="assets/tunnel-crab.png">Transparent</a> ·
  <a href="assets/tunnel-crab-cream.webp">Cream</a> ·
  <a href="assets/tunnel-crab-midnight.webp">Midnight blue</a>
</p>

## macOS menu bar icons

The macOS desktop app renders the Tunnel Crab as a 6-state glyph (`18×18 pt` at
`@1x`/`@2x`/`@3x` in `macos-app/Sources/GluetunStackUI/Resources/MenuBarIcons/`).
By default it uses monochrome template icons that adapt automatically to light,
dark, and wallpaper-tinted menu bars. An optional **Colorized** style in
**Settings → General → Menu Bar & Dock** enforces high-contrast semantic status
accents (emerald green connected, sky blue transitioning, cool slate stopped,
amber warning, crimson leak, slate + amber unknown) while keeping the exact same
crab alignment across transitions. Warnings and leaks always use their colored
glyph (amber and crimson), even in monochrome mode, so a problem stands out at a
glance.

<p align="center">
  <img src="assets/tunnel-crab-menubar-icons.png" width="600" alt="Six monochrome Tunnel Crab macOS menu bar template icons on light and dark menu bars: Connected, Transitioning, Stopped, Warning, Leak, and Unknown.">
</p>
<p align="center">
  <img src="assets/tunnel-crab-menubar-icons-color.png" width="600" alt="Six colorized Tunnel Crab macOS menu bar icons with semantic status accents on light and dark menu bars: Connected (green), Transitioning (blue), Stopped (slate), Warning (amber), Leak (crimson), and Unknown (slate and amber).">
</p>

## Screenshots

The pictures of the app in the README and the [app guide](app.md) are in
`assets/screens/`, each as `NAME-light.webp` and `NAME-dark.webp`. They are
rendered from the app's own views, so they can be made again after a UI change:

```sh
brew install webp   # once, for cwebp and img2webp
just docs-images
```

This runs `GluetunStackSnapshotter --docs`, which needs no running stack and
opens no window, and then `packaging/encode-doc-images.sh`, which compresses the
images and writes `manifest.json` with sizes, alt text and captions. A still may
take up to 120 kB and the animation up to 1.2 MB; the script stops if an image
does not fit. Look at every picture, light and dark, before you commit it.

- **Only sample data.** Names, addresses, transfers and server counts are
  invented in `SampleData.swift` and `DocImages.swift`. Use `/Users/alex` paths
  and documentation addresses such as `203.0.113.24`, never a real capture.
- **Real views, drawn surroundings.** Windows, title bars and panels are the
  app's. The backdrop, menu bar strip, shadows, settings tab bar, dragged file
  and pointer are added by the tool.
- **Say what is staged.** The leak is simulated and the startup in the
  `lifecycle` animation is shortened. Captions must keep saying so.

Scenes, alt texts and captions are next to each other in
`macos-app/Sources/GluetunStackSnapshotter/DocImages.swift`.

## Watercolor

<p align="center">
  <img src="assets/tunnel-crab-watercolor-transparent.webp" width="320" alt="A red shore crab stands in shallow water beneath a stone arch, with the sea visible through the tunnel.">
</p>
<p align="center">
  <a href="assets/tunnel-crab-watercolor.png">Original PNG</a> ·
  <a href="assets/tunnel-crab-watercolor-transparent.webp">Transparent WebP</a>
</p>
