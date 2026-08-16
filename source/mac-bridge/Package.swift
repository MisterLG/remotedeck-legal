// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "RemoteDeckBridge",
    platforms: [.macOS(.v13)],
    targets: [
        .executableTarget(name: "RemoteDeckBridge", path: "Sources/RemoteDeckBridge")
    ]
)
