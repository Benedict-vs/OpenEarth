"""Timelapse burn-ins: date label, colorbar, scale bar and attribution (pure Pillow).

Pillow is an imaging library, not a UI framework; ``test_no_ui_deps`` allows
it. We deliberately use ``ImageFont.load_default(size=…)`` (needs Pillow ≥ 10.1)
so no TTF is committed and the repo stays font-license-free.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageFont

from openearth.geometry import M_PER_DEG

if TYPE_CHECKING:
    from openearth.geometry import BBox

# Round "nice" scale-bar lengths in km: 1/2/5 × 10ⁿ from 10 m to 10 000 km.
_NICE_KM = [factor * 10.0**exp for exp in range(-2, 5) for factor in (1.0, 2.0, 5.0)]

# Fraction of the frame width the scale bar may span at most.
_SCALE_BAR_MAX_FRACTION = 0.25


def scale_bar_spec(bbox: BBox, width_px: int) -> tuple[float, int]:
    """Pick a round scale-bar length for a frame *width_px* wide over *bbox*.

    Returns ``(km, px)``: the largest 1/2/5×10ⁿ km length whose on-screen span
    is ≤ ~25 % of the frame width, and that span in pixels. Longitude is
    cosine-corrected at the box centre latitude (same ``M_PER_DEG`` as the
    pixel grid), so the bar is metrically honest.
    """
    center_lat, _ = bbox.center
    total_width_m = bbox.width_deg * M_PER_DEG * math.cos(math.radians(center_lat))
    if total_width_m <= 0 or width_px <= 0:
        return (_NICE_KM[0], 1)

    m_per_px = total_width_m / width_px
    max_bar_m = total_width_m * _SCALE_BAR_MAX_FRACTION

    # Largest nice length that fits; fall back to the smallest if none do.
    km = _NICE_KM[0]
    for candidate in _NICE_KM:
        if candidate * 1000.0 <= max_bar_m:
            km = candidate
        else:
            break

    px = max(1, round(km * 1000.0 / m_per_px))
    return (km, px)


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    h = value.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _sample_palette(palette: list[str], t: float) -> tuple[int, int, int]:
    """Piecewise-linear colour at fraction ``t`` in [0, 1] across *palette*."""
    if not palette:
        return (255, 255, 255)
    if len(palette) == 1:
        return _hex_to_rgb(palette[0])
    pos = max(0.0, min(1.0, t)) * (len(palette) - 1)
    i = int(pos)
    if i >= len(palette) - 1:
        return _hex_to_rgb(palette[-1])
    frac = pos - i
    c0 = _hex_to_rgb(palette[i])
    c1 = _hex_to_rgb(palette[i + 1])
    return (
        round(c0[0] + (c1[0] - c0[0]) * frac),
        round(c0[1] + (c1[1] - c0[1]) * frac),
        round(c0[2] + (c1[2] - c0[2]) * frac),
    )


def _fmt_value(value: float) -> str:
    """Compact numeric label — trims trailing zeros, avoids sci-notation noise."""
    if value == 0:
        return "0"
    magnitude = abs(value)
    if magnitude >= 1000 or magnitude < 0.01:
        return f"{value:.2e}"
    text = f"{value:.3g}"
    return text


def _fmt_km(km: float) -> str:
    if km >= 1:
        return f"{km:g} km"
    return f"{round(km * 1000)} m"


def render_colorbar(
    palette: list[str],
    vis_min: float,
    vis_max: float,
    *,
    width: int,
    height: int,
) -> Image.Image:
    """Horizontal gradient strip (RGBA) with min/max tick labels beneath it."""
    img = Image.new("RGBA", (max(1, width), max(1, height)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    font_size = max(9, round(height * 0.42))
    font = ImageFont.load_default(size=font_size)
    label_h = font_size + 4
    bar_h = max(1, height - label_h)

    for x in range(img.width):
        t = x / (img.width - 1) if img.width > 1 else 0.0
        r, g, b = _sample_palette(palette, t)
        draw.line([(x, 0), (x, bar_h - 1)], fill=(r, g, b, 255))

    lo, hi = _fmt_value(vis_min), _fmt_value(vis_max)
    draw.text((0, bar_h + 2), lo, fill=(255, 255, 255, 255), font=font)
    hi_w = draw.textlength(hi, font=font)
    draw.text((img.width - hi_w, bar_h + 2), hi, fill=(255, 255, 255, 255), font=font)
    return img


def annotate_frame(
    img: Image.Image,
    *,
    label: str,
    attribution: str,
    colorbar: Image.Image | None,
    scale_bar: tuple[float, int] | None,
) -> Image.Image:
    """Composite a translucent bottom strip onto *img* with frame metadata.

    Layout along the strip: the date ``label`` at the left, the ``scale_bar``
    centred, and the ``colorbar`` + ``attribution`` at the right. Returns a new
    RGBA image the same size as *img*.
    """
    base = img.convert("RGBA")
    w, h = base.size

    font_size = max(11, round(h * 0.024))
    font = ImageFont.load_default(size=font_size)
    small_size = max(9, round(font_size * 0.72))
    small_font = ImageFont.load_default(size=small_size)
    pad = max(6, round(font_size * 0.5))

    strip_h = font_size + 2 * pad
    if colorbar is not None:
        strip_h = max(strip_h, colorbar.height + small_size + 3 * pad)
    strip_top = h - strip_h

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rectangle([0, strip_top, w, h], fill=(0, 0, 0, 140))

    label_y = strip_top + (strip_h - font_size) // 2
    if label:
        odraw.text((pad, label_y), label, fill=(255, 255, 255, 255), font=font)

    if scale_bar is not None:
        _draw_scale_bar(odraw, scale_bar, frame_w=w, frame_h=h, pad=pad, font=font)

    right_edge = w - pad
    if colorbar is not None:
        cb_x = w - pad - colorbar.width
        cb_y = strip_top + pad
        overlay.alpha_composite(colorbar, (cb_x, cb_y))
        right_edge = w - pad  # attribution sits under the colorbar
        if attribution:
            aw = odraw.textlength(attribution, font=small_font)
            odraw.text(
                (right_edge - aw, cb_y + colorbar.height + 2),
                attribution,
                fill=(220, 220, 220, 255),
                font=small_font,
            )
    elif attribution:
        aw = odraw.textlength(attribution, font=small_font)
        odraw.text(
            (right_edge - aw, strip_top + (strip_h - small_size) // 2),
            attribution,
            fill=(220, 220, 220, 255),
            font=small_font,
        )

    return Image.alpha_composite(base, overlay)


def _draw_scale_bar(
    draw: ImageDraw.ImageDraw,
    scale_bar: tuple[float, int],
    *,
    frame_w: int,
    frame_h: int,
    pad: int,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> None:
    km, px = scale_bar
    tick_h = max(4, pad)
    bar_y = frame_h - pad - tick_h
    cx = frame_w // 2
    x0 = cx - px // 2
    x1 = x0 + px

    white = (255, 255, 255, 255)
    draw.line([(x0, bar_y), (x1, bar_y)], fill=white, width=2)
    draw.line([(x0, bar_y - tick_h), (x0, bar_y)], fill=white, width=2)
    draw.line([(x1, bar_y - tick_h), (x1, bar_y)], fill=white, width=2)

    text = _fmt_km(km)
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    tw = right - left
    th = bottom - top
    draw.text((cx - tw / 2, bar_y - tick_h - th - 2), text, fill=white, font=font)
