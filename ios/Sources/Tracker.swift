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
    /// The picture behind every pose: capture time, pixels, and focal length as a fraction of the width.
    /// Called on a background queue.
    var onFrame: ((_ time: Double, _ pixels: CVPixelBuffer, _ focal: Double) -> Void)?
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
        // Smooth motion first, then the shape of a film frame, then resolution up to Full HD.
        func rank(_ format: ARConfiguration.VideoFormat) -> [Double] {
            let size = format.imageResolution
            return [Double(format.framesPerSecond), size.width / size.height > 1.7 ? 1 : 0,
                    size.width <= 1920 ? size.width : 0]
        }
        if let best = ARWorldTrackingConfiguration.supportedVideoFormats
            .max(by: { rank($0).lexicographicallyPrecedes(rank($1)) }) {
            configuration.videoFormat = best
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
        let camera = frame.camera
        onFrame?(frame.timestamp, frame.capturedImage,
                 Double(camera.intrinsics.columns.0.x) / camera.imageResolution.width)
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
            if let onFrame = self?.onFrame, let pixels = Self.fakePicture(at: t) {
                onFrame(t, pixels, 0.8)
            }
            self?.report(.normal)
            self?.onPose?(t, SIMD3(Float(cos(t)) * 0.3, 0, Float(sin(t)) * 0.3),
                          simd_quatf(angle: Float(sin(t)) * 0.2, axis: SIMD3(0, 1, 0)), 2)
        }
        timer.resume()
        self.timer = timer
    }

    /// Flat grey that brightens over two seconds, so a test can tell when a frame was taken.
    private static func fakePicture(at time: Double) -> CVPixelBuffer? {
        var buffer: CVPixelBuffer?
        CVPixelBufferCreate(nil, 640, 360, kCVPixelFormatType_420YpCbCr8BiPlanarFullRange,
                            [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &buffer)
        guard let buffer else { return nil }
        CVPixelBufferLockBaseAddress(buffer, [])
        defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
        // One step of grey is a hundredth of a second, half of what the test tolerates.
        let luma = Int32(25 + 100 * time.truncatingRemainder(dividingBy: 2))
        for (plane, value) in [(0, luma), (1, 128)] {
            memset(CVPixelBufferGetBaseAddressOfPlane(buffer, plane), value,
                   CVPixelBufferGetBytesPerRowOfPlane(buffer, plane) * CVPixelBufferGetHeightOfPlane(buffer, plane))
        }
        return buffer
    }
    #endif
}
