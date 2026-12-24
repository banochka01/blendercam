import Foundation
import Network
import simd

/// The connection to the Blender add-on. The wire format is described in addon/blendercam/net.py.
final class Link {
    enum Event {
        case welcome
        case json([String: Any])
        case picture(Data)
        case h264(Data)
        case uploaded(id: String, fraction: Double)
        case failed(Failure)
    }

    enum Failure: Equatable {
        case wrongCode, wrongVersion, unreachable, lost
    }

    private enum Kind { static let json: UInt8 = 1, pose: UInt8 = 2, jpeg: UInt8 = 3, h264: UInt8 = 4, clip: UInt8 = 5 }
    private static let maxMessage = 16 * 1024 * 1024

    private let queue = DispatchQueue(label: "link", qos: .userInteractive)
    private let connection: NWConnection
    private let onEvent: (Event) -> Void
    // Everything below is touched on `queue` only.
    private var welcomed = false
    private var finished = false
    private var posesInFlight = 0
    private var uploadsPaused = false

    /// `onEvent` is called on a background queue. `.failed` comes at most once and is the last event.
    init(host: String, port: UInt16, code: String, name: String, timeout: Double,
         onEvent: @escaping (Event) -> Void) {
        self.onEvent = onEvent
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        tcp.connectionTimeout = max(1, Int(timeout))
        connection = NWConnection(host: NWEndpoint.Host(host), port: NWEndpoint.Port(rawValue: port) ?? 8765,
                                  using: NWParameters(tls: nil, tcp: tcp))
        connection.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                self.write(["t": "hello", "v": 2, "code": code, "name": name, "video": ["h264"]])
                self.readHeader()
            case .failed:
                self.finish(self.welcomed ? .lost : .unreachable)
            default:
                break
            }
        }
        connection.start(queue: queue)
        // `.waiting` (no route, refused, no local network permission yet) may recover by itself,
        // so only give up after a while.
        queue.asyncAfter(deadline: .now() + timeout) { [weak self] in
            guard let self, !self.welcomed else { return }
            self.finish(.unreachable)
        }
    }

    func close() {
        queue.async {
            self.finished = true
            self.connection.cancel()
        }
    }

    func send(_ message: [String: Any]) {
        queue.async { self.write(message) }
    }

    func send(time: Double, position: SIMD3<Float>, rotation: simd_quatf, tracking: UInt8) {
        queue.async {
            // A stalled network: drop new poses rather than pile them up.
            guard self.welcomed, !self.finished, self.posesInFlight < 120 else { return }
            var data = Data(capacity: 37)
            withUnsafeBytes(of: time.bitPattern.littleEndian) { data.append(contentsOf: $0) }
            let q = rotation.vector
            for value in [position.x, position.y, position.z, q.x, q.y, q.z, q.w] {
                withUnsafeBytes(of: value.bitPattern.littleEndian) { data.append(contentsOf: $0) }
            }
            data.append(tracking)
            self.posesInFlight += 1
            self.connection.send(content: Self.pack(Kind.pose, data), completion: .contentProcessed { _ in
                self.posesInFlight -= 1
            })
        }
    }

    /// Uploads wait while a take is being recorded, so the pose stream has the network to itself.
    func pauseUploads(_ paused: Bool) {
        queue.async { self.uploadsPaused = paused }
    }

    func upload(id: String, file: URL, meta: [String: Any]) {
        queue.async {
            guard let handle = try? FileHandle(forReadingFrom: file),
                  let size = try? handle.seekToEnd(), size > 0 else { return }
            try? handle.seek(toOffset: 0)
            var message = meta
            message["t"] = "clip"
            message["size"] = size
            self.write(message)
            self.sendChunk(id: id, handle: handle, sent: 0, size: size)
        }
    }

    private func sendChunk(id: String, handle: FileHandle, sent: UInt64, size: UInt64) {
        guard !finished, sent < size else { return }
        guard !uploadsPaused else {
            queue.asyncAfter(deadline: .now() + 0.3) { self.sendChunk(id: id, handle: handle, sent: sent, size: size) }
            return
        }
        let count = Int(min(128 * 1024, size - sent))
        guard let data = try? handle.read(upToCount: count), data.count == count else {
            finish(.lost)
            return
        }
        // The next piece goes out only after this one, leaving room for poses in between.
        connection.send(content: Self.pack(Kind.clip, data), completion: .contentProcessed { [weak self] error in
            guard let self, error == nil else { return }
            let total = sent + UInt64(count)
            self.onEvent(.uploaded(id: id, fraction: Double(total) / Double(size)))
            self.sendChunk(id: id, handle: handle, sent: total, size: size)
        })
    }

    private static func pack(_ kind: UInt8, _ payload: Data) -> Data {
        var data = Data(capacity: payload.count + 5)
        withUnsafeBytes(of: UInt32(payload.count + 1).bigEndian) { data.append(contentsOf: $0) }
        data.append(kind)
        data.append(payload)
        return data
    }

    private func write(_ message: [String: Any]) {
        guard !finished, let data = try? JSONSerialization.data(withJSONObject: message) else { return }
        connection.send(content: Self.pack(Kind.json, data), completion: .contentProcessed { _ in })
    }

    private func finish(_ failure: Failure) {
        guard !finished else { return }
        finished = true
        connection.cancel()
        onEvent(.failed(failure))
    }

    private func read(_ count: Int, then: @escaping (Data) -> Void) {
        connection.receive(minimumIncompleteLength: count, maximumLength: count) { [weak self] data, _, _, _ in
            guard let self, !self.finished else { return }
            guard let data, data.count == count else {
                self.finish(self.welcomed ? .lost : .unreachable)
                return
            }
            then(data)
        }
    }

    private func readHeader() {
        read(5) { [weak self] header in
            guard let self else { return }
            let size = header.prefix(4).reduce(0) { $0 << 8 | Int($1) } - 1
            let kind = header[header.startIndex + 4]
            guard size > 0, size <= Self.maxMessage else {
                self.finish(.lost)
                return
            }
            self.read(size) { [weak self] payload in
                self?.handle(kind, payload)
                self?.readHeader()
            }
        }
    }

    private func handle(_ kind: UInt8, _ payload: Data) {
        if kind == Kind.jpeg {
            onEvent(.picture(payload))
            return
        }
        if kind == Kind.h264 {
            onEvent(.h264(payload))
            return
        }
        guard kind == Kind.json,
              let message = try? JSONSerialization.jsonObject(with: payload) as? [String: Any] else { return }
        switch message["t"] as? String {
        case "welcome":
            welcomed = true
            onEvent(.welcome)
        case "denied":
            finish(message["reason"] as? String == "version" ? .wrongVersion : .wrongCode)
        default:
            onEvent(.json(message))
        }
    }
}
