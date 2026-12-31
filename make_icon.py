"""Draws companion.ico: a red pen stroke on a light page. Standard library only.

python make_icon.py
"""

import math
import struct
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)
BACK, PAGE, STROKE = (47, 95, 174), (244, 245, 247), (229, 56, 59)
LINE = [(0.26, 0.68), (0.38, 0.48), (0.50, 0.58), (0.62, 0.62), (0.75, 0.32)]


def rounded(x: float, y: float, inset: float, radius: float) -> bool:
    dx = max(inset + radius - x, x - (1 - inset - radius), 0)
    dy = max(inset + radius - y, y - (1 - inset - radius), 0)
    return inset <= x <= 1 - inset and inset <= y <= 1 - inset and math.hypot(dx, dy) <= radius


def on_line(x: float, y: float) -> bool:
    for (ax, ay), (bx, by) in zip(LINE, LINE[1:]):
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
        if math.hypot(x - ax - t * dx, y - ay - t * dy) <= 0.055:
            return True
    return False


def png(size: int, samples: int = 3) -> bytes:
    rows = bytearray()
    for row in range(size):
        rows.append(0)  # no filter
        for column in range(size):
            total, covered = [0, 0, 0], 0
            for i in range(samples * samples):
                x = (column + (i % samples + 0.5) / samples) / size
                y = (row + (i // samples + 0.5) / samples) / size
                if not rounded(x, y, 0.02, 0.2):
                    continue
                color = STROKE if on_line(x, y) else PAGE if rounded(x, y, 0.15, 0.06) else BACK
                total = [a + b for a, b in zip(total, color)]
                covered += 1
            rows += bytes([round(c / max(covered, 1)) for c in total] + [round(255 * covered / samples ** 2)])

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


def main() -> None:
    pictures = [png(size) for size in SIZES]
    out = struct.pack("<HHH", 0, 1, len(SIZES))
    offset = len(out) + 16 * len(SIZES)
    for size, data in zip(SIZES, pictures):
        out += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    (Path(__file__).resolve().parent / "companion.ico").write_bytes(out + b"".join(pictures))


if __name__ == "__main__":
    main()
