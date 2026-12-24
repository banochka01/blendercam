import AVFoundation
import VideoToolbox

/// Films what the phone's camera sees during a take, at the scene's frame rate, and notes when
/// each frame was exposed so that Blender can match the virtual camera to it exactly.
///
/// Every clip is a pair of files in Documents, `<id>.mp4` and `<id>.json`, which stay there until
/// Blender confirms it has the video.
final class ClipRecorder: @unchecked Sendable {
    struct Clip {
        let id: String
        let file: URL
        let meta: [String: Any]
    }

    private let queue = DispatchQueue(label: "clip", qos: .userInitiated)
    private let lock = NSLock()
    private var active = false
    // Everything below is touched on `queue` only.
    private var id = ""
    private var fps = 24.0
    private var upsideDown = false
    private var writer: AVAssetWriter?
    private var input: AVAssetWriterInput?
    private var adaptor: AVAssetWriterInputPixelBufferAdaptor?
    private var rotation: VTPixelRotationSession?
    private var times: [Double] = []
    private var focals: [Double] = []

    private static var folder: URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
    }

    func start(id: String, fps: Double, upsideDown: Bool) {
        lock.withLock { active = true }
        queue.async {
            self.id = id
            self.fps = max(1, fps)
            self.upsideDown = upsideDown
            self.writer = nil
            self.times = []
            self.focals = []
        }
    }

    /// Call for every camera frame; does nothing unless recording.
    func add(time: Double, pixels: CVPixelBuffer, focal: Double) {
        guard lock.withLock({ active }) else { return }
        queue.async { self.write(time, pixels, focal) }
    }

    func cancel() {
        lock.withLock { active = false }
        queue.async {
            self.writer?.cancelWriting()
            self.writer = nil
        }
    }

    /// `done` is called on the main queue.
    func finish(done: @escaping () -> Void) {
        lock.withLock { active = false }
        queue.async {
            guard let writer = self.writer, writer.status == .writing, !self.times.isEmpty else {
                self.writer = nil
                return
            }
            self.writer = nil
            self.rotation = nil
            let meta: [String: Any] = ["id": self.id, "times": self.times, "fx": self.focals]
            let note = Self.folder.appendingPathComponent(self.id + ".json")
            self.input?.markAsFinished()
            writer.finishWriting {
                guard writer.status == .completed,
                      let data = try? JSONSerialization.data(withJSONObject: meta) else { return }
                try? data.write(to: note)
                DispatchQueue.main.async(execute: done)
            }
        }
    }

    static func pending() -> [Clip] {
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        return files.filter { $0.pathExtension == "json" }.compactMap { note in
            let file = note.deletingPathExtension().appendingPathExtension("mp4")
            guard FileManager.default.fileExists(atPath: file.path), let data = try? Data(contentsOf: note),
                  let meta = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let id = meta["id"] as? String else { return nil }
            return Clip(id: id, file: file, meta: meta)
        }
    }

    static func remove(id: String) {
        for clip in pending() where clip.id == id {
            try? FileManager.default.removeItem(at: clip.file)
            try? FileManager.default.removeItem(at: clip.file.deletingPathExtension().appendingPathExtension("json"))
        }
    }

    private func write(_ time: Double, _ source: CVPixelBuffer, _ focal: Double) {
        if writer == nil {
            guard times.isEmpty, open(like: source) else { return }
        }
        guard let input, let adaptor, let writer, writer.status == .writing else { return }
        let first = times.first ?? time
        // Constant frame rate: the camera frame closest to each tick, repeated if the camera stalled.
        while time >= first + Double(times.count) / fps - 1.0 / 120, input.isReadyForMoreMediaData {
            guard let pixels = upsideDown ? rotated(source, adaptor) : source else { return }
            let at = CMTime(seconds: Double(times.count) / fps, preferredTimescale: 90_000)
            guard adaptor.append(pixels, withPresentationTime: at) else { return }
            times.append(time)
            focals.append(focal)
        }
    }

    private func open(like pixels: CVPixelBuffer) -> Bool {
        let width = CVPixelBufferGetWidth(pixels), height = CVPixelBufferGetHeight(pixels)
        let file = Self.folder.appendingPathComponent(id + ".mp4")
        try? FileManager.default.removeItem(at: file)
        guard let writer = try? AVAssetWriter(outputURL: file, fileType: .mp4) else { return false }
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height,
            AVVideoCompressionPropertiesKey: [
                AVVideoAverageBitRateKey: width * height * 10,
                AVVideoAllowFrameReorderingKey: false,
                AVVideoMaxKeyFrameIntervalDurationKey: 1,
            ],
        ])
        input.expectsMediaDataInRealTime = true
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: CVPixelBufferGetPixelFormatType(pixels),
            kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height,
        ])
        writer.add(input)
        guard writer.startWriting() else { return false }
        writer.startSession(atSourceTime: .zero)
        (self.writer, self.input, self.adaptor) = (writer, input, adaptor)
        return true
    }

    /// The sensor is upright only when the phone lies on one of its two sides.
    private func rotated(_ source: CVPixelBuffer, _ adaptor: AVAssetWriterInputPixelBufferAdaptor) -> CVPixelBuffer? {
        if rotation == nil {
            VTPixelRotationSessionCreate(nil, &rotation)
            if let rotation {
                VTSessionSetProperty(rotation, key: kVTPixelRotationPropertyKey_Rotation, value: kVTRotation_180)
            }
        }
        guard let rotation, let pool = adaptor.pixelBufferPool else { return nil }
        var target: CVPixelBuffer?
        CVPixelBufferPoolCreatePixelBuffer(nil, pool, &target)
        guard let target, VTPixelRotationSessionRotateImage(rotation, source, target) == noErr else { return nil }
        return target
    }
}
