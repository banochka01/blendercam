# SPDX-License-Identifier: GPL-3.0-or-later
"""Low-latency H.264 for the viewfinder. Needs PyAV, which ships with the Windows package."""
from fractions import Fraction

try:
    import av
    from av.video.reformatter import ColorRange, Colorspace
except ImportError:
    av = None

available = av is not None


class H264Encoder:
    """Every encode() returns one complete access unit in Annex B form."""

    def __init__(self, width, height, fps, quality):
        self.size = (width, height)
        self.quality = quality
        self.count = 0
        self.key = True
        self.codec = codec = av.CodecContext.create("libx264", "w")
        codec.width, codec.height = width, height
        codec.pix_fmt = "yuv420p"
        codec.time_base = Fraction(1, fps)
        codec.framerate = Fraction(fps, 1)
        codec.gop_size = fps * 2
        codec.thread_count = 4
        codec.options = {
            "preset": "superfast", "tune": "zerolatency", "profile": "main",
            "crf": str(round(38 - quality / 5)),  # 75 -> 23
            # Whole-frame slices only, and SPS/PPS with every key frame for a phone joining late.
            "x264-params": "repeat-headers=1:sliced-threads=0:threads=1:"
                           "colorprim=bt709:transfer=iec61966-2-1:colormatrix=bt709",
        }

    def encode(self, rgba):
        frame = av.VideoFrame.from_ndarray(rgba, format="rgba").reformat(
            format="yuv420p", dst_colorspace=Colorspace.ITU709, dst_color_range=ColorRange.MPEG)
        frame.pts = self.count
        if self.key:
            frame.pict_type = av.video.frame.PictureType.I
            self.key = False
        self.count += 1
        return b"".join(bytes(packet) for packet in self.codec.encode(frame))
