import Foundation

/// Lifecycle states which control whether a read-only desktop overlay is visible.
public enum OverlayTaskState: String, CaseIterable, Sendable {
    case queued
    case planning
    case running
    case awaitingApproval
    case paused
    case attentionRequired
    case completed
    case failed
    case rejected
    case cancelled

    public init?(supervisorState: String) {
        switch supervisorState.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() {
        case "CREATED", "QUEUED": self = .queued
        case "PLANNING": self = .planning
        case "RUNNING", "VERIFYING": self = .running
        case "WAITING_APPROVAL": self = .awaitingApproval
        case "PAUSED": self = .paused
        case "NEEDS_REVIEW", "EXPIRED": self = .attentionRequired
        case "COMPLETED": self = .completed
        case "FAILED": self = .failed
        case "REJECTED": self = .rejected
        case "CANCELLED": self = .cancelled
        default: return nil
        }
    }

    public var showsIndicator: Bool {
        switch self {
        case .planning, .running, .awaitingApproval, .paused, .attentionRequired,
             .completed, .failed, .rejected:
            return true
        case .queued, .cancelled:
            return false
        }
    }

    /// Guidance itself is hidden unless a task is actively executing.
    public var showsGuidance: Bool { self == .running }

    public var displayName: String {
        switch self {
        case .queued: "Queued"
        case .planning: "Planning"
        case .running: "Running"
        case .awaitingApproval: "Awaiting approval"
        case .paused: "Paused"
        case .attentionRequired: "Attention required"
        case .completed: "Completed"
        case .failed: "Failed"
        case .rejected: "Rejected"
        case .cancelled: "Cancelled"
        }
    }
}

/// Coordinates in the unit square, independent of display resolution or window geometry.
public struct NormalizedPoint: Equatable, Sendable {
    public let x: Double
    public let y: Double

    public init?(x: Double, y: Double) {
        guard x.isFinite, y.isFinite, (0...1).contains(x), (0...1).contains(y) else { return nil }
        self.x = x
        self.y = y
    }
}

/// Target geometry is normalized and must remain wholly inside the preview canvas.
public struct NormalizedRect: Equatable, Sendable {
    public let x: Double
    public let y: Double
    public let width: Double
    public let height: Double

    public init?(x: Double, y: Double, width: Double, height: Double) {
        guard x.isFinite, y.isFinite, width.isFinite, height.isFinite,
              width > 0, height > 0,
              x >= 0, y >= 0, x + width <= 1, y + height <= 1 else { return nil }
        self.x = x
        self.y = y
        self.width = width
        self.height = height
    }
}

public struct OverlaySnapshot: Equatable, Sendable {
    public let taskID: String
    public let state: OverlayTaskState
    public let cursor: NormalizedPoint?
    public let target: NormalizedRect?
    public let reducedMotion: Bool

    public init(
        taskID: String,
        state: OverlayTaskState,
        cursor: NormalizedPoint?,
        target: NormalizedRect?,
        reducedMotion: Bool
    ) {
        self.taskID = taskID
        self.state = state
        self.cursor = cursor
        self.target = target
        self.reducedMotion = reducedMotion
    }
}

public struct PixelPoint: Equatable, Sendable {
    public let x: Double
    public let y: Double
}

public struct PixelRect: Equatable, Sendable {
    public let x: Double
    public let y: Double
    public let width: Double
    public let height: Double
}

public struct OverlayFrame: Equatable, Sendable {
    public let visible: Bool
    public let cursorCenter: PixelPoint?
    public let highlight: PixelRect?
    public let transitionDurationMilliseconds: Int
    public let status: String
}

/// Pure test seam for the native overlay's geometry and visibility policy.
/// It returns deterministic fixture data only; it is not a production window or UI renderer.
public enum OverlayPreviewRenderer {
    public static func frame(for snapshot: OverlaySnapshot, width: Double, height: Double) -> OverlayFrame? {
        guard width.isFinite, height.isFinite, width > 0, height > 0 else { return nil }
        guard snapshot.state.showsIndicator else {
            return OverlayFrame(
                visible: false,
                cursorCenter: nil,
                highlight: nil,
                transitionDurationMilliseconds: 0,
                status: snapshot.state.displayName
            )
        }

        let cursor = snapshot.state.showsGuidance
            ? snapshot.cursor.map { PixelPoint(x: $0.x * width, y: $0.y * height) }
            : nil
        let target = snapshot.state.showsGuidance
            ? snapshot.target.map {
                PixelRect(x: $0.x * width, y: $0.y * height, width: $0.width * width, height: $0.height * height)
            }
            : nil
        return OverlayFrame(
            visible: true,
            cursorCenter: cursor,
            highlight: target,
            transitionDurationMilliseconds: snapshot.reducedMotion ? 0 : 160,
            status: snapshot.state.displayName
        )
    }

    public static func renderSVG(_ snapshot: OverlaySnapshot, width: Int = 800, height: Int = 600) -> String {
        guard let frame = frame(for: snapshot, width: Double(width), height: Double(height)) else {
            return ""
        }
        let motion = snapshot.reducedMotion ? "reduced" : "standard"
        let task = escapeXML(snapshot.taskID)
        var content = """
        <svg xmlns="http://www.w3.org/2000/svg" width="\(width)" height="\(height)" viewBox="0 0 \(width) \(height)" data-task="\(task)" data-state="\(snapshot.state.rawValue)" data-motion="\(motion)" data-input="none">
          <title>Read-only task overlay preview — no desktop input</title>
        """
        guard frame.visible else {
            content += "\n</svg>\n"
            return content
        }
        content += "\n  <text x=\"16\" y=\"28\" font-family=\"sans-serif\" font-size=\"14\" fill=\"#374151\">\(escapeXML(frame.status))</text>"
        if let target = frame.highlight {
            content += """

              <rect class="target-highlight" x="\(fmt(target.x))" y="\(fmt(target.y))" width="\(fmt(target.width))" height="\(fmt(target.height))" rx="8" fill="none" stroke="#2563eb" stroke-width="3" pointer-events="none" />
            """
        }
        if let cursor = frame.cursorCenter {
            content += """

              <g class="ghost-cursor" transform="translate(\(fmt(cursor.x)) \(fmt(cursor.y)))" opacity="0.58" pointer-events="none">
                <circle r="10" fill="#111827" stroke="#ffffff" stroke-width="2" />
                <circle r="2" fill="#ffffff" />
              </g>
            """
        }
        content += "\n</svg>\n"
        return content
    }

    private static func fmt(_ value: Double) -> String {
        String(format: "%.2f", locale: Locale(identifier: "en_US_POSIX"), value)
    }

    private static func escapeXML(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
            .replacingOccurrences(of: "'", with: "&apos;")
    }
}
