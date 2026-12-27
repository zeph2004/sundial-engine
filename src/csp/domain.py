import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Any

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.csp.rules import (
    EntityRuleIndex,
    TimeWindowRule,
    VenueExclusionRule,
    VenueTagRule,
    load_schema,
    migrate_config,
    session_matches_rule,
)


def load_json(filepath: str | Path) -> Any:
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def get_valid_start_periods_for_day(
    day: str,
    is_evening: bool,
    duration: int,
    schema: Dict[str, Any]
) -> List[int]:
    """
    Dynamically computes valid start periods for a given (day, stream, duration)
    using only declarative rules from institution_schema.json.
    """
    grid = schema["calendar_grid"]
    day_overrides = grid.get("day_overrides", {}).get(day, {})
    override_active = day_overrides.get("apply_override", False)

    # 1. If override is active and explicitly disables the entire day, return empty
    if override_active and not day_overrides.get("day_active", True):
        return []

    stream_key = "evening" if is_evening else "full_time"
    stream_cfg = schema["streams"][stream_key]

    if duration not in stream_cfg["supported_durations"]:
        return []

    min_p = stream_cfg["min_period"]
    max_p = stream_cfg["max_period"]
    if override_active:
        max_p = min(max_p, day_overrides.get("max_period", grid["periods_per_day"]))

    # Handle Evening Twilight Buffer (Periods 11-12)
    breaks = list(grid.get("breaks_after_periods", []))
    if is_evening:
        buffer_cfg = stream_cfg.get("twilight_buffer", {})
        if buffer_cfg.get("enabled", False):
            min_p = buffer_cfg["buffer_min_period"]
            # If bridging across 12 -> 13 is disallowed, treat Period 12 as a break boundary
            if not buffer_cfg.get("allow_bridge_into_evening", True):
                breaks.append(buffer_cfg["buffer_max_period"])
    else:
        # Full-Time cannot cross the stream boundary after Period 12
        if not stream_cfg.get("allow_stream_boundary_crossing", False):
            breaks.append(stream_cfg["max_period"])

    # Merge any day-specific breaks and blocked periods (e.g., Friday Jummah prayers)
    if override_active:
        breaks.extend(day_overrides.get("additional_breaks_after_periods", []))
        blocked_periods = set(day_overrides.get("blocked_periods", []))
    else:
        blocked_periods = set()

    enforce_odd = grid.get("enforce_odd_start_alignment_for_multi_period", True)
    valid_starts: List[int] = []

    for p in range(min_p, max_p - duration + 2):
        end_p = p + duration - 1

        # Rule A: Multi-period sessions (duration >= 2) must start on odd periods
        if enforce_odd and duration >= 2 and (p % 2 == 0):
            continue

        # Rule B: Cannot cover any blocked period on this day
        session_periods = set(range(p, end_p + 1))
        if session_periods & blocked_periods:
            continue

        # Rule C: Break-crossing inequality (p <= b < end_p)
        crosses_break = any(p <= b < end_p for b in breaks)
        if crosses_break:
            continue

        # Rule D: For evening buffer starts (11-12), ensure a 6-period block doesn't start at 11
        if is_evening and p < stream_cfg["min_period"] and duration == 6:
            continue

        valid_starts.append(p)

    return valid_starts


def get_valid_time_slots(
    is_evening: bool,
    duration: int,
    schema: Dict[str, Any]
) -> List[Tuple[str, int]]:
    """Returns all valid (day, start_period) pairs across active calendar days."""
    slots: List[Tuple[str, int]] = []
    for day in schema["calendar_grid"]["active_days"]:
        for start_p in get_valid_start_periods_for_day(day, is_evening, duration, schema):
            slots.append((day, start_p))
    return slots


def get_valid_time_slots_for_session(
    session: Dict[str, Any],
    schema: Dict[str, Any],
    rule_index: Optional[EntityRuleIndex] = None,
) -> List[Tuple[str, int]]:
    """
    Returns valid (day, start_period) slots for `session`, applying both calendar/stream
    rules and any active hard entity time_window_rule constraints via the shared predicate.
    """
    dur = int(session["durationPeriods"])
    slots = get_valid_time_slots(
        is_evening=bool(session["isEveningStream"]),
        duration=dur,
        schema=schema,
    )
    if rule_index is None and schema.get("entity_rules"):
        rule_index = EntityRuleIndex.from_schema(schema, sessions=[session])
    if rule_index is None or not rule_index.hard_session_time_rules:
        return slots
    return [
        (day, start_p)
        for (day, start_p) in slots
        if rule_index.is_time_slot_allowed_for_session(session, day, start_p, dur)
    ]


def compute_session_required_capacity(
    session: Dict[str, Any],
    cohorts_meta: Dict[str, Dict[str, Any]] | None = None,
) -> int:
    """
    Computes total required student seat capacity across all cohorts in `session`.
    Returns 0 if cohorts_meta is empty or no cohort in the session has a student_count.
    """
    if not cohorts_meta:
        return 0
    total = 0
    for c in session.get("targetCohorts", []):
        meta = cohorts_meta.get(c)
        if isinstance(meta, dict):
            sc = meta.get("student_count")
            if isinstance(sc, (int, float)) and sc > 0:
                total += int(sc)
    return total


def get_venue_tags(venue: Dict[str, Any]) -> List[str]:
    """Returns normalized lowercase tag list for `venue`, or [] if untagged (legacy)."""
    raw = venue.get("tags")
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(t).strip().lower() for t in raw if str(t).strip()]
    return [t.strip().lower() for t in str(raw).replace(",", ";").split(";") if t.strip()]


def get_session_required_tag(
    session: Dict[str, Any],
    schema: Dict[str, Any] | None = None,
) -> str | None:
    """Returns normalized lowercase required_tag if present on `session`, else None."""
    raw = session.get("requiredTag", session.get("required_tag"))
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower()
    return None


def _find_preferred_venue_id(
    session: Dict[str, Any],
    venues: List[Dict[str, Any]],
) -> int | str | None:
    pref = session.get("preferredVenue", session.get("preferred_venue"))
    if pref is None or str(pref).strip() == "":
        return None
    pref_str = str(pref).strip()
    pref_lower = pref_str.lower()
    for v in venues:
        vid = v.get("venueId")
        if str(vid) == pref_str or str(v.get("name", "")).strip().lower() == pref_lower:
            return vid
    return None


def get_compatible_venues(
    required_category: str,
    venues: List[Dict[str, Any]],
    schema: Dict[str, Any],
    include_fallbacks: bool | None = None,
    session: Dict[str, Any] | None = None,
    cohorts_meta: Dict[str, Dict[str, Any]] | None = None,
    rule_index: Optional[EntityRuleIndex] = None,
) -> List[int | str]:
    """
    Returns venueIds matching the session's venue eligibility rules:
      1. Hard Tag Filter (when session carries `requiredTag` and venues carry `tags`)
         or legacy `compatibility_map` category filter.
      2. Optional Hard Capacity Filter (when `venue_rules.enforce_capacity` is True).
      3. Shared Hard Entity-Rule Filter (`venue_tag_rule` intersection + `venue_exclusion_rule`),
         applied strictly BEFORE 3-tier departmental venue affinity and `preferred_venue` habits.
      4. `preferred_venue` Override: includes an explicitly specified preferred_venue
         if it exists in `venues` and satisfies all hard entity rules.
    """
    venue_rules = schema.get("venue_rules", {})
    if include_fallbacks is None:
        include_fallbacks = venue_rules.get("allow_fallback_venues_in_initial_domain", True)

    if session is not None and rule_index is None and schema.get("entity_rules"):
        rule_index = EntityRuleIndex.from_schema(schema, sessions=[session], venues=venues)
    apply_hard_venue_rules = bool(
        session is not None
        and rule_index is not None
        and (rule_index.hard_venue_tag_rules or rule_index.hard_venue_exclusion_rules)
    )

    req_tag = get_session_required_tag(session, schema) if session is not None else None
    has_tagged_venues = any(bool(get_venue_tags(v)) for v in venues)
    use_tag_filter = bool(req_tag and has_tagged_venues)

    enforce_capacity = bool(venue_rules.get("enforce_capacity", False))
    tolerance = float(venue_rules.get("capacity_overflow_tolerance", 0.05))
    req_cap = (
        compute_session_required_capacity(session, cohorts_meta)
        if (enforce_capacity and session is not None)
        else 0
    )

    if not use_tag_filter:
        compat_map = venue_rules.get("compatibility_map", {})
        compat_entry = compat_map.get(required_category, {
            "primary": [required_category],
            "fallback": []
        })
        allowed_categories = set(compat_entry["primary"])
        if include_fallbacks:
            allowed_categories.update(compat_entry.get("fallback", []))
    else:
        allowed_categories = set()

    matched_venue_ids: List[int | str] = []
    for v in venues:
        if use_tag_filter:
            if req_tag not in get_venue_tags(v):
                continue
        else:
            v_cat = v.get("category", "").strip()
            if v_cat not in allowed_categories:
                continue

        if enforce_capacity and req_cap > 0:
            v_cap = v.get("capacity")
            if isinstance(v_cap, (int, float)) and v_cap > 0:
                if float(v_cap) * (1.0 + tolerance) < float(req_cap):
                    continue

        if apply_hard_venue_rules and not rule_index.is_venue_allowed_for_session(session, v):  # type: ignore[union-attr,arg-type]
            continue

        matched_venue_ids.append(v["venueId"])

    # Registrar preferred_venue override: include if it exists in venues AND satisfies hard entity rules
    if session is not None:
        pref_vid = _find_preferred_venue_id(session, venues)
        if pref_vid is not None and pref_vid not in matched_venue_ids:
            pref_v_obj = next((v for v in venues if v.get("venueId") == pref_vid), None)
            if pref_v_obj is not None and (
                not apply_hard_venue_rules
                or rule_index.is_venue_allowed_for_session(session, pref_v_obj)  # type: ignore[union-attr]
            ):
                matched_venue_ids.insert(0, pref_vid)

    return matched_venue_ids


def build_domains(
    sessions: List[Dict[str, Any]],
    venues: List[Dict[str, Any]],
    schema: Dict[str, Any],
    include_fallback_venues: bool = False,
    affinity_config: Dict[str, Any] | None = None,
    cohorts_meta: Dict[str, Dict[str, Any]] | None = None,
    rule_index: Optional[EntityRuleIndex] = None,
) -> Dict[str, List[Tuple[str, int, int | str]]]:
    """
    Constructs the Unary-Filtered Domain D_i = [(day, start_period, venue_id), ...]
    for every session x_i in X, applying all active hard entity rules via the shared predicate.
    """
    from src.csp.affinity import resolve_session_venues_and_tiers

    if rule_index is None:
        rule_index = EntityRuleIndex.from_schema(schema, sessions=sessions, venues=venues)
    has_venue_time_blocks = bool(rule_index.hard_venue_time_rules)

    domains: Dict[str, List[Tuple[str, int, int | str]]] = {}

    for s in sessions:
        sid = s["sessionId"]
        dur = int(s["durationPeriods"])
        time_slots = get_valid_time_slots_for_session(
            session=s,
            schema=schema,
            rule_index=rule_index,
        )
        if affinity_config is not None:
            compat_venues, _, _ = resolve_session_venues_and_tiers(
                session=s,
                venues=venues,
                schema=schema,
                affinity_config=affinity_config,
                include_fallbacks=include_fallback_venues,
                cohorts_meta=cohorts_meta,
                rule_index=rule_index,
            )
        else:
            compat_venues = get_compatible_venues(
                required_category=s["requiredVenueCategory"],
                venues=venues,
                schema=schema,
                include_fallbacks=include_fallback_venues,
                session=s,
                cohorts_meta=cohorts_meta,
                rule_index=rule_index,
            )

        # Cartesian product of valid (day, start_period) x valid venue_id
        if has_venue_time_blocks:
            domains[sid] = [
                (day, start_p, vid)
                for (day, start_p) in time_slots
                for vid in compat_venues
                if rule_index.is_venue_time_allowed(vid, day, start_p, dur)
            ]
        else:
            domains[sid] = [
                (day, start_p, vid)
                for (day, start_p) in time_slots
                for vid in compat_venues
            ]

    return domains


def run_preflight_checks(
    sessions: List[Dict[str, Any]],
    venues: List[Dict[str, Any]],
    schema: Dict[str, Any],
    include_fallback_venues: bool = False,
    affinity_config: Dict[str, Any] | None = None,
    cohorts_meta: Dict[str, Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    """
    Verifies necessary (pigeonhole) capacity conditions and active hard entity_rules
    before search starts:
      1. Lecturer Capacity Check (including remaining slots after hard time_window_rule)
      2. Cohort Capacity Check (including remaining slots after hard time_window_rule)
      3. Venue Category Capacity Check (per stream, accounting for hard venue time blocks)
      4. Departmental Restricted Sub-Pool Capacity Check (when affinity_config is provided)
      5. Entity Rules Diagnostics:
         - Tag-existence check (`missing_tag_metadata`)
         - Tag-intersection & exclusion check (`zero_compatible_venues` & `partial_tag_coverage`)
         - Hard time_window_rule capacity deficit & domain wipeout checks
    """
    from src.csp.affinity import resolve_session_venues_and_tiers

    rule_index = EntityRuleIndex.from_schema(schema, sessions=sessions, venues=venues)
    periods_per_day = int(schema.get("calendar_grid", {}).get("periods_per_day", 18))

    ft_slots = set(get_valid_time_slots(is_evening=False, duration=1, schema=schema))
    eve_slots = set(get_valid_time_slots(is_evening=True, duration=1, schema=schema))
    both_slots = ft_slots | eve_slots

    ft_capacity = len(ft_slots)
    eve_capacity = len(eve_slots)
    both_capacity = len(both_slots)

    # Precompute hard time_window_rule blocked slots per lecturer and per cohort
    lec_blocked_slots: Dict[str, Set[Tuple[str, int]]] = defaultdict(set)
    lec_blocking_rule_ids: Dict[str, List[str]] = defaultdict(list)
    coh_shared_blocked_slots: Dict[str, Set[Tuple[str, int]]] = defaultdict(set)
    coh_primary_blocked_slots: Dict[str, Set[Tuple[str, int]]] = defaultdict(set)
    coh_blocking_rule_ids: Dict[str, List[str]] = defaultdict(list)

    for r in rule_index.hard_session_time_rules:
        r_slots = r.resolve_window_slots(periods_per_day)
        t_norm = r.target_id.strip().lower()
        if r.target_type == "lecturer":
            lec_blocked_slots[t_norm].update(r_slots)
            lec_blocking_rule_ids[t_norm].append(r.id)
        elif r.target_type == "cohort":
            if r.include_shared_sessions:
                coh_shared_blocked_slots[t_norm].update(r_slots)
            else:
                coh_primary_blocked_slots[t_norm].update(r_slots)
            coh_blocking_rule_ids[t_norm].append(r.id)

    entity_findings: List[Dict[str, Any]] = []
    entity_warnings: List[Dict[str, Any]] = []
    missing_tag_findings: List[Dict[str, Any]] = []
    zero_compat_findings: List[Dict[str, Any]] = []
    partial_coverage_summaries: List[Dict[str, Any]] = []
    capacity_deficit_findings: List[Dict[str, Any]] = []

    # 1. Lecturer Capacity Check (accounting for hard time_window_rule blocks)
    lec_loads: Dict[str, Dict[str, int]] = defaultdict(lambda: {"full_time": 0, "evening": 0, "total": 0})
    for s in sessions:
        dur = s["durationPeriods"]
        stream_key = "evening" if s["isEveningStream"] else "full_time"
        for lec in s.get("lecturers", []):
            lec_loads[lec][stream_key] += dur
            lec_loads[lec]["total"] += dur

    lecturer_violations: List[Dict[str, Any]] = []
    for lec, load in sorted(lec_loads.items()):
        lec_norm = lec.strip().lower()
        blocked = lec_blocked_slots.get(lec_norm, set())
        lec_ft_avail = len(ft_slots - blocked) if blocked else ft_capacity
        lec_eve_avail = len(eve_slots - blocked) if blocked else eve_capacity
        lec_both_avail = len(both_slots - blocked) if blocked else both_capacity

        if load["full_time"] > 0 and load["evening"] > 0:
            avail = lec_both_avail
        elif load["evening"] > 0:
            avail = lec_eve_avail
        else:
            avail = lec_ft_avail

        deficit = max(
            0,
            load["total"] - avail,
            load["full_time"] - lec_ft_avail,
            load["evening"] - lec_eve_avail,
        )
        if deficit > 0:
            v_entry: Dict[str, Any] = {
                "lecturer": lec,
                "demand_periods": load["total"],
                "full_time_periods": load["full_time"],
                "evening_periods": load["evening"],
                "available_periods": avail,
                "deficit_periods": deficit,
            }
            if blocked:
                v_entry["blocked_periods_count"] = len(both_slots & blocked)
                v_entry["rule_ids"] = list(lec_blocking_rule_ids.get(lec_norm, []))
                finding = {
                    "code": "time_window_capacity_deficit",
                    "severity": "error",
                    "target_type": "lecturer",
                    "target_id": lec,
                    "rule_ids": v_entry["rule_ids"],
                    "demand_periods": load["total"],
                    "available_periods": avail,
                    "deficit_periods": deficit,
                    "message": (
                        f"Lecturer '{lec}' has {load['total']} required weekly periods, "
                        f"but only {avail} allowed periods remain after hard time_window_rule "
                        f"{v_entry['rule_ids']} (deficit: {deficit} period(s))."
                    ),
                }
                capacity_deficit_findings.append(finding)
                entity_findings.append(finding)
            lecturer_violations.append(v_entry)

    # 2. Cohort Capacity Check (accounting for hard time_window_rule blocks)
    cohort_loads: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"full_time": 0, "evening": 0, "total": 0, "primary_ft": 0, "primary_eve": 0, "primary_total": 0}
    )
    for s in sessions:
        dur = s["durationPeriods"]
        stream_key = "evening" if s["isEveningStream"] else "full_time"
        prim_key = "primary_eve" if s["isEveningStream"] else "primary_ft"
        cohs = s.get("targetCohorts", [])
        for idx_c, coh in enumerate(cohs):
            cohort_loads[coh][stream_key] += dur
            cohort_loads[coh]["total"] += dur
            if idx_c == 0:
                cohort_loads[coh][prim_key] += dur
                cohort_loads[coh]["primary_total"] += dur

    cohort_violations: List[Dict[str, Any]] = []
    for coh, load in sorted(cohort_loads.items()):
        coh_norm = coh.strip().lower()
        shared_blocked = coh_shared_blocked_slots.get(coh_norm, set())
        prim_blocked = shared_blocked | coh_primary_blocked_slots.get(coh_norm, set())

        coh_ft_avail = len(ft_slots - shared_blocked) if shared_blocked else ft_capacity
        coh_eve_avail = len(eve_slots - shared_blocked) if shared_blocked else eve_capacity
        coh_both_avail = len(both_slots - shared_blocked) if shared_blocked else both_capacity

        if load["full_time"] > 0 and load["evening"] > 0:
            avail = coh_both_avail
        elif load["evening"] > 0:
            avail = coh_eve_avail
        else:
            avail = coh_ft_avail

        deficit_all = max(
            0,
            load["total"] - avail,
            load["full_time"] - coh_ft_avail,
            load["evening"] - coh_eve_avail,
        )

        # Also check primary-only cohort rules (include_shared_sessions=False)
        deficit_prim = 0
        prim_avail = avail
        if coh_primary_blocked_slots.get(coh_norm):
            p_ft_avail = len(ft_slots - prim_blocked)
            p_eve_avail = len(eve_slots - prim_blocked)
            p_both_avail = len(both_slots - prim_blocked)
            if load["primary_ft"] > 0 and load["primary_eve"] > 0:
                prim_avail = p_both_avail
            elif load["primary_eve"] > 0:
                prim_avail = p_eve_avail
            else:
                prim_avail = p_ft_avail
            deficit_prim = max(
                0,
                load["primary_total"] - prim_avail,
                load["primary_ft"] - p_ft_avail,
                load["primary_eve"] - p_eve_avail,
            )

        deficit = max(deficit_all, deficit_prim)
        if deficit > 0:
            eff_demand = load["total"] if deficit_all >= deficit_prim else load["primary_total"]
            eff_avail = avail if deficit_all >= deficit_prim else prim_avail
            v_entry = {
                "cohort": coh,
                "demand_periods": eff_demand,
                "full_time_periods": load["full_time"],
                "evening_periods": load["evening"],
                "available_periods": eff_avail,
                "deficit_periods": deficit,
            }
            if prim_blocked:
                v_entry["blocked_periods_count"] = len(both_slots & prim_blocked)
                v_entry["rule_ids"] = list(coh_blocking_rule_ids.get(coh_norm, []))
                finding = {
                    "code": "time_window_capacity_deficit",
                    "severity": "error",
                    "target_type": "cohort",
                    "target_id": coh,
                    "rule_ids": v_entry["rule_ids"],
                    "demand_periods": eff_demand,
                    "available_periods": eff_avail,
                    "deficit_periods": deficit,
                    "message": (
                        f"Cohort '{coh}' has {eff_demand} required weekly periods, "
                        f"but only {eff_avail} allowed periods remain after hard time_window_rule "
                        f"{v_entry['rule_ids']} (deficit: {deficit} period(s))."
                    ),
                }
                capacity_deficit_findings.append(finding)
                entity_findings.append(finding)
            cohort_violations.append(v_entry)

    # Helper for remaining stream periods on a venue accounting for hard venue time_window_rules
    def _venue_stream_periods(vid: int | str, is_eve: bool) -> int:
        base_slots = eve_slots if is_eve else ft_slots
        v_blocked = rule_index.venue_blocked_slots.get(vid)
        if not v_blocked:
            return len(base_slots)
        return len(base_slots - v_blocked)

    # 3. Venue Category Capacity Check (per requiredVenueCategory, per stream)
    cat_stream_demand: Dict[Tuple[str, bool], int] = defaultdict(int)
    for s in sessions:
        cat_stream_demand[(s["requiredVenueCategory"], s["isEveningStream"])] += s["durationPeriods"]

    venue_category_violations: List[Dict[str, Any]] = []
    venue_category_utilization: List[Dict[str, Any]] = []
    for (cat, is_eve), demand in sorted(cat_stream_demand.items()):
        compat_venues = get_compatible_venues(
            required_category=cat,
            venues=venues,
            schema=schema,
            include_fallbacks=include_fallback_venues,
        )
        stream_periods = eve_capacity if is_eve else ft_capacity
        if rule_index.venue_blocked_slots:
            total_capacity = sum(_venue_stream_periods(vid, is_eve) for vid in compat_venues)
        else:
            total_capacity = len(compat_venues) * stream_periods
        entry = {
            "category": cat,
            "stream": "evening" if is_eve else "full_time",
            "demand_periods": demand,
            "compatible_venues": len(compat_venues),
            "stream_periods": stream_periods,
            "capacity_periods": total_capacity,
            "utilization": round(demand / total_capacity, 4) if total_capacity > 0 else float("inf"),
        }
        venue_category_utilization.append(entry)
        if demand > total_capacity:
            venue_category_violations.append(entry)
            if rule_index.hard_venue_time_rules:
                deficit = demand - total_capacity
                finding = {
                    "code": "time_window_capacity_deficit",
                    "severity": "error",
                    "target_type": "venue",
                    "target_id": cat,
                    "rule_ids": [r.id for r in rule_index.hard_venue_time_rules],
                    "demand_periods": demand,
                    "available_periods": total_capacity,
                    "deficit_periods": deficit,
                    "message": (
                        f"Venue category '{cat}' ({entry['stream']}) requires {demand}p, "
                        f"but only {total_capacity}p remain after hard venue time_window_rule(s) "
                        f"(deficit: {deficit} period(s))."
                    ),
                }
                capacity_deficit_findings.append(finding)
                entity_findings.append(finding)

    # 4. Restricted Sub-Pool Capacity Check (for hard-locked specialized lab/workshop pools)
    subpool_violations: List[Dict[str, Any]] = []
    if affinity_config is not None:
        policies = affinity_config.get("category_overflow_policies", {})
        pool_demand: Dict[Tuple[str, bool, Tuple[int | str, ...]], int] = defaultdict(int)
        for s in sessions:
            cat = s["requiredVenueCategory"]
            if not policies.get(cat, {}).get("restrict_to_prefix_or_module_pool", False):
                continue
            vids, _, _ = resolve_session_venues_and_tiers(
                session=s,
                venues=venues,
                schema=schema,
                affinity_config=affinity_config,
                include_fallbacks=include_fallback_venues,
                cohorts_meta=cohorts_meta,
                rule_index=rule_index,
            )
            pool_key = (cat, s["isEveningStream"], tuple(sorted(vids, key=str)))
            pool_demand[pool_key] += s["durationPeriods"]

        for (cat, is_eve, pool_vids), demand in sorted(pool_demand.items(), key=lambda x: str(x[0])):
            stream_periods = eve_capacity if is_eve else ft_capacity
            if rule_index.venue_blocked_slots:
                cap = sum(_venue_stream_periods(vid, is_eve) for vid in pool_vids)
            else:
                cap = len(pool_vids) * stream_periods
            if demand > cap:
                subpool_violations.append({
                    "category": cat,
                    "stream": "evening" if is_eve else "full_time",
                    "venue_pool": list(pool_vids),
                    "demand_periods": demand,
                    "capacity_periods": cap,
                })

    # 5. Entity-Rule Specific Preflight Diagnostics
    # 5a. Tag-existence check across loaded venues
    all_venue_tags: Set[str] = set()
    for v in venues:
        all_venue_tags.update(get_venue_tags(v))

    for rule in rule_index.enabled_rules:
        if not isinstance(rule, VenueTagRule):
            continue
        missing = [t for t in rule.tags if t not in all_venue_tags]
        if not missing:
            continue
        if rule.mode == "hard":
            is_blocking = (rule.match == "all") or (len(missing) == len(rule.tags))
            finding = {
                "code": "missing_tag_metadata",
                "severity": "error" if is_blocking else "warning",
                "rule_id": rule.id,
                "rule_type": rule.rule_type,
                "target_type": rule.target_type,
                "target_id": rule.target_id,
                "missing_tags": missing,
                "message": (
                    f"Hard venue_tag_rule '{rule.id}' for {rule.target_type} '{rule.target_id}' "
                    f"requires tag(s) {missing}, which appear on 0 loaded venues."
                ),
            }
            missing_tag_findings.append(finding)
            if is_blocking:
                entity_findings.append(finding)
            else:
                entity_warnings.append(finding)
        else:
            warn = {
                "code": "missing_tag_metadata",
                "severity": "warning",
                "rule_id": rule.id,
                "rule_type": rule.rule_type,
                "target_type": rule.target_type,
                "target_id": rule.target_id,
                "missing_tags": missing,
                "message": (
                    f"Soft venue_tag_rule '{rule.id}' for {rule.target_type} '{rule.target_id}' "
                    f"references tag(s) {missing}, which appear on 0 loaded venues."
                ),
            }
            entity_warnings.append(warn)

    # 5b. Tag-intersection & exclusion check + partial-coverage summary
    if rule_index.hard_venue_tag_rules or rule_index.hard_venue_exclusion_rules:
        # Track coverage per (target_type, target_id) across affected sessions
        target_coverage: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for s in sessions:
            sid = s["sessionId"]
            tag_rules = rule_index.session_hard_tag_rules.get(sid, [])
            excl_rules = rule_index.session_hard_excl_rules.get(sid, [])
            if not tag_rules and not excl_rules:
                continue

            compat_vids = get_compatible_venues(
                required_category=s["requiredVenueCategory"],
                venues=venues,
                schema=schema,
                include_fallbacks=include_fallback_venues,
                session=s,
                cohorts_meta=cohorts_meta,
                rule_index=rule_index,
            )
            req_tag = get_session_required_tag(s, schema)
            s_type = str(s.get("sessionType", "") or "").strip()
            type_label = req_tag or s_type or str(s.get("requiredVenueCategory", ""))
            matched_rules = list(tag_rules) + list(excl_rules)

            for r in matched_rules:
                tkey = (r.target_type, r.target_id)
                bucket = target_coverage.setdefault(
                    tkey,
                    {
                        "rule_ids": set(),
                        "covered": [],
                        "blocked": [],
                        "covered_types": set(),
                        "blocked_types": set(),
                        "blocked_by_type": defaultdict(list),
                    },
                )
                bucket["rule_ids"].add(r.id)
                if compat_vids:
                    bucket["covered"].append(sid)
                    bucket["covered_types"].add(type_label)
                else:
                    if sid not in bucket["blocked"]:
                        bucket["blocked"].append(sid)
                    bucket["blocked_types"].add(type_label)
                    if sid not in bucket["blocked_by_type"][type_label]:
                        bucket["blocked_by_type"][type_label].append(sid)

            if not compat_vids:
                req_tags_all: List[str] = []
                if req_tag:
                    req_tags_all.append(req_tag)
                for r in tag_rules:
                    for t in r.tags:
                        if t not in req_tags_all:
                            req_tags_all.append(t)
                excl_vids = [vid for r in excl_rules for vid in r.venue_ids]
                excl_zones = [z for r in excl_rules for z in r.campus_zones]
                primary_rule = matched_rules[0]
                req_desc = " + ".join(req_tags_all) if req_tags_all else s["requiredVenueCategory"]
                excl_note = ""
                if excl_vids or excl_zones:
                    parts = []
                    if excl_vids:
                        parts.append(f"excluded venues {excl_vids}")
                    if excl_zones:
                        parts.append(f"excluded zones {excl_zones}")
                    excl_note = f" (with {', '.join(parts)})"
                finding = {
                    "code": "zero_compatible_venues",
                    "severity": "error",
                    "session_id": sid,
                    "session_type": s_type,
                    "required_tag": req_tag,
                    "required_category": s["requiredVenueCategory"],
                    "required_tags": req_tags_all,
                    "excluded_venue_ids": excl_vids,
                    "excluded_campus_zones": excl_zones,
                    "rule_ids": [r.id for r in matched_rules],
                    "target_type": primary_rule.target_type,
                    "target_id": primary_rule.target_id,
                    "message": (
                        f"{primary_rule.target_id} session {sid} ({type_label}) requires {req_desc}"
                        f"{excl_note}, but 0 venues satisfy all constraints."
                    ),
                }
                zero_compat_findings.append(finding)
                entity_findings.append(finding)

        for (t_type, t_id), bucket in sorted(target_coverage.items()):
            if not bucket["blocked"]:
                continue
            blocked_by_type_summary = {
                t_lbl: {
                    "count": len(sids),
                    "sample_session_ids": sids[:5],
                }
                for t_lbl, sids in sorted(bucket["blocked_by_type"].items())
            }
            is_partial = len(bucket["covered"]) > 0
            summary_entry = {
                "code": "partial_tag_coverage" if is_partial else "full_tag_blockage",
                "severity": "error",
                "target_type": t_type,
                "target_id": t_id,
                "rule_ids": sorted(bucket["rule_ids"]),
                "is_partial_coverage": is_partial,
                "covered_session_count": len(bucket["covered"]),
                "blocked_session_count": len(bucket["blocked"]),
                "covered_session_types": sorted(bucket["covered_types"]),
                "blocked_session_types": sorted(bucket["blocked_types"]),
                "blocked_by_type": blocked_by_type_summary,
                "sample_blocked_session_ids": bucket["blocked"][:10],
                "message": (
                    f"{t_type} '{t_id}': {len(bucket['covered'])} session(s) covered "
                    f"({sorted(bucket['covered_types'])}), but {len(bucket['blocked'])} session(s) "
                    f"have 0 compatible venues across blocked type(s) {sorted(bucket['blocked_types'])} "
                    f"(samples: {bucket['blocked'][:5]})."
                ),
            }
            partial_coverage_summaries.append(summary_entry)
            if is_partial:
                entity_findings.append(summary_entry)

    # 5c. Per-session time-window domain wipeout check (e.g. session-targeted or multi-period squeeze)
    if rule_index.hard_session_time_rules:
        for s in sessions:
            sid = s["sessionId"]
            if sid not in rule_index.session_hard_time_rules:
                continue
            rem_slots = get_valid_time_slots_for_session(s, schema, rule_index=rule_index)
            if not rem_slots:
                r_ids = [r.id for r in rule_index.session_hard_time_rules[sid]]
                finding = {
                    "code": "time_window_domain_wipeout",
                    "severity": "error",
                    "session_id": sid,
                    "rule_ids": r_ids,
                    "message": (
                        f"Session '{sid}' (duration {s['durationPeriods']}p) has 0 valid time slots "
                        f"remaining after hard time_window_rule(s) {r_ids}."
                    ),
                }
                entity_findings.append(finding)

    entity_rules_passed = len(entity_findings) == 0

    passed = (
        len(lecturer_violations) == 0
        and len(cohort_violations) == 0
        and len(venue_category_violations) == 0
        and len(subpool_violations) == 0
        and entity_rules_passed
    )

    return {
        "passed": passed,
        "stream_periods": {
            "full_time": ft_capacity,
            "evening": eve_capacity,
            "combined": both_capacity,
        },
        "lecturer_check": {
            "passed": len(lecturer_violations) == 0,
            "total_lecturers": len(lec_loads),
            "max_demand_periods": max((v["total"] for v in lec_loads.values()), default=0),
            "violations": lecturer_violations,
        },
        "cohort_check": {
            "passed": len(cohort_violations) == 0,
            "total_cohorts": len(cohort_loads),
            "max_demand_periods": max((v["total"] for v in cohort_loads.values()), default=0),
            "violations": cohort_violations,
        },
        "venue_category_check": {
            "passed": len(venue_category_violations) == 0,
            "utilization": venue_category_utilization,
            "violations": venue_category_violations,
        },
        "subpool_check": {
            "passed": len(subpool_violations) == 0,
            "violations": subpool_violations,
        },
        "entity_rules_check": {
            "passed": entity_rules_passed,
            "active_hard_rules": len(rule_index.hard_rules),
            "active_soft_rules": len(rule_index.soft_rules),
            "findings": entity_findings,
            "warnings": entity_warnings,
            "missing_tag_metadata": missing_tag_findings,
            "zero_compatible_venues": zero_compat_findings,
            "partial_coverage_summaries": partial_coverage_summaries,
            "capacity_deficits": capacity_deficit_findings,
        },
    }


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    schema = load_json(root / "configs" / "institution_schema.json")
    affinity_path = root / "configs" / "atc_venue_affinity.json"
    affinity_cfg = load_json(affinity_path) if affinity_path.exists() else None
    dataset = load_json(root / "data" / "raw" / "atc" / "atc-timetable-dataset.json")
    sessions = load_json(root / "data" / "raw" / "atc" / "atc-csp-sessions.json")["sessions"]
    venues = dataset["venues"]

    print("=== 1. Computed Start Periods Verification (MONDAY) ===")
    for is_eve in [False, True]:
        stream_label = "Evening" if is_eve else "Full-Time"
        for dur in [1, 2, 4, 6]:
            starts = get_valid_start_periods_for_day("MONDAY", is_eve, dur, schema)
            print(f"  {stream_label:9s} | duration={dur} -> {starts}")

    # Build strict primary domains with departmental affinity config active
    domains_primary = build_domains(
        sessions, venues, schema, include_fallback_venues=False, affinity_config=affinity_cfg
    )
    wipeouts = [sid for sid, dom in domains_primary.items() if len(dom) == 0]
    sizes = [len(dom) for dom in domains_primary.values()]

    print(f"\n=== 2. Domain Generation Summary (Affinity Sub-Pools Active) ===")
    print(f"  Total variables (|X|) : {len(domains_primary)}")
    print(f"  Domain wipeouts (|D|=0): {len(wipeouts)}")
    print(f"  Min |D_i|              : {min(sizes)}")
    print(f"  Max |D_i|              : {max(sizes)}")
    print(f"  Avg |D_i|              : {sum(sizes) / len(sizes):.1f}")

    gt_hits = 0
    for s in sessions:
        gt_tuple = (s["groundTruth"]["scheduledDay"], s["groundTruth"]["startPeriod"], s["groundTruth"]["venueId"])
        if gt_tuple in domains_primary[s["sessionId"]]:
            gt_hits += 1
    print(f"  Ground-truth in domain : {gt_hits} / {len(sessions)}")

    preflight = run_preflight_checks(
        sessions, venues, schema, include_fallback_venues=False, affinity_config=affinity_cfg
    )
    print(f"\n=== 3. Preflight Pigeonhole Capacity Checks ===")
    print(f"  Overall Passed         : {preflight['passed']}")
    print(f"  1. Lecturer Check      : {'PASS' if preflight['lecturer_check']['passed'] else 'FAIL'} "
          f"(max={preflight['lecturer_check']['max_demand_periods']}p, violations={len(preflight['lecturer_check']['violations'])})")
    print(f"  2. Cohort Check        : {'PASS' if preflight['cohort_check']['passed'] else 'FAIL'} "
          f"(max={preflight['cohort_check']['max_demand_periods']}p, violations={len(preflight['cohort_check']['violations'])})")
    for v in preflight["cohort_check"]["violations"]:
        print(f"       -> Cohort {v['cohort']}: {v['demand_periods']}p required > {v['available_periods']}p available")
    print(f"  3. Venue Category Check: {'PASS' if preflight['venue_category_check']['passed'] else 'FAIL'} "
          f"(violations={len(preflight['venue_category_check']['violations'])})")
    for u in preflight["venue_category_check"]["utilization"]:
        print(f"       -> {u['category']:26s} [{u['stream']:9s}]: {u['demand_periods']:4d} / {u['capacity_periods']:4d}p ({u['utilization']*100:5.1f}%)")
    print(f"  4. Dept Sub-Pool Check : {'PASS' if preflight['subpool_check']['passed'] else 'FAIL'} "
          f"(violations={len(preflight['subpool_check']['violations'])})")
