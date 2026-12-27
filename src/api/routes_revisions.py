from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from src.api.auth import require_admin
from src.api.state import AppStateManager
from src.csp.revisions import (
    RevisionConflictError,
    RevisionNotFoundError,
    RevisionValidationError,
)

router = APIRouter(tags=["Revisions & Publishing"])


class CheckpointRequest(BaseModel):
    label: str
    rev_id: Optional[str] = None


class RestoreRequest(BaseModel):
    expected_working_rev: Optional[str] = None
    note: Optional[str] = None


class PublishRequest(BaseModel):
    allow_violations: bool = False


def _get_manager(request: Request) -> AppStateManager:
    return request.app.state.manager


@router.get("/api/revisions")
def list_revisions(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    return manager.revisions.list_history(limit=limit)


@router.get("/api/revisions/diff")
def diff_revisions(
    request: Request,
    from_rev: str = Query(..., alias="from", description="Source revision ID (e.g. rev_0001)"),
    to_rev: str = Query(..., alias="to", description="Target revision ID (e.g. rev_0002)"),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    try:
        return manager.revisions.diff(from_rev, to_rev)
    except RevisionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/revisions/{rev_id}")
def get_revision(
    rev_id: str,
    request: Request,
    include_payloads: bool = Query(False),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    try:
        return manager.revisions.get_revision(rev_id, include_payloads=include_payloads)
    except RevisionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/api/revisions/checkpoint")
def create_checkpoint(
    payload: CheckpointRequest,
    request: Request,
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    refs = manager.revisions.get_refs()
    target_rev = payload.rev_id or refs.get("working_rev")
    if not target_rev:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No working revision exists to tag.",
        )
    try:
        tagged = manager.revisions.tag(target_rev, payload.label)
        return {"status": "tagged", "label": payload.label.strip(), "revision": tagged}
    except RevisionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RevisionValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/api/revisions/{rev_id}/restore")
def restore_revision(
    rev_id: str,
    request: Request,
    payload: Optional[RestoreRequest] = None,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    body = payload or RestoreRequest()
    actor = str(admin.get("sub", "admin"))
    try:
        restored = manager.revisions.restore(
            rev_id,
            actor=actor,
            expected_working_rev=body.expected_working_rev,
            note=body.note,
        )
        manager.sync_working_state_from_revision(restored["rev_id"])
        return {"status": "restored", "revision": restored}
    except RevisionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "revision_conflict",
                "message": str(exc),
                "expected_working_rev": exc.expected_working_rev,
                "actual_working_rev": exc.actual_working_rev,
            },
        ) from exc
    except RevisionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/api/revisions/{rev_id}/publish")
def publish_revision(
    rev_id: str,
    request: Request,
    payload: Optional[PublishRequest] = None,
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    body = payload or PublishRequest()
    try:
        published = manager.revisions.publish(
            rev_id,
            allow_violations=body.allow_violations,
        )
        prune_summary = manager.revisions.prune_drafts(keep_recent=40)
        return {
            "status": "published",
            "revision": published,
            "prune_summary": prune_summary,
        }
    except RevisionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RevisionValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "publish_blocked", "message": str(exc)},
        ) from exc
