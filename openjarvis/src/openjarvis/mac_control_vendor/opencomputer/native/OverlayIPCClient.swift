import AppKit
import Darwin
import Foundation

/// Read-only subscriber for the local Supervisor Unix socket. The server emits
/// persisted records; this client sends only a one-task subscription and exact
/// sequence acknowledgements, never event content.
final class OverlayIPCClient {
    private let socketPath: String
    private let taskID: String
    private let cursorURL: URL?
    private weak var overlay: ActivityOverlay?
    private let queue = DispatchQueue(label: "com.thozha.overlay-ipc", qos: .utility)
    private let lock = NSLock()
    private var stopped = false
    private var fd: Int32 = -1
    private var didReplayFromBeginning = false

    init(socketPath: String, cursorDirectory: String?, taskID: String, overlay: ActivityOverlay) {
        self.socketPath = socketPath
        self.taskID = taskID
        self.overlay = overlay
        cursorURL = cursorDirectory.map {
            URL(fileURLWithPath: $0, isDirectory: true).appendingPathComponent(taskID + ".cursor")
        }
        queue.async { [weak self] in self?.run() }
    }

    func stop() {
        lock.lock()
        stopped = true
        let openFD = fd
        fd = -1
        lock.unlock()
        if openFD >= 0 { Darwin.shutdown(openFD, SHUT_RDWR); Darwin.close(openFD) }
    }

    private var isStopped: Bool {
        lock.lock(); defer { lock.unlock() }
        return stopped
    }

    private func run() {
        var retry: TimeInterval = 0.25
        while !isStopped {
            guard let socket = connectSocket() else {
                Thread.sleep(forTimeInterval: retry)
                retry = min(8, retry * 2)
                continue
            }
            lock.lock(); fd = socket; lock.unlock()
            let cursors = readCursors()
            var globalCursor = cursors.global
            var taskCursor = cursors.task
            let subscribe: [String:Any] = [
                "type": "subscribe", "task_id": taskID,
                "after_seq": globalCursor, "after_task_seq": taskCursor,
            ]
            guard send(subscribe, to: socket), let greeting = readFrame(from: socket),
                  greeting["type"] as? String == "subscribed",
                  greeting["task_id"] as? String == taskID,
                  (greeting["after_seq"] as? Int) == globalCursor,
                  (greeting["after_task_seq"] as? Int) == taskCursor else {
                closeSocket(socket)
                if isStopped { break }
                Thread.sleep(forTimeInterval: retry)
                retry = min(8, retry * 2)
                continue
            }
            retry = 0.25
            let snapshotState = greeting["state"] as? String
            DispatchQueue.main.sync { [weak self] in
                self?.overlay?.supervisorSubscriptionConnected(
                    taskID: self?.taskID ?? "", globalSequence: globalCursor,
                    taskSequence: taskCursor, state: snapshotState
                )
            }
            var reconnectFromBeginning = false
            while !isStopped, let frame = readFrame(from: socket) {
                switch frame["type"] as? String ?? "" {
                case "event":
                    guard let event = frame["event"] as? [String:Any],
                          event["task_id"] as? String == taskID,
                          let seq = event["seq"] as? Int,
                          let taskSeq = event["task_seq"] as? Int else {
                        closeSocket(socket); break
                    }
                    var accepted = false
                    DispatchQueue.main.sync { [weak self] in
                        guard let self, let overlay = self.overlay else { return }
                        overlay.noteSupervisorEventReceived(globalSequence: seq, taskSequence: taskSeq)
                        accepted = overlay.applySupervisorEvent(event)
                    }
                    guard accepted, send(["type":"ack", "seq":seq, "task_seq":taskSeq], to: socket) else {
                        closeSocket(socket); break
                    }
                    globalCursor = seq
                    taskCursor = taskSeq
                    writeCursors(global: globalCursor, task: taskCursor)
                case "gap":
                    if !didReplayFromBeginning {
                        didReplayFromBeginning = true
                        writeCursors(global: 0, task: 0)
                        DispatchQueue.main.sync { [weak self] in self?.overlay?.supervisorSubscriptionClosed() }
                        reconnectFromBeginning = true
                    } else {
                        DispatchQueue.main.sync { [weak self] in self?.overlay?.supervisorSubscriptionClosed() }
                        stop()
                    }
                    closeSocket(socket)
                case "closed":
                    if frame["reason"] as? String == "terminal" {
                        DispatchQueue.main.sync { [weak self] in self?.overlay?.supervisorSubscriptionEndedTerminal() }
                    } else {
                        DispatchQueue.main.sync { [weak self] in self?.overlay?.supervisorSubscriptionClosed() }
                    }
                    closeSocket(socket)
                    stop()
                case "revoked", "denied", "busy":
                    DispatchQueue.main.sync { [weak self] in self?.overlay?.supervisorSubscriptionClosed() }
                    closeSocket(socket)
                    if frame["type"] as? String != "busy" { stop() }
                default:
                    closeSocket(socket)
                }
                if isStopped || reconnectFromBeginning { break }
            }
            closeSocket(socket)
            if isStopped { break }
            Thread.sleep(forTimeInterval: retry)
            retry = min(8, retry * 2)
        }
    }

    private func readCursors() -> (global: Int, task: Int) {
        guard let cursorURL, let data = try? Data(contentsOf: cursorURL),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String:Int] else { return (0, 0) }
        return (max(0, object["global_seq"] ?? 0), max(0, object["task_seq"] ?? 0))
    }

    private func writeCursors(global: Int, task: Int) {
        guard let cursorURL else { return }
        let directory = cursorURL.deletingLastPathComponent()
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            let data = try JSONSerialization.data(withJSONObject: ["global_seq":global, "task_seq":task], options: [.sortedKeys])
            try data.write(to: cursorURL, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: cursorURL.path)
        } catch { /* replay from the start on the next native connection */ }
    }

    private func connectSocket() -> Int32? {
        var address = sockaddr_un()
        let pathCapacity = MemoryLayout.size(ofValue: address.sun_path)
        guard socketPath.utf8.count < pathCapacity else { return nil }
        let descriptor = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
        guard descriptor >= 0 else { return nil }
        var noSignal: Int32 = 1
        _ = Darwin.setsockopt(descriptor, SOL_SOCKET, SO_NOSIGPIPE, &noSignal, socklen_t(MemoryLayout<Int32>.size))
        address.sun_family = sa_family_t(AF_UNIX)
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let copied = withUnsafeMutablePointer(to: &address.sun_path) { pointer in
            pointer.withMemoryRebound(to: CChar.self, capacity: pathCapacity) {
                strlcpy($0, socketPath, pathCapacity)
            }
        }
        guard copied < pathCapacity else { Darwin.close(descriptor); return nil }
        let result = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(descriptor, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard result == 0 else { Darwin.close(descriptor); return nil }
        return descriptor
    }

    private func closeSocket(_ descriptor: Int32) {
        lock.lock()
        let shouldClose = fd == descriptor
        if shouldClose { fd = -1 }
        lock.unlock()
        guard shouldClose else { return }
        Darwin.shutdown(descriptor, SHUT_RDWR)
        Darwin.close(descriptor)
    }

    private func send(_ value: [String:Any], to descriptor: Int32) -> Bool {
        guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) else { return false }
        var bytes = Array(data) + [0x0A]
        return bytes.withUnsafeMutableBytes { raw in
            guard let base = raw.baseAddress else { return false }
            var offset = 0
            while offset < raw.count {
                let count = Darwin.send(descriptor, base.advanced(by: offset), raw.count - offset, 0)
                if count <= 0 { return false }
                offset += count
            }
            return true
        }
    }

    private func readFrame(from descriptor: Int32) -> [String:Any]? {
        var bytes = [UInt8]()
        bytes.reserveCapacity(512)
        while bytes.count <= 4096 {
            var byte: UInt8 = 0
            let count = Darwin.recv(descriptor, &byte, 1, 0)
            guard count == 1 else { return nil }
            if byte == 0x0A { break }
            bytes.append(byte)
        }
        guard bytes.count <= 4096,
              let object = try? JSONSerialization.jsonObject(with: Data(bytes)) as? [String:Any] else { return nil }
        return object
    }
}
