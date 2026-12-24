import simd
import SwiftUI
import UIKit

struct Take: Identifiable, Equatable {
    let id: String
    let name: String
    let seconds: Double
    let clip: Bool
    let active: Bool
    var smooth: Double

    init?(_ m: [String: Any]) {
        guard let id = m["id"] as? String, let name = m["name"] as? String else { return nil }
        self.id = id
        self.name = name
        seconds = m["seconds"] as? Double ?? 0
        clip = m["clip"] as? Bool ?? false
        active = m["active"] as? Bool ?? false
        smooth = m["smooth"] as? Double ?? 0
    }
}

/// What Blender last told us. Field names match `Engine._state` in the add-on.
struct RemoteState: Equatable {
    var camera: String?
    var rec = false
    var hold = false
    var playing = false
    var video = true
    var frame = 1
    var fps = 24.0
    var lens = 50.0
    var ortho = false
    var dof = false
    var focus = 10.0
    var focusObject: String?
    var scale = 1.0
    var smooth = 0.3
    var flySpeed = 2.0
    var torch = false
    var torchPower = 200.0
    var takes: [Take] = []
    var lockX = false, lockY = false, lockZ = false
    var lockPan = false, lockTilt = false, level = false
}

@MainActor
final class CameraModel: ObservableObject {
    @AppStorage("host") var host = ""
    @AppStorage("port") var port = "8765"
    @AppStorage("code") var code = ""
    @AppStorage("countdown") var countdownLength = 3
    @AppStorage("film") var films = false
    @AppStorage("pullSeconds") var pullSeconds = 2.0

    @Published private(set) var state = RemoteState()
    @Published private(set) var image: UIImage?
    /// Set while the H.264 stream is on `surface`.
    @Published private(set) var videoSize: CGSize?
    @Published private(set) var countdown: Int?
    @Published private(set) var uploadProgress: Double?
    /// Distances for focus pulls.
    @Published var focusMarks: [Double?] = [nil, nil]
    @Published private(set) var tracking = Tracker.Status.starting
    /// Metres between the phone and the place where tracking began.
    @Published private(set) var moved = 0.0
    @Published private(set) var toast: String?
    @Published private(set) var error: String?
    @Published private(set) var isConnecting = false
    @Published private(set) var isLive = false
    @Published private(set) var isReconnecting = false

    let surface = VideoSurface()

    private let tracker = Tracker()
    private let recorder = ClipRecorder()
    private var isFilming = false
    private var takeID = ""
    private var upsideDown = false
    private var uploading: String?
    private var uploadAttempts: [String: Int] = [:]
    private var countdownTask: Task<Void, Never>?
    private var velocity = SIMD3<Double>()
    /// Addresses still to try when the QR code listed several.
    private var otherHosts: [String] = []
    private var lastState: [String: Any] = [:]
    private var remergeTask: Task<Void, Never>?
    private var link: Link?
    private var linkID = 0
    private var wantsLive = false
    private var inBackground = false
    /// Fields being edited here: Blender's echo of older values is ignored for a moment.
    private var edited: [String: Date] = [:]
    private var toastTask: Task<Void, Never>?
    private var retryTask: Task<Void, Never>?
    private let decodeQueue = DispatchQueue(label: "decode", qos: .userInteractive)

    init() {
        tracker.onStatus = { [weak self] status in
            MainActor.assumeIsolated { self?.tracking = status }
        }
        NotificationCenter.default.addObserver(
            forName: UIDevice.orientationDidChangeNotification, object: nil, queue: .main) { [weak self] _ in
            // The interface turns a little after the device does.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                MainActor.assumeIsolated { self?.updateOrientation() }
            }
        }
        UIDevice.current.beginGeneratingDeviceOrientationNotifications()
        surface.onNeedsKeyFrame = { [weak self] in
            DispatchQueue.main.async {
                MainActor.assumeIsolated { self?.send(["t": "key"]) }
            }
        }
        tracker.onFrame = { [recorder] in recorder.add(time: $0, pixels: $1, focal: $2) }
        #if targetEnvironment(simulator)
        if UserDefaults.standard.bool(forKey: "autorecord") {
            films = true
            UserDefaults.standard.set(true, forKey: "grid")
        }
        if let link = UserDefaults.standard.string(forKey: "scan"), let url = URL(string: link) {
            scanned(url)
        }
        #endif
    }

    var canConnect: Bool { !cleanHost.isEmpty && UInt16(port) != nil && !code.isEmpty }

    /// Russian number pads type a comma where the address needs a dot.
    private var cleanHost: String {
        host.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: ",", with: ".")
    }

    // MARK: Connection

    /// Reads blendercam://c?h=address,address&p=port&k=code
    func fill(from url: URL) {
        guard !isLive, url.scheme == "blendercam",
              let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems else { return }
        func value(_ name: String) -> String { items.first { $0.name == name }?.value ?? "" }
        let hosts = value("h").split(separator: ",").map(String.init)
        guard let first = hosts.first, UInt16(value("p")) != nil else { return }
        host = first
        port = value("p")
        code = value("k")
        otherHosts = Array(hosts.dropFirst())
        error = nil
    }

    /// A code read by our own scanner connects at once; a link from elsewhere only fills the form.
    func scanned(_ url: URL) {
        fill(from: url)
        connect()
    }

    func connect() {
        guard canConnect, let port = UInt16(port) else { return }
        wantsLive = true
        error = nil
        isConnecting = !isLive
        retryTask?.cancel()
        link?.close()
        linkID += 1
        let id = linkID
        link = Link(host: cleanHost, port: port, code: code.trimmingCharacters(in: .whitespaces),
                    name: UIDevice.current.name, timeout: otherHosts.isEmpty ? 8 : 3) { [weak self] event in
            self?.receive(event, id: id)
        }
    }

    func disconnect() {
        wantsLive = false
        otherHosts = []
        retryTask?.cancel()
        link?.close()
        link = nil
        linkID += 1
        leaveLive()
    }

    private func leaveLive() {
        isLive = false
        isConnecting = false
        isReconnecting = false
        image = nil
        videoSize = nil
        focusMarks = [nil, nil]
        surface.reset()
        stopRecordingLocally()
        state = RemoteState()
        tracker.stop()
        tracker.onPose = nil
        UIApplication.shared.isIdleTimerDisabled = false
    }

    private nonisolated func receive(_ event: Link.Event, id: Int) {
        if case .h264(let data) = event {
            decodeQueue.async {
                let size = self.surface.show(data)
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        guard id == self.linkID else { return }
                        if let size, size != self.videoSize { self.videoSize = size }
                        self.link?.send(["t": "ack"])
                    }
                }
            }
            return
        }
        if case .picture(let data) = event {
            decodeQueue.async {
                let image = UIImage(data: data)?.preparingForDisplay()
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        guard id == self.linkID else { return }
                        if let image { self.image = image }
                        self.link?.send(["t": "ack"])
                    }
                }
            }
            return
        }
        DispatchQueue.main.async {
            MainActor.assumeIsolated {
                guard id == self.linkID else { return }
                self.handle(event)
            }
        }
    }

    private func handle(_ event: Link.Event) {
        switch event {
        case .welcome:
            isConnecting = false
            isReconnecting = false
            isLive = true
            otherHosts = []
            UIApplication.shared.isIdleTimerDisabled = true
            updateOrientation()
            let link = self.link
            var shown = 0.0
            tracker.onPose = { [weak self] time, position, rotation, tracking in
                link?.send(time: time, position: position, rotation: rotation, tracking: tracking)
                guard time - shown > 0.2 else { return }
                shown = time
                let distance = Double(simd_length(position))
                DispatchQueue.main.async {
                    MainActor.assumeIsolated { self?.moved = distance }
                }
            }
            tracker.start()
            uploading = nil
            uploadNext()
            #if targetEnvironment(simulator)
            if UserDefaults.standard.bool(forKey: "autorecord") { autoRecord() }
            #endif
        case .json(let message):
            if message["t"] as? String == "toast" {
                show(message["text"] as? String ?? "")
            } else if message["t"] as? String == "state" {
                merge(message)
            } else if message["t"] as? String == "recDenied" {
                // Wait for this answer however long it takes: a busy Blender may confirm a take late.
                if isFilming, !state.rec {
                    isFilming = false
                    recorder.cancel()
                }
            } else if message["t"] as? String == "clipDone", let id = message["id"] as? String {
                ClipRecorder.remove(id: id)
                uploading = nil
                uploadProgress = nil
                uploadNext()
            }
        case .uploaded(_, let fraction):
            uploadProgress = fraction
        case .failed(let failure):
            link = nil
            failed(failure)
        case .picture, .h264:
            break
        }
    }

    private func failed(_ failure: Link.Failure) {
        uploading = nil
        uploadProgress = nil
        if !isLive, wantsLive, failure == .unreachable, !otherHosts.isEmpty {
            host = otherHosts.removeFirst()
            connect()
            return
        }
        // Once live, a drop is usually Wi-Fi: keep the screen and try again.
        if isLive, wantsLive, failure == .lost || failure == .unreachable {
            isReconnecting = true
            stopRecordingLocally()  // Blender saves its half by itself
            tracker.onPose = nil
            guard !inBackground else { return }
            retryTask = Task {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                if !Task.isCancelled { connect() }
            }
            return
        }
        wantsLive = false
        leaveLive()
        switch failure {
        case .wrongCode: error = "Неверный код. Он показан в Blender на вкладке BlenderCam."
        case .wrongVersion: error = "Версии приложения и аддона не совпадают. Обнови оба."
        case .unreachable:
            error = "Blender не отвечает. Проверь адрес, доступ приложения к локальной сети и брандмауэр Windows."
        case .lost: error = "Связь прервалась."
        }
    }

    func scenePhaseChanged(_ phase: ScenePhase) {
        switch phase {
        case .background:
            inBackground = true
            retryTask?.cancel()
            stopRecordingLocally()
            if isLive { tracker.stop() }
        case .active:
            guard inBackground else { return }
            inBackground = false
            guard isLive else { return }
            // Tracking restarts with a new origin; without this the camera would jump.
            send(["t": "reanchor"])
            tracker.start()
            if isReconnecting { connect() }
        default:
            break
        }
    }

    private func updateOrientation() {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        if let orientation = scenes.first?.interfaceOrientation {
            tracker.setOrientation(orientation)
            upsideDown = orientation == .landscapeLeft
        }
    }

    // MARK: State

    private func send(_ message: [String: Any]) {
        link?.send(message)
    }

    private func merge(_ m: [String: Any]) {
        var new = state
        lastState = m
        var skipped = false
        func isEdited(_ key: String) -> Bool {
            guard let since = edited[key], Date().timeIntervalSince(since) < 0.6 else { return false }
            skipped = true
            return true
        }
        func take<T>(_ key: String, _ path: WritableKeyPath<RemoteState, T>) {
            if isEdited(key) { return }
            if let value = m[key] as? T { new[keyPath: path] = value }
        }
        new.camera = m["camera"] as? String
        new.focusObject = m["focusObject"] as? String
        take("rec", \.rec)
        take("hold", \.hold)
        take("playing", \.playing)
        take("video", \.video)
        take("frame", \.frame)
        take("fps", \.fps)
        take("lens", \.lens)
        take("ortho", \.ortho)
        take("dof", \.dof)
        take("focus", \.focus)
        take("scale", \.scale)
        take("smooth", \.smooth)
        take("flySpeed", \.flySpeed)
        take("torch", \.torch)
        take("torchPower", \.torchPower)
        if let list = m["takes"] as? [[String: Any]], !isEdited("takeSmooth") {
            new.takes = list.compactMap(Take.init)
        }
        take("lockX", \.lockX)
        take("lockY", \.lockY)
        take("lockZ", \.lockZ)
        take("lockPan", \.lockPan)
        take("lockTilt", \.lockTilt)
        take("level", \.level)
        if new.rec != state.rec {
            UIImpactFeedbackGenerator(style: new.rec ? .heavy : .medium).impactOccurred()
            link?.pauseUploads(new.rec)
            if !new.rec { stopRecordingLocally() }
        }
        if !new.video {
            image = nil
            videoSize = nil
        }
        if new != state { state = new }
        if skipped {
            // Blender only reports changes, so look at this one again once the finger is off.
            remergeTask?.cancel()
            remergeTask = Task {
                try? await Task.sleep(nanoseconds: 700_000_000)
                if !Task.isCancelled, isLive { merge(lastState) }
            }
        }
    }

    /// Changes a setting here at once and in Blender right after.
    func set<T>(_ key: String, _ path: WritableKeyPath<RemoteState, T>, _ value: T) {
        edited[key] = Date()
        state[keyPath: path] = value
        send(["t": "set", key: value])
    }

    func binding<T>(_ key: String, _ path: WritableKeyPath<RemoteState, T>) -> Binding<T> {
        Binding(get: { self.state[keyPath: path] }, set: { self.set(key, path, $0) })
    }

    // MARK: Commands

    var activeTake: Take? { state.takes.first(where: \.active) }

    func toggleRecording() {
        if countdown != nil {
            countdownTask?.cancel()
            countdown = nil
        } else if state.rec {
            send(["t": "rec", "on": false])
        } else if countdownLength == 0 {
            startRecording()
        } else {
            countdown = countdownLength
            countdownTask = Task {
                let tick = UIImpactFeedbackGenerator(style: .light)
                while let left = countdown, left > 0 {
                    tick.impactOccurred()
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    if Task.isCancelled { return }
                    countdown = left - 1
                }
                countdown = nil
                startRecording()
            }
        }
    }

    private func startRecording() {
        guard isLive, !isReconnecting else { return }
        // A second tap before Blender has answered must not start another video.
        if !isFilming { takeID = UUID().uuidString }
        if films, !isFilming {
            isFilming = true
            recorder.start(id: takeID, fps: state.fps, upsideDown: upsideDown)
        }
        send(["t": "rec", "on": true, "id": takeID, "clip": isFilming])
    }

    private func stopRecordingLocally() {
        countdownTask?.cancel()
        countdown = nil
        guard isFilming else { return }
        isFilming = false
        recorder.finish { [weak self] in
            MainActor.assumeIsolated { self?.uploadNext() }
        }
    }

    private func uploadNext() {
        guard isLive, !isReconnecting, uploading == nil, let link,
              let clip = ClipRecorder.pending().first(where: { uploadAttempts[$0.id, default: 0] < 3 }) else { return }
        uploading = clip.id
        uploadAttempts[clip.id, default: 0] += 1
        uploadProgress = 0
        link.upload(id: clip.id, file: clip.file, meta: clip.meta)
    }

    func use(_ take: Take) { send(["t": "takeUse", "id": take.id]) }
    func delete(_ take: Take) { send(["t": "takeDelete", "id": take.id]) }

    func setTakeSmooth(_ value: Double) {
        guard let index = state.takes.firstIndex(where: \.active) else { return }
        edited["takeSmooth"] = Date()
        state.takes[index].smooth = value
        send(["t": "takeSmooth", "id": state.takes[index].id, "value": value])
    }

    func fly(right: Double, forward: Double) {
        velocity.x = right
        velocity.y = forward
        sendVelocity()
    }

    func fly(up: Double) {
        velocity.z = up
        sendVelocity()
    }

    private func sendVelocity() {
        send(["t": "fly", "x": velocity.x, "y": velocity.y, "z": velocity.z])
    }

    func pullFocus(to distance: Double) {
        send(["t": "pull", "to": distance, "seconds": pullSeconds])
    }

    #if targetEnvironment(simulator)
    private func autoRecord() {
        Task {
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            startRecording()
            for _ in 0..<100 where !state.rec { try? await Task.sleep(nanoseconds: 100_000_000) }
            try? await Task.sleep(nanoseconds: 4_000_000_000)
            if state.rec { toggleRecording() }
        }
    }
    #endif

    func toggleHold() { send(["t": "hold", "on": !state.hold]) }
    func togglePlay() { send(["t": "play"]) }
    func goHome() { send(["t": "home"]) }
    func focus(atX x: Double, y: Double) { send(["t": "tapFocus", "x": x, "y": y]) }

    private func show(_ text: String) {
        toast = text
        toastTask?.cancel()
        toastTask = Task {
            try? await Task.sleep(nanoseconds: 2_500_000_000)
            if !Task.isCancelled { toast = nil }
        }
    }
}
