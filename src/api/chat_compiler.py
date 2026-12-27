from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from typing import Any, Dict, List, Optional, Tuple

from src.api.llm_client import LLMTranslatorError, PatchOp, PatchOutput, generate_debrief
from src.csp.domain import get_venue_tags, run_preflight_checks
from src.csp.entity_resolver import EntityResolver, ResolutionResult
from src.csp.rules import (
    EntityRule,
    migrate_config,
    parse_entity_rules,
)

MIN_WEIGHT = 0.0
MAX_WEIGHT = 100.0


def build_dataset_summary(
    sessions: List[Dict[str, Any]],
    venues: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Extracts privacy-safe schema/metadata summary (available tags, zones, session types, counts)
    without ever including raw CSV rows, lecturer rosters, cohort lists, or timetable assignments.
    """
    tags = sorted({t for v in venues for t in get_venue_tags(v)})
    zones = sorted(
        {str(v.get("zone", "") or "").strip() for v in venues if str(v.get("zone", "") or "").strip()}
    )
    session_types = sorted(
        {
            str(s.get("sessionType", "") or "").strip()
            for s in sessions
            if str(s.get("sessionType", "") or "").strip()
        }
    )
    required_tags = sorted(
        {
            str(s.get("requiredTag", s.get("required_tag", "")) or "").strip().lower()
            for s in sessions
            if str(s.get("requiredTag", s.get("required_tag", "")) or "").strip()
        }
    )
    return {
        "available_tags": tags,
        "available_zones": zones,
        "session_types": session_types,
        "required_tags": required_tags,
        "session_count": len(sessions),
        "venue_count": len(venues),
    }


def build_system_prompt(
    config: Dict[str, Any],
    dataset_summary: Dict[str, Any],
) -> str:
    """
    Dynamically constructs the privacy-minimized system prompt from live schema v2 metadata.
    Never includes raw CSV rows, timetable assignments, full entity rosters, emails, or
    sensitive accommodation `reason` notes.
    """
    cfg = migrate_config(config)
    grid = cfg.get("calendar_grid") or {}
    active_days = list(grid.get("active_days") or [])
    periods_per_day = int(grid.get("periods_per_day", 18))

    global_rules_meta: List[Dict[str, Any]] = []
    for rid, rcfg in (cfg.get("soft_constraints") or {}).items():
        if not isinstance(rcfg, dict):
            continue
        entry: Dict[str, Any] = {
            "rule_id": rid,
            "enabled": bool(rcfg.get("enabled", True)),
            "weight": float(rcfg.get("weight", 0.0)),
        }
        if rcfg.get("description"):
            entry["description"] = str(rcfg["description"])
        global_rules_meta.append(entry)

    # Compact active entity_rules summary — omit `reason` and raw private notes
    active_entity_rules_meta: List[Dict[str, Any]] = []
    for er in cfg.get("entity_rules") or []:
        if not isinstance(er, dict):
            continue
        active_entity_rules_meta.append(
            {
                "id": er.get("id"),
                "rule_type": er.get("rule_type"),
                "mode": er.get("mode"),
                "enabled": bool(er.get("enabled", True)),
                "target_type": er.get("target_type"),
                "weight": float(er.get("weight", 0.0)),
            }
        )

    avail_tags = list(dataset_summary.get("available_tags") or [])
    avail_zones = list(dataset_summary.get("available_zones") or [])
    session_types = list(dataset_summary.get("session_types") or [])

    metadata_block = {
        "weight_range": [MIN_WEIGHT, MAX_WEIGHT],
        "active_days": active_days,
        "valid_periods": f"1..{periods_per_day}",
        "available_venue_tags": avail_tags,
        "available_campus_zones": avail_zones,
        "session_types": session_types,
        "global_soft_constraints": global_rules_meta,
        "active_entity_rules": active_entity_rules_meta,
        "entity_rule_templates": {
            "time_window_rule": {
                "target_type": ["lecturer", "cohort", "venue", "session"],
                "mode": ["hard", "soft"],
                "effect": {
                    "hard": ["block"],
                    "soft": ["avoid", "prefer"],
                },
                "fields": ["target_query", "days", "periods (optional)", "weight (soft)", "include_shared_sessions"],
            },
            "venue_tag_rule": {
                "target_type": ["cohort", "lecturer", "session"],
                "mode": ["hard", "soft"],
                "match": ["all", "any"],
                "fields": ["target_query", "tags", "match", "applies_to_session_types (optional)", "weight (soft)", "include_shared_sessions"],
            },
            "venue_exclusion_rule": {
                "target_type": ["cohort", "lecturer", "session"],
                "mode": ["hard", "soft"],
                "fields": ["target_query", "venue_queries", "campus_zone_queries", "weight (soft)", "include_shared_sessions"],
            },
        },
    }

    return (
        "You are a neuro-symbolic constraint translator for an academic timetabling engine.\n"
        "Convert the registrar's natural-language request into a strict JSON PatchOutput object.\n\n"
        "RULES:\n"
        "1. Understand English, Swahili, and code-switched phrasing (for example, requests to reduce "
        "or avoid Saturday classes map to `minimize_saturday_theory` or a `time_window_rule` on SATURDAY).\n"
        "2. Map qualitative priority cues to weights in [0.0, 100.0]: low/slight ~ 15-25, moderate ~ 45-60, "
        "high/strong ~ 75-85, maximum/top priority ~ 95-100.\n"
        "3. Global soft edits use `op_kind='global_soft'` and MUST use an exact `rule_id` from "
        "`global_soft_constraints` below. Never invent global rule IDs.\n"
        "4. Entity-level rules use `op_kind='entity_rule_upsert'` or `op_kind='entity_rule_remove'`. "
        "Put raw user-mentioned names/IDs into `target_query`, `venue_queries`, `campus_zone_queries`, or `tags`; "
        "the local engine resolves them deterministically.\n"
        "5. If the user's wording is ambiguous between a strict hard ban and a soft preference "
        "(e.g., 'don't schedule X on Saturday'), set `action='clarify_hard_vs_soft'`, ask a concise "
        "`clarification_question`, and keep `patch_ops` empty.\n"
        "6. If the user asks to lock a specific class to a specific time/room, set `action='pin_session'` "
        "and populate `pin_hint`.\n"
        "7. If the user asks why the schedule/score looks the way it does, set `action='explain_scorecard'` "
        "with empty `patch_ops`.\n"
        "8. If any part of the request cannot be represented by the supported rules below (for example, "
        "changing curriculum credits, hiring staff, or arbitrary unsupported constraints), list it in "
        "`unsupported_requests` and NEVER fabricate compliance. Use `action='reject_unsupported'` if nothing "
        "in the request is supported.\n"
        "9. Multi-rule requests in one turn should emit multiple entries in `patch_ops`.\n\n"
        "LIVE ENGINE METADATA:\n"
        f"{json.dumps(metadata_block, indent=2, sort_keys=True)}"
    )


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")
    return slug[:32] or "target"


def _clamp_weight(raw_weight: Optional[float], label: str, warnings: List[str]) -> float:
    if raw_weight is None:
        return 50.0
    fval = float(raw_weight)
    if fval < MIN_WEIGHT:
        warnings.append(f"Weight {fval} for '{label}' was clamped to {MIN_WEIGHT}.")
        return MIN_WEIGHT
    if fval > MAX_WEIGHT:
        warnings.append(f"Weight {fval} for '{label}' was clamped to {MAX_WEIGHT}.")
        return MAX_WEIGHT
    return round(fval, 2)


def _resolve_target(resolver: EntityResolver, target_type: str, query: str) -> ResolutionResult:
    return resolver.resolve_entity(query, entity_type=target_type)


def _summarize_ops(proposed_patch: Dict[str, Any], config: Dict[str, Any]) -> Tuple[List[str], Dict[str, Any]]:
    raw_ops_summary: List[str] = []
    global_diffs: Dict[str, Any] = {}
    sc = config.get("soft_constraints") or {}

    for rid, upd in (proposed_patch.get("global_soft_updates") or {}).items():
        old_cfg = sc.get(rid) or {}
        new_cfg = {
            "enabled": upd.get("enabled", old_cfg.get("enabled", True)),
            "weight": upd.get("weight", old_cfg.get("weight", 0.0)),
        }
        global_diffs[rid] = {
            "before": {"enabled": old_cfg.get("enabled"), "weight": old_cfg.get("weight")},
            "after": new_cfg,
        }
        raw_ops_summary.append(
            f"Update global soft rule '{rid}': enabled={new_cfg['enabled']}, weight={old_cfg.get('weight')} -> {new_cfg['weight']}"
        )

    existing_er = {r["id"]: r for r in (config.get("entity_rules") or []) if isinstance(r, dict) and "id" in r}
    added: List[Dict[str, Any]] = []
    modified: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []

    for rule in proposed_patch.get("entity_rules_upsert") or []:
        rid = rule["id"]
        if rid in existing_er:
            modified.append({"id": rid, "before": existing_er[rid], "after": rule})
            raw_ops_summary.append(
                f"Update {rule['mode']} {rule['rule_type']} '{rid}' for {rule['target_type']} '{rule['target_id']}'"
            )
        else:
            added.append(rule)
            raw_ops_summary.append(
                f"Add {rule['mode']} {rule['rule_type']} '{rid}' for {rule['target_type']} '{rule['target_id']}'"
            )

    for rid in proposed_patch.get("entity_rules_remove") or []:
        if rid in existing_er:
            removed.append(existing_er[rid])
        raw_ops_summary.append(f"Remove entity rule '{rid}'")

    hard_changed = any(r.get("mode") == "hard" for r in added) or any(
        (m["before"].get("mode") == "hard" or m["after"].get("mode") == "hard") for m in modified
    ) or any(r.get("mode") == "hard" for r in removed)

    diff_preview = {
        "global_soft_constraints": global_diffs,
        "entity_rules_added": added,
        "entity_rules_modified": modified,
        "entity_rules_removed": removed,
        "hard_changed": hard_changed,
    }
    return raw_ops_summary, diff_preview


def apply_patch_to_config(
    config: Dict[str, Any],
    proposed_patch: Dict[str, Any],
) -> Tuple[Dict[str, Any], bool, List[str], List[str]]:
    """
    Statelessly re-validates and applies `proposed_patch` to a cloned schema v2 config.
    Returns `(patched_config, hard_changed, validation_errors, warnings)`.
    Never mutates the input `config`.
    """
    patched = migrate_config(config)
    validation_errors: List[str] = []
    warnings: List[str] = []

    if not isinstance(proposed_patch, dict):
        return patched, False, ["proposed_patch must be a JSON object."], warnings

    sc = patched.setdefault("soft_constraints", {})
    allowed_global_ids = set(sc.keys())

    # 1. Global soft updates (strict whitelist + weight clamp)
    global_updates = proposed_patch.get("global_soft_updates") or {}
    if not isinstance(global_updates, dict):
        validation_errors.append("'global_soft_updates' must be an object.")
    else:
        for rid, upd in global_updates.items():
            if rid not in allowed_global_ids:
                validation_errors.append(
                    f"Unknown global soft constraint '{rid}'. Allowed: {sorted(allowed_global_ids)}."
                )
                continue
            if not isinstance(upd, dict):
                validation_errors.append(f"Invalid update payload for global rule '{rid}'.")
                continue
            if "enabled" in upd and upd["enabled"] is not None:
                if not isinstance(upd["enabled"], bool):
                    validation_errors.append(f"'enabled' for '{rid}' must be a boolean.")
                else:
                    sc[rid]["enabled"] = upd["enabled"]
            if "weight" in upd and upd["weight"] is not None:
                if isinstance(upd["weight"], bool) or not isinstance(upd["weight"], (int, float)):
                    validation_errors.append(f"'weight' for '{rid}' must be numeric.")
                else:
                    sc[rid]["weight"] = _clamp_weight(float(upd["weight"]), rid, warnings)

    # 2. Entity rules upsert & remove
    existing_list = list(patched.get("entity_rules") or [])
    existing_by_id: Dict[str, Dict[str, Any]] = {
        r["id"]: deepcopy(r) for r in existing_list if isinstance(r, dict) and "id" in r
    }
    order_ids: List[str] = [r["id"] for r in existing_list if isinstance(r, dict) and "id" in r]

    hard_changed = False

    remove_ids = proposed_patch.get("entity_rules_remove") or []
    if not isinstance(remove_ids, list):
        validation_errors.append("'entity_rules_remove' must be a list of rule IDs.")
    else:
        for rid in remove_ids:
            if rid not in existing_by_id:
                validation_errors.append(f"Cannot remove entity rule '{rid}': rule ID does not exist.")
                continue
            if existing_by_id[rid].get("mode") == "hard":
                hard_changed = True
            del existing_by_id[rid]
            order_ids = [x for x in order_ids if x != rid]

    upserts = proposed_patch.get("entity_rules_upsert") or []
    if not isinstance(upserts, list):
        validation_errors.append("'entity_rules_upsert' must be a list of entity rule objects.")
    else:
        for raw_rule in upserts:
            if not isinstance(raw_rule, dict):
                validation_errors.append("Each entry in 'entity_rules_upsert' must be an object.")
                continue
            cand = deepcopy(raw_rule)
            if cand.get("mode") == "soft" and cand.get("weight") is not None:
                if not isinstance(cand["weight"], bool) and isinstance(cand["weight"], (int, float)):
                    cand["weight"] = _clamp_weight(
                        float(cand["weight"]), str(cand.get("id", "entity_rule")), warnings
                    )
            try:
                validated: List[EntityRule] = parse_entity_rules([cand], schema=patched)
            except Exception as exc:
                validation_errors.append(f"Invalid entity rule '{cand.get('id', '?')}': {exc}")
                continue
            rule_dict = validated[0].model_dump(mode="python")
            rid = rule_dict["id"]
            prev = existing_by_id.get(rid)
            if rule_dict.get("mode") == "hard" or (prev is not None and prev.get("mode") == "hard"):
                hard_changed = True
            existing_by_id[rid] = rule_dict
            if rid not in order_ids:
                order_ids.append(rid)

    patched["entity_rules"] = [existing_by_id[rid] for rid in order_ids if rid in existing_by_id]

    # Final whole-list validation (guarantees ID uniqueness & schema calendar bounds)
    if not validation_errors:
        try:
            parse_entity_rules(patched["entity_rules"], schema=patched)
        except Exception as exc:
            validation_errors.append(f"Compiled entity_rules validation failed: {exc}")

    return patched, hard_changed, validation_errors, warnings


def compile_patch(
    patch_output: PatchOutput,
    config: Dict[str, Any],
    resolver: EntityResolver,
    *,
    sessions: Optional[List[Dict[str, Any]]] = None,
    venues: Optional[List[Dict[str, Any]]] = None,
    affinity_config: Optional[Dict[str, Any]] = None,
    cohorts_meta: Optional[Dict[str, Dict[str, Any]]] = None,
    active_scorecard: Optional[Dict[str, Any]] = None,
    active_metrics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Post-LLM deterministic compilation & safety gate.
    Resolves entity/tag queries locally via `EntityResolver`, clamps weights, whitelists
    global rule IDs, validates every compiled rule against Sprint 3 Pydantic models, and
    runs dry-run preflight preview for hard entity rules.
    """
    cfg = migrate_config(config)
    allowed_global_ids = set((cfg.get("soft_constraints") or {}).keys())
    existing_er_by_id = {
        r["id"]: r for r in (cfg.get("entity_rules") or []) if isinstance(r, dict) and "id" in r
    }

    global_soft_updates: Dict[str, Dict[str, Any]] = {}
    entity_rules_upsert: List[Dict[str, Any]] = []
    entity_rules_remove: List[str] = []

    warnings: List[str] = []
    validation_errors: List[str] = []
    preflight_warnings: List[Dict[str, Any]] = []
    ambiguity_candidates: List[Dict[str, Any]] = []
    missing_tag_metadata: List[Dict[str, Any]] = []
    needs_clarification = patch_output.action == "clarify_hard_vs_soft"
    clarification_question = patch_output.clarification_question
    assistant_reply = patch_output.assistant_reply
    unsupported_requests = list(patch_output.unsupported_requests or [])

    # Handle explain_scorecard directly from grounded stored metrics
    if patch_output.action == "explain_scorecard":
        assistant_reply = format_scorecard_explanation(
            scorecard=active_scorecard,
            metrics=active_metrics,
            config=cfg,
        )

    # Resolve pin_hint if action == pin_session
    resolved_pin_hint: Optional[Dict[str, Any]] = None
    if patch_output.pin_hint is not None:
        ph = patch_output.pin_hint
        resolved_pin_hint = {
            "session_query": ph.session_query,
            "day": ph.day,
            "period": ph.period,
            "venue_query": ph.venue_query,
        }
        if ph.session_query:
            s_res = resolver.resolve_session(ph.session_query)
            resolved_pin_hint["session_resolution"] = s_res.to_dict()
            if s_res.status == "ambiguous":
                needs_clarification = True
                ambiguity_candidates.append(s_res.to_dict())
            elif s_res.status == "not_found":
                validation_errors.append(s_res.message)
        if ph.venue_query:
            v_res = resolver.resolve_venue(ph.venue_query)
            resolved_pin_hint["venue_resolution"] = v_res.to_dict()
            if v_res.status == "ambiguous":
                needs_clarification = True
                ambiguity_candidates.append(v_res.to_dict())
            elif v_res.status == "not_found":
                validation_errors.append(v_res.message)

    # Compile each PatchOp deterministically
    for idx, op in enumerate(patch_output.patch_ops):
        if op.op_kind == "global_soft":
            rid = (op.rule_id or "").strip()
            if not rid or rid not in allowed_global_ids:
                validation_errors.append(
                    f"Unknown global soft constraint '{rid or '(missing)'}'. "
                    f"Valid IDs: {sorted(allowed_global_ids)}."
                )
                continue
            upd: Dict[str, Any] = {}
            if op.enabled is not None:
                upd["enabled"] = bool(op.enabled)
            if op.weight is not None:
                upd["weight"] = _clamp_weight(op.weight, rid, warnings)
            if not upd:
                warnings.append(f"Global soft op for '{rid}' had neither 'enabled' nor 'weight'; ignored.")
                continue
            global_soft_updates[rid] = {**global_soft_updates.get(rid, {}), **upd}

        elif op.op_kind == "entity_rule_remove":
            rid = (op.rule_id or "").strip()
            if rid and rid in existing_er_by_id:
                if rid not in entity_rules_remove:
                    entity_rules_remove.append(rid)
            elif op.target_query and op.target_type and op.target_type != "global":
                t_res = _resolve_target(resolver, op.target_type, op.target_query)
                if t_res.status == "ambiguous":
                    needs_clarification = True
                    ambiguity_candidates.append(t_res.to_dict())
                elif t_res.status == "resolved" and t_res.canonical_id:
                    matched_ids = [
                        r_id
                        for r_id, r_obj in existing_er_by_id.items()
                        if r_obj.get("target_type") == op.target_type
                        and str(r_obj.get("target_id", "")).lower() == t_res.canonical_id.lower()
                        and (op.rule_type is None or r_obj.get("rule_type") == op.rule_type)
                    ]
                    if len(matched_ids) == 1:
                        if matched_ids[0] not in entity_rules_remove:
                            entity_rules_remove.append(matched_ids[0])
                    elif len(matched_ids) > 1:
                        needs_clarification = True
                        ambiguity_candidates.append(
                            {
                                "status": "ambiguous",
                                "entity_type": "entity_rule",
                                "query": op.target_query,
                                "candidates": [{"canonical_id": mid, "display_name": mid} for mid in matched_ids],
                                "message": f"Multiple active rules match '{t_res.canonical_id}': {matched_ids}.",
                            }
                        )
                    else:
                        validation_errors.append(
                            f"No active entity rule found for {op.target_type} '{t_res.canonical_id}'."
                        )
                else:
                    validation_errors.append(t_res.message or f"Could not resolve target '{op.target_query}'.")
            else:
                validation_errors.append(f"Entity rule '{rid or '(missing)'}' does not exist.")

        elif op.op_kind == "entity_rule_upsert":
            compiled_rule = _compile_entity_upsert_op(
                op=op,
                idx=idx,
                cfg=cfg,
                resolver=resolver,
                warnings=warnings,
                validation_errors=validation_errors,
                ambiguity_candidates=ambiguity_candidates,
                missing_tag_metadata=missing_tag_metadata,
                preflight_warnings=preflight_warnings,
            )
            if compiled_rule is None:
                if ambiguity_candidates:
                    needs_clarification = True
                continue
            entity_rules_upsert.append(compiled_rule)

    if ambiguity_candidates:
        needs_clarification = True
        if not clarification_question:
            first = ambiguity_candidates[0]
            cands = ", ".join(str(c.get("display_name") or c.get("canonical_id")) for c in first.get("candidates", [])[:6])
            clarification_question = (
                f"'{first.get('query')}' is ambiguous. Did you mean one of: {cands}?"
            )

    proposed_patch: Dict[str, Any] = {
        "global_soft_updates": global_soft_updates,
        "entity_rules_upsert": entity_rules_upsert,
        "entity_rules_remove": entity_rules_remove,
        "pin_hint": resolved_pin_hint,
    }

    raw_ops_summary, diff_preview = _summarize_ops(proposed_patch, cfg)

    # Dry-run Sprint 3 preflight preview whenever a hard entity rule is proposed
    has_blocking_preflight = False
    if (
        sessions is not None
        and venues is not None
        and not validation_errors
        and not needs_clarification
        and (entity_rules_upsert or entity_rules_remove)
        and diff_preview.get("hard_changed")
    ):
        preview_cfg, _, preview_errs, _ = apply_patch_to_config(cfg, proposed_patch)
        if preview_errs:
            validation_errors.extend(preview_errs)
        else:
            pf = run_preflight_checks(
                sessions=sessions,
                venues=venues,
                schema=preview_cfg,
                include_fallback_venues=False,
                affinity_config=affinity_config,
                cohorts_meta=cohorts_meta,
            )
            er_check = pf.get("entity_rules_check") or {}
            for finding in er_check.get("findings") or []:
                preflight_warnings.append(finding)
                has_blocking_preflight = True
            for warn in er_check.get("warnings") or []:
                preflight_warnings.append(warn)
            if not pf.get("passed", True):
                has_blocking_preflight = True

    has_mutations = bool(global_soft_updates or entity_rules_upsert or entity_rules_remove)
    non_mutating_actions = {
        "clarify_hard_vs_soft",
        "explain_scorecard",
        "reject_unsupported",
        "pin_session",
    }
    can_apply = (
        has_mutations
        and patch_output.action not in non_mutating_actions
        and not needs_clarification
        and len(validation_errors) == 0
        and len(missing_tag_metadata) == 0
        and not has_blocking_preflight
    )

    return {
        "action": patch_output.action,
        "assistant_reply": assistant_reply,
        "proposed_patch": proposed_patch,
        "raw_ops_summary": raw_ops_summary,
        "diff_preview": diff_preview,
        "needs_clarification": needs_clarification,
        "clarification_question": clarification_question,
        "ambiguity_candidates": ambiguity_candidates,
        "missing_tag_metadata": missing_tag_metadata,
        "unsupported_requests": unsupported_requests,
        "preflight_warnings": preflight_warnings,
        "warnings": warnings,
        "validation_errors": validation_errors,
        "can_apply": can_apply,
    }


def _compile_entity_upsert_op(
    *,
    op: PatchOp,
    idx: int,
    cfg: Dict[str, Any],
    resolver: EntityResolver,
    warnings: List[str],
    validation_errors: List[str],
    ambiguity_candidates: List[Dict[str, Any]],
    missing_tag_metadata: List[Dict[str, Any]],
    preflight_warnings: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    rule_type = op.rule_type
    if rule_type not in ("time_window_rule", "venue_tag_rule", "venue_exclusion_rule"):
        validation_errors.append(f"Op #{idx + 1}: missing or invalid rule_type '{rule_type}'.")
        return None

    target_type = op.target_type
    if not target_type or target_type == "global":
        validation_errors.append(f"Op #{idx + 1}: entity rule requires a non-global target_type.")
        return None

    target_query = (op.target_query or "").strip()
    if not target_query:
        validation_errors.append(f"Op #{idx + 1}: entity rule requires a non-empty target_query.")
        return None

    target_res = _resolve_target(resolver, target_type, target_query)
    if target_res.status == "ambiguous":
        ambiguity_candidates.append(target_res.to_dict())
        return None
    if target_res.status != "resolved" or not target_res.canonical_id:
        validation_errors.append(target_res.message or f"Could not resolve {target_type} '{target_query}'.")
        return None
    canonical_target_id = target_res.canonical_id

    mode = op.mode or "soft"
    enabled = True if op.enabled is None else bool(op.enabled)
    include_shared = True if op.include_shared_sessions is None else bool(op.include_shared_sessions)
    weight = 0.0 if mode == "hard" else _clamp_weight(op.weight, op.rule_id or canonical_target_id, warnings)
    rule_id = (op.rule_id or "").strip() or f"chat_{rule_type}_{target_type}_{_slugify(canonical_target_id)}"

    candidate: Dict[str, Any] = {
        "id": rule_id,
        "rule_type": rule_type,
        "mode": mode,
        "enabled": enabled,
        "target_type": target_type,
        "target_id": canonical_target_id,
        "weight": weight,
        "include_shared_sessions": include_shared,
        "reason": op.reason,
    }

    if rule_type == "time_window_rule":
        effect = op.effect or ("block" if mode == "hard" else "avoid")
        candidate["effect"] = effect
        candidate["days"] = list(op.days or [])
        if op.periods is not None:
            candidate["periods"] = list(op.periods)

    elif rule_type == "venue_tag_rule":
        raw_tags = list(op.tags or [])
        if not raw_tags:
            validation_errors.append(f"Op #{idx + 1}: venue_tag_rule requires at least one tag.")
            return None
        resolved_tags: List[str] = []
        blocked_by_tag = False
        for tq in raw_tags:
            t_res = resolver.resolve_venue_tag(tq)
            if t_res.status == "resolved" and t_res.canonical_id:
                if t_res.canonical_id not in resolved_tags:
                    resolved_tags.append(t_res.canonical_id)
            elif t_res.status == "missing_tag_metadata":
                entry = {
                    "code": "missing_tag_metadata",
                    "query": tq,
                    "target_type": target_type,
                    "target_id": canonical_target_id,
                    "suggested_tags": list(t_res.suggested_tags),
                    "message": t_res.message,
                }
                missing_tag_metadata.append(entry)
                preflight_warnings.append(entry)
                blocked_by_tag = True
            elif t_res.status == "ambiguous":
                ambiguity_candidates.append(t_res.to_dict())
                blocked_by_tag = True
            else:
                validation_errors.append(t_res.message or f"Unknown venue tag '{tq}'.")
                blocked_by_tag = True
        if blocked_by_tag:
            return None
        candidate["tags"] = resolved_tags
        candidate["match"] = op.match or "all"
        if op.applies_to_session_types is not None:
            candidate["applies_to_session_types"] = list(op.applies_to_session_types)

    elif rule_type == "venue_exclusion_rule":
        resolved_vids: List[str] = []
        resolved_zones: List[str] = []
        blocked = False
        for vq in op.venue_queries or []:
            v_res = resolver.resolve_venue(vq)
            if v_res.status == "resolved" and v_res.canonical_id:
                if v_res.canonical_id not in resolved_vids:
                    resolved_vids.append(v_res.canonical_id)
            elif v_res.status == "ambiguous":
                ambiguity_candidates.append(v_res.to_dict())
                blocked = True
            else:
                validation_errors.append(v_res.message or f"Unknown venue '{vq}'.")
                blocked = True
        for zq in op.campus_zone_queries or []:
            z_res = resolver.resolve_campus_zone(zq)
            if z_res.status == "resolved" and z_res.canonical_id:
                if z_res.canonical_id not in resolved_zones:
                    resolved_zones.append(z_res.canonical_id)
            elif z_res.status == "ambiguous":
                ambiguity_candidates.append(z_res.to_dict())
                blocked = True
            else:
                validation_errors.append(z_res.message or f"Unknown campus zone '{zq}'.")
                blocked = True
        if blocked:
            return None
        candidate["venue_ids"] = resolved_vids
        candidate["campus_zones"] = resolved_zones

    # Validate strictly through Sprint 3 Pydantic models
    try:
        validated = parse_entity_rules([candidate], schema=cfg)
        return validated[0].model_dump(mode="python")
    except Exception as exc:
        validation_errors.append(f"Op #{idx + 1} ('{rule_id}') failed schema validation: {exc}")
        return None


def format_scorecard_explanation(
    scorecard: Optional[Dict[str, Any]],
    metrics: Optional[Dict[str, Any]],
    config: Dict[str, Any],
) -> str:
    """Grounded explanation of the active revision's scorecard with zero re-solving."""
    sc = scorecard if isinstance(scorecard, dict) else {}
    met = metrics if isinstance(metrics, dict) else {}
    final_bd = sc.get("finalBreakdown") if isinstance(sc.get("finalBreakdown"), dict) else {}
    weighted = final_bd.get("weightedByRule") if isinstance(final_bd.get("weightedByRule"), dict) else {}
    counts = final_bd.get("countsByRule") if isinstance(final_bd.get("countsByRule"), dict) else {}

    total_pen = met.get("total_penalty")
    if total_pen is None:
        total_pen = sc.get("finalObjective", final_bd.get("totalObjective"))
    hv = met.get("hard_violations", 0)
    sat_th = met.get("saturday_theory", counts.get("minimize_saturday_theory", 0))
    idle_gaps = met.get("cohort_idle_gaps", counts.get("minimize_cohort_idle_gaps", 0))
    er_count = len(config.get("entity_rules") or [])

    if total_pen is None:
        return (
            f"Active revision has {hv} hard violation(s) and {er_count} configured entity rule(s), "
            "but no optimization scorecard has been recorded yet."
        )

    top_contributors = sorted(
        [(k, float(v)) for k, v in weighted.items() if float(v) > 0.0],
        key=lambda item: -item[1],
    )[:3]
    top_str = (
        "; ".join(f"{k}={v:.2f} (count={counts.get(k, 0)})" for k, v in top_contributors)
        if top_contributors
        else "none"
    )
    return (
        f"Current schedule scorecard: hard_violations={hv}, total_penalty={float(total_pen):.2f}, "
        f"saturday_theory={sat_th}, cohort_idle_gaps={idle_gaps}, active_entity_rules={er_count}. "
        f"Top penalty contributors: {top_str}."
    )


def build_debrief(
    diff: Dict[str, Any],
    scorecard: Optional[Dict[str, Any]] = None,
    warnings: Optional[List[str]] = None,
) -> str:
    """
    Deterministic grounded debrief formatted directly from `RevisionStore.diff()` + scorecard.
    Optionally passes the compact JSON summary to `llm_client.generate_debrief()` ONLY when
    `USE_LLM_DEBRIEF=true`, falling back automatically to the deterministic summary on error.
    """
    sched_diff = diff.get("schedule_diff") or {}
    sc_delta = diff.get("scorecard_delta") or {}
    cfg_diff = diff.get("config_diff") or {}

    moved_count = int(sched_diff.get("moved_count", 0))
    hv_info = sc_delta.get("hard_violations") or {}
    hv_after = hv_info.get("after", 0)
    tot_info = sc_delta.get("total_penalty") or {}
    sat_info = sc_delta.get("saturday_theory") or {}
    gap_info = sc_delta.get("cohort_idle_gaps") or {}

    parts: List[str] = [
        f"Moved {moved_count} session(s) with {hv_after} hard violation(s)."
    ]
    if tot_info.get("after") is not None:
        parts.append(
            f"Total penalty: {tot_info.get('before')} -> {tot_info.get('after')} "
            f"(delta {tot_info.get('delta'):+g})."
        )
    if sat_info.get("after") is not None:
        parts.append(
            f"Saturday theory: {sat_info.get('before')} -> {sat_info.get('after')} "
            f"(delta {sat_info.get('delta'):+g})."
        )
    if gap_info.get("after") is not None:
        parts.append(
            f"Cohort idle gaps: {gap_info.get('before')} -> {gap_info.get('after')} "
            f"(delta {gap_info.get('delta'):+g})."
        )

    added_n = len(cfg_diff.get("entity_rules_added") or [])
    mod_n = len(cfg_diff.get("entity_rules_modified") or [])
    rem_n = len(cfg_diff.get("entity_rules_removed") or [])
    if added_n or mod_n or rem_n:
        parts.append(f"Entity rules updated (+{added_n} / ~{mod_n} / -{rem_n}).")

    er_sc_deltas = sc_delta.get("entity_rules") or {}
    if isinstance(er_sc_deltas, dict) and er_sc_deltas:
        er_summary = ", ".join(
            f"{rid}: {v['before_penalty']}->{v['after_penalty']}"
            for rid, v in sorted(er_sc_deltas.items())
        )
        parts.append(f"Entity rule penalties: {er_summary}.")

    if warnings:
        parts.append(f"Warnings: {'; '.join(warnings)}.")

    deterministic = " ".join(parts)

    if os.getenv("USE_LLM_DEBRIEF", "false").strip().lower() == "true":
        compact_payload = {
            "moved_count": moved_count,
            "hard_violations": hv_after,
            "scorecard_delta": sc_delta,
            "entity_rules_changed": {"added": added_n, "modified": mod_n, "removed": rem_n},
            "warnings": warnings or [],
        }
        try:
            llm_text = generate_debrief(json.dumps(compact_payload, sort_keys=True))
            if llm_text:
                return llm_text
        except LLMTranslatorError:
            pass

    return deterministic
