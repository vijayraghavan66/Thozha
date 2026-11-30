import AppKit

final class FixtureController: NSObject, NSApplicationDelegate {
    private var window: NSWindow!
    private var counter = 0
    private let valueLabel = NSTextField(labelWithString: "Counter: 0")

    func applicationDidFinishLaunching(_ notification: Notification) {
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 420, height: 220),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        window.title = "Thozha Native Control Fixture"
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
        if CommandLine.arguments.contains("--thozha-background") {
            // Background mode remains best-effort; observe must fail closed if macOS
            // keeps the window hidden or outside the active Space.
            window.orderBack(nil)
            app.unhideWithoutActivation()
        } else {
            // Foreground mode is used only after the exact Android Supervisor
            // approval explicitly warns about changing the active app and focus.
            window.makeKeyAndOrderFront(nil)
        }
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        // A foreground-mode Supervisor approval is the explicit user consent to
        // raise this disposable window; background launches keep it ordered back.
        window.makeKeyAndOrderFront(nil)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        // A regular launch can leave this fixture's window behind on another Space.
        // Launch Services reopen is the supported app-owned path to restore it.
        window.makeKeyAndOrderFront(nil)
        return true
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
