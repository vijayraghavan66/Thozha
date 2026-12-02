import AppKit
import ApplicationServices

// These windows are visual annotations, never input or activation targets.
class AnnotationPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
    init(size: NSSize) {
        super.init(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        ignoresMouseEvents = true
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        level = .statusBar
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        animationBehavior = .none
    }
}

/// Bounding-box panel for guidance. Like the ghost panel it cannot activate,
/// receive input, or appear in the Accessibility tree.
final class TargetHighlightPanel: AnnotationPanel {
    init() {
        super.init(size: NSSize(width: 1, height: 1))
        hasShadow = false
        setAccessibilityHidden(true)
        let view = TargetHighlightView(frame: NSRect(origin: .zero, size: frame.size))
        view.autoresizingMask = [.width, .height]
        contentView = view
    }
}

func elementFrame(_ element: AXUIElement) -> CGRect? {
    guard let p = attribute(element, kAXPositionAttribute), CFGetTypeID(p) == AXValueGetTypeID(),
          let s = attribute(element, kAXSizeAttribute), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
    var point = CGPoint.zero; var size = CGSize.zero
    guard AXValueGetValue(unsafeBitCast(p, to: AXValue.self), .cgPoint, &point),
          AXValueGetValue(unsafeBitCast(s, to: AXValue.self), .cgSize, &size),
          size.width > 0, size.height > 0 else { return nil }
    return CGRect(origin: point, size: size)
}
func axElement(_ value: CFTypeRef?) -> AXUIElement? {
    guard let value = value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
    return unsafeBitCast(value, to: AXUIElement.self)
}
func cleanLabel(_ value: String, limit: Int = 100) -> String {
    String(value.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) && ![0x202A,0x202B,0x202D,0x202E,0x202C,0x2066,0x2067,0x2068,0x2069].contains(Int($0.value)) }.prefix(limit))
}
enum OverlaySupervisorState: String {
    case queued = "CREATED", planning = "PLANNING", running = "RUNNING", verifying = "VERIFYING"
    case awaitingApproval = "WAITING_APPROVAL", paused = "PAUSED"
    case attentionRequired = "NEEDS_REVIEW", expired = "EXPIRED"
    case completed = "COMPLETED", failed = "FAILED", rejected = "REJECTED", cancelled = "CANCELLED"
    var isAttentionRequired: Bool { self == .attentionRequired || self == .expired }
}
struct AgentIdentity {
    let name: String
    let bundle: String?
    let color: NSColor
    init(_ raw: String) {
        let value = raw.lowercased()
        if value.contains("claude") { name = "Claude"; bundle = "com.anthropic.claudefordesktop"; color = NSColor(srgbRed:0.93,green:0.60,blue:0.43,alpha:1) }
        else if value.contains("grok") { name = "Grok"; bundle = "com.anysphere.sand"; color = NSColor(srgbRed:0.76,green:0.70,blue:1,alpha:1) }
        else if value.contains("codex") || value.contains("chatgpt") || value.contains("openai") { name = "ChatGPT"; bundle = "com.openai.codex"; color = NSColor(srgbRed:0.43,green:0.85,blue:0.71,alpha:1) }
        else { name = cleanLabel(raw.isEmpty ? "Agent" : raw, limit: 24); bundle = nil; color = .systemTeal }
    }
    var icon: NSImage? {
        guard let bundle = bundle, let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundle) else { return nil }
        return NSWorkspace.shared.icon(forFile: url.path)
    }
}

@MainActor
final class ActivityOverlay {
    let panel = AnnotationPanel(size:NSSize(width:ActivityView.pillWidth,height:ActivityView.pillHeight))
    let ghost = AnnotationPanel(size:GhostView.size)
    let highlight = TargetHighlightPanel()
    let glass = NSVisualEffectView()
    let view = ActivityView()
    let ghostView = GhostView()
    let sessionID = "\(getpid())-\(UUID().uuidString)"
    let registry = URL(fileURLWithPath:NSTemporaryDirectory()).appendingPathComponent("cc.opencomputer.activity-\(getuid())",isDirectory:true)
    var app: NSRunningApplication?
    var foregroundPreparing = false
    var window: AXUIElement?
    var targetElement: AXUIElement?
    var pointOffset: CGPoint?
    var windowID: CGWindowID?
    var lastRegistryWrite = Date.distantPast
    var lastWindowRefresh = Date.distantPast
    var lastHover = Date.distantPast
    var active = false
    var ghostReason = "idle"
    var row = 0
    var offset: CGFloat = 0
    var timer: Timer?
    var ghostMotion = GhostMotion()
    var lastGhostX: CGFloat?
    var enabled = ProcessInfo.processInfo.environment["OPENCOMPUTER_OVERLAY"] != "0"
    /// Guidance-only mode never accepts overlay pointer or accessibility actions.
    var guidanceOnly = ProcessInfo.processInfo.environment["THOZHA_OVERLAY_GUIDANCE_ONLY"] == "1"
    /// Seconds without a request before the indicator hides by itself; 0 keeps it up until `release`.
    /// Agents often end a task without calling release, and the helper lives as long as the MCP client,
    /// so without this the pill would sit in the corner for the rest of the client's session.
    var idleTimeout: TimeInterval = ActivityOverlay.idleSetting(ProcessInfo.processInfo.environment["OPENCOMPUTER_OVERLAY_IDLE"])
    var lastActivity = Date()
    /// Requests in flight. A slow action never counts as idle.
    var busy = 0
    var registryReady = false
    var supervisorTaskID: String?
    var supervisorTaskSequence = 0
    var supervisorGlobalSequence = 0
    var supervisorTaskActive = false
    var supervisorIPCConnected = false
    var supervisorLastReceivedGlobalSequence = 0
    var supervisorLastReceivedTaskSequence = 0
    var supervisorLastIPCError = ""
    /// The person pressed Take over: mutations are refused until they press Resume.
    /// Survives release, so an agent cannot end the pause by finishing its session.
    var paused = false
    /// Serial of the newest step, so a failed request can mark only the steps it started.
    var stepSerial = 0
    var revealFrom: CGFloat = 0
    var revealTo: CGFloat = 0
    var revealStart: TimeInterval = 0
    var cardHeight: CGFloat = 0
    var masks: [Int:NSImage] = [:]
    var actionTitles: [String] = []
    /// Called when the person hands control back, so the helper drops snapshots taken before.
    var onResume: (() -> Void)?
    let pointerLocation: () -> NSPoint
    var sessionURL: URL { registry.appendingPathComponent(sessionID + ".json") }
    init(pointer: @escaping () -> NSPoint = { NSEvent.mouseLocation }) {
        pointerLocation = pointer
        glass.material = .popover
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.frame = NSRect(origin:.zero,size:panel.frame.size)
        glass.autoresizingMask = [.width,.height]
        view.frame = glass.bounds
        view.autoresizingMask = [.width,.height]
        glass.addSubview(view)
        panel.contentView = glass
        ghostView.frame = NSRect(origin:.zero,size:ghost.frame.size); ghost.contentView = ghostView
        panel.title = "OpenComputer activity"; ghost.title = "OpenComputer ghost cursor"
        ghost.hasShadow = false
        ghost.setAccessibilityHidden(true)
        ghostView.setAccessibilityHidden(true)
        panel.setAccessibilityLabel("OpenComputer activity. Hover to expand.")
        view.onButton = { [weak self] button in MainActor.assumeIsolated { self?.press(button) } }
        view.guidanceOnly = guidanceOnly
        applyMask()
        do {
            try FileManager.default.createDirectory(at:registry,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
            let attrs = try FileManager.default.attributesOfItem(atPath:registry.path)
            registryReady = attrs[.type] as? FileAttributeType == .typeDirectory && (attrs[.ownerAccountID] as? NSNumber)?.uint32Value == getuid()
        } catch { registryReady = false }
        configure(ProcessInfo.processInfo.environment["OPENCOMPUTER_AGENT"] ?? "Agent")
    }
    private func startTimer() {
        guard enabled, timer == nil else { return }
        timer = Timer.scheduledTimer(withTimeInterval:1.0/30.0,repeats:true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
    }
    private func stopTimer() {
        timer?.invalidate()
        timer = nil
    }
    static func idleSetting(_ value: String?) -> TimeInterval {
        guard let value = value, let seconds = Double(value.trimmingCharacters(in:.whitespaces)), seconds.isFinite, seconds >= 0 else { return 20 }
        return seconds
    }
    func begin() { busy += 1; lastActivity = Date() }
    func end() { busy = max(0,busy - 1); lastActivity = Date() }
    func prepareForeground(appName: String, action: String) {
        if !active { view.startedAt = Date(); view.steps = [] }
        app = nil; window = nil; pointOffset = nil; windowID = nil
        foregroundPreparing = true; active = true; lastActivity = Date()
        startTimer()
        view.appName = cleanLabel(appName,limit:50)
        view.appIcon = nil
        view.action = cleanLabel(action); view.blocked = false
        record(view.action)
        tick()
    }
    func configure(_ label: String) {
        view.agent = AgentIdentity(label); view.agentIcon = view.agent.icon
        ghostView.tint = view.agent.color; ghostView.name = view.agent.name
        view.needsDisplay = true; ghostView.needsDisplay = true
    }
    func track(_ target: NSRunningApplication, element: AXUIElement? = nil, title: String? = nil, captureWindowID: CGWindowID? = nil, captureFrame: CGRect? = nil, action: String) {
        let changed = app?.processIdentifier != target.processIdentifier
        if !active { view.startedAt = Date(); view.steps = [] }
        app = target; foregroundPreparing = false; active = true; lastActivity = Date()
        startTimer()
        view.appName = cleanLabel(target.localizedName ?? target.bundleIdentifier ?? "App",limit:50)
        if changed { view.appIcon = target.bundleURL.map { NSWorkspace.shared.icon(forFile:$0.path) }; pointOffset = nil; window = nil; windowID = nil }
        let root = AXUIElementCreateApplication(target.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.15)
        var selectedWindow = element.flatMap { owningWindow($0) }
            ?? axElement(attribute(root,kAXFocusedWindowAttribute))
            ?? (attribute(root,kAXWindowsAttribute) as? [AXUIElement])?.first
        if let captureFrame = captureFrame {
            selectedWindow = (attribute(root,kAXWindowsAttribute) as? [AXUIElement])?.first {
                guard let rect = elementFrame($0) else { return false }
                return abs(rect.minX-captureFrame.minX) < 3 && abs(rect.minY-captureFrame.minY) < 3 && abs(rect.width-captureFrame.width) < 3 && abs(rect.height-captureFrame.height) < 3
            }
            if selectedWindow == nil { window = nil; pointOffset = nil }
        }
        if let selectedWindow = selectedWindow {
            if window == nil || !CFEqual(window!,selectedWindow) { pointOffset = nil; windowID = nil }
            window = selectedWindow
        }
        if let title = title { view.windowTitle = cleanLabel(title) }
        else if let window = window { view.windowTitle = cleanLabel(attribute(window,kAXTitleAttribute) as? String ?? "") }
        if let captureWindowID = captureWindowID { windowID = captureWindowID }
        if let element = element, let rect = elementFrame(element), let window = window, let frame = elementFrame(window) {
            targetElement = element
            pointOffset = CGPoint(x:rect.midX-frame.minX,y:rect.midY-frame.minY)
            ghostView.pulseUntil = Date().addingTimeInterval(0.6)
        } else {
            targetElement = nil
            highlight.orderOut(nil)
        }
        view.action = cleanLabel(action); view.blocked = false
        record(view.action)
        lastWindowRefresh = .distantPast
        tick()
    }
    /// Adds a step to the card's timeline; repeating the current step only clears its wait.
    func record(_ text: String) {
        if let last = view.steps.indices.last, view.steps[last].open {
            if view.steps[last].text == text { view.steps[last].state = .running; view.steps[last].detail = nil; return }
            view.steps[last].state = .done
        }
        stepSerial += 1
        view.steps.append(ActivityStep(text:text,detail:nil,state:.running,started:Date(),serial:stepSerial))
        if view.steps.count > 8 { view.steps.removeFirst(view.steps.count - 8) }
    }
    func markWaiting(_ reason: String) {
        view.blocked = true; view.action = cleanLabel(reason)
        if let last = view.steps.indices.last, view.steps[last].open { view.steps[last].state = .waiting; view.steps[last].detail = cleanLabel(reason) }
        view.needsDisplay = true
    }
    /// Shows why a request that started steps did not finish them.
    func settle(since serial: Int, code: String) {
        guard let last = view.steps.indices.last, view.steps[last].serial > serial, view.steps[last].open else { return }
        let reasons = ["PAUSED_BY_USER":"stopped, you took over","TARGET_CHANGED":"the page changed",
                       "STALE_ELEMENT":"the control is gone","STALE_SNAPSHOT":"needs a fresh look","UNSUPPORTED_ACTION":"not supported here",
                       "SECURE_FIELD":"secure field","FOCUS_UNSAFE":"would steal focus"]
        switch code {
        case "USER_BUSY": return
        default:
            view.steps[last].state = .failed
            view.steps[last].detail = reasons[code] ?? code.lowercased().replacingOccurrences(of:"_",with:" ")
        }
        view.needsDisplay = true
    }
    func press(_ button: CardButton) {
        switch button {
        case .takeOver: takeOver()
        case .resume: resume()
        }
        tick()
    }
    func takeOver() {
        paused = true
        if let last = view.steps.indices.last, view.steps[last].open { view.steps[last].state = .done }
        view.needsDisplay = true
    }
    func resume() {
        paused = false; view.blocked = false; view.needsDisplay = true
        // The person may have changed anything while they had control.
        onResume?()
    }
    /// Refuses a mutation while the person has taken over, and shows them how to resume.
    func ensureNotPaused(_ target: NSRunningApplication?) throws {
        guard paused else { return }
        if !active, let target { track(target,action:"Waiting for you to resume") }
        throw Failure(code:"PAUSED_BY_USER",message:"The person pressed Take over on the activity indicator, so nothing was dispatched. Actions stay refused until they press Resume there. Ask them in chat if you need to continue, then observe again before acting.",details:["dispatched":false])
    }
    func release(preserveSupervisorCursor: Bool = false) {
        stopTimer()
        active = false; app = nil; foregroundPreparing = false; window = nil; targetElement = nil; pointOffset = nil; windowID = nil
        supervisorTaskActive = false
        if !preserveSupervisorCursor {
            supervisorTaskID = nil; supervisorTaskSequence = 0; supervisorGlobalSequence = 0
        }
        view.supervisorStatus = nil
        panel.orderOut(nil); ghost.orderOut(nil); highlight.orderOut(nil); view.expanded = false
        revealFrom = 0; revealTo = 0; view.reveal = 0; cardHeight = 0
        view.steps = []; view.blocked = false
        ghostMotion = GhostMotion(); lastGhostX = nil
        if registryReady { try? FileManager.default.removeItem(at:sessionURL) }
    }
    func shutdown() { release() }
    func updateRegistry(force: Bool = false) {
        guard registryReady, force || Date().timeIntervalSince(lastRegistryWrite) > 0.5 else { return }
        lastRegistryWrite = Date()
        let height = view.expanded ? Double(view.expandedHeight) : Double(ActivityView.pillHeight)
        let record: [String:Any] = ["pid":getpid(),"updated":Date().timeIntervalSince1970,"expanded":view.expanded,"height":height]
        if let data = try? JSONSerialization.data(withJSONObject:record) {
            try? data.write(to:sessionURL,options:.atomic)
            try? FileManager.default.setAttributes([.posixPermissions:0o600],ofItemAtPath:sessionURL.path)
        }
        let files = (try? FileManager.default.contentsOfDirectory(at:registry,includingPropertiesForKeys:nil)) ?? []
        var peers: [(String,CGFloat)] = []
        for file in files where file.pathExtension == "json" {
            guard let data = try? Data(contentsOf:file), let record = try? JSONSerialization.jsonObject(with:data) as? [String:Any],
                  let pid = record["pid"] as? Int32, let updated = record["updated"] as? Double,
                  Date().timeIntervalSince1970-updated < 3, kill(pid,0) == 0 else { continue }
            // Older helpers report only expanded/collapsed.
            let fallback: CGFloat = (record["expanded"] as? Bool ?? false) ? 84 : 30
            peers.append((file.deletingPathExtension().lastPathComponent,(record["height"] as? Double).map { CGFloat($0) } ?? fallback))
        }
        peers.sort { $0.0 < $1.0 }
        row = peers.firstIndex(where:{$0.0 == sessionID}) ?? 0
        offset = peers.prefix(row).reduce(0) { $0 + $1.1 + 8 }
    }
    func animateReveal(to target: CGFloat) {
        revealFrom = currentReveal(); revealTo = target; revealStart = Date.timeIntervalSinceReferenceDate
    }
    func currentReveal() -> CGFloat {
        let duration = revealTo > revealFrom ? 0.28 : 0.18
        return revealFrom + (revealTo - revealFrom) * easeOut(CGFloat((Date.timeIntervalSinceReferenceDate - revealStart) / duration))
    }
    func applyMask() {
        let radius = Int(ActivityView.radius(view.reveal).rounded())
        if masks[radius] == nil { masks[radius] = ActivityOverlay.mask(radius:CGFloat(radius)) }
        glass.maskImage = masks[radius]
    }
    /// A stretchable rounded rectangle, so the glass keeps its corners at any size.
    static func mask(radius: CGFloat) -> NSImage {
        let edge = radius * 2 + 1
        let image = NSImage(size:NSSize(width:edge,height:edge),flipped:false) { rect in
            NSColor.black.setFill(); NSBezierPath(roundedRect:rect,xRadius:radius,yRadius:radius).fill(); return true
        }
        image.capInsets = NSEdgeInsets(top:radius,left:radius,bottom:radius,right:radius)
        image.resizingMode = .stretch
        return image
    }
    func tick() {
        guard enabled, active else { return }
        if let app, app.isTerminated { release(); return }
        if app == nil && !foregroundPreparing {
            release()
            return
        }
        let now = Date()
        view.paused = paused
        // Polling the pointer gives hover behavior without the dots ever taking a click.
        let pointer = guidanceOnly ? NSPoint(x:-1,y:-1) : pointerLocation()
        if !guidanceOnly && panel.isVisible && panel.frame.insetBy(dx:-5,dy:-5).contains(pointer) { lastHover = now }
        // Nothing has happened for a while: the task is over even if the agent never called release.
        // Kept up while a request runs, a question waits for an answer (or for the agent's retry to pick
        // the answer up), or the pointer is on the card. A pause survives this like it survives release:
        // the card comes back with Resume if the agent acts again.
        if !supervisorTaskActive, idleTimeout > 0, busy == 0, now.timeIntervalSince(lastActivity) > idleTimeout, now.timeIntervalSince(lastHover) > 1 {
            release(); return
        }
        let expanded = !guidanceOnly && now.timeIntervalSince(lastHover) < 0.25
        if view.expanded != expanded { view.expanded = expanded; animateReveal(to:expanded ? 1 : 0); updateRegistry(force:true) }
        updateRegistry()
        view.advanceHold(now:now)
        // Assistive apps can stop or decline, never grant: Allow needs a person's held click.
        let offered = guidanceOnly ? [] : view.buttons.filter { !$0.needsHold }
        let titles = offered.map { $0.title }
        if titles != actionTitles {
            actionTitles = titles
            view.setAccessibilityCustomActions(offered.map { button in
                NSAccessibilityCustomAction(name:button.title) { [weak self] in _ = MainActor.assumeIsolated { self?.press(button) }; return true }
            })
        }
        let reveal = currentReveal()
        view.reveal = reveal
        guard let screen = NSScreen.screens.first else { return }
        let frame = screen.visibleFrame
        // Height changes glide instead of jumping.
        cardHeight = cardHeight == 0 || reveal < 0.05 ? view.expandedHeight : cardHeight + (view.expandedHeight - cardHeight) * 0.3
        if abs(cardHeight - view.expandedHeight) < 0.5 { cardHeight = view.expandedHeight }
        let compactWidth: CGFloat = guidanceOnly ? 196 : ActivityView.pillWidth
        let size = NSSize(width:round(compactWidth + (ActivityView.cardWidth - compactWidth) * reveal),
                          height:round(ActivityView.pillHeight + (cardHeight - ActivityView.pillHeight) * reveal))
        let target = NSRect(x:frame.maxX-size.width-16,y:frame.maxY-size.height-12-offset,width:size.width,height:size.height)
        if panel.frame != target {
            panel.setFrame(target,display:true)
            applyMask()
            panel.invalidateShadow()
        }
        view.guidanceOnly = guidanceOnly
        // Only the fully open card takes clicks, for its buttons. The dots and the ghost never do.
        panel.ignoresMouseEvents = guidanceOnly || !(view.expanded && reveal > 0.95)
        view.hovered = guidanceOnly
            ? nil
            : view.button(at:NSPoint(x:pointer.x - panel.frame.minX,y:panel.frame.maxY - pointer.y))
        if !panel.isVisible { panel.orderFrontRegardless() }
        view.needsDisplay = true
        if app != nil && Date().timeIntervalSince(lastWindowRefresh) >= 0.15 {
            lastWindowRefresh = Date(); refreshGhost()
        }
        if ghost.isVisible, let point = ghostMotion.position(at:Date.timeIntervalSinceReferenceDate) {
            // Lean a little into horizontal travel, then settle upright.
            let dx = lastGhostX.map { point.x - $0 } ?? 0
            lastGhostX = point.x
            ghostView.tilt += (max(-9,min(9,dx * 0.8)) - ghostView.tilt) * 0.18
            ghost.setFrameOrigin(point)
        } else { lastGhostX = nil; ghostView.tilt = 0 }
        ghostView.needsDisplay = true
    }
    func refreshGhost() {
        guard let app = app, !app.isHidden, let window = window, let frame = elementFrame(window),
              (attribute(window,kAXMinimizedAttribute) as? Bool) != true else { ghostReason = "hidden-or-no-window"; ghost.orderOut(nil); highlight.orderOut(nil); return }
        let title = cleanLabel(attribute(window,kAXTitleAttribute) as? String ?? "")
        if !title.isEmpty { view.windowTitle = title }
        let offset = pointOffset ?? CGPoint(x:min(40,frame.width/2),y:min(65,frame.height/2))
        let point = CGPoint(x:frame.minX+offset.x,y:frame.minY+offset.y)
        guard frame.contains(point) else { ghostReason = "point-outside-window"; ghost.orderOut(nil); return }
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly,.excludeDesktopElements], kCGNullWindowID) as? [[String:Any]] ?? []
        let onScreen = windows.contains { info in
            guard (info[kCGWindowOwnerPID as String] as? Int32) == app.processIdentifier,
                  let bounds = info[kCGWindowBounds as String] as? [String:Any],
                  let rect = CGRect(dictionaryRepresentation:bounds as CFDictionary) else { return false }
            return abs(rect.minX-frame.minX) < 3 && abs(rect.minY-frame.minY) < 3 && abs(rect.width-frame.width) < 3 && abs(rect.height-frame.height) < 3
        }
        // AX hit-testing respects transparent system windows (for example Dock's full-screen surface).
        // Only inspect the hit owner's PID/window identity; never read another app's content.
        var hit: AXUIElement?
        let result = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(),Float(point.x),Float(point.y),&hit)
        var hitPID: pid_t = 0
        if let hit = hit { AXUIElementGetPid(hit,&hitPID) }
        var sameWindow = false
        if let hit = hit, hitPID == app.processIdentifier {
            let hitWindow = axElement(attribute(hit,kAXWindowAttribute)) ?? ((attribute(hit,kAXRoleAttribute) as? String) == kAXWindowRole ? hit : nil)
            sameWindow = hitWindow.map { CFEqual($0,window) } ?? false
        }
        let visible = onScreen && result == .success && hitPID == app.processIdentifier && sameWindow
        ghostReason = visible ? "visible" : !onScreen ? "offscreen" : result != .success ? "hit-test-unavailable" : "occluded"
        guard visible, let primary = NSScreen.screens.first else { ghost.orderOut(nil); highlight.orderOut(nil); return }
        refreshHighlight(on: app)
        let cocoa = CGPoint(x:point.x,y:primary.frame.maxY-point.y)
        let origin = NSPoint(x:cocoa.x-GhostView.tip.x,y:cocoa.y-ghost.frame.height+GhostView.tip.y)
        ghostMotion.move(to:origin,at:Date.timeIntervalSinceReferenceDate,snap:!ghost.isVisible)
        if let point = ghostMotion.position(at:Date.timeIntervalSinceReferenceDate) { ghost.setFrameOrigin(point) }
        if !ghost.isVisible { ghost.orderFrontRegardless() }
    }
    func refreshHighlight(on app: NSRunningApplication) {
        guard guidanceOnly, let targetElement = targetElement,
              let rect = elementFrame(targetElement), rect.width >= 2, rect.height >= 2
        else { highlight.orderOut(nil); return }
        var targetPID: pid_t = 0
        guard AXUIElementGetPid(targetElement, &targetPID) == .success,
              targetPID == app.processIdentifier else { highlight.orderOut(nil); return }
        // AX uses a top-left origin; AppKit uses bottom-left. The primary
        // display's top edge anchors the global conversion for every screen.
        let primaryTop = NSScreen.screens.first?.frame.maxY ?? 0
        let panelRect = NSRect(x: rect.minX, y: primaryTop - rect.maxY, width: rect.width, height: rect.height).insetBy(dx: -3, dy: -3)
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(NSPoint(x: panelRect.midX, y: panelRect.midY)) }) else {
            highlight.orderOut(nil)
            return
        }
        guard screen.frame.intersects(panelRect), panelRect.width.isFinite, panelRect.height.isFinite else {
            highlight.orderOut(nil)
            return
        }
        if highlight.frame != panelRect { highlight.setFrame(panelRect, display: true) }
        if let view = highlight.contentView as? TargetHighlightView {
            view.tint = ghostView.tint
            view.needsDisplay = true
        }
        if !highlight.isVisible { highlight.orderFrontRegardless() }
    }
    func state() -> [String:Any] {
        ["enabled":enabled,"active":active,"agent":view.agent.name,"app":app?.bundleIdentifier ?? "", "action":view.action,"windowTitle":view.windowTitle,
         "pillVisible":panel.isVisible,"ghostVisible":ghost.isVisible,"targetHighlightVisible":highlight.isVisible,"ghostFloating":ghost.isVisible && ghostMotion.isFloating(at:Date.timeIntervalSinceReferenceDate),"ghostReason":ghostReason,"expanded":view.expanded,"stackRow":row,
         "nonActivating":!panel.canBecomeKey && !panel.canBecomeMain && !ghost.canBecomeKey,
         "paused":paused,"idleTimeout":idleTimeout,"guidanceOnly":guidanceOnly,"supervisorIPCConnected":supervisorIPCConnected,"supervisorLastReceivedGlobalSequence":supervisorLastReceivedGlobalSequence,"supervisorLastReceivedTaskSequence":supervisorLastReceivedTaskSequence,"supervisorLastIPCError":supervisorLastIPCError,"supervisorTaskId":supervisorTaskID ?? "","supervisorTaskSequence":supervisorTaskSequence,"supervisorTaskActive":supervisorTaskActive,"steps":view.steps.count,"controlsInteractive":!panel.ignoresMouseEvents,
         "clickThrough":panel.ignoresMouseEvents && ghost.ignoresMouseEvents,
         "pillWindowId":panel.windowNumber,"ghostWindowId":ghost.windowNumber,
         "pillFrame":["screenY":(NSScreen.screens.first?.frame.maxY ?? 0)-panel.frame.maxY,"x":panel.frame.minX,"y":panel.frame.minY,"width":panel.frame.width,"height":panel.frame.height],
         "buttons":buttonCenters()]
    }
    /// Apply one event received from the authenticated local Supervisor bridge.
    /// The expected task ID is fixed by the MCP process environment before the
    /// helper starts; event content can never switch the subscription.
    func applySupervisorEvent(_ event: [String:Any]) -> Bool {
        let expected = ProcessInfo.processInfo.environment["JARVIS_SUPERVISOR_TASK_ID"] ?? ""
        guard guidanceOnly else { supervisorLastIPCError = "guidance_mode_disabled"; return false }
        guard !expected.isEmpty, event["task_id"] as? String == expected else { supervisorLastIPCError = "task_binding_mismatch"; return false }
        guard let seq = event["seq"] as? Int, seq > 0,
              let taskSeq = event["task_seq"] as? Int, taskSeq > 0,
              let kind = event["event_type"] as? String else { supervisorLastIPCError = "invalid_event_frame"; return false }
        if taskSeq <= supervisorTaskSequence { return true }
        guard taskSeq == supervisorTaskSequence + 1 else { supervisorLastIPCError = "task_sequence_gap"; return false }
        let payload = event["payload"] as? [String:Any] ?? [:]
        let stateValue = (payload["state"] as? String ?? "").uppercased()
        let state = stateValue.isEmpty ? nil : OverlaySupervisorState(rawValue: stateValue)
        let normalizedKind = kind.lowercased()
        if normalizedKind == "overlay.noop" { return recordSupervisorCursor(taskID: expected, seq: seq, taskSeq: taskSeq) }

        let status: String
        if normalizedKind == "task.cancelled" || state == .cancelled {
            supervisorTaskSequence = taskSeq; supervisorGlobalSequence = seq
            release(preserveSupervisorCursor: true)
            return true
        } else if normalizedKind == "approval.expired" || state?.isAttentionRequired == true {
            status = "Attention required"
        } else if normalizedKind.contains("waiting_approval") || normalizedKind == "approval.created" || state == .awaitingApproval {
            status = "Waiting for approval"
        } else if state == .paused {
            status = "Paused"
        } else if state == .completed || normalizedKind.hasSuffix(".completed") {
            status = "Completed"
        } else if state == .failed || normalizedKind.hasSuffix(".failed") {
            status = "Failed"
        } else if state == .rejected || normalizedKind == "link_task.approval_rejected" {
            status = "Rejected"
        } else if normalizedKind == "agent.thinking" {
            status = "Thinking"
        } else if normalizedKind == "mac.target.identified" {
            status = "Target identified"
        } else if normalizedKind.contains("research") || normalizedKind.contains("browser") {
            status = "Researching"
        } else if normalizedKind.contains("test") {
            status = "Running tests"
        } else if normalizedKind.contains("inspect") || normalizedKind.contains("finder") || normalizedKind.contains("intellij") {
            status = "Inspecting an authorized app"
        } else if state == .queued || state == .planning {
            status = stateValue == "PLANNING" ? "Planning" : "Queued"
        } else {
            status = "Working"
        }

        supervisorTaskID = expected
        supervisorTaskSequence = taskSeq
        supervisorGlobalSequence = seq
        supervisorTaskActive = state != .completed && state != .failed && state != .rejected
            && !normalizedKind.hasSuffix(".completed") && !normalizedKind.hasSuffix(".failed")
        if !active { view.startedAt = Date(); view.steps = [] }
        active = true; foregroundPreparing = true; lastActivity = Date()
        view.supervisorStatus = status
        view.action = status
        view.blocked = state == .awaitingApproval || state?.isAttentionRequired == true
        startTimer()
        tick()
        if !supervisorTaskActive {
            DispatchQueue.main.asyncAfter(deadline: .now() + 4) { [weak self] in
                guard let self, self.supervisorTaskID == expected, self.supervisorTaskSequence == taskSeq else { return }
                self.release()
            }
        }
        return true
    }
    func noteSupervisorEventReceived(globalSequence: Int, taskSequence: Int) {
        supervisorLastReceivedGlobalSequence = globalSequence
        supervisorLastReceivedTaskSequence = taskSequence
        supervisorLastIPCError = ""
    }
    func noteSupervisorEventRejected() { supervisorLastIPCError = "overlay_reducer_rejected" }
    private func recordSupervisorCursor(taskID: String, seq: Int, taskSeq: Int) -> Bool {
        supervisorTaskID = taskID
        supervisorGlobalSequence = seq
        supervisorTaskSequence = taskSeq
        return true
    }
    private func scheduleTerminalHide(taskID: String, taskSequence: Int) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) { [weak self] in
            guard let self, self.supervisorTaskID == taskID, self.supervisorTaskSequence == taskSequence else { return }
            self.release()
        }
    }
    func supervisorSubscriptionConnected(taskID: String, globalSequence: Int, taskSequence: Int, state: String?) {
        let expected = ProcessInfo.processInfo.environment["JARVIS_SUPERVISOR_TASK_ID"] ?? ""
        guard !expected.isEmpty, taskID == expected, globalSequence >= 0, taskSequence >= 0 else { return }
        supervisorIPCConnected = true
        supervisorTaskID = taskID
        supervisorGlobalSequence = globalSequence
        supervisorTaskSequence = taskSequence
        guard let state, let mapped = OverlaySupervisorState(rawValue: state.uppercased()) else { return }
        guard mapped != .queued else { return }
        let label: String
        switch mapped {
        case .planning: label = "Planning"
        case .awaitingApproval: label = "Waiting for approval"
        case .paused: label = "Paused"
        case .attentionRequired, .expired: label = "Attention required"
        case .completed: label = "Completed"
        case .failed: label = "Failed"
        case .rejected: label = "Rejected"
        case .cancelled: return
        case .running, .verifying: label = "Working"
        case .queued: return
        }
        supervisorTaskActive = mapped == .planning || mapped == .running || mapped == .verifying
            || mapped == .awaitingApproval || mapped == .paused || mapped.isAttentionRequired
        active = true; foregroundPreparing = true; lastActivity = Date()
        view.supervisorStatus = label; view.action = label
        view.blocked = mapped == .awaitingApproval || mapped.isAttentionRequired
        startTimer()
        tick()
        if !supervisorTaskActive { scheduleTerminalHide(taskID: taskID, taskSequence: taskSequence) }
    }
    func supervisorSubscriptionEndedTerminal() {
        supervisorIPCConnected = false
        if !supervisorTaskActive && view.supervisorStatus == nil { release() }
    }
    func supervisorSubscriptionClosed() { supervisorIPCConnected = false; release() }
    /// Centers of the open card's buttons in screen points from the top left, for tests and the demo.
    func buttonCenters() -> [[String:Any]] {
        guard view.expanded, view.reveal > 0.9 else { return [] }
        let top = (NSScreen.screens.first?.frame.maxY ?? 0) - panel.frame.maxY
        return view.buttonFrames().map { ["title":$0.0.title,"x":panel.frame.minX + $0.1.midX,"y":top + $0.1.midY] }
    }
}
