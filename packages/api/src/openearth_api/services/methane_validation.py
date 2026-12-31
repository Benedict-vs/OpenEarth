"""Validation: import published reference events and match detections against them."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from sqlmodel import Session, select

from openearth.methane.validation import ReferenceEvent as CoreReferenceEvent
from openearth.methane.validation import match_detection, parse_events
from openearth_api.models import ReferenceEvent, utcnow_iso
from openearth_api.schemas import ReferenceEventOut, ValidationImportOut, ValidationOut
from openearth_api.services.methane_detections import detection_center, require_detection

if TYPE_CHECKING:
    from sqlalchemy import Engine


def _count_records(data: bytes, fmt: str) -> int:
    """Count every record so ``skipped = total − imported − duplicates``.

    Every GeoJSON feature counts — a Polygon or malformed feature that cannot
    import is *skipped*, not invisible (a Polygon-only file read 0 + 0).
    """
    if fmt == "csv":
        return sum(1 for _ in csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    doc = json.loads(data.decode("utf-8"))
    features = doc.get("features", []) if isinstance(doc, dict) else []
    return len(features) if isinstance(features, list) else 0


def _event_key(
    source: str, event_time_utc: str, lat: float, lon: float
) -> tuple[str, str, float, float]:
    """Identity of a reference event: re-importing a file must not duplicate it
    (duplicates inflated ``matched_event_ids``)."""
    return (source, event_time_utc, round(lat, 6), round(lon, 6))


def import_events(
    engine: Engine, data: bytes, source: str, fmt: str, unit: str = "auto"
) -> ValidationImportOut:
    if fmt not in ("csv", "geojson"):
        raise HTTPException(422, "fmt must be 'csv' or 'geojson'.")
    if unit not in ("auto", "t_h", "kg_h"):
        raise HTTPException(422, "unit must be 'auto', 't_h', or 'kg_h'.")
    try:
        events = parse_events(data, fmt=fmt, source=source, unit=unit)  # type: ignore[arg-type]
        total = _count_records(data, fmt)
    except (UnicodeDecodeError, json.JSONDecodeError, csv.Error) as exc:
        raise HTTPException(422, f"Could not read the file as UTF-8 {fmt.upper()}: {exc}") from exc
    now = utcnow_iso()
    duplicates = 0
    with Session(engine) as session:
        seen = {
            _event_key(e.source, e.event_time_utc, e.lat, e.lon)
            for e in session.exec(select(ReferenceEvent).where(ReferenceEvent.source == source))
        }
        stored: list[Any] = []
        for event in events:
            key = _event_key(event.source, event.event_time_utc, event.lat, event.lon)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            stored.append(event)
            session.add(
                ReferenceEvent(
                    source=event.source,
                    event_time_utc=event.event_time_utc,
                    lat=event.lat,
                    lon=event.lon,
                    q_kg_h=event.q_kg_h,
                    q_sigma_kg_h=event.q_sigma_kg_h,
                    raw_json=json.dumps(event.raw, default=str),
                    imported_at=now,
                )
            )
        session.commit()
    # A rate was present in the source but not stored (ambiguous unit or guard).
    rates_dropped = sum(1 for e in stored if "rate_dropped" in e.raw)
    return ValidationImportOut(
        imported=len(stored),
        skipped=max(0, total - len(events)),
        duplicates=duplicates,
        rates_dropped=rates_dropped,
    )


def list_events(engine: Engine) -> list[ReferenceEventOut]:
    with Session(engine) as session:
        rows = session.exec(
            select(ReferenceEvent).order_by(ReferenceEvent.event_time_utc.desc())  # type: ignore[attr-defined]
        ).all()
        return [
            ReferenceEventOut(
                id=r.id,  # type: ignore[arg-type]
                source=r.source,
                event_time_utc=r.event_time_utc,
                lat=r.lat,
                lon=r.lon,
                q_kg_h=r.q_kg_h,
                q_sigma_kg_h=r.q_sigma_kg_h,
                imported_at=r.imported_at,
            )
            for r in rows
        ]


def validate_detection(engine: Engine, det_id: str) -> ValidationOut:
    """Cross-match a detection against all imported reference events; persist the verdict."""
    with Session(engine) as session:
        row = require_detection(session, det_id)
        det_lat, det_lon = detection_center(row)
        det_time = datetime.fromisoformat(row.scene_time_utc)
        event_rows = session.exec(select(ReferenceEvent)).all()
        events = [
            CoreReferenceEvent(
                source=e.source,
                event_time_utc=e.event_time_utc,
                lat=e.lat,
                lon=e.lon,
                q_kg_h=e.q_kg_h,
                q_sigma_kg_h=e.q_sigma_kg_h,
                raw={},
            )
            for e in event_rows
        ]
        verdict, matched_idx = match_detection(det_lat, det_lon, det_time, events)
        matched_ids = [e.id for i, e in enumerate(event_rows) if i in set(matched_idx) and e.id]
        prior = json.loads(row.validation_json) if row.validation_json else {}
        stored: dict[str, Any] = {
            "verdict": verdict,
            "matched_event_ids": matched_ids,
            "validated_at": utcnow_iso(),
        }
        if prior.get("set_by") == "human":
            # A human "contradicted" outranks the automatic match: keep it, refresh
            # only the matched events (re-running Validate used to overwrite it).
            verdict = prior["verdict"]
            stored.update(verdict=verdict, set_by="human")
        result = ValidationOut(verdict=verdict, matched_event_ids=matched_ids)  # type: ignore[arg-type]
        row.validation_json = json.dumps(stored)
        row.updated_at = utcnow_iso()
        session.add(row)
        session.commit()
    return result
