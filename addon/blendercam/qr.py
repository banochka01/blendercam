# SPDX-License-Identifier: GPL-3.0-or-later
"""A small QR encoder: byte mode, error correction L, versions 1 to 5 (up to 106 bytes)."""

_BLOCKS = {1: (19, 7), 2: (34, 10), 3: (55, 15), 4: (80, 20), 5: (108, 26)}  # data, correction

_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _EXP[_i + 255] = _x
    _LOG[_x] = _i
    _x = _x << 1 ^ (0x11D if _x & 0x80 else 0)


def _mul(a, b):
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _correction(data, count):
    generator = [1]
    for i in range(count):
        generator = [a ^ b for a, b in zip(generator + [0],
                                           [0] + [_mul(g, _EXP[i]) for g in generator])]
    rest = list(data) + [0] * count
    for i in range(len(data)):
        factor = rest[i]
        for j, g in enumerate(generator):
            rest[i + j] ^= _mul(g, factor)
    return rest[-count:]


_MASKS = [
    lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: r * c % 2 + r * c % 3 == 0, lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0,
]


def _penalty(m):
    n, score = len(m), 0
    finder = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    for lines in (m, [list(c) for c in zip(*m)]):
        for line in lines:
            run = 1
            for a, b in zip(line, line[1:] + [None]):
                if a == b:
                    run += 1
                    continue
                if run >= 5:
                    score += run - 2
                run = 1
            for i in range(n - 10):
                if line[i:i + 11] in (finder, finder[::-1]):
                    score += 40
    for r in range(n - 1):
        for c in range(n - 1):
            if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    dark = sum(map(sum, m)) * 100 / (n * n)
    return score + int(abs(dark - 50) // 5) * 10


def encode(text):
    """Returns a square matrix of 0 and 1 (1 is dark), without the quiet zone."""
    raw = text.encode()
    version = next((v for v, (size, _) in _BLOCKS.items() if len(raw) + 2 <= size), None)
    if version is None:
        raise ValueError("text is too long for a QR code")
    size, ec = _BLOCKS[version]
    bits = f"0100{len(raw):08b}" + "".join(f"{b:08b}" for b in raw)
    bits += "0" * min(4, size * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [0xEC, 0x11] * size
    data = data[:size]
    stream = [int(b) for byte in data + _correction(data, ec) for b in f"{byte:08b}"]

    n = 17 + 4 * version
    grid = [[None] * n for _ in range(n)]

    def square(row, col, radius, rings):
        for r in range(row - radius, row + radius + 1):
            for c in range(col - radius, col + radius + 1):
                if 0 <= r < n and 0 <= c < n:
                    grid[r][c] = int(max(abs(r - row), abs(c - col)) in rings)

    for row, col in ((3, 3), (3, n - 4), (n - 4, 3)):
        square(row, col, 4, (0, 1, 3))
    if version > 1:
        square(n - 7, n - 7, 2, (0, 2))
    for i in range(8, n - 8):
        grid[6][i] = grid[i][6] = (i + 1) % 2
    grid[n - 8][8] = 1

    def place_format(target, mask):
        value = 0b01 << 3 | mask
        rest = value << 10
        for i in range(4, -1, -1):
            if rest >> (i + 10) & 1:
                rest ^= 0x537 << i
        code = (value << 10 | rest) ^ 0x5412
        first = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
                 (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
        second = [(n - 1 - i, 8) for i in range(7)] + [(8, n - 8 + i) for i in range(8)]
        for i in range(15):
            bit = code >> (14 - i) & 1
            for r, c in (first[i], second[i]):
                target[r][c] = bit

    place_format(grid, 0)  # reserve the area
    cells, up, col = [], True, n - 1
    while col > 0:
        col -= col == 6
        for r in (range(n - 1, -1, -1) if up else range(n)):
            cells += [(r, c) for c in (col, col - 1) if grid[r][c] is None]
        up, col = not up, col - 2
    stream += [0] * (len(cells) - len(stream))

    best = None
    for index, mask in enumerate(_MASKS):
        candidate = [row[:] for row in grid]
        for (r, c), bit in zip(cells, stream):
            candidate[r][c] = bit ^ mask(r, c)
        place_format(candidate, index)
        score = _penalty(candidate)
        if best is None or score < best[0]:
            best = score, candidate
    return best[1]
