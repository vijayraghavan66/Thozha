import Foundation
import NativeOverlay

let snapshot = OverlaySnapshot(
    taskID: "fixture-task-001",
    state: .running,
    cursor: NormalizedPoint(x: 0.71, y: 0.43),
    target: NormalizedRect(x: 0.62, y: 0.34, width: 0.24, height: 0.12),
    reducedMotion: true
)
FileHandle.standardOutput.write(Data(OverlayPreviewRenderer.renderSVG(snapshot).utf8))
