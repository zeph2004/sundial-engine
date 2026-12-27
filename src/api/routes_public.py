from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request, status

from src.api.auth import verify_access_token
from src.api.routes_solve import build_public_sessions_list
from src.api.state import AppStateManager, DEFAULT_BRANDING
from src.csp.revisions import RevisionNotFoundError

router = APIRouter(tags=["Public Consumer"])


def _get_manager(request: Request) -> AppStateManager:
    return request.app.state.manager


def _verify_optional_admin_header(request: Request) -> Optional[Dict[str, Any]]:
    auth = request.headers.get("authorization") or ""
    scheme, _, token = auth.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return verify_access_token(token.strip())


def resolve_public_state_snapshot(
    request: Request,
    manager: AppStateManager,
    rev_override: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """
    Pins public endpoints strictly to `published_rev`.
    - Rejects unauthenticated `?rev=` overrides with HTTP 401.
    - Allows authenticated registrars to preview any valid `rev_id`.
    Returns `(snapshot_state_or_None, served_rev_id, published_rev_id)`.
    """
    refs = manager.revisions.get_refs()
    published_rev = refs.get("published_rev")

    if rev_override is not None and rev_override.strip():
        admin_claims = _verify_optional_admin_header(request)
        if admin_claims is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required to preview a specific revision.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        target_rev = rev_override.strip()
        try:
            snap = manager.get_snapshot_state(target_rev)
        except RevisionNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        return snap, target_rev, published_rev

    if not published_rev:
        return None, None, None

    try:
        snap = manager.get_snapshot_state(published_rev)
    except RevisionNotFoundError:
        return None, None, None
    return snap, published_rev, published_rev


@router.get("/api/public/timetable")
def get_public_timetable(
    request: Request,
    rev: Optional[str] = Query(
        default=None,
        description="Optional revision ID preview (requires admin bearer authentication).",
    ),
) -> Dict[str, Any]:
    """
    Public endpoint serving the currently published revision (`published_rev`).
    Unauthenticated callers never see draft `working_rev` changes and cannot override `?rev=`.
    """
    manager = _get_manager(request)
    snapshot, served_rev, published_rev = resolve_public_state_snapshot(
        request, manager, rev_override=rev
    )

    base_state = snapshot if snapshot is not None else manager.state
    schema = base_state.get("schema", {})
    grid = schema.get("calendar_grid", {})
    streams = schema.get("streams", {})
    ft_cfg = streams.get("full_time", {})
    eve_cfg = streams.get("evening", {})
    twi_cfg = eve_cfg.get("twilight_buffer", {})

    grid_config = {
        "days": list(grid.get("active_days", [])),
        "periods_per_day": int(grid.get("periods_per_day", 18)),
        "period_duration_minutes": int(grid.get("period_duration_minutes", 45)),
        "periods": base_state.get("teaching_periods", []),
        "break_slots": list(grid.get("breaks_after_periods", [4, 6])),
        "stream_boundaries": {
            "full_time_min": int(ft_cfg.get("min_period", 1)),
            "full_time_max": int(ft_cfg.get("max_period", 12)),
            "evening_min": int(eve_cfg.get("min_period", 13)),
            "evening_max": int(eve_cfg.get("max_period", 18)),
            "twilight_periods": (
                list(
                    range(
                        int(twi_cfg.get("buffer_min_period", 11)),
                        int(twi_cfg.get("buffer_max_period", 12)) + 1,
                    )
                )
                if twi_cfg.get("enabled", True)
                else []
            ),
        },
    }

    if snapshot is None:
        return {
            "branding": manager.state.get("branding", DEFAULT_BRANDING),
            "grid_config": grid_config,
            "has_timetable": False,
            "published_rev": None,
            "revision_id": None,
            "generated_at": None,
            "entities": {"cohorts": [], "lecturers": [], "venues": []},
            "sessions": [],
        }

    sessions_raw = snapshot.get("sessions", [])
    venues_raw = snapshot.get("venues", [])
    assignments = snapshot.get("assignments", {})
    pinned_ids = set(snapshot.get("pinned_assignments", {}).keys())
    active_tt = snapshot.get("active_timetable", {})

    # Build sorted entity catalogs [{id, label}] for cohorts, lecturers, and venues
    cohort_meta: Dict[str, Dict[str, Any]] = {}
    lecturer_names: set[str] = set()
    for s in sessions_raw:
        lvl = str(s.get("cohortLevel", "")).strip()
        is_eve = bool(s.get("isEveningStream", False))
        for c in s.get("targetCohorts", []):
            if c not in cohort_meta:
                stream_tag = "Evening" if (is_eve or c.endswith("-E")) else "Full-Time"
                label = f"{c} (Level {lvl} • {stream_tag})" if lvl else f"{c} ({stream_tag})"
                cohort_meta[c] = {"id": c, "label": label}
        for l in s.get("lecturers", []):
            if l:
                lecturer_names.add(l)

    cohorts_entities: List[Dict[str, str]] = [
        cohort_meta[k] for k in sorted(cohort_meta.keys())
    ]
    lecturers_entities: List[Dict[str, str]] = [
        {"id": l, "label": l} for l in sorted(lecturer_names)
    ]
    venues_entities: List[Dict[str, str]] = sorted(
        [
            {
                "id": str(v["venueId"]),
                "label": f"{v['name']} ({v.get('category', 'Venue')})",
            }
            for v in venues_raw
        ],
        key=lambda x: x["label"].lower(),
    )

    scheduled_sessions = build_public_sessions_list(
        sessions=sessions_raw,
        assignments=assignments,
        pinned_ids=pinned_ids,
    )

    return {
        "branding": snapshot.get("branding", DEFAULT_BRANDING),
        "grid_config": grid_config,
        "has_timetable": len(scheduled_sessions) > 0,
        "published_rev": published_rev,
        "revision_id": served_rev,
        "generated_at": active_tt.get("generated_at") or snapshot.get("updated_at"),
        "entities": {
            "cohorts": cohorts_entities,
            "lecturers": lecturers_entities,
            "venues": venues_entities,
        },
        "sessions": scheduled_sessions,
    }
