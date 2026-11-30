import Foundation

@main
struct InteractionPolicyTests {
    static func main() {
        var passed = 0
        check("background AX action allowed after idle", expected: true) {
            var signals = InteractionSignals(nonInterrupting: true)
            signals.sameApp = false
            signals.keyAge = 0.5
            signals.clickAge = 0.5
            signals.scrollAge = 0.5
            signals.movementAge = 0.5
            return InteractionDecision.evaluate(signals).canProceed
        }
        check("foreground target refused", expected: "target-is-foreground") {
            var signals = InteractionSignals(nonInterrupting: true)
            signals.sameApp = true
            return InteractionDecision.evaluate(signals).reason
        }
        check("held keyboard refused", expected: "input-held") {
            var signals = InteractionSignals(nonInterrupting: true)
            signals.keyboardHeld = true
            return InteractionDecision.evaluate(signals).reason
        }
        check("recent global typing pauses", expected: "recent-user-input") {
            var signals = InteractionSignals(nonInterrupting: true)
            signals.keyAge = 0.1
            return InteractionDecision.evaluate(signals).reason
        }
        check("unknown foreground fails closed", expected: "foreground-unavailable") {
            var signals = InteractionSignals(nonInterrupting: true)
            signals.foregroundKnown = false
            return InteractionDecision.evaluate(signals).reason
        }
        check("approved foreground mode proceeds after an idle pause", expected: true) {
            var signals = InteractionSignals(foregroundActivation: true)
            signals.keyAge = 3.1
            signals.clickAge = 3.1
            signals.scrollAge = 3.1
            signals.movementAge = 3.1
            return InteractionDecision.evaluate(signals).canProceed
        }
        check("foreground mode pauses after user typing", expected: "recent-user-input") {
            var signals = InteractionSignals(foregroundActivation: true)
            signals.keyAge = 2.9
            return InteractionDecision.evaluate(signals).reason
        }
        check("foreground mode pauses while a button is held", expected: "input-held") {
            var signals = InteractionSignals(foregroundActivation: true)
            signals.mouseHeld = true
            return InteractionDecision.evaluate(signals).reason
        }

        func check<T: Equatable>(_ name: String, expected: T, _ actual: () -> T) {
            let value = actual()
            guard value == expected else {
                fputs("FAIL \(name): expected \(expected), got \(value)\n", stderr)
                exit(1)
            }
            passed += 1
        }
        print("\(passed) non-interrupting policy checks passed")
    }
}
