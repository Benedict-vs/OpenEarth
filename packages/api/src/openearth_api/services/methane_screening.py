"""The ``methane_screening`` job: S5P hotspots over a region.

``screen_region`` is imported by name so offline tests fake it at this module level.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from openearth.methane.tropomi import check_lattice, screen_region
from openearth_api.schemas import JobCreated, ScreeningRequest

if TYPE_CHECKING:
    from openearth_api.jobs import JobContext, JobManager


async def submit_screening(req: ScreeningRequest, jobs: JobManager) -> JobCreated:
    """Validate the bbox, then submit the ``methane_screening`` job.

    The hotspot list (≤ top_n) fits comfortably in the job's ``result_json``;
    there is no separate artifact.
    """
    bbox = req.roi.to_domain()  # 422 on malformed geometry
    try:
        check_lattice(bbox, req.cell_deg)  # oversized lattice → 422 now, not mid-job
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    def runner(ctx: JobContext) -> dict[str, Any]:
        hotspots = screen_region(
            bbox,
            req.start,
            req.end,
            background_days=req.background_days,
            cell_deg=req.cell_deg,
            sigma_thresh=req.sigma_thresh,
            top_n=req.top_n,
            on_progress=lambda i, n, label: ctx.progress(i, n, label),
            cancel=ctx.cancelled,
        )
        return {
            "hotspots": [
                {
                    "lat": h.lat,
                    "lon": h.lon,
                    "mean_enh_ppb": h.mean_enh_ppb,
                    "max_enh_ppb": h.max_enh_ppb,
                    "score": h.score,
                    "weeks_flagged": h.weeks_flagged,
                    "weeks_observed": h.weeks_observed,
                }
                for h in hotspots
            ]
        }

    job_id = await jobs.submit("methane_screening", req.model_dump(mode="json"), runner)
    return JobCreated(job_id=job_id)
