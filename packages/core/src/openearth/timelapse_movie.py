"""Timelapse encoding: rendered frames → mp4/webm/gif, with cross-fades, title and
end cards, a watermark and crops. Works on the kept frames only, never on Earth Engine.
"""

from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw, ImageFont

from openearth.errors import JobError

MovieFormat = Literal["mp4", "gif", "webm"]

MAX_DIM_GIF = 720  # Pillow holds every GIF frame in RAM

# One output frame in the encode plan: ``Image.blend(open(a), open(b), alpha)``
# — ``alpha == 0`` (or ``a is b``) is the original frame ``a`` verbatim.
BlendStep = tuple[Path, Path, float]


def expand_frames(frame_paths: list[Path], tween: int) -> list[BlendStep]:
    """The encode plan for *tween* linear cross-fades between each consecutive pair.

    Between frame ``k`` and ``k+1`` it inserts *tween* blends at α = j/(tween+1),
    so the output length is ``len(frame_paths) + (len(frame_paths) - 1) * tween``.
    A display effect only — no new data. Pure (no image I/O), so the plan itself
    is unit-tested; the codec just executes it.
    """
    if tween <= 0 or len(frame_paths) < 2:
        return [(p, p, 0.0) for p in frame_paths]
    plan: list[BlendStep] = []
    for k in range(len(frame_paths) - 1):
        a, b = frame_paths[k], frame_paths[k + 1]
        plan.append((a, a, 0.0))  # original frame k
        for j in range(1, tween + 1):
            plan.append((a, b, j / (tween + 1)))
    plan.append((frame_paths[-1], frame_paths[-1], 0.0))  # final original frame
    return plan


def _plan_frame(step: BlendStep) -> Image.Image:
    """Realise one plan step into an RGB image (opening 1–2 frames, blending)."""
    a, b, alpha = step
    with Image.open(a) as ia:
        base: Image.Image = ia.convert("RGB")
    if alpha == 0.0 or a == b:
        return base
    with Image.open(b) as ib:
        other = ib.convert("RGB")
    return Image.blend(base, other, alpha)


def encode_movie(
    frame_paths: list[Path],
    out_path: Path,
    *,
    fmt: MovieFormat,
    fps: int,
    tween: int = 0,
) -> None:
    """Encode *frame_paths* into a movie at *out_path* (atomic temp + replace).

    mp4 → libx264/yuv420p, webm → libvpx-vp9, gif → Pillow. All frames must
    already share one exact size; video sizes must be even (guaranteed by
    :func:`render_frames`). A cancelled/crashed encode never leaves a truncated
    gallery item — the movie lands via ``os.replace``.

    *tween* inserts that many cross-faded frames between each consecutive pair
    (see :func:`expand_frames`); the encoder fps is scaled by ``tween + 1`` so
    wall-clock pacing is unchanged. The caller enforces any post-expansion frame
    cap (e.g. the GIF limit) — core encodes exactly the plan it is given, except
    that a GIF drops cross-fades it could not play back at speed
    (:data:`MAX_GIF_FPS`).
    """
    if not frame_paths:
        raise JobError("Cannot encode a movie with no frames.")
    if fmt == "gif":
        tween = min(tween, max(0, MAX_GIF_FPS // fps - 1))

    plan = expand_frames(frame_paths, tween)
    fps_out = fps * (tween + 1)

    # Keep the real extension on the temp file — ffmpeg picks the muxer from it.
    tmp = out_path.parent / f"{out_path.stem}.tmp{out_path.suffix}"
    try:
        if fmt == "gif":
            _encode_gif(plan, tmp, fps_out)
        else:
            _encode_video(plan, tmp, fmt=fmt, fps=fps_out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, out_path)


# GIF delays are whole centiseconds, and browsers treat a delay of 1 cs or less as
# "unset" and play it at 10 cs. Above 50 fps a smoothed GIF would run ~10x too slow.
MAX_GIF_FPS = 50


def _encode_gif(plan: list[BlendStep], dest: Path, fps: int) -> None:
    # Pillow holds every frame in memory to write a GIF — MAX_DIM_GIF bounds it.
    frames = [_plan_frame(step) for step in plan]
    first, *rest = frames
    first.save(
        dest,
        format="GIF",
        save_all=True,
        append_images=rest,
        duration=round(1000 / fps),
        loop=0,
        optimize=True,
    )


# Constant-quality encode settings. imageio-ffmpeg's default quality=5 maps to
# x264 CRF 25 / vp9 -qscale 16 — visibly soft on satellite frames (a 12-frame
# 1080p render came out 172 KB). CRF 18 is the usual "visually lossless" x264
# point; vp9's scale differs, 30 with -b:v 0 selects its constant-quality mode.
X264_CRF = 18
VP9_CRF = 30


def _encode_video(plan: list[BlendStep], dest: Path, *, fmt: MovieFormat, fps: int) -> None:
    import imageio_ffmpeg

    size = _plan_frame(plan[0]).size  # (W, H) — all frames share it

    codec = "libx264" if fmt == "mp4" else "libvpx-vp9"
    crf_params = ["-crf", str(X264_CRF)] if fmt == "mp4" else ["-crf", str(VP9_CRF), "-b:v", "0"]
    try:
        # macro_block_size=1 disables imageio's pad-to-multiple-of-16 (our even
        # dims are already yuv420p-legal; padding would resample annotations).
        # quality=None keeps imageio-ffmpeg from emitting its own -crf/-qscale;
        # the explicit constants above are the only quality flags on the command.
        writer = imageio_ffmpeg.write_frames(
            str(dest),
            size,
            fps=fps,
            codec=codec,
            pix_fmt_out="yuv420p",
            macro_block_size=1,
            quality=None,
            output_params=crf_params,
        )
        # Closing waits for ffmpeg, also after an error: it would write the file again
        # after the caller has removed it.
        with closing(writer):
            writer.send(None)  # prime the generator
            for step in plan:
                writer.send(_plan_frame(step).tobytes())
        # imageio-ffmpeg ignores ffmpeg's exit code: a full disk leaves a cut-off file.
        written, _ = imageio_ffmpeg.count_frames_and_secs(str(dest))
        if written != len(plan):
            raise JobError(f"only {written} of {len(plan)} frames were written; is the disk full?")
    except Exception as exc:  # surface ffmpeg's own stderr
        raise JobError(f"Movie encoding failed ({codec}): {exc}") from exc


# ── Pacing + extras (crop, cards, watermark) ──

# Frames a title/end card is held for is derived from fps; this is the floor.
MIN_CARD_HOLD_FRAMES = 1

CropRatio = Literal["1:1", "9:16"]
CROP_RATIOS: dict[CropRatio, tuple[int, int]] = {"1:1": (1, 1), "9:16": (9, 16)}


def plan_fps(n_frames: int, *, duration_s: float | None = None, fps: int | None = None) -> int:
    """Compile the two authoring modes to one fps (decision 8).

    Duration-first (``duration_s``) picks the fps that fits *n_frames* into the
    target seconds; frame-first uses *fps* directly. Result is clamped to [1, 30].
    """
    if duration_s is not None and duration_s > 0:
        return max(1, min(30, round(n_frames / duration_s)))
    return fps if fps is not None else 6


def center_crop_to_ratio(img: Image.Image, ratio_w: int, ratio_h: int) -> Image.Image:
    """Center-crop *img* to the *ratio_w*:*ratio_h* aspect, rounded to even dims."""
    w, h = img.size
    target = ratio_w / ratio_h
    if w / h > target:  # too wide — trim width
        new_w, new_h = round(h * target), h
    else:  # too tall — trim height
        new_w, new_h = w, round(w / target)
    left, top = (w - new_w) // 2, (h - new_h) // 2
    crop = img.crop((left, top, left + new_w, top + new_h))
    cw, ch = crop.size
    return crop.crop((0, 0, cw - cw % 2, ch - ch % 2))


def make_card(text: str, size: tuple[int, int], *, subtitle: str | None = None) -> Image.Image:
    """A declared title/end card: word-wrapped centred text on a near-black field."""
    w, h = size
    card = Image.new("RGB", (w, h), (12, 14, 18))
    draw = ImageDraw.Draw(card)
    title_size = max(16, round(h * 0.09))
    font = ImageFont.load_default(size=title_size)
    lines = _wrap_text(draw, text, font, int(w * 0.86))
    line_h = title_size + max(4, round(title_size * 0.25))
    block_h = line_h * len(lines)
    y = (h - block_h) // 2
    for line in lines:
        tw = draw.textlength(line, font=font)
        draw.text(((w - tw) / 2, y), line, fill=(238, 240, 244), font=font)
        y += line_h
    if subtitle:
        sub_size = max(11, round(title_size * 0.5))
        sub_font = ImageFont.load_default(size=sub_size)
        sw = draw.textlength(subtitle, font=sub_font)
        draw.text(((w - sw) / 2, y + line_h // 2), subtitle, fill=(150, 156, 168), font=sub_font)
    return card


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def watermark_frame(img: Image.Image, text: str) -> Image.Image:
    """Composite a small semi-transparent *text* watermark at the bottom-right."""
    base = img.convert("RGBA")
    w, h = base.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    size = max(10, round(h * 0.03))
    font = ImageFont.load_default(size=size)
    tw = draw.textlength(text, font=font)
    pad = max(6, round(size * 0.6))
    x, y = w - tw - pad, h - size - pad
    draw.text((x + 1, y + 1), text, fill=(0, 0, 0, 140), font=font)  # shadow
    draw.text((x, y), text, fill=(255, 255, 255, 190), font=font)
    return Image.alpha_composite(base, overlay).convert("RGB")


def compose_extra_frames(
    frame_paths: list[Path],
    work_dir: Path,
    *,
    crop: CropRatio | None = None,
    watermark: str | None = None,
    title_card: str | None = None,
    end_card: str | None = None,
    card_hold: int = MIN_CARD_HOLD_FRAMES,
) -> list[Path]:
    """Materialise an extras frame sequence (cards + crop + watermark) in *work_dir*.

    Re-encodes from the kept frames only (never re-renders): optional intro/end
    cards bookend a per-frame transform of center-crop then watermark. Returns the
    new frame paths in order; the caller encodes them and removes *work_dir*.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    ratio = CROP_RATIOS[crop] if crop is not None else None

    def _transform(img: Image.Image) -> Image.Image:
        out = center_crop_to_ratio(img, *ratio) if ratio is not None else img.convert("RGB")
        return watermark_frame(out, watermark) if watermark else out.convert("RGB")

    with Image.open(frame_paths[0]) as first:
        size = _transform(first.convert("RGB")).size

    out: list[Path] = []
    counter = 0

    def _emit(image: Image.Image) -> None:
        nonlocal counter
        if image.size != size:
            image = image.resize(size)
        path = work_dir / f"x_{counter:05d}.png"
        image.convert("RGB").save(path, format="PNG")
        out.append(path)
        counter += 1

    if title_card:
        card = make_card(title_card, size)
        for _ in range(max(MIN_CARD_HOLD_FRAMES, card_hold)):
            _emit(card)
    for fp in frame_paths:
        with Image.open(fp) as im:
            _emit(_transform(im.convert("RGB")))
    if end_card:
        card = make_card(end_card, size)
        for _ in range(max(MIN_CARD_HOLD_FRAMES, card_hold)):
            _emit(card)
    return out
