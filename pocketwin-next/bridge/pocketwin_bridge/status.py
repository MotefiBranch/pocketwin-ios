"""Status frames shown on the phone before the game window is capturable."""

from __future__ import annotations

import io
import time
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from .session import CapturedFrame

_BG = (11, 12, 16)
_PANEL = (22, 24, 32)
_ACCENT = (148, 120, 250)
_TEXT = (240, 240, 246)
_MUTED = (160, 163, 178)


def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf", "Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        if draw.textlength(trial, font=font) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines[:4]


def make_status_frame(
    text: str,
    width: int,
    height: int,
    quality: int = 70,
    subtitle: Optional[str] = None,
) -> CapturedFrame:
    started = time.perf_counter()
    base_w = max(320, int(width))
    base_h = max(240, int(height))
    image = Image.new("RGB", (base_w, base_h), _BG)
    draw = ImageDraw.Draw(image)

    # Soft top accent so the status card belongs to the same dark visual
    # language as the iOS library.
    for y in range(max(1, base_h // 5)):
        blend = 1.0 - y / max(1, base_h // 5)
        colour = tuple(int(b + (a - b) * 0.10 * blend) for a, b in zip(_BG, _ACCENT))
        draw.line([(0, y), (base_w, y)], fill=colour)

    card_w = int(base_w * 0.76)
    card_h = int(base_h * 0.36)
    left = (base_w - card_w) // 2
    top = (base_h - card_h) // 2
    draw.rounded_rectangle(
        [left, top, left + card_w, top + card_h],
        radius=max(12, base_h // 36),
        fill=_PANEL,
        outline=(48, 52, 70),
        width=2,
    )

    title_size = max(18, min(44, base_h // 14))
    title_font = _load_font(title_size)
    sub_font = _load_font(max(13, title_size // 2))
    padding = max(18, card_w // 18)
    lines = _wrap(draw, text, title_font, card_w - padding * 2)
    line_height = int(title_size * 1.25)
    block_h = line_height * len(lines) + (int(title_size * 0.9) if subtitle else 0)
    y = top + (card_h - block_h) // 2
    for line in lines:
        line_w = draw.textlength(line, font=title_font)
        draw.text((left + (card_w - line_w) / 2, y), line, font=title_font, fill=_TEXT)
        y += line_height
    if subtitle:
        sub_w = draw.textlength(subtitle, font=sub_font)
        draw.text(
            (left + (card_w - sub_w) / 2, y + int(title_size * 0.25)),
            subtitle,
            font=sub_font,
            fill=_MUTED,
        )

    # Small pulsing dots under the card make it obvious the bridge is alive.
    phase = int(time.time() * 3) % 3
    dot_y = top + card_h + max(18, base_h // 24)
    dot_r = max(4, base_h // 110)
    gap = dot_r * 4
    start_x = base_w // 2 - gap
    for index in range(3):
        colour = _ACCENT if index == phase else (62, 66, 86)
        cx = start_x + index * gap
        draw.ellipse([cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r], fill=colour)

    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=max(20, min(95, int(quality))))
    return CapturedFrame(
        jpeg=buf.getvalue(),
        width=base_w,
        height=base_h,
        capture_ms=(time.perf_counter() - started) * 1000.0,
        timestamp_ms=int(time.time() * 1000) & 0xFFFFFFFF,
    )
