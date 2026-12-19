// swift-tools-version: 5.10

import PackageDescription

let package = Package(
    name: "GluetunStack",
    platforms: [
        .macOS(.v14),
    ],
    products: [
        .library(name: "GluetunStackCore", targets: ["GluetunStackCore"]),
        .library(name: "GluetunStackUI", targets: ["GluetunStackUI"]),
        .executable(name: "GluetunStack", targets: ["GluetunStack"]),
        .executable(name: "GluetunStackSnapshotter", targets: ["GluetunStackSnapshotter"]),
    ],
    targets: [
        .target(
            name: "GluetunStackCore",
            path: "Sources/GluetunStackCore"
        ),
        .target(
            name: "GluetunStackUI",
            dependencies: ["GluetunStackCore"],
            path: "Sources/GluetunStackUI",
            resources: [
                .copy("Resources/MenuBarIcons"),
            ]
        ),
        .executableTarget(
            name: "GluetunStack",
            dependencies: ["GluetunStackCore", "GluetunStackUI"],
            path: "Sources/GluetunStack"
        ),
        .executableTarget(
            name: "GluetunStackSnapshotter",
            dependencies: ["GluetunStackCore", "GluetunStackUI"],
            path: "Sources/GluetunStackSnapshotter"
        ),
        .testTarget(
            name: "GluetunStackCoreTests",
            dependencies: ["GluetunStackCore"],
            path: "Tests/GluetunStackCoreTests"
        ),
        .testTarget(
            name: "GluetunStackUITests",
            dependencies: ["GluetunStackCore", "GluetunStackUI"],
            path: "Tests/GluetunStackUITests"
        ),
    ]
)
