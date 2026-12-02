import XCTest
@testable import NativeOverlay

final class OverlayModelTests: XCTestCase {
    func testNormalizedGeometryMapsDeterministicallyToCanvasPixels() throws {
        let snapshot = OverlaySnapshot(
            taskID: "task-1",
            state: .running,
            cursor: try XCTUnwrap(NormalizedPoint(x: 0.25, y: 0.5)),
            target: try XCTUnwrap(NormalizedRect(x: 0.1, y: 0.2, width: 0.3, height: 0.4)),
            reducedMotion: false
        )

        let frame = try XCTUnwrap(OverlayPreviewRenderer.frame(for: snapshot, width: 1000, height: 500))
        XCTAssertTrue(frame.visible)
        XCTAssertEqual(frame.cursorCenter, PixelPoint(x: 250, y: 250))
        XCTAssertEqual(frame.highlight, PixelRect(x: 100, y: 100, width: 300, height: 200))
        XCTAssertEqual(frame.transitionDurationMilliseconds, 160)
    }

    func testReducedMotionKeepsGeometryButDisablesTransition() throws {
        let snapshot = OverlaySnapshot(
            taskID: "task-2",
            state: .running,
            cursor: try XCTUnwrap(NormalizedPoint(x: 0.5, y: 0.5)),
            target: try XCTUnwrap(NormalizedRect(x: 0.4, y: 0.4, width: 0.2, height: 0.2)),
            reducedMotion: true
        )

        let frame = try XCTUnwrap(OverlayPreviewRenderer.frame(for: snapshot, width: 800, height: 600))
        XCTAssertTrue(frame.visible)
        XCTAssertEqual(frame.cursorCenter, PixelPoint(x: 400, y: 300))
        XCTAssertEqual(frame.highlight, PixelRect(x: 320, y: 240, width: 160, height: 120))
        XCTAssertEqual(frame.transitionDurationMilliseconds, 0)
    }

    func testGhostInterpolationIsDeterministicAndReducedMotionSnaps() throws {
        let from = try XCTUnwrap(NormalizedPoint(x: 0.1, y: 0.2))
        let to = try XCTUnwrap(NormalizedPoint(x: 0.9, y: 0.8))
        XCTAssertEqual(GhostPointerMotion.interpolate(from: from, to: to, progress: 0, reducedMotion: false), from)
        XCTAssertEqual(GhostPointerMotion.interpolate(from: from, to: to, progress: 1, reducedMotion: false), to)
        XCTAssertEqual(GhostPointerMotion.interpolate(from: from, to: to, progress: 0.5, reducedMotion: true), to)
        XCTAssertNil(GhostPointerMotion.interpolate(from: from, to: to, progress: .nan, reducedMotion: false))
    }

    func testQueuedAndCancelledStatesHideAllOverlayGeometry() throws {
        for state in [OverlayTaskState.queued, .cancelled] {
            let snapshot = OverlaySnapshot(
                taskID: "task-hidden",
                state: state,
                cursor: try XCTUnwrap(NormalizedPoint(x: 0.5, y: 0.5)),
                target: try XCTUnwrap(NormalizedRect(x: 0.1, y: 0.1, width: 0.2, height: 0.2)),
                reducedMotion: false
            )
            let frame = try XCTUnwrap(OverlayPreviewRenderer.frame(for: snapshot, width: 640, height: 480))
            XCTAssertFalse(frame.visible, "\(state) must not display a desktop overlay")
            XCTAssertNil(frame.cursorCenter)
            XCTAssertNil(frame.highlight)
            XCTAssertEqual(frame.transitionDurationMilliseconds, 0)

            let svg = OverlayPreviewRenderer.renderSVG(snapshot, width: 640, height: 480)
            XCTAssertFalse(svg.contains("ghost-cursor"))
            XCTAssertFalse(svg.contains("target-highlight"))
            XCTAssertTrue(svg.contains("data-input=\"none\""))
        }
    }

    func testNonRunningTaskStatesKeepOnlyTheFloatingIndicator() throws {
        for state in [
            OverlayTaskState.paused,
            .awaitingApproval,
            .attentionRequired,
            .completed,
            .failed,
            .rejected,
        ] {
            let snapshot = OverlaySnapshot(
                taskID: "task-indicator",
                state: state,
                cursor: try XCTUnwrap(NormalizedPoint(x: 0.5, y: 0.5)),
                target: try XCTUnwrap(NormalizedRect(x: 0.25, y: 0.25, width: 0.2, height: 0.2)),
                reducedMotion: true
            )
            let frame = try XCTUnwrap(OverlayPreviewRenderer.frame(for: snapshot, width: 800, height: 600))
            XCTAssertTrue(frame.visible)
            XCTAssertNil(frame.cursorCenter)
            XCTAssertNil(frame.highlight)
            XCTAssertEqual(frame.status, state.displayName)
        }
    }

    func testSupervisorStateDecoderCoversTaskLifecycle() {
        XCTAssertEqual(OverlayTaskState(supervisorState: "RUNNING"), .running)
        XCTAssertEqual(OverlayTaskState(supervisorState: "WAITING_APPROVAL"), .awaitingApproval)
        XCTAssertEqual(OverlayTaskState(supervisorState: "PAUSED"), .paused)
        XCTAssertEqual(OverlayTaskState(supervisorState: "NEEDS_REVIEW"), .attentionRequired)
        XCTAssertEqual(OverlayTaskState(supervisorState: "REJECTED"), .rejected)
        XCTAssertNil(OverlayTaskState(supervisorState: "UNKNOWN_STATE"))
    }

    func testInvalidGeometryAndCanvasDimensionsAreRejected() {
        XCTAssertNil(NormalizedPoint(x: .nan, y: 0.5))
        XCTAssertNil(NormalizedPoint(x: 1.01, y: 0.5))
        XCTAssertNil(NormalizedRect(x: 0.9, y: 0.1, width: 0.2, height: 0.2))
        XCTAssertNil(NormalizedRect(x: 0.1, y: 0.1, width: 0, height: 0.2))

        let snapshot = OverlaySnapshot(taskID: "task", state: .running, cursor: nil, target: nil, reducedMotion: true)
        XCTAssertNil(OverlayPreviewRenderer.frame(for: snapshot, width: .infinity, height: 600))
        XCTAssertNil(OverlayPreviewRenderer.frame(for: snapshot, width: 0, height: 600))
    }

    func testSVGEscapesMetadataAndDeclaresNoInput() throws {
        let snapshot = OverlaySnapshot(
            taskID: "task<&\"'",
            state: .running,
            cursor: try XCTUnwrap(NormalizedPoint(x: 0.5, y: 0.5)),
            target: nil,
            reducedMotion: true
        )
        let svg = OverlayPreviewRenderer.renderSVG(snapshot)
        XCTAssertTrue(svg.contains("data-task=\"task&lt;&amp;&quot;&apos;\""))
        XCTAssertTrue(svg.contains("data-input=\"none\""))
        XCTAssertTrue(svg.contains("pointer-events=\"none\""))
        XCTAssertTrue(svg.contains("data-motion=\"reduced\""))
        XCTAssertFalse(svg.contains("<script"))
    }

    func testSupervisorEventsPinTaskDeduplicateAndReportSequenceGaps() {
        var reducer = SupervisorOverlayReducer(taskID: "task-a")
        let started = SupervisorOverlayEvent(taskID: "task-a", seq: 1, eventType: "link_task.started")
        XCTAssertEqual(reducer.apply(started), .applied)
        XCTAssertEqual(reducer.state, .running)
        XCTAssertEqual(reducer.activityLabel, "Working")
        XCTAssertTrue(reducer.guidanceVisible)
        XCTAssertEqual(reducer.apply(started), .duplicate)
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-b", seq: 2, eventType: "task.state")), .rejected)
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-a", seq: 3, eventType: "task.state")), .gap(expected: 2, received: 3))
        XCTAssertEqual(reducer.lastSequence, 1)
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-a", seq: 2, eventType: "private.unrelated_event", payload: ["text": .string("ignore me")])), .ignored)
        XCTAssertEqual(reducer.lastSequence, 2)
    }

    func testSupervisorLifecycleMapsActivityAndCancellationHidesGuidance() {
        var reducer = SupervisorOverlayReducer(taskID: "task-cancel")
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-cancel", seq: 1, eventType: "mac.safari.research_progress")), .applied)
        XCTAssertEqual(reducer.activityLabel, "Researching")
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-cancel", seq: 2, eventType: "task.cancelled")), .applied)
        XCTAssertEqual(reducer.state, .cancelled)
        XCTAssertFalse(reducer.guidanceVisible)
        XCTAssertEqual(reducer.activityLabel, "Cancelled")
    }

    func testAgentActivityAndAuthorizedTargetLabelsAreNormalized() {
        var reducer = SupervisorOverlayReducer(taskID: "task-labels")
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-labels", seq: 1, eventType: "agent.thinking")), .applied)
        XCTAssertEqual(reducer.activityLabel, "Thinking")
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-labels", seq: 2, eventType: "mac.target.identified")), .applied)
        XCTAssertEqual(reducer.activityLabel, "Target identified")
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-labels", seq: 3, eventType: "task.state", payload: ["to": .string("REJECTED")])), .applied)
        XCTAssertEqual(reducer.activityLabel, "Rejected")
    }

    func testExpiredApprovalRequiresAttentionAndHidesTargetGuidance() {
        var reducer = SupervisorOverlayReducer(taskID: "task-expired")
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-expired", seq: 1, eventType: "approval.expired")), .applied)
        XCTAssertEqual(reducer.state, .attentionRequired)
        XCTAssertEqual(reducer.activityLabel, "Attention required")
        XCTAssertFalse(reducer.guidanceVisible)
    }

    func testReducerCanResumeFromPersistedSequenceAfterReconnect() {
        var reducer = SupervisorOverlayReducer(taskID: "task-reconnect", afterSequence: 8)
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-reconnect", seq: 9, eventType: "link_task.started")), .applied)
        XCTAssertEqual(reducer.lastSequence, 9)
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-reconnect", seq: 8, eventType: "link_task.queued")), .duplicate)
    }

    func testSupervisorEventPayloadCannotInjectOverlayLabelOrGeometry() throws {
        // Canonical backend SSE frame: the authorized task path is attached by
        // the Web route; the event's payload never chooses its task identity.
        let data = #"{"task_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","seq":9,"task_seq":1,"event_type":"development.tests_completed","created_at":"2026-12-02T00:00:00Z","payload":{"step":"<script>steal</script>","target":"other app","state":"RUNNING"}}"#.data(using: .utf8)!
        let event = try JSONDecoder().decode(SupervisorOverlayEvent.self, from: data)
        var reducer = SupervisorOverlayReducer(taskID: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        XCTAssertEqual(reducer.apply(event), .applied)
        XCTAssertEqual(reducer.activityLabel, "Running tests")
        XCTAssertFalse(reducer.activityLabel.contains("script"))
    }

    func testSparseGlobalSequenceUsesContiguousPersistedTaskSequence() {
        var reducer = SupervisorOverlayReducer(taskID: "task-global-seq")
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-global-seq", seq: 4, taskSeq: 1, eventType: "task.state")), .applied)
        // Other tasks consume global SQLite seq values; task_seq is the cursor
        // used to detect missing records within this task.
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-global-seq", seq: 9, taskSeq: 2, eventType: "task.progress")), .applied)
        XCTAssertEqual(reducer.lastSequence, 2)
        XCTAssertEqual(reducer.apply(SupervisorOverlayEvent(taskID: "task-global-seq", seq: 10, taskSeq: 4, eventType: "task.progress")), .gap(expected: 3, received: 4))
    }

    func testMultiDisplayCoordinateMappingHonorsOriginAndBackingScale() throws {
        let left = try XCTUnwrap(DisplayGeometry(
            id: "left", logicalFrame: PixelRect(x: -1280, y: 0, width: 1280, height: 800), backingScale: 1
        ))
        let retina = try XCTUnwrap(DisplayGeometry(
            id: "main", logicalFrame: PixelRect(x: 0, y: 0, width: 1440, height: 900), backingScale: 2
        ))
        XCTAssertEqual(
            DisplayCoordinateMapper.backingRect(PixelRect(x: -1200, y: 100, width: 100, height: 40), on: left),
            PixelRect(x: 80, y: 100, width: 100, height: 40)
        )
        XCTAssertEqual(
            DisplayCoordinateMapper.backingRect(PixelRect(x: 120, y: 50, width: 80, height: 20), on: retina),
            PixelRect(x: 240, y: 100, width: 160, height: 40)
        )
        XCTAssertNil(DisplayCoordinateMapper.backingRect(PixelRect(x: 1440, y: 0, width: 1, height: 1), on: retina))
        XCTAssertNil(DisplayCoordinateMapper.backingRect(PixelRect(x: 20, y: 20, width: .infinity, height: 1), on: retina))
    }
}
