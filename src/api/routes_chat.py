from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from src.api import llm_client
from src.api.auth import require_admin
from src.api.chat_compiler import (
    apply_patch_to_config,
    build_dataset_summary,
    build_debrief,
    build_system_prompt,
    compile_patch,
)
from src.api.routes_solve import build_saturday_explanations
from src.api.state import AppStateManager
from src.csp.affinity import resolve_session_venues_and_tiers
from src.csp.domain import build_domains, run_preflight_checks
from src.csp.entity_resolver import EntityResolver
from src.csp.optimizer import SimulatedAnnealingOptimizer
from src.csp.revisions import RevisionConflictError, RevisionNotFoundError
from src.csp.rules import EntityRuleIndex
from src.csp.solver import TimetableCSPSolver, verify_solution

router = APIRouter(tags=["AI Chat Compiler"])


class ChatInterpretRequest(BaseModel):
    message: str
    expected_working_rev: Optional[str] = None


class ChatApplyRequest(BaseModel):
    proposed_patch: Dict[str, Any]
    summary: Optional[str] = None
    expected_working_rev: Optional[str] = None
    max_iterations: Optional[int] = None


class ChatUndoRequest(BaseModel):
    target_rev_id: Optional[str] = None
    expected_working_rev: Optional[str] = None
    note: Optional[str] = None


def _get_manager(request: Request) -> AppStateManager:
    return request.app.state.manager


def _get_active_affinity(manager: AppStateManager) -> Optional[Dict[str, Any]]:
    return (
        manager.state.get("venue_affinity")
        if manager.state.get("dataset_mode") != "custom_upload"
        else None
    )


def _extract_raw_assignments_tuples(
    formatted_assignments: Dict[str, Any],
) -> Dict[str, Tuple[str, int, int | str]]:
    out: Dict[str, Tuple[str, int, int | str]] = {}
    for sid, val in (formatted_assignments or {}).items():
        if isinstance(val, dict):
            day = val.get("day")
            sp = val.get("start_period", val.get("startPeriod"))
            vid = val.get("venue_id", val.get("venueId"))
            if day is not None and sp is not None and vid is not None:
                out[sid] = (str(day), int(sp), vid)
        elif isinstance(val, (list, tuple)) and len(val) >= 3:
            out[sid] = (str(val[0]), int(val[1]), val[2])
    return out


def _format_assignments_for_state(
    final_assignments: Dict[str, Tuple[str, int, int | str]],
    sessions: List[Dict[str, Any]],
    venues: List[Dict[str, Any]],
    schema: Dict[str, Any],
    venue_tier_label: Dict[str, Dict[int | str, str]],
    sat_reasons: Dict[str, str],
    pinned_id_set: set[str],
) -> Dict[str, Dict[str, Any]]:
    venue_by_id = {v["venueId"]: v for v in venues}
    session_by_id = {s["sessionId"]: s for s in sessions}
    active_days = schema["calendar_grid"]["active_days"]
    day_to_idx = {d: i for i, d in enumerate(active_days)}

    formatted: Dict[str, Dict[str, Any]] = {}
    for sid, (d_str, sp, vid) in final_assignments.items():
        s_obj = session_by_id[sid]
        dur = int(s_obj["durationPeriods"])
        is_eve = bool(s_obj.get("isEveningStream", False))
        raw_tier = venue_tier_label.get(sid, {}).get(vid, "Tier 1A: Module Preferred")
        formatted[sid] = {
            "day": d_str,
            "day_idx": day_to_idx[d_str],
            "start_period": sp,
            "end_period": sp + dur - 1,
            "venue_id": vid,
            "venue_name": venue_by_id.get(vid, {}).get("name", f"Venue {vid}"),
            "venue_tier": raw_tier,
            "venue_sub_tier": raw_tier,
            "is_twilight": bool(is_eve and sp < 13),
            "saturday_reason": sat_reasons.get(sid, "Weekday"),
            "is_pinned": sid in pinned_id_set,
        }
    return formatted


@router.post("/api/chat/interpret")
def chat_interpret(
    payload: ChatInterpretRequest,
    request: Request,
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """
    Translates natural language into a validated, previewable constraint patch.
    Strictly read-only: zero workspace mutation and zero revision commits.
    """
    msg = (payload.message or "").strip()
    if not msg:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="message must be a non-empty string.",
        )

    manager = _get_manager(request)
    refs = manager.revisions.get_refs()
    working_rev = refs.get("working_rev")

    if payload.expected_working_rev is not None and payload.expected_working_rev != working_rev:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "revision_conflict",
                "message": (
                    f"Expected working_rev='{payload.expected_working_rev}', "
                    f"but current working_rev is '{working_rev}'."
                ),
                "expected_working_rev": payload.expected_working_rev,
                "actual_working_rev": working_rev,
            },
        )

    sessions = manager.state.get("sessions", [])
    venues = manager.state.get("venues", [])
    lecturers = manager.state.get("lecturers", [])
    cohorts_meta = manager.state.get("cohorts") or None
    active_schema = manager.state.get("schema", {})
    affinity_config = _get_active_affinity(manager)

    active_scorecard = (manager.state.get("active_timetable") or {}).get("scorecard") or {}
    active_metrics: Dict[str, Any] = {}
    if working_rev:
        try:
            rev_info = manager.revisions.get_revision(working_rev, include_payloads=True)
            active_metrics = rev_info.get("metrics") or {}
            rev_sc = (rev_info.get("payloads") or {}).get("scorecard")
            if rev_sc:
                active_scorecard = rev_sc
        except RevisionNotFoundError:
            pass

    dataset_summary = build_dataset_summary(sessions, venues)
    system_prompt = build_system_prompt(active_schema, dataset_summary)
    provider_used = llm_client.get_active_provider()

    try:
        patch_output = llm_client.translate_constraint(system_prompt, msg)
    except llm_client.LLMTranslatorError as exc:
        raise HTTPException(
            status_code=exc.http_status,
            detail=exc.to_dict(),
        ) from exc

    resolver = EntityResolver.from_dataset(
        sessions=sessions,
        venues=venues,
        lecturers=lecturers,
        cohorts=cohorts_meta,
    )
    compiled = compile_patch(
        patch_output=patch_output,
        config=active_schema,
        resolver=resolver,
        sessions=sessions,
        venues=venues,
        affinity_config=affinity_config,
        cohorts_meta=cohorts_meta,
        active_scorecard=active_scorecard,
        active_metrics=active_metrics,
    )
    compiled["working_rev"] = working_rev
    compiled["provider_used"] = provider_used
    return compiled


@router.post("/api/chat/apply")
def chat_apply(
    payload: ChatApplyRequest,
    request: Request,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """
    Statelessly re-validates `proposed_patch`, executes either Stage 2 SA warm-start
    (soft-only edits) or full Stage 1 CSP + Stage 2 SA (hard edits), commits a new
    `chat_apply` revision, and returns a grounded diff + debrief.
    """
    t0 = time.perf_counter()
    manager = _get_manager(request)
    actor = str(admin.get("sub", "admin"))

    refs = manager.revisions.get_refs()
    parent_rev = refs.get("working_rev")
    if payload.expected_working_rev is not None and payload.expected_working_rev != parent_rev:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "revision_conflict",
                "message": (
                    f"Expected working_rev='{payload.expected_working_rev}', "
                    f"but current working_rev is '{parent_rev}'."
                ),
                "expected_working_rev": payload.expected_working_rev,
                "actual_working_rev": parent_rev,
            },
        )

    sessions = manager.state.get("sessions", [])
    venues = manager.state.get("venues", [])
    cohorts_meta = manager.state.get("cohorts") or None
    active_schema = manager.state.get("schema", {})
    affinity_config = _get_active_affinity(manager)
    solver_pins = manager.get_pins_as_solver_tuples()
    pinned_id_set = set(solver_pins.keys())

    patched_schema, hard_changed, val_errors, warnings = apply_patch_to_config(
        active_schema, payload.proposed_patch
    )
    if val_errors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "invalid_patch", "errors": val_errors, "warnings": warnings},
        )

    current_raw_assignments = _extract_raw_assignments_tuples(manager.state.get("assignments") or {})
    all_session_ids = {s["sessionId"] for s in sessions}
    can_warm_start = (
        not hard_changed
        and len(current_raw_assignments) == len(all_session_ids)
        and set(current_raw_assignments.keys()) == all_session_ids
    )

    csp_solve_ms = 0.0
    csp_nodes = 0
    csp_backtracks = 0
    csp_pruned = 0

    if can_warm_start:
        # Fast path: soft-only edit -> skip Stage 1 CSP and warm-start Stage 2 SA directly
        solver_path = "sa_warm_start"
        rule_idx = EntityRuleIndex.from_schema(patched_schema, sessions=sessions, venues=venues)
        compatible_venues: Dict[str, List[int | str]] = {}
        venue_tier_label: Dict[str, Dict[int | str, str]] = {}
        for s in sessions:
            sid = s["sessionId"]
            vids, t_labels, _ = resolve_session_venues_and_tiers(
                session=s,
                venues=venues,
                schema=patched_schema,
                affinity_config=affinity_config,
                include_fallbacks=False,
                cohorts_meta=cohorts_meta,
                rule_index=rule_idx,
            )
            compatible_venues[sid] = vids
            venue_tier_label[sid] = t_labels
        start_assignments = current_raw_assignments
    else:
        # Hard path: run Sprint 3 preflight checks first, then full Stage 1 CSP + Stage 2 SA
        solver_path = "full_csp_sa"
        preflight = run_preflight_checks(
            sessions=sessions,
            venues=venues,
            schema=patched_schema,
            include_fallback_venues=False,
            affinity_config=affinity_config,
            cohorts_meta=cohorts_meta,
        )
        if not preflight["passed"]:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "preflight_failed",
                    "message": "Hard constraint patch failed preflight checks; no revision committed.",
                    "preflight": preflight,
                },
            )

        solver = TimetableCSPSolver(
            sessions=sessions,
            venues=venues,
            schema=patched_schema,
            affinity_config=affinity_config,
            pinned_assignments=solver_pins,
            cohorts_meta=cohorts_meta,
        )
        try:
            start_assignments, csp_stats = solver.solve(pinned_assignments=solver_pins)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "pin_or_domain_error", "message": str(exc)},
            ) from exc

        if csp_stats.status != "SOLVED":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "unsatisfiable",
                    "status": csp_stats.status,
                    "message": f"Solver returned status '{csp_stats.status}'; no revision committed.",
                },
            )

        csp_solve_ms = round(csp_stats.runtime_seconds * 1000.0, 2)
        csp_nodes = csp_stats.nodes_visited
        csp_backtracks = csp_stats.backtracks
        csp_pruned = csp_stats.pruned_values
        compatible_venues = solver.compatible_venues
        venue_tier_label = solver.venue_tier_label

    optimizer = SimulatedAnnealingOptimizer(
        sessions=sessions,
        venues=venues,
        schema=patched_schema,
        initial_assignments=start_assignments,
        compatible_venues=compatible_venues,
        venue_tier_label=venue_tier_label,
        affinity_config=affinity_config,
        pinned_session_ids=pinned_id_set,
        cohorts_meta=cohorts_meta,
    )
    final_assignments, opt_stats = optimizer.optimize(max_iterations=payload.max_iterations)
    optimize_ms = round(opt_stats.runtime_seconds * 1000.0, 2)
    scorecard = opt_stats.to_dict()

    initial_domains = build_domains(
        sessions,
        venues,
        patched_schema,
        affinity_config=affinity_config,
        cohorts_meta=cohorts_meta,
    )
    verification = verify_solution(
        sessions,
        final_assignments,
        initial_domains,
        venue_tier_labels=venue_tier_label,
        venues=venues,
        schema=patched_schema,
    )
    hard_violations = (
        verification["unassigned_count"]
        + verification["unary_violations"]
        + verification["lecturer_overlaps"]
        + verification["cohort_overlaps"]
        + verification["venue_double_bookings"]
        + verification.get("venue_hopping_violations", 0)
        + verification.get("zone_switch_violations", 0)
        + verification.get("entity_rule_violations", 0)
    )
    scorecard["hard_violations"] = hard_violations

    sat_report = verification.get("saturday_report", {})
    sat_reasons = sat_report.get("session_reasons", {})
    saturday_explanations = build_saturday_explanations(
        sessions=sessions,
        assignments=final_assignments,
        schema=patched_schema,
    )
    formatted_assignments = _format_assignments_for_state(
        final_assignments=final_assignments,
        sessions=sessions,
        venues=venues,
        schema=patched_schema,
        venue_tier_label=venue_tier_label,
        sat_reasons=sat_reasons,
        pinned_id_set=pinned_id_set,
    )

    tot = max(1, verification["total_sessions"])
    total_cohorts = max(1, sat_report.get("total_cohorts", 1))
    kpis: Dict[str, Any] = {
        "total_sessions": verification["total_sessions"],
        "assigned_sessions": verification["assigned_sessions"],
        "backtracks": csp_backtracks,
        "hard_violations": hard_violations,
        "tier1_affinity_pct": round(verification["tier_1_total"] / tot * 100.0, 1),
        "tier1a_exact_pct": round(verification["tier_1a_count"] / tot * 100.0, 1),
        "saturday_sessions": sat_report.get("csp_saturday_total", 0),
        "saturday_theory_sessions": sat_report.get("csp_saturday_theory_count", 0),
        "saturday_free_cohorts": sat_report.get("csp_saturday_free_cohorts", 0),
        "total_cohorts": sat_report.get("total_cohorts", 0),
        "saturday_free_cohorts_pct": round(
            sat_report.get("csp_saturday_free_cohorts", 0) / total_cohorts * 100.0, 1
        ),
        "evening_twilight_sessions": verification["evening_twilight_used"],
        "objective_improvement_pct": scorecard.get("improvementPct", 0.0),
    }

    summary_text = (payload.summary or "").strip() or (
        f"Chat apply ({solver_path}): "
        f"{len(payload.proposed_patch.get('global_soft_updates') or {})} global, "
        f"{len(payload.proposed_patch.get('entity_rules_upsert') or [])} upserted, "
        f"{len(payload.proposed_patch.get('entity_rules_remove') or [])} removed"
    )

    generated_at = datetime.now(timezone.utc).isoformat()
    try:
        new_rev = manager.commit_revision(
            action="chat_apply",
            actor=actor,
            summary=summary_text,
            config=patched_schema,
            pins=manager.state.get("pinned_assignments", {}),
            schedule=formatted_assignments,
            scorecard=scorecard,
            metrics={"hard_violations": hard_violations},
            expected_working_rev=payload.expected_working_rev,
        )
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

    with manager._lock:
        manager.state["schema"] = patched_schema
        manager.state["assignments"] = formatted_assignments
        manager.state["telemetry"] = {
            "status": "SOLVED",
            "totalVariables": verification["total_sessions"],
            "runtimeMs": csp_solve_ms,
            "optimizeMs": optimize_ms,
            "nodesVisited": csp_nodes,
            "backtracks": csp_backtracks,
            "prunedValues": csp_pruned,
            "pinnedCount": len(pinned_id_set),
            "validHardConstraints": hard_violations == 0,
            "tier1AffinityCount": verification["tier_1_total"],
            "tier1AffinityPct": kpis["tier1_affinity_pct"],
            "tier1AExactModuleCount": verification["tier_1a_count"],
            "cspSaturdayTotal": kpis["saturday_sessions"],
            "cspSaturdayFreeCohorts": kpis["saturday_free_cohorts"],
            "totalCohorts": kpis["total_cohorts"],
            "twilightCount": kpis["evening_twilight_sessions"],
            "optimizer": scorecard,
            "solverPath": solver_path,
        }
        manager.state["active_timetable"] = {
            "generated_at": generated_at,
            "has_timetable": True,
            "status": "SOLVED",
            "solve_ms": csp_solve_ms,
            "optimize_ms": optimize_ms,
            "hard_violations": hard_violations,
            "kpis": kpis,
            "scorecard": scorecard,
            "saturday_explanations": saturday_explanations,
            "pinned_count": len(pinned_id_set),
            "revision_id": new_rev["rev_id"],
        }
        manager.save()

    diff = (
        manager.revisions.diff(parent_rev, new_rev["rev_id"])
        if parent_rev
        else {
            "from_rev": None,
            "to_rev": new_rev["rev_id"],
            "datasets_changed": [],
            "config_diff": {},
            "pin_diff": {},
            "schedule_diff": {"moved_count": 0, "added": [], "removed": [], "moved": [], "truncated": False},
            "scorecard_delta": {},
            "schema_changed": True,
        }
    )
    debrief = build_debrief(diff, scorecard=scorecard, warnings=warnings)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "revision": new_rev,
        "schedule_summary": kpis,
        "scorecard": scorecard,
        "diff": diff,
        "debrief": debrief,
        "solver_path": solver_path,
        "elapsed_ms": elapsed_ms,
        "warnings": warnings,
    }


@router.post("/api/chat/undo")
def chat_undo(
    request: Request,
    payload: Optional[ChatUndoRequest] = None,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Append-only undo restoring `target_rev_id` (defaulting to current `working_rev`'s parent)."""
    manager = _get_manager(request)
    body = payload or ChatUndoRequest()
    actor = str(admin.get("sub", "admin"))

    refs = manager.revisions.get_refs()
    current_rev_id = refs.get("working_rev")
    if not current_rev_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No working revision exists to undo.",
        )

    if body.expected_working_rev is not None and body.expected_working_rev != current_rev_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "revision_conflict",
                "message": (
                    f"Expected working_rev='{body.expected_working_rev}', "
                    f"but current working_rev is '{current_rev_id}'."
                ),
                "expected_working_rev": body.expected_working_rev,
                "actual_working_rev": current_rev_id,
            },
        )

    current_manifest = manager.revisions.get_revision(current_rev_id, include_payloads=False)
    target_rev_id = body.target_rev_id or current_manifest.get("parent_rev_id")
    if not target_rev_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Revision '{current_rev_id}' has no parent revision to undo to.",
        )

    try:
        restored = manager.revisions.restore(
            target_rev_id,
            actor=actor,
            expected_working_rev=body.expected_working_rev,
            note=body.note or "Chat undo",
        )
        manager.sync_working_state_from_revision(restored["rev_id"])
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

    diff = manager.revisions.diff(current_rev_id, restored["rev_id"])
    restored_full = manager.revisions.get_revision(restored["rev_id"], include_payloads=True)
    scorecard = (restored_full.get("payloads") or {}).get("scorecard")
    debrief = build_debrief(diff, scorecard=scorecard)

    return {
        "restored_revision": restored,
        "diff": diff,
        "debrief": debrief,
    }
