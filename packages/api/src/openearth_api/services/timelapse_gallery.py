"""Finished and running renders: gallery rows, frames, downloads, deletion."""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

from fastapi import HTTPException
from fastapi.responses import FileResponse
from sqlmodel import Session, select

from openearth_api.models import Render, utcnow_iso
from openearth_api.schemas import ROI_ADAPTER, RenderDetailOut, RenderOut

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Engine

    from openearth.settings import Settings

_MOVIE_MEDIA_TYPES = {"mp4": "video/mp4", "webm": "video/webm", "gif": "image/gif"}


def render_dir(settings: Settings, render_id: str) -> Path:
    return settings.data_dir / "timelapse" / render_id


def sweep_orphaned_renders(engine: Engine) -> None:
    """Startup: fail renders a previous process left ``running``.

    Their runner died with that process, so nothing would ever finish the row, and
    a ``running`` render can't be deleted. The jobs table has the same sweep.
    """
    with Session(engine) as session:
        for row in session.exec(select(Render).where(Render.status == "running")).all():
            row.status = "failed"
            row.updated_at = utcnow_iso()
            session.add(row)
        session.commit()


def _render_out(row: Render) -> RenderOut:
    # draft / preset / crops are surfaced from params_json (no dedicated columns).
    draft = False
    preset: str | None = None
    crops: list[str] = []
    try:
        params = json.loads(row.params_json)
        draft = bool(params.get("draft", False))
        preset = params.get("preset")
        crops = list(params.get("extras", {}).get("crops", []))
    except (json.JSONDecodeError, AttributeError, TypeError):
        pass
    return RenderOut(
        id=row.id,
        title=row.title,
        dataset=row.dataset,
        product=row.product,
        status=row.status,  # type: ignore[arg-type]
        frame_count=row.frame_count,
        fps=row.fps,
        format=row.format,  # type: ignore[arg-type]
        movie_bytes=row.movie_bytes,
        created_at=row.created_at,
        updated_at=row.updated_at,
        draft=draft,
        preset=preset,
        crops=crops,
    )


def list_renders(engine: Engine) -> list[RenderOut]:
    with Session(engine) as session:
        rows = session.exec(
            select(Render).order_by(Render.created_at.desc())  # type: ignore[attr-defined]
        ).all()
        return [_render_out(r) for r in rows]


def _require_render(session: Session, render_id: str) -> Render:
    row = session.get(Render, render_id)
    if row is None:
        raise HTTPException(404, f"No render {render_id!r}.")
    return row


def update_render(engine: Engine, render_id: str, title: str) -> RenderOut:
    """Rename a gallery render. Allowed while running — the title is pure metadata."""
    cleaned = title.strip()
    if not cleaned:
        raise HTTPException(422, "Title must not be blank.")
    with Session(engine) as session:
        row = _require_render(session, render_id)
        row.title = cleaned
        row.updated_at = utcnow_iso()
        session.add(row)
        session.commit()
        session.refresh(row)
        return _render_out(row)


def get_render_detail(engine: Engine, settings: Settings, render_id: str) -> RenderDetailOut:
    with Session(engine) as session:
        row = _require_render(session, render_id)
        base = _render_out(row).model_dump()
        manifest_path = render_dir(settings, render_id) / "manifest.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
        return RenderDetailOut(
            **base,
            roi=ROI_ADAPTER.validate_json(row.roi_json),
            params=json.loads(row.params_json),
            manifest=manifest,
        )


def frame_response(settings: Settings, render_id: str, index: int) -> FileResponse:
    path = render_dir(settings, render_id) / f"frame_{index:04d}.png"
    if not path.exists():
        raise HTTPException(404, f"No frame {index} in render {render_id!r}.")
    # Frames are immutable once written — let clients cache them hard.
    return FileResponse(
        path, media_type="image/png", headers={"Cache-Control": "public, max-age=31536000"}
    )


def still_response(settings: Settings, render_id: str, index: int) -> FileResponse:
    """Download one frame as a full-resolution still (attachment, not inline)."""
    path = render_dir(settings, render_id) / f"frame_{index:04d}.png"
    if not path.exists():
        raise HTTPException(404, f"No frame {index} in render {render_id!r}.")
    return FileResponse(
        path,
        media_type="image/png",
        filename=f"{render_id}_still_{index:04d}.png",
        headers={"Cache-Control": "public, max-age=31536000"},
    )


def download_response(
    engine: Engine, settings: Settings, render_id: str, variant: str | None = None
) -> FileResponse:
    with Session(engine) as session:
        row = _require_render(session, render_id)
    # A cancelled *partial* with an encoded movie is downloadable too.
    if row.status not in ("succeeded", "cancelled"):
        raise HTTPException(
            409, f"Render is not finished (status={row.status!r}); watch its events."
        )

    suffix = "" if variant is None else f"_{variant.replace(':', '_')}"
    movie = render_dir(settings, render_id) / f"movie{suffix}.{row.format}"
    if not movie.exists():
        if variant is not None:
            raise HTTPException(404, f"No {variant} crop was encoded for this render.")
        raise HTTPException(410, "The rendered movie was removed; re-run the timelapse.")

    params = json.loads(row.params_json)
    dates = params.get("dates", {})
    download_name = (
        f"{row.dataset}_{row.product}_{dates.get('start')}_{dates.get('end')}{suffix}.{row.format}"
    )
    return FileResponse(movie, media_type=_MOVIE_MEDIA_TYPES[row.format], filename=download_name)


def delete_render(engine: Engine, settings: Settings, render_id: str) -> None:
    with Session(engine) as session:
        row = _require_render(session, render_id)
        if row.status == "running":
            raise HTTPException(409, "Cannot delete a render while it is still running.")
        session.delete(row)
        session.commit()
    shutil.rmtree(render_dir(settings, render_id), ignore_errors=True)
