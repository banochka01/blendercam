"""Checks the QR and H.264 encoders against independent decoders (opencv, PyAV)."""
import unittest

import av
import cv2
import numpy as np

from test_core import load

qr, video = load("qr"), load("video")


class QrTest(unittest.TestCase):
    def test_decodes(self):
        for text in ("a", "blendercam://c?h=192.168.1.103&p=8765&k=424242",
                     "blendercam://c?h=192.168.100.103,10.10.10.200,172.16.100.100&p=65535&k=000000", "x" * 106):
            for scale in (4, 9):
                m = np.pad(np.array(qr.encode(text), np.uint8), 4)
                image = np.kron(255 * (1 - m), np.ones((scale, scale), np.uint8))
                self.assertEqual(cv2.QRCodeDetector().detectAndDecode(image)[0], text)
        with self.assertRaises(ValueError):
            qr.encode("x" * 107)


class VideoTest(unittest.TestCase):
    def test_roundtrip(self):
        w, h = 960, 540
        encoder = video.H264Encoder(w, h, 30, 75)
        decoder = av.CodecContext.create("h264", "r")
        decoder.flags |= av.codec.context.Flags.low_delay
        colors = [(200, 40, 40, 255), (40, 200, 40, 255), (40, 40, 200, 255), (118, 118, 118, 255)]
        for i in range(8):
            image = np.zeros((h, w, 4), np.uint8)
            for k, color in enumerate(colors):
                image[k // 2 * h // 2:(k // 2 + 1) * h // 2, k % 2 * w // 2:(k % 2 + 1) * w // 2] = color
            image[250:290, 100 + i * 20:140 + i * 20] = 255
            if i == 5:
                encoder.key = True
            unit = encoder.encode(image)
            kinds = [p[0] & 31 for p in unit.replace(b"\0\0\0\1", b"\0\0\1").split(b"\0\0\1")[1:]]
            self.assertEqual({7, 8, 5} <= set(kinds), i in (0, 5), kinds)  # one unit per frame, no delay
            self.assertEqual(sum(k in (1, 5) for k in kinds), 1)
            frames = decoder.decode(av.Packet(unit))
        out = frames[-1].reformat(format="rgb24", src_colorspace="ITU709").to_ndarray()
        for k, color in enumerate(colors):
            got = out[k // 2 * h // 2 + 20, k % 2 * w // 2 + 20]
            self.assertLess(np.abs(got.astype(int) - color[:3]).max(), 8, (got, color))


if __name__ == "__main__":
    unittest.main()
