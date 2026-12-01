import AppKit

struct KeyStroke { let code: CGKeyCode; let flags: CGEventFlags }

// Key events are posted to one process, never to the session, so they cannot reach
// the app the person is using. They carry their own modifier state for the same reason.
enum Keys {
    static let codes: [String: CGKeyCode] = [
        "a":0,"s":1,"d":2,"f":3,"h":4,"g":5,"z":6,"x":7,"c":8,"v":9,"b":11,"q":12,"w":13,"e":14,"r":15,"y":16,"t":17,
        "1":18,"2":19,"3":20,"4":21,"6":22,"5":23,"=":24,"9":25,"7":26,"-":27,"8":28,"0":29,"]":30,"o":31,"u":32,"[":33,
        "i":34,"p":35,"l":37,"j":38,"'":39,"k":40,";":41,"\\":42,",":43,"/":44,"n":45,"m":46,".":47,"`":50,
        "return":36,"enter":36,"tab":48,"space":49,"delete":51,"backspace":51,"escape":53,"esc":53,
        "forwarddelete":117,"home":115,"end":119,"pageup":116,"pagedown":121,
        "left":123,"right":124,"down":125,"up":126,
        "f1":122,"f2":120,"f3":99,"f4":118,"f5":96,"f6":97,"f7":98,"f8":100,"f9":101,"f10":109,"f11":103,"f12":111,
        "plus":24,"minus":27,
    ]
    // Names for keys a menu shortcut gives by key code rather than by character.
    static let names: [CGKeyCode: String] = [
        36:"Return",48:"Tab",49:"Space",51:"Delete",53:"Escape",117:"ForwardDelete",115:"Home",119:"End",116:"PageUp",121:"PageDown",
        123:"Left",124:"Right",125:"Down",126:"Up",122:"F1",120:"F2",99:"F3",118:"F4",96:"F5",97:"F6",98:"F7",100:"F8",101:"F9",109:"F10",103:"F11",111:"F12",
    ]
    static let modifiers: [String: CGEventFlags] = [
        "cmd":.maskCommand,"command":.maskCommand,"meta":.maskCommand,"ctrl":.maskControl,"control":.maskControl,
        "alt":.maskAlternate,"option":.maskAlternate,"opt":.maskAlternate,"shift":.maskShift,"fn":.maskSecondaryFn,
    ]
    static func parse(_ spec: String) throws -> KeyStroke {
        let parts = spec.lowercased().split(separator:"+").map { $0.trimmingCharacters(in:.whitespaces) }
        guard let name = parts.last, let code = codes[name] else {
            try fail("INVALID_ARGUMENT","Unknown key \"\(spec)\". Use names like Return, Tab, Escape, Space, Delete, Up, PageDown, F5, or a character, with optional cmd/ctrl/alt/shift modifiers joined by +, e.g. cmd+shift+t.")
        }
        var flags: CGEventFlags = []
        for part in parts.dropLast() {
            guard let flag = modifiers[part] else { try fail("INVALID_ARGUMENT","Unknown modifier \"\(part)\". Use cmd, ctrl, alt, shift, or fn.") }
            flags.insert(flag)
        }
        if (123...126).contains(code) { flags.insert([.maskNumericPad,.maskSecondaryFn]) }
        else if [115,116,117,119,121].contains(code) || name.hasPrefix("f") && name.count > 1 { flags.insert(.maskSecondaryFn) }
        return KeyStroke(code:code,flags:flags)
    }
    static func post(_ stroke: KeyStroke, to pid: pid_t, count: Int = 1) {
        let source = CGEventSource(stateID:.privateState)
        for _ in 0..<count {
            for down in [true,false] {
                guard let event = CGEvent(keyboardEventSource:source,virtualKey:stroke.code,keyDown:down) else { continue }
                event.flags = stroke.flags
                event.postToPid(pid)
                usleep(1500)
            }
        }
    }
    static func type(_ text: String, to pid: pid_t) {
        let source = CGEventSource(stateID:.privateState)
        for character in text {
            if character.isNewline { post(KeyStroke(code:36,flags:[]),to:pid); continue }
            if character == "\t" { post(KeyStroke(code:48,flags:[]),to:pid); continue }
            let units = Array(String(character).utf16)
            for down in [true,false] {
                guard let event = CGEvent(keyboardEventSource:source,virtualKey:0,keyDown:down) else { continue }
                event.flags = []
                event.keyboardSetUnicodeString(stringLength:units.count,unicodeString:units)
                event.postToPid(pid)
            }
            usleep(700)
        }
    }
}

enum Pointer {
    static func post(_ point: CGPoint, button: String?, count: Int = 1) throws {
        let source = CGEventSource(stateID: .privateState)
        guard let source else { try fail("INPUT_UNAVAILABLE", "Could not create a private mouse event source.") }
        let move = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left)
        guard let move else { try fail("INPUT_UNAVAILABLE", "Could not create a mouse movement event.") }
        move.post(tap: .cghidEventTap)
        guard let button else { return }
        let mouseButton: CGMouseButton = button == "right" ? .right : .left
        let down: CGEventType = button == "right" ? .rightMouseDown : .leftMouseDown
        let up: CGEventType = button == "right" ? .rightMouseUp : .leftMouseUp
        let clicks = min(2, max(1, count))
        for index in 1...clicks {
            guard let press = CGEvent(mouseEventSource: source, mouseType: down, mouseCursorPosition: point, mouseButton: mouseButton),
                  let release = CGEvent(mouseEventSource: source, mouseType: up, mouseCursorPosition: point, mouseButton: mouseButton) else {
                try fail("INPUT_UNAVAILABLE", "Could not create a mouse click event.")
            }
            press.setIntegerValueField(.mouseEventClickState, value: Int64(index))
            release.setIntegerValueField(.mouseEventClickState, value: Int64(index))
            press.post(tap: .cghidEventTap)
            usleep(12_000)
            release.post(tap: .cghidEventTap)
            usleep(12_000)
        }
    }

    static func drag(from start: CGPoint, to end: CGPoint) throws {
        guard let source = CGEventSource(stateID: .privateState),
              let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: start, mouseButton: .left),
              let release = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: end, mouseButton: .left) else {
            try fail("INPUT_UNAVAILABLE", "Could not create the guarded drag events.")
        }
        CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: start, mouseButton: .left)?.post(tap: .cghidEventTap)
        down.post(tap: .cghidEventTap)
        defer { release.post(tap: .cghidEventTap) }
        for step in 1...16 {
            let fraction = CGFloat(step) / 16
            let point = CGPoint(
                x: start.x + (end.x - start.x) * fraction,
                y: start.y + (end.y - start.y) * fraction
            )
            CGEvent(mouseEventSource: source, mouseType: .leftMouseDragged, mouseCursorPosition: point, mouseButton: .left)?.post(tap: .cghidEventTap)
            usleep(8_000)
        }
    }
}
