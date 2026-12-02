// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "NativeOverlayPrototype",
    platforms: [.macOS(.v13)],
    products: [
        .library(name: "NativeOverlay", targets: ["NativeOverlay"]),
        .executable(name: "overlay-fixture", targets: ["OverlayFixture"]),
    ],
    targets: [
        .target(name: "NativeOverlay"),
        .executableTarget(name: "OverlayFixture", dependencies: ["NativeOverlay"]),
        .testTarget(name: "NativeOverlayTests", dependencies: ["NativeOverlay"]),
    ]
)
