import SwiftUI
import UIKit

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
    var dof = false
    var focus = 10.0
    var focusObject: String?
    var scale = 1.0
    var smooth = 0.3
    var lockX = false, lockY = false, lockZ = false
    var lockPan = false, lockTilt = false, level = false
}

@MainActor
final class CameraModel: ObservableObject {
    @AppStorage("host") var host = ""
    @AppStorage("port") var port = "8765"
    @AppStorage("code") var code = ""

    @Published private(set) var state = RemoteState()
    @Published private(set) var image: UIImage?
    @Published private(set) var tracking = Tracker.Status.starting
    @Published private(set) var toast: String?
    @Published private(set) var error: String?
    @Published private(set) var isConnecting = false
    @Published private(set) var isLive = false
    @Published private(set) var isReconnecting = false

    private let tracker = Tracker()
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
        if UserDefaults.standard.bool(forKey: "autoconnect") {
            connect()
        }
    }

    var canConnect: Bool { !cleanHost.isEmpty && UInt16(port) != nil && !code.isEmpty }

    /// Russian number pads type a comma where the address needs a dot.
    private var cleanHost: String {
        host.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: ",", with: ".")
    }

    // MARK: Connection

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
                    name: UIDevice.current.name) { [weak self] event in
            self?.receive(event, id: id)
        }
    }

    func disconnect() {
        wantsLive = false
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
        state = RemoteState()
        tracker.stop()
        tracker.onPose = nil
        UIApplication.shared.isIdleTimerDisabled = false
    }

    private nonisolated func receive(_ event: Link.Event, id: Int) {
        if case .frame(let data) = event {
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
            UIApplication.shared.isIdleTimerDisabled = true
            updateOrientation()
            let link = self.link
            tracker.onPose = { time, position, rotation, tracking in
                link?.send(time: time, position: position, rotation: rotation, tracking: tracking)
            }
            tracker.start()
        case .json(let message):
            if message["t"] as? String == "toast" {
                show(message["text"] as? String ?? "")
            } else if message["t"] as? String == "state" {
                merge(message)
            }
        case .failed(let failure):
            link = nil
            failed(failure)
        case .frame:
            break
        }
    }

    private func failed(_ failure: Link.Failure) {
        // Once live, a drop is usually Wi-Fi: keep the screen and try again.
        if isLive, wantsLive, failure == .lost || failure == .unreachable {
            isReconnecting = true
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
        }
    }

    // MARK: State

    private func send(_ message: [String: Any]) {
        link?.send(message)
    }

    private func merge(_ m: [String: Any]) {
        var new = state
        func take<T>(_ key: String, _ path: WritableKeyPath<RemoteState, T>) {
            if let since = edited[key], Date().timeIntervalSince(since) < 0.6 { return }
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
        take("dof", \.dof)
        take("focus", \.focus)
        take("scale", \.scale)
        take("smooth", \.smooth)
        take("lockX", \.lockX)
        take("lockY", \.lockY)
        take("lockZ", \.lockZ)
        take("lockPan", \.lockPan)
        take("lockTilt", \.lockTilt)
        take("level", \.level)
        if new.rec != state.rec {
            UIImpactFeedbackGenerator(style: new.rec ? .heavy : .medium).impactOccurred()
        }
        if !new.video { image = nil }
        if new != state { state = new }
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

    func toggleRecording() { send(["t": "rec", "on": !state.rec]) }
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
