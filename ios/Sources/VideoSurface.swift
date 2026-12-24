import AVFoundation
import UIKit

/// Shows the H.264 viewfinder stream with as little delay as possible.
final class VideoSurface: @unchecked Sendable {
    final class View: UIView {
        override class var layerClass: AnyClass { AVSampleBufferDisplayLayer.self }
        var display: AVSampleBufferDisplayLayer { layer as! AVSampleBufferDisplayLayer }
    }

    let view: View
    /// Called on the queue that feeds `show` when decoding cannot go on without a key frame.
    var onNeedsKeyFrame: (() -> Void)?

    private let display: AVSampleBufferDisplayLayer
    private var format: CMVideoFormatDescription?
    private var sps: Data?
    private var pps: Data?
    private var askedForKey = Date.distantPast

    @MainActor init() {
        view = View()
        display = view.display
        display.videoGravity = .resizeAspect
    }

    /// Takes one access unit in Annex B form. Returns the picture size once it is known.
    /// Always call from the same serial queue.
    func show(_ data: Data) -> CGSize? {
        var picture = Data(capacity: data.count + 16)
        var isKey = false
        for unit in Self.units(in: data) {
            switch unit[unit.startIndex] & 0x1F {
            case 7 where sps != unit:
                sps = unit
                format = nil
            case 8 where pps != unit:
                pps = unit
                format = nil
            case 1, 5:
                isKey = isKey || unit[unit.startIndex] & 0x1F == 5
                withUnsafeBytes(of: UInt32(unit.count).bigEndian) { picture.append(contentsOf: $0) }
                picture.append(unit)
            default:
                break
            }
        }
        if format == nil { format = makeFormat() }
        if display.status == .failed || display.requiresFlushToResumeDecoding {
            display.flush()
            if !isKey { needKey() }
        }
        guard let format, !picture.isEmpty else {
            needKey()
            return nil
        }
        if let sample = Self.sample(picture, format) { display.enqueue(sample) }
        let size = CMVideoFormatDescriptionGetDimensions(format)
        return CGSize(width: Int(size.width), height: Int(size.height))
    }

    func reset() {
        display.flushAndRemoveImage()
    }

    private func needKey() {
        guard Date().timeIntervalSince(askedForKey) > 0.5 else { return }
        askedForKey = Date()
        onNeedsKeyFrame?()
    }

    private func makeFormat() -> CMVideoFormatDescription? {
        guard let sps, let pps else { return nil }
        var format: CMVideoFormatDescription?
        sps.withUnsafeBytes { s in
            pps.withUnsafeBytes { p in
                let pointers = [s.bindMemory(to: UInt8.self).baseAddress!, p.bindMemory(to: UInt8.self).baseAddress!]
                CMVideoFormatDescriptionCreateFromH264ParameterSets(
                    allocator: nil, parameterSetCount: 2, parameterSetPointers: pointers,
                    parameterSetSizes: [s.count, p.count], nalUnitHeaderLength: 4, formatDescriptionOut: &format)
            }
        }
        return format
    }

    private static func sample(_ data: Data, _ format: CMVideoFormatDescription) -> CMSampleBuffer? {
        var block: CMBlockBuffer?
        guard CMBlockBufferCreateWithMemoryBlock(
            allocator: nil, memoryBlock: nil, blockLength: data.count, blockAllocator: nil, customBlockSource: nil,
            offsetToData: 0, dataLength: data.count, flags: kCMBlockBufferAssureMemoryNowFlag,
            blockBufferOut: &block) == noErr, let block else { return nil }
        let copied = data.withUnsafeBytes {
            CMBlockBufferReplaceDataBytes(with: $0.baseAddress!, blockBuffer: block, offsetIntoDestination: 0,
                                          dataLength: data.count)
        }
        guard copied == noErr else { return nil }
        var sample: CMSampleBuffer?
        var size = data.count
        CMSampleBufferCreateReady(
            allocator: nil, dataBuffer: block, formatDescription: format, sampleCount: 1, sampleTimingEntryCount: 0,
            sampleTimingArray: nil, sampleSizeEntryCount: 1, sampleSizeArray: &size, sampleBufferOut: &sample)
        if let sample,
           let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: true) as? [NSMutableDictionary] {
            attachments.first?[kCMSampleAttachmentKey_DisplayImmediately] = true
        }
        return sample
    }

    /// Splits at 00 00 01 start codes.
    private static func units(in data: Data) -> [Data] {
        let bytes = [UInt8](data)
        var starts: [Int] = []
        var i = 0
        while i + 2 < bytes.count {
            if bytes[i + 2] > 1 {
                i += 3
            } else if bytes[i] == 0, bytes[i + 1] == 0, bytes[i + 2] == 1 {
                starts.append(i + 3)
                i += 3
            } else {
                i += 1
            }
        }
        return starts.enumerated().compactMap { index, start in
            var end = index + 1 < starts.count ? starts[index + 1] - 3 : bytes.count
            while end > start, bytes[end - 1] == 0 { end -= 1 }
            return end > start ? Data(bytes[start..<end]) : nil
        }
    }
}
