import ARKit
import UIKit

/// Follows the phone in space and reports its pose for every camera frame.
final class Tracker: NSObject, ARSessionDelegate {
    enum Status: Equatable {
        case starting, normal, tooDark, tooFast, noDetail, denied, unsupported
    }

    typealias PoseHandler = (_ time: Double, _ position: SIMD3<Float>, _ rotation: simd_quatf, _ tracking: UInt8) -> Void

    /// Called on a background queue.
    var onPose: PoseHandler?
    /// Called on the main queue, only when the status changes.
    var onStatus: ((Status) -> Void)?

    private let queue = DispatchQueue(label: "tracker", qos: .userInteractive)
    private let session = ARSession()
    private let lock = NSLock()
    private var orientation = UIInterfaceOrientation.landscapeRight
    private var status: Status?
    #if targetEnvironment(simulator)
    private var timer: DispatchSourceTimer?
    #endif

    override init() {
        super.init()
        session.delegate = self
        session.delegateQueue = queue
    }

    func setOrientation(_ value: UIInterfaceOrientation) {
        guard value.isLandscape else { return }
        lock.withLock { orientation = value }
    }

    /// Always starts from scratch. Blender re-anchors, so a new world origin does not matter.
    func start() {
        #if targetEnvironment(simulator)
        startFake()
        #else
        guard ARWorldTrackingConfiguration.isSupported else {
            report(.unsupported)
            return
        }
        let configuration = ARWorldTrackingConfiguration()
        configuration.worldAlignment = .gravity
        let formats = ARWorldTrackingConfiguration.supportedVideoFormats
        if let fps = formats.map(\.framesPerSecond).max(),
           let format = formats.first(where: { $0.framesPerSecond == fps }) {
            configuration.videoFormat = format
        }
        session.run(configuration, options: [.resetTracking, .removeExistingAnchors])
        #endif
    }

    func stop() {
        #if targetEnvironment(simulator)
        timer?.cancel()
        timer = nil
        #endif
        session.pause()
    }

    func session(_ session: ARSession, didUpdate frame: ARFrame) {
        let tracking: UInt8
        switch frame.camera.trackingState {
        case .normal:
            tracking = 2
            report(.normal)
        case .limited(let reason):
            // Before the first fix the pose is meaningless; later on it is still usable.
            if case .initializing = reason { tracking = 0 } else { tracking = 1 }
            switch reason {
            case .excessiveMotion: report(.tooFast)
            case .insufficientFeatures:
                report((frame.lightEstimate?.ambientIntensity ?? 1000) < 200 ? .tooDark : .noDetail)
            default: report(.starting)
            }
        case .notAvailable:
            tracking = 0
            report(.starting)
        }
        let orientation = lock.withLock { self.orientation }
        // Relative to how the screen is held, so "up" on the screen is up in Blender.
        let pose = frame.camera.viewMatrix(for: orientation).inverse
        let position = SIMD3(pose.columns.3.x, pose.columns.3.y, pose.columns.3.z)
        onPose?(frame.timestamp, position, simd_quatf(pose).normalized, tracking)
    }

    func session(_ session: ARSession, didFailWithError error: Error) {
        report((error as? ARError)?.code == .cameraUnauthorized ? .denied : .unsupported)
    }

    private func report(_ new: Status) {
        let changed = lock.withLock { () -> Bool in
            defer { status = new }
            return status != new
        }
        guard changed else { return }
        DispatchQueue.main.async { self.onStatus?(new) }
    }

    #if targetEnvironment(simulator)
    /// The simulator has no camera, so walk in a circle to exercise the rest of the app.
    private func startFake() {
        timer?.cancel()
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now(), repeating: 1.0 / 60)
        timer.setEventHandler { [weak self] in
            let t = ProcessInfo.processInfo.systemUptime
            self?.report(.normal)
            self?.onPose?(t, SIMD3(Float(cos(t)) * 0.3, 0, Float(sin(t)) * 0.3),
                          simd_quatf(angle: Float(sin(t)) * 0.2, axis: SIMD3(0, 1, 0)), 2)
        }
        timer.resume()
        self.timer = timer
    }
    #endif
}
