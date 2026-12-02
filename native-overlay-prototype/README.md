# Native overlay geometry test seam

This Foundation-only Swift package is a deterministic model/test seam for the existing native `ActivityOverlay`; it is not a second production overlay implementation. The native implementation remains in:

- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityOverlay.swift`
- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityViews.swift`
- `../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/GhostMotion.swift`

The seam maps Supervisor lifecycle-state names, projects normalized ghost-cursor positions and candidate target-highlight rectangles to a deterministic preview canvas, and applies a reduced-motion duration policy. It shows movement and highlights only while the task is running; paused, approval, attention, and completed states retain only the status indicator, while queued and cancelled states hide the overlay. Awaiting-approval is status only and never implies approval.

## Relationship to the existing overlay

`ActivityOverlay.track` records an Accessibility target's center relative to its owning window (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityOverlay.swift`, `track`); `refreshGhost` converts that target point to a visible screen position and verifies the same app/window is on-screen (`ActivityOverlay.swift`, `refreshGhost`). `GhostMotion.position` eases the ghost arrow between positions with a small idle hover (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/GhostMotion.swift`). `GhostView.draw` draws the ghost arrow, agent label, and a pulse ring (`../openjarvis/src/openjarvis/mac_control_vendor/opencomputer/native/ActivityViews.swift`, `GhostView`); the production renderer has no rectangular target highlight. `AnnotationPanel` and the ghost panel are non-activating, and mouse events pass through except when the activity card is deliberately expanded.

The native helper now has a read-only target bounding-box panel in guidance-only mode. It follows the locally tracked AX element, verifies its owning PID is the already authorized application, and hides when geometry is stale or off-screen. Existing ghost motion remains separate from actual pointer input. Foundation tests model the persisted Web Supervisor event schema (`task_id`, `seq`, `event_type`, sanitized `payload`) and enforce task pinning, deduplication, gap detection, cancellation hiding, known activity labels, multi-display scaling and off-screen rejection.

The Web Supervisor already exposes the authenticated, owner-scoped persisted event stream at `/v1/web/tasks/{task_id}/events/stream`; it rechecks owner/device mapping and supports `Last-Event-ID`. The reducer in this package is the native adapter contract for that feed. This milestone does **not** provision a separate native Web session or keep a live subscription connected to the helper: no cookie/token handoff to a native process has been introduced, and the native interactive overlay was not launched. As a result, serialized persisted events and the adapter are tested independently, but live Supervisor-to-native event delivery remains unaccepted. This avoids copying Web credentials into MCP/model context or logs. A follow-up must use an owner-approved short-lived read-only credential or a same-user local bridge with a reviewed session handoff before claiming live delivery.

The SVG fixture is generated from a fixed in-memory model. It is **not a screenshot of the desktop** and the package performs no screen capture.

## No-input invariant

This package has no AppKit, Accessibility, CoreGraphics capture, screen-recording, network, sound, mouse, or keyboard dependencies or calls. The seam only returns layout data and SVG fixture text. Cursor and target elements declare `pointer-events="none"` and the root SVG declares `data-input="none"`. It cannot activate a window or control an application.

## Verify

```sh
swift test
swift run overlay-fixture > Fixtures/overlay-fixture.svg
```
