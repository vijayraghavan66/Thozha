# Native overlay geometry test seam

This Foundation-only Swift package is a deterministic model/test seam for the existing native `ActivityOverlay`; it is not a second production overlay implementation. The native implementation remains in:

- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityOverlay.swift`
- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityViews.swift`
- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/GhostMotion.swift`

The seam maps Supervisor lifecycle-state names, projects normalized ghost-cursor positions and candidate target-highlight rectangles to a deterministic preview canvas, and applies a reduced-motion duration policy. It shows movement and highlights only while the task is running; paused, approval, attention, and completed states retain only the status indicator, while queued and cancelled states hide the overlay. Awaiting-approval is status only and never implies approval.

## Relationship to the existing overlay

`ActivityOverlay.track` records an Accessibility target's center relative to its owning window (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityOverlay.swift`, `track`); `refreshGhost` converts that target point to a visible screen position and verifies the same app/window is on-screen (`ActivityOverlay.swift`, `refreshGhost`). `GhostMotion.position` eases the ghost arrow between positions with a small idle hover (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/GhostMotion.swift`). `GhostView.draw` draws the ghost arrow, agent label, and a pulse ring (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityViews.swift`, `GhostView`); the production renderer has no rectangular target highlight. `AnnotationPanel` and the ghost panel are non-activating, and mouse events pass through except when the activity card is deliberately expanded.

The existing native overlay does not draw a rectangular target highlight; its pulse ring is the current target feedback. Its ghost easing/idle hover has no reduced-motion branch in `GhostMotion`. Supervisor task terminal state is not passed into `ActivityOverlay`; the overlay hides on explicit `release`, app/window loss, or idle timeout (`ActivityOverlay.tick` / `release`). This seam tests geometry and maps real state names but does not subscribe to Supervisor events or share geometry with `GhostMotion`. Live task-event wiring and native target-highlight rendering remain unaccepted work; those can be added without introducing pointer or keyboard dispatch.

The SVG fixture is generated from a fixed in-memory model. It is **not a screenshot of the desktop** and the package performs no screen capture.

## No-input invariant

This package has no AppKit, Accessibility, CoreGraphics capture, screen-recording, network, sound, mouse, or keyboard dependencies or calls. The seam only returns layout data and SVG fixture text. Cursor and target elements declare `pointer-events="none"` and the root SVG declares `data-input="none"`. It cannot activate a window or control an application.

## Verify

```sh
swift test
swift run overlay-fixture > Fixtures/overlay-fixture.svg
```
