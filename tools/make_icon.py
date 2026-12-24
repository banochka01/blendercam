"""Draws the app icon: a viewfinder frame around a record dot. No dependencies."""
import math
import pathlib
import struct
import zlib

N = 1024
OUT = pathlib.Path(__file__).parent.parent / "ios/Resources/Assets.xcassets/AppIcon.appiconset/icon.png"
BG, LINE, DOT = (22, 23, 25), (240, 240, 238), (242, 140, 40)


def coverage(d):
    return min(max(0.5 - d, 0.0), 1.0)


def segment(px, py, ax, ay, bx, by, r):
    t = max(0, min(1, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2)))
    return math.hypot(px - ax - t * (bx - ax), py - ay - t * (by - ay)) - r


rows = bytearray()
for y in range(N):
    rows.append(0)
    for x in range(N):
        # The four corners are mirror images of one.
        qx, qy = abs(x - 511.5), abs(y - 511.5)
        d = min(segment(qx, qy, 330, 250, 170, 250, 26), segment(qx, qy, 330, 250, 330, 120, 26))
        color = BG
        for d, c in ((d, LINE), (math.hypot(qx, qy) - 112, DOT)):
            a = coverage(d)
            if a:
                color = tuple(round(p + (q - p) * a) for p, q in zip(color, c))
        rows += bytes(color)


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


OUT.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", N, N, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))
