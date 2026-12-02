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
}
