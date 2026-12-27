from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response

from src.api.auth import require_admin
from src.api.pdf_export import (
    VALID_LENSES,
    render_master_timetable_pdf,
    render_single_timetable_pdf,
    sanitize_filename,
)
from src.api.routes_public import resolve_public_state_snapshot
from src.api.state import AppStateManager
from src.csp.revisions import RevisionNotFoundError

router = APIRouter(tags=["PDF Exports"])


def _get_manager(request: Request) -> AppStateManager:
    return request.app.state.manager


@router.get("/api/public/export/pdf")
def export_public_single_pdf(
    request: Request,
    lens: str = Query(..., description="Entity lens: cohort, lecturer, or venue"),
    id: str = Query(..., description="Entity identifier"),
    rev: Optional[str] = Query(
        default=None,
        description="Optional revision ID preview (requires admin bearer authentication).",
    ),
) -> Response:
    if lens.strip().lower() not in VALID_LENSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid lens '{lens}'. Valid lenses: {list(VALID_LENSES)}.",
        )

    manager = _get_manager(request)
    snapshot, _served_rev, _pub_rev = resolve_public_state_snapshot(
        request, manager, rev_override=rev
    )
    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No published timetable is available for export.",
        )

    try:
        pdf_bytes = render_single_timetable_pdf(
            state=snapshot,
            lens=lens,
            entity_id=id,
            logo_path=manager.get_logo_path(),
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc.args[0] if exc.args else exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    safe_id = sanitize_filename(id)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_id}_timetable.pdf"'
        },
    )


@router.get("/api/export/master-pdf")
def export_master_pdf(
    request: Request,
    lens: str = Query("cohort", description="Entity lens: cohort, lecturer, or venue"),
    rev: Optional[str] = Query(default=None, description="Optional revision ID to render."),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Response:
    lens_norm = lens.strip().lower()
    if lens_norm not in VALID_LENSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid lens '{lens}'. Valid lenses: {list(VALID_LENSES)}.",
        )

    manager = _get_manager(request)
    if rev is not None and rev.strip():
        try:
            render_state = manager.get_snapshot_state(rev.strip())
        except RevisionNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        if render_state is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Revision '{rev}' not found.",
            )
    else:
        render_state = manager.state

    try:
        pdf_bytes = render_master_timetable_pdf(
            state=render_state,
            lens=lens_norm,
            logo_path=manager.get_logo_path(),
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc.args[0] if exc.args else exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="master_{lens_norm}_timetables.pdf"'
        },
    )
