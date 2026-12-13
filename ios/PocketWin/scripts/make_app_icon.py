"""Generate the PocketWin app icon (1024x1024 PNG) with no image library.

The asset catalog shipped an AppIcon.appiconset containing only a placeholder Contents.json with no
image, so iOS drew a blank icon and the Info.plist had no CFBundleIconName at all. This writes a real
PNG plus the catalog entry that references it.

Design: dark teal-to-navy gradient with a white window frame, so the icon reads as "a desktop in a
box" at small sizes.
"""

import struct
import zlib

W = H = 1024
OUT = "PocketWin/Assets.xcassets/AppIcon.appiconset/AppIcon.png"


def rounded_inside(x, y, x1, y1, x2, y2, r):
    """True when (x, y) is inside the rounded rectangle."""
    if x < x1 or x > x2 or y < y1 or y > y2:
        return False
    cx = x1 + r if x < x1 + r else (x2 - r if x > x2 - r else x)
    cy = y1 + r if y < y1 + r else (y2 - r if y > y2 - r else y)
    if cx == x or cy == y:
        return True
    dx, dy = x - cx, y - cy
    return dx * dx + dy * dy <= r * r


def main():
    px = bytearray(W * H * 3)
    # Ink colours
    top = (13, 22, 40)
    bot = (9, 62, 84)
    frame = (240, 248, 255)

    for y in range(H):
        t = y / (H - 1)
        # Ease the gradient so the lower half is richer
        e = t * t * (3 - 2 * t)
        r0 = int(top[0] + (bot[0] - top[0]) * e)
        g0 = int(top[1] + (bot[1] - top[1]) * e)
        b0 = int(top[2] + (bot[2] - top[2]) * e)
        row = y * W * 3
        for x in range(W):
            # Subtle radial glow behind the glyph
            dx, dy = (x - 512) / 512.0, (y - 470) / 512.0
            glow = max(0.0, 1.0 - (dx * dx + dy * dy)) * 0.18
            r = min(255, int(r0 + glow * 90))
            g = min(255, int(g0 + glow * 120))
            b = min(255, int(b0 + glow * 130))
            px[row + x * 3] = r
            px[row + x * 3 + 1] = g
            px[row + x * 3 + 2] = b

    # Window frame: rounded rect minus its inner rect, plus a title bar and a vertical divider.
    X1, Y1, X2, Y2 = 232, 268, 792, 756
    R = 58
    STROKE = 22
    BAR_Y = 372  # bottom of the title bar
    MID_X = 512

    for y in range(Y1 - 2, Y2 + 3):
        for x in range(X1 - 2, X2 + 3):
            inside = rounded_inside(x, y, X1, Y1, X2, Y2, R)
            if not inside:
                continue
            inner = rounded_inside(x, y, X1 + STROKE, Y1 + STROKE, X2 - STROKE, Y2 - STROKE,
                                   max(6, R - STROKE))
            is_frame = not inner
            is_bar_edge = abs(y - BAR_Y) <= STROKE // 2 and inner
            is_mid = abs(x - MID_X) <= STROKE // 2 and inner and y > BAR_Y
            if is_frame or is_bar_edge or is_mid:
                i = (y * W + x) * 3
                px[i] = frame[0]
                px[i + 1] = frame[1]
                px[i + 2] = frame[2]

    # Three title dots on the left of the bar
    for cy, r in ((320, 12),):
        for y in range(cy - r - 1, cy + r + 2):
            for x in range(X1 + 40 - r - 1, X1 + 40 + r + 2):
                dx, dy = x - (X1 + 40), y - cy
                if dx * dx + dy * dy <= r * r:
                    i = (y * W + x) * 3
                    px[i] = px[i + 1] = px[i + 2] = 240

    raw = bytearray()
    stride = W * 3
    for y in range(H):
        raw.append(0)  # filter byte: none
        raw.extend(px[y * stride:(y + 1) * stride])

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    png += chunk(b"IEND", b"")

    with open(OUT, "wb") as f:
        f.write(png)
    print(f"wrote {OUT} ({len(png)} bytes)")


if __name__ == "__main__":
    main()
