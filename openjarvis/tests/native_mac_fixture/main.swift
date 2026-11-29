import AppKit

final class FixtureController: NSObject, NSApplicationDelegate {
    private var window: NSPanel!
    private var counter = 0
    private let valueLabel = NSTextField(labelWithString: "Counter: 0")

    func applicationDidFinishLaunching(_ notification: Notification) {
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        window = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 420, height: 220),
            styleMask: [.titled, .closable, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        window.title = "Thozha Native Control Fixture"
        // Ask WindowServer to include the harmless fixture across Spaces, without
        // changing the selected Space or injecting global input.
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        window.center()

        let title = NSTextField(labelWithString: "Disposable Thozha accessibility fixture")
        title.font = .systemFont(ofSize: 16, weight: .semibold)
        valueLabel.identifier = NSUserInterfaceItemIdentifier("counter-value")
        valueLabel.setAccessibilityIdentifier("counter-value")
        valueLabel.setAccessibilityLabel("Counter value")

        let button = NSButton(title: "Increment counter", target: self, action: #selector(increment))
        button.identifier = NSUserInterfaceItemIdentifier("increment")
        button.setAccessibilityIdentifier("increment")
        button.setAccessibilityLabel("Increment counter")
        button.bezelStyle = .rounded

        let stack = NSStackView(views: [title, valueLabel, button])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 18
        stack.translatesAutoresizingMaskIntoConstraints = false
        window.contentView?.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: window.contentView!.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: window.contentView!.centerYAnchor),
        ])
        // Keep the non-activating panel behind other windows. OpenComputer launches
        // this exact test bundle with NSWorkspace.OpenConfiguration.activates=false.
        window.orderBack(nil)
        // LaunchServices keeps an activate=false app hidden on this macOS build;
        // restore the panel without activating the app so AX can expose its tree.
        app.unhideWithoutActivation()
    }

    @objc private func increment() {
        counter += 1
        valueLabel.stringValue = "Counter: \(counter)"
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

let application = NSApplication.shared
let delegate = FixtureController()
application.delegate = delegate
application.run()
