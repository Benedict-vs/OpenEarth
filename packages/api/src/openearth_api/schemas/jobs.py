"""Background jobs."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from openearth_api.models import JobStatus


class JobCreated(BaseModel):
    job_id: str


class JobOut(BaseModel):
    id: str
    kind: str
    status: JobStatus
    progress_done: int
    progress_total: int
    message: str | None
    # Parsed from the row's small ``result_json`` (e.g. ``{"cache_key": …}``).
    result: dict[str, Any] | None
    error: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None
