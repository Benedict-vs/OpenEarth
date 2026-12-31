"""Methane sites: CRUD, noise-floor context, the analysis area, and scene search.

``list_scenes`` is imported by name so offline tests fake it at this module level.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from openearth.catalog.presets import METHANE_SITES
from openearth.geometry import BBox
from openearth.methane.retrieval import check_chip_bbox
from openearth.methane.scenes import list_scenes
from openearth_api.models import Detection, Site, utcnow_iso
from openearth_api.schemas import BBoxIn, NoiseFloorOut, SceneInfoOut, SiteIn, SiteOut, SitePatch
from openearth_api.services.noise_floor import ReferenceMode, load_floor, resolve_floor

if TYPE_CHECKING:
    from datetime import date

    from sqlalchemy import Engine

# Cloud fraction at or below which a scene can serve as an MBMP reference.
_REF_MAX_CLOUD = 30.0


def _site_out(row: Site) -> SiteOut:
    assert row.id is not None
    return SiteOut(
        id=row.id,
        name=row.name,
        bbox=BBoxIn(west=row.west, south=row.south, east=row.east, north=row.north),
        date_hint_start=row.date_hint_start,  # type: ignore[arg-type]
        date_hint_end=row.date_hint_end,  # type: ignore[arg-type]
        notes=row.notes,
        created_at=row.created_at,
    )


def seed_sites(engine: Engine) -> None:
    """Insert the 7 built-in methane sites if the table is empty (idempotent)."""
    with Session(engine) as session:
        if session.exec(select(Site).limit(1)).first() is not None:
            return
        for preset in METHANE_SITES.values():
            hint = preset.date_hint
            session.add(
                Site(
                    name=preset.name.removeprefix("CH4: "),
                    west=preset.bbox.west,
                    south=preset.bbox.south,
                    east=preset.bbox.east,
                    north=preset.bbox.north,
                    date_hint_start=hint[0] if hint else None,
                    date_hint_end=hint[1] if hint else None,
                    notes=None,
                    created_at=utcnow_iso(),
                    floor_key=preset.name.removeprefix("CH4: "),
                )
            )
        session.commit()


def list_sites(engine: Engine) -> list[SiteOut]:
    with Session(engine) as session:
        return [_site_out(r) for r in session.exec(select(Site).order_by(Site.name)).all()]


def create_site(body: SiteIn, engine: Engine) -> SiteOut:
    body.bbox.to_domain()  # geometry sanity → 422
    row = Site(
        name=body.name,
        west=body.bbox.west,
        south=body.bbox.south,
        east=body.bbox.east,
        north=body.bbox.north,
        date_hint_start=body.date_hint_start.isoformat() if body.date_hint_start else None,
        date_hint_end=body.date_hint_end.isoformat() if body.date_hint_end else None,
        notes=body.notes,
        created_at=utcnow_iso(),
    )
    with Session(engine) as session:
        session.add(row)
        try:
            session.commit()
        except IntegrityError as exc:
            raise HTTPException(409, f"Site {body.name!r} already exists.") from exc
        session.refresh(row)
        return _site_out(row)


def _require_site(session: Session, site_id: int) -> Site:
    row = session.get(Site, site_id)
    if row is None:
        raise HTTPException(404, f"No site {site_id}.")
    return row


def patch_site(site_id: int, body: SitePatch, engine: Engine) -> SiteOut:
    fields = body.model_dump(exclude_unset=True)
    with Session(engine) as session:
        row = _require_site(session, site_id)
        if "name" in fields and fields["name"] is not None:
            row.name = fields["name"]
        if "bbox" in fields and fields["bbox"] is not None:
            bbox = body.bbox
            assert bbox is not None
            bbox.to_domain()
            row.west, row.south, row.east, row.north = bbox.west, bbox.south, bbox.east, bbox.north
        if "date_hint_start" in fields:
            row.date_hint_start = body.date_hint_start.isoformat() if body.date_hint_start else None
        if "date_hint_end" in fields:
            row.date_hint_end = body.date_hint_end.isoformat() if body.date_hint_end else None
        if "notes" in fields:
            row.notes = body.notes
        # A one-sided hint patch can still invert the stored pair.
        if row.date_hint_start and row.date_hint_end and row.date_hint_end < row.date_hint_start:
            raise HTTPException(422, "date hint: end must not be before start.")
        session.add(row)
        try:
            session.commit()
        except IntegrityError as exc:
            raise HTTPException(409, "A site with that name already exists.") from exc
        session.refresh(row)
        return _site_out(row)


def delete_site(site_id: int, engine: Engine) -> None:
    with Session(engine) as session:
        row = _require_site(session, site_id)
        # Detections outlive their site, unlinked. Done explicitly: the schema's
        # ON DELETE SET NULL is inert without PRAGMA foreign_keys, and a dangling
        # id would be inherited by the next site (ids are reused).
        session.exec(
            update(Detection).where(col(Detection.site_id) == site_id).values(site_id=None)
        )
        session.delete(row)
        session.commit()


def get_site_floor(engine: Engine, site_id: int, reference_mode: ReferenceMode) -> NoiseFloorOut:
    """The noise-floor context for one site — static Lab context before a run (fix 1)."""
    floor = load_floor(reference_mode)
    with Session(engine) as session:
        site = _require_site(session, site_id)  # 404, not a global floor for a ghost site
        name = site.floor_key
    floor_kg_h, floor_source, _ = resolve_floor(floor, name, None)
    entry = floor["sites"][name] if floor_source == "site" else {}
    return NoiseFloorOut(
        floor_kg_h=floor_kg_h,
        floor_source=floor_source,  # type: ignore[arg-type]
        detect_rate=entry.get("detect_rate"),
        n_pairs=entry.get("n_pairs"),
    )


# ── Analysis area + scenes ──


def _resolve_bbox(session: Session, site_id: int | None, roi: BBoxIn | None) -> BBox:
    """Locate the analysis bbox from a site id and/or an inline ROI.

    An inline ROI wins so a request can stay linked to its site (``site_id``)
    while analysing a sub-area of it — site ROIs are browse-scale and far
    exceed the 20 m chip limit. A ``site_id`` given alongside a ROI is still
    validated (404 on an unknown site).
    """
    if site_id is not None:
        row = _require_site(session, site_id)
        if roi is None:
            return BBox(row.west, row.south, row.east, row.north)
    elif roi is None:
        raise HTTPException(422, "Provide 'site_id' and/or 'roi'.")
    return roi.to_domain()


def resolve_chip_bbox(engine: Engine, site_id: int | None, roi: BBoxIn | None) -> BBox:
    """The area a job analyzes, refused at submit when it is too large for one chip."""
    with Session(engine) as session:
        bbox = _resolve_bbox(session, site_id, roi)
    try:
        check_chip_bbox(bbox)
    except ValueError as exc:
        raise HTTPException(
            422, f"{exc} At 20 m the analysis area is limited to ~20 km per side."
        ) from exc
    return bbox


def list_scenes_for(
    engine: Engine,
    site_id: int | None,
    roi: BBoxIn | None,
    start: str | date,
    end: str | date,
    max_cloud: float,
) -> list[SceneInfoOut]:
    with Session(engine) as session:
        bbox = _resolve_bbox(session, site_id, roi)
    scenes = list_scenes(bbox, start, end, max_cloud=max_cloud)
    return [
        SceneInfoOut(
            scene_id=s.scene_id,
            time=s.time,
            cloud_pct=s.cloud_pct,
            relative_orbit=s.relative_orbit,
            spacecraft=s.spacecraft,
            sun_zenith_deg=s.sun_zenith_deg,
            view_zenith_deg=s.view_zenith_deg,
            amf=s.amf,
            ref_ok=s.cloud_pct <= _REF_MAX_CLOUD,
        )
        for s in scenes
    ]
