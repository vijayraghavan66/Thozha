# Native overlay geometry test seam

This Foundation-only Swift package is a deterministic model/test seam for the existing native `ActivityOverlay`; it is not a second production overlay implementation. The native implementation remains in:

- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityOverlay.swift`
- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityViews.swift`
- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/GhostMotion.swift`

The seam maps Supervisor lifecycle-state names, projects normalized ghost-cursor positions and candidate target-highlight rectangles to a deterministic preview canvas, and applies a reduced-motion duration policy. It shows movement and highlights only while the task is running; paused, approval, attention, and completed states retain only the status indicator, while queued and cancelled states hide the overlay. Awaiting-approval is status only and never implies approval.

## Relationship to the existing overlay

`ActivityOverlay.track` records an Accessibility target's center relative to its owning window (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityOverlay.swift`, `track`); `refreshGhost` converts that target point to a visible screen position and verifies the same app/window is on-screen (`ActivityOverlay.swift`, `refreshGhost`). `GhostMotion.position` eases the ghost arrow between positions with a small idle hover (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/GhostMotion.swift`). `GhostView.draw` draws the ghost arrow, agent label, and pulse ring (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityViews.swift`, `GhostView`). The existing helper's guidance-only target panel draws the local AX bounds; it remains non-activating and click-through.

The native helper now has a read-only target bounding-box panel in guidance-only mode. It follows the locally tracked AX element, verifies its owning PID is the already authorized application, and hides when geometry is stale or off-screen. Existing ghost motion remains separate from actual pointer input. Foundation tests model the persisted Web Supervisor event schema (`task_id`, `seq`, `event_type`, sanitized `payload`) and enforce task pinning, deduplication, gap detection, cancellation hiding, known activity labels, multi-display scaling and off-screen rejection.

The Web Supervisor route binds `task_id` from the authorized URL path and emits the persisted global `seq` plus contiguous per-task `task_seq`. On macOS, opt-in `THOZHA_NATIVE_OVERLAY_IPC_ENABLED=1` starts a same-user Unix socket under the mode-0700 Thozha config directory. Peer UID is verified, task ownership is rechecked, a connection cannot change tasks, and the server sends only status-safe frames; clients can ACK but cannot inject event records. Per-task sequence gaps recover by replay, while the global sequence may naturally skip because other tasks share its AUTOINCREMENT counter. No browser cookie or bearer token is sent to the helper. The compiled OpenComputer binary was run as a headless client against an isolated Supervisor store; the overlay was disabled throughout. Actual on-screen rendering remains deferred.

The SVG fixture is generated from a fixed in-memory model. It is **not a screenshot of the desktop** and the package performs no screen capture.

## No-input invariant

This package has no AppKit, Accessibility, CoreGraphics capture, screen-recording, network, sound, mouse, or keyboard dependencies or calls. The seam only returns layout data and SVG fixture text. Cursor and target elements declare `pointer-events="none"` and the root SVG declares `data-input="none"`. It cannot activate a window or control an application.

## Verify

```sh
swift test
swift run overlay-fixture > Fixtures/overlay-fixture.svg
```
