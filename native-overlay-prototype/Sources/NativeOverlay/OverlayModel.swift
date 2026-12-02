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

public enum GhostPointerMotion {
    /// Deterministic cubic ease-out interpolation. Reduced motion snaps to the
    /// final permitted point and invalid progress/geometry fails closed.
    public static func interpolate(from: NormalizedPoint, to: NormalizedPoint, progress: Double, reducedMotion: Bool) -> NormalizedPoint? {
        guard progress.isFinite else { return nil }
        if reducedMotion { return to }
        let t = min(1, max(0, progress))
        let eased = 1 - pow(1 - t, 3)
        return NormalizedPoint(
            x: from.x + (to.x - from.x) * eased,
            y: from.y + (to.y - from.y) * eased
        )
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

    public init(x: Double, y: Double, width: Double, height: Double) {
        self.x = x
        self.y = y
        self.width = width
        self.height = height
    }
}

public struct OverlayFrame: Equatable, Sendable {
    public let visible: Bool
    public let cursorCenter: PixelPoint?
    public let highlight: PixelRect?
    public let transitionDurationMilliseconds: Int
    public let status: String
}

/// The bounded event shape emitted by `/v1/web/tasks/{task_id}/events`.
/// Task ownership is established by the authenticated route; the adapter also
/// pins one task locally so another task's event can never redirect the overlay.
public struct SupervisorOverlayEvent: Decodable, Equatable, Sendable {
    public let task_id: String
    public let seq: Int
    public let task_seq: Int?
    public let event_type: String
    public let payload: [String: EventValue]

    public enum EventValue: Decodable, Equatable, Sendable {
        case string(String)
        case number(Double)
        case bool(Bool)
        case null

        public init(from decoder: Decoder) throws {
            let container = try decoder.singleValueContainer()
            if container.decodeNil() { self = .null }
            else if let value = try? container.decode(Bool.self) { self = .bool(value) }
            else if let value = try? container.decode(Double.self) { self = .number(value) }
            else if let value = try? container.decode(String.self) { self = .string(value) }
            else { throw DecodingError.typeMismatch(EventValue.self, .init(codingPath: decoder.codingPath, debugDescription: "Unsupported event value")) }
        }
    }

    public init(taskID: String, seq: Int, taskSeq: Int? = nil, eventType: String, payload: [String: EventValue] = [:]) {
        task_id = taskID
        self.seq = seq
        task_seq = taskSeq
        event_type = eventType
        self.payload = payload
    }
}

public enum OverlayEventDisposition: Equatable, Sendable {
    case applied
    case ignored
    case duplicate
    case gap(expected: Int, received: Int)
    case rejected
}

/// Ordered, replay-safe projection from persisted Supervisor events to the
/// overlay's deliberately small status vocabulary. It never accepts geometry
/// from server/model text; target rectangles are installed from local AX data.
public struct SupervisorOverlayReducer: Sendable {
    public let taskID: String
    public private(set) var lastSequence: Int
    public private(set) var state: OverlayTaskState
    public private(set) var activityLabel: String
    public private(set) var guidanceVisible: Bool

    public init(taskID: String, afterSequence: Int = 0) {
        self.taskID = taskID
        lastSequence = max(0, afterSequence)
        state = .queued
        activityLabel = "Queued"
        guidanceVisible = false
    }

    @discardableResult
    public mutating func apply(_ event: SupervisorOverlayEvent) -> OverlayEventDisposition {
        let taskSequence = event.task_seq ?? event.seq
        guard event.task_id == taskID, event.seq > 0, taskSequence > 0, !event.event_type.isEmpty else { return .rejected }
        guard taskSequence > lastSequence else { return .duplicate }
        if taskSequence != lastSequence + 1 { return .gap(expected: lastSequence + 1, received: taskSequence) }

        guard let projection = Self.project(event) else {
            // Persisted feeds include backend events outside the overlay's
            // display vocabulary. Advance their sequence without rendering
            // arbitrary event names or payload text.
            lastSequence = taskSequence
            return .ignored
        }
        lastSequence = taskSequence
        state = projection.state
        activityLabel = projection.label
        guidanceVisible = projection.guidanceVisible
        return .applied
    }

    private static func project(_ event: SupervisorOverlayEvent) -> (state: OverlayTaskState, label: String, guidanceVisible: Bool)? {
        let payloadState = event.payload["to"]?.stringValue ?? event.payload["state"]?.stringValue
        let mapped = payloadState.flatMap(OverlayTaskState.init(supervisorState:))
        let kind = event.event_type.lowercased()
        let state: OverlayTaskState
        if let mapped { state = mapped }
        else if kind.hasSuffix("waiting_approval") || kind == "approval.created" { state = .awaitingApproval }
        else if kind == "approval.expired" { state = .attentionRequired }
        else if kind == "link_task.approval_rejected" { state = .rejected }
        else if kind.contains("cancel") { state = .cancelled }
        else if kind.hasSuffix("completed") || kind == "approval.execution_completed" { state = .completed }
        else if kind.hasSuffix("failed") || kind == "approval.execution_failed" { state = .failed }
        else if ["task.state", "task.progress", "progress.updated", "agent.thinking", "agent.working", "agent.progress"].contains(kind)
            || kind.hasPrefix("link_task.") || kind.hasPrefix("development.") || kind.hasPrefix("workspace.")
            || kind.hasPrefix("authorization.") || kind.hasPrefix("approval.") || kind.hasPrefix("mac.") || kind.hasPrefix("finder.") || kind.hasPrefix("browser.") {
            state = .running
        } else { return nil }

        let label: String
        if state == .awaitingApproval { label = "Waiting for approval" }
        else if state == .paused { label = "Paused" }
        else if state == .completed { label = "Completed" }
        else if state == .failed { label = "Failed" }
        else if state == .rejected { label = "Rejected" }
        else if state == .cancelled { label = "Cancelled" }
        else if state == .running {
            // Map only known supervisor activity categories. Ignore arbitrary
            // summaries because tool/web output is untrusted display content.
            let safeType = kind
            if safeType == "agent.thinking" { label = "Thinking" }
            else if safeType == "agent.working" { label = "Working" }
            else if safeType.contains("target.identified") { label = "Target identified" }
            else if safeType.contains("research") || safeType.contains("browser") { label = "Researching" }
            else if safeType.contains("test") { label = "Running tests" }
            else if safeType.contains("inspect") || safeType.contains("finder") || safeType.contains("intellij") { label = "Inspecting an authorized app" }
            else if safeType.contains("artifact") || safeType.contains("completed") { label = "Preparing results" }
            else { label = "Working" }
        } else { label = state.displayName }

        return (state, label, state == .running)
    }
}

private extension SupervisorOverlayEvent.EventValue {
    var stringValue: String? {
        if case let .string(value) = self { return value }
        return nil
    }
}

/// Logical display coordinates use a top-left origin. Accessibility bounds are
/// accepted only when fully contained by the selected display; conversion to
/// backing pixels applies that display's own scale, including Retina mixes.
public struct DisplayGeometry: Equatable, Sendable {
    public let id: String
    public let logicalFrame: PixelRect
    public let backingScale: Double

    public init?(id: String, logicalFrame: PixelRect, backingScale: Double) {
        guard !id.isEmpty, logicalFrame.width > 0, logicalFrame.height > 0,
              backingScale.isFinite, backingScale > 0 else { return nil }
        self.id = id
        self.logicalFrame = logicalFrame
        self.backingScale = backingScale
    }
}

public enum DisplayCoordinateMapper {
    public static func backingRect(_ rect: PixelRect, on display: DisplayGeometry) -> PixelRect? {
        guard [rect.x, rect.y, rect.width, rect.height].allSatisfy(\.isFinite), rect.width > 0, rect.height > 0 else { return nil }
        let bounds = display.logicalFrame
        guard rect.x >= bounds.x, rect.y >= bounds.y,
              rect.x + rect.width <= bounds.x + bounds.width,
              rect.y + rect.height <= bounds.y + bounds.height else { return nil }
        let scale = display.backingScale
        return PixelRect(
            x: (rect.x - bounds.x) * scale,
            y: (rect.y - bounds.y) * scale,
            width: rect.width * scale,
            height: rect.height * scale
        )
    }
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
