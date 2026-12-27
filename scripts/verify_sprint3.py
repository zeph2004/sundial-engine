"""
Automated Sprint 3 Verification Suite (Parameterized Rule Primitives & Entity Resolver).

Runnable directly via:
    python3 scripts/verify_sprint3.py
or via unittest / pytest:
    python3 -m unittest scripts/verify_sprint3.py

All sample entities (lecturers, cohorts, venues, sessions) are selected dynamically at
runtime from the loaded dataset and printed for auditability. Every mutation runs strictly
on in-memory or tempfile clones — real benchmark files are never modified.
"""

from __future__ import annotations

import copy
import csv
import json
import random
import sys
import tempfile
import time
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pydantic import ValidationError

from src.api.state import validate_schema_config
from src.csp.domain import (
    build_domains,
    get_compatible_venues,
    get_session_required_tag,
    get_venue_tags,
    load_json,
    run_preflight_checks,
)
from src.csp.entity_resolver import EntityResolver
from src.csp.optimizer import SimulatedAnnealingOptimizer
from src.csp.rules import (
    SCHEMA_VERSION_V2,
    TimeWindowRule,
    VenueExclusionRule,
    VenueTagRule,
    migrate_config,
    parse_entity_rules,
)
from src.csp.solver import TimetableCSPSolver, verify_solution


def _load_benchmark_fixture() -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    schema = load_json(ROOT / "configs" / "institution_schema.json")
    dataset_dir = ROOT / "data" / "raw"
    # Discover raw dataset files dynamically without hardcoding institution-specific names
    session_files = sorted(dataset_dir.rglob("*-csp-sessions.json"))
    dataset_files = sorted(dataset_dir.rglob("*-timetable-dataset.json"))
    affinity_files = sorted((ROOT / "configs").glob("*_venue_affinity.json"))
    assert session_files and dataset_files, "Benchmark dataset JSON files not found under data/raw/"

    csp_raw = load_json(session_files[0])
    dataset = load_json(dataset_files[0])
    affinity_cfg = load_json(affinity_files[0]) if affinity_files else None

    all_sessions = csp_raw["sessions"]
    # Primary clean benchmark slice (first 1,233 sessions if larger, else all)
    primary_sessions = (
        [s for s in all_sessions if str(s["sessionId"]).lstrip("S").isdigit() and int(str(s["sessionId"]).lstrip("S")) <= 1233]
        if len(all_sessions) > 1233
        else list(all_sessions)
    )
    venues = dataset["venues"]
    lecturers = dataset.get("lecturers", [])
    return schema, primary_sessions, venues, lecturers, affinity_cfg


def _select_sample_lecturer(sessions: List[Dict[str, Any]]) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Dynamically picks a lecturer who appears as a non-primary co-lecturer in at least one
    co-taught session (falling back to any co-taught lecturer, then highest-load lecturer).
    """
    non_primary_counts: Counter = Counter()
    any_cotaught_counts: Counter = Counter()
    total_periods: Counter = Counter()

    for s in sessions:
        lecs = s.get("lecturers") or []
        dur = int(s["durationPeriods"])
        for idx, l in enumerate(lecs):
            total_periods[l] += dur
            if len(lecs) >= 2:
                any_cotaught_counts[l] += 1
                if idx > 0:
                    non_primary_counts[l] += 1

    if non_primary_counts:
        # Prefer a non-primary co-lecturer who also teaches a meaningful load (>= 8 periods)
        candidates = sorted(
            non_primary_counts.keys(),
            key=lambda l: (-non_primary_counts[l], -total_periods[l], l),
        )
        chosen = candidates[0]
    elif any_cotaught_counts:
        chosen = sorted(any_cotaught_counts.keys(), key=lambda l: (-any_cotaught_counts[l], -total_periods[l], l))[0]
    else:
        chosen = sorted(total_periods.keys(), key=lambda l: (-total_periods[l], l))[0]

    cotaught = [s for s in sessions if chosen in (s.get("lecturers") or []) and len(s.get("lecturers") or []) >= 2]
    return chosen, cotaught


def _select_sample_cohort(
    sessions: List[Dict[str, Any]],
    schema: Dict[str, Any],
) -> Tuple[str, Dict[str, int]]:
    """
    Dynamically picks a cohort that has BOTH lecture/theory AND lab/practical sessions,
    preferring one that also participates in shared/combined sessions AND has moderate load
    (<= 58p so accessibility room tests remain cleanly feasible).
    """
    cohort_stats: Dict[str, Dict[str, Any]] = {}
    for s in sessions:
        cohs = s.get("targetCohorts") or []
        is_shared = len(cohs) >= 2
        dur = int(s["durationPeriods"])
        rtag = get_session_required_tag(s, schema) or str(s.get("sessionType", "")).lower()
        is_lec = rtag == "lecture" or str(s.get("sessionType", "")).lower() in ("theory", "lecture")
        for c in cohs:
            st = cohort_stats.setdefault(
                c,
                {
                    "total_periods": 0,
                    "lecture_sessions": 0,
                    "practical_sessions": 0,
                    "shared_sessions": 0,
                    "solo_sessions": 0,
                    "required_tags": set(),
                },
            )
            st["total_periods"] += dur
            if is_lec:
                st["lecture_sessions"] += 1
            else:
                st["practical_sessions"] += 1
            if is_shared:
                st["shared_sessions"] += 1
            else:
                st["solo_sessions"] += 1
            st["required_tags"].add(rtag)

    eligible = [
        (c, st)
        for c, st in cohort_stats.items()
        if st["lecture_sessions"] >= 2
        and st["practical_sessions"] >= 1
        and st["shared_sessions"] >= 1
        and st["solo_sessions"] >= 1
        and "computer-lab" in st["required_tags"]
    ]
    if not eligible:
        eligible = [
            (c, st)
            for c, st in cohort_stats.items()
            if st["lecture_sessions"] >= 1 and st["practical_sessions"] >= 1
        ]
    assert eligible, "No cohort found with both lecture and practical sessions."

    # Pick a well-structured cohort with clean separability (preferring '-' in ID for resolver tests too)
    eligible.sort(
        key=lambda item: (
            0 if "-" in item[0] else 1,
            0 if item[1]["total_periods"] <= 56 else 1,
            -item[1]["shared_sessions"],
            -item[1]["practical_sessions"],
            item[0],
        )
    )
    chosen_id, st = eligible[0]
    return chosen_id, {
        "total_periods": st["total_periods"],
        "lecture_sessions": st["lecture_sessions"],
        "practical_sessions": st["practical_sessions"],
        "shared_sessions": st["shared_sessions"],
        "solo_sessions": st["solo_sessions"],
    }


def _select_unique_surname_lecturer(sessions: List[Dict[str, Any]], lecturers: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Dynamically finds a lecturer whose surname is unique across the loaded dataset."""
    names: Set[str] = set()
    for l in lecturers:
        if isinstance(l, dict) and l.get("name"):
            names.add(str(l["name"]).strip())
    for s in sessions:
        for l in s.get("lecturers") or []:
            if l and str(l).strip():
                names.add(str(l).strip())

    surname_map: Dict[str, List[str]] = defaultdict(list)
    for name in sorted(names):
        parts = [p for p in name.replace(".", " ").split() if len(p) >= 2]
        if len(parts) >= 2:
            surname = parts[-1]
            surname_map[surname.lower()].append(name)

    for _s_low, matched in sorted(surname_map.items()):
        if len(matched) == 1:
            full = matched[0]
            surname = full.replace(".", " ").split()[-1]
            if len(surname) >= 4:
                return full, surname
    raise RuntimeError("Could not find a lecturer with a unique surname in the loaded dataset.")


def _clone_venues_via_temp_csv(venues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Round-trips a cloned venue list through a temporary CSV file (in tempfile.TemporaryDirectory)
    to exercise CSV-level tag mutation without touching any real benchmark file.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        csv_path = Path(tmpdir) / "venues_clone.csv"
        fieldnames = ["venueId", "name", "category", "capacity", "tags", "zone", "location"]
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for v in venues:
                writer.writerow(
                    {
                        "venueId": v["venueId"],
                        "name": v.get("name", ""),
                        "category": v.get("category", ""),
                        "capacity": v.get("capacity") if v.get("capacity") is not None else "",
                        "tags": ";".join(get_venue_tags(v)),
                        "zone": v.get("zone", ""),
                        "location": v.get("location", ""),
                    }
                )
        reloaded: List[Dict[str, Any]] = []
        with open(csv_path, "r", encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                vid_s = str(row["venueId"]).strip()
                vid: int | str = int(vid_s) if vid_s.isdigit() else vid_s
                cap = int(row["capacity"]) if str(row["capacity"]).strip().isdigit() else None
                tags = [t.strip().lower() for t in row["tags"].split(";") if t.strip()]
                reloaded.append(
                    {
                        "venueId": vid,
                        "name": row["name"],
                        "category": row["category"],
                        "capacity": cap,
                        "tags": tags,
                        "zone": row["zone"],
                        "location": row["location"],
                    }
                )
        return reloaded


def _solve_and_optimize(
    sessions: List[Dict[str, Any]],
    venues: List[Dict[str, Any]],
    schema: Dict[str, Any],
    affinity_cfg: Optional[Dict[str, Any]],
    sa_iterations: Optional[int] = None,
) -> Tuple[Dict[str, Tuple[str, int, int | str]], Dict[str, Tuple[str, int, int | str]], Any, Any, Dict[str, Any], Dict[str, Any]]:
    solver = TimetableCSPSolver(
        sessions=sessions,
        venues=venues,
        schema=schema,
        affinity_config=affinity_cfg,
    )
    csp_assignments, csp_stats = solver.solve()
    assert csp_stats.status == "SOLVED", f"CSP solve failed with status={csp_stats.status}"

    initial_domains = build_domains(sessions, venues, schema, affinity_config=affinity_cfg)
    csp_ver = verify_solution(
        sessions, csp_assignments, initial_domains, solver.venue_tier_label, venues=venues, schema=schema
    )

    optimizer = SimulatedAnnealingOptimizer(
        sessions=sessions,
        venues=venues,
        schema=schema,
        initial_assignments=csp_assignments,
        compatible_venues=solver.compatible_venues,
        venue_tier_label=solver.venue_tier_label,
        affinity_config=affinity_cfg,
    )
    opt_assignments, opt_stats = optimizer.optimize(max_iterations=sa_iterations)
    sa_ver = verify_solution(
        sessions, opt_assignments, initial_domains, solver.venue_tier_label, venues=venues, schema=schema
    )
    return csp_assignments, opt_assignments, csp_stats, opt_stats, csp_ver, sa_ver


class TestSprint3RulePrimitivesAndResolver(unittest.TestCase):
    schema: Dict[str, Any]
    sessions: List[Dict[str, Any]]
    venues: List[Dict[str, Any]]
    lecturers: List[Dict[str, Any]]
    affinity_cfg: Optional[Dict[str, Any]]
    sampled_lecturer: str
    sampled_lecturer_cotaught: List[Dict[str, Any]]
    sampled_cohort: str
    sampled_cohort_summary: Dict[str, int]
    unique_surname_lecturer: str
    unique_surname: str
    baseline_csp_assignments: Dict[str, Tuple[str, int, int | str]]
    baseline_assignments: Dict[str, Tuple[str, int, int | str]]
    baseline_csp_ms: float
    baseline_sa_ms: float
    baseline_opt_stats: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema, cls.sessions, cls.venues, cls.lecturers, cls.affinity_cfg = _load_benchmark_fixture()
        cls.sampled_lecturer, cls.sampled_lecturer_cotaught = _select_sample_lecturer(cls.sessions)
        cls.sampled_cohort, cls.sampled_cohort_summary = _select_sample_cohort(cls.sessions, cls.schema)
        cls.unique_surname_lecturer, cls.unique_surname = _select_unique_surname_lecturer(
            cls.sessions, cls.lecturers
        )

        print("\n=== Sprint 3 Dynamically Selected Sample Entities ===")
        print(f"  Sampled Lecturer (co-taught) : {cls.sampled_lecturer} ({len(cls.sampled_lecturer_cotaught)} co-taught session(s))")
        print(f"  Sampled Cohort (mixed)       : {cls.sampled_cohort} ({cls.sampled_cohort_summary})")
        print(f"  Unique-Surname Lecturer      : {cls.unique_surname_lecturer} (surname='{cls.unique_surname}')")

        # Run baseline solve once with empty entity_rules for reuse in exclusion & regression checks
        base_schema = migrate_config(cls.schema)
        base_schema["entity_rules"] = []
        csp_a, opt_a, csp_st, opt_st, csp_ver, sa_ver = _solve_and_optimize(
            cls.sessions, cls.venues, base_schema, cls.affinity_cfg
        )
        assert csp_ver["valid"] and sa_ver["valid"], "Baseline solve failed verification!"
        cls.baseline_csp_assignments = csp_a
        cls.baseline_assignments = opt_a
        cls.baseline_csp_ms = csp_st.runtime_seconds * 1000.0
        cls.baseline_sa_ms = opt_st.runtime_seconds * 1000.0
        cls.baseline_opt_stats = opt_st

    # 1. Migration & validation
    def test_01_migration_and_validation(self) -> None:
        legacy = copy.deepcopy(self.schema)
        legacy.pop("schema_version", None)
        legacy.pop("entity_rules", None)
        snapshot = copy.deepcopy(legacy)

        migrated = migrate_config(legacy)
        # Pure function: input not mutated
        self.assertEqual(legacy, snapshot)
        self.assertEqual(migrated["schema_version"], SCHEMA_VERSION_V2)
        self.assertEqual(migrated["entity_rules"], [])
        # All existing global soft constraints preserved
        for key in ("minimize_saturday_theory", "minimize_cohort_idle_gaps", "balance_weekly_workload"):
            self.assertIn(key, migrated["soft_constraints"])
            self.assertEqual(migrated["soft_constraints"][key], self.schema["soft_constraints"][key])

        # Valid rules pass Pydantic & schema validator
        valid_rules = [
            {
                "id": "r_tw_hard",
                "rule_type": "time_window_rule",
                "mode": "hard",
                "target_type": "lecturer",
                "target_id": self.sampled_lecturer,
                "effect": "block",
                "days": ["sat"],
            },
            {
                "id": "r_tag_soft",
                "rule_type": "venue_tag_rule",
                "mode": "soft",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "weight": 45.0,
                "tags": [" Ground_Floor "],
                "match": "all",
                "applies_to_session_types": ["lecture"],
            },
            {
                "id": "r_excl_hard",
                "rule_type": "venue_exclusion_rule",
                "mode": "hard",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "venue_ids": [str(self.venues[0]["venueId"])],
            },
        ]
        parsed = parse_entity_rules(valid_rules, schema=migrated)
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed[0].days, ["SATURDAY"])
        self.assertEqual(parsed[1].tags, ["ground_floor"])
        schema_with_rules = copy.deepcopy(migrated)
        schema_with_rules["entity_rules"] = valid_rules
        self.assertEqual(validate_schema_config(schema_with_rules), [])

        # Invalid cases must raise validation errors
        invalid_payloads: List[Dict[str, Any]] = [
            # Invalid mode
            {
                "id": "bad_mode",
                "rule_type": "time_window_rule",
                "mode": "mandatory",
                "target_type": "lecturer",
                "target_id": "X",
                "effect": "block",
                "days": ["SAT"],
            },
            # Effect mismatch: block on soft
            {
                "id": "bad_soft_block",
                "rule_type": "time_window_rule",
                "mode": "soft",
                "target_type": "lecturer",
                "target_id": "X",
                "effect": "block",
                "days": ["SAT"],
                "weight": 50.0,
            },
            # Effect mismatch: avoid on hard
            {
                "id": "bad_hard_avoid",
                "rule_type": "time_window_rule",
                "mode": "hard",
                "target_type": "lecturer",
                "target_id": "X",
                "effect": "avoid",
                "days": ["SAT"],
            },
            # Weight > 100
            {
                "id": "bad_weight_hi",
                "rule_type": "time_window_rule",
                "mode": "soft",
                "target_type": "lecturer",
                "target_id": "X",
                "effect": "avoid",
                "days": ["SAT"],
                "weight": 150.0,
            },
            # Weight < 0
            {
                "id": "bad_weight_lo",
                "rule_type": "time_window_rule",
                "mode": "soft",
                "target_type": "lecturer",
                "target_id": "X",
                "effect": "avoid",
                "days": ["SAT"],
                "weight": -5.0,
            },
            # Empty days
            {
                "id": "bad_empty_days",
                "rule_type": "time_window_rule",
                "mode": "hard",
                "target_type": "lecturer",
                "target_id": "X",
                "effect": "block",
                "days": [],
            },
            # Invalid day name
            {
                "id": "bad_day_name",
                "rule_type": "time_window_rule",
                "mode": "hard",
                "target_type": "lecturer",
                "target_id": "X",
                "effect": "block",
                "days": ["FUNDAY"],
            },
            # Invalid period index (> periods_per_day)
            {
                "id": "bad_period_idx",
                "rule_type": "time_window_rule",
                "mode": "hard",
                "target_type": "lecturer",
                "target_id": "X",
                "effect": "block",
                "days": ["MON"],
                "periods": [99],
            },
            # Empty tags
            {
                "id": "bad_empty_tags",
                "rule_type": "venue_tag_rule",
                "mode": "hard",
                "target_type": "cohort",
                "target_id": "C1",
                "tags": [],
            },
            # Empty venue_exclusion_rule (both venue_ids and campus_zones empty)
            {
                "id": "bad_empty_excl",
                "rule_type": "venue_exclusion_rule",
                "mode": "hard",
                "target_type": "cohort",
                "target_id": "C1",
                "venue_ids": [],
                "campus_zones": [],
            },
        ]
        for bad in invalid_payloads:
            with self.assertRaises((ValidationError, ValueError), msg=f"Expected failure for {bad['id']}"):
                parse_entity_rules([bad], schema=migrated)

        # Duplicate rule ID rejected
        with self.assertRaises(ValueError):
            parse_entity_rules([valid_rules[0], valid_rules[0]], schema=migrated)

        print("[PASS] 1. Config migration v2 & Pydantic rule validation (11 invalid cases rejected)")

    # 2. Sample lecturer soft Saturday rule
    def test_02_sample_lecturer_soft_saturday_rule(self) -> None:
        schema = migrate_config(self.schema)
        rule_id = "soft_lec_avoid_sat"
        schema["entity_rules"] = [
            {
                "id": rule_id,
                "rule_type": "time_window_rule",
                "mode": "soft",
                "target_type": "lecturer",
                "target_id": self.sampled_lecturer,
                "effect": "avoid",
                "days": ["SAT"],
                "weight": 85.0,
                "reason": "Soft preference to avoid Saturday teaching",
            }
        ]
        _, opt_assignments, _, opt_stats, csp_ver, sa_ver = _solve_and_optimize(
            self.sessions, self.venues, schema, self.affinity_cfg, sa_iterations=8000
        )
        self.assertTrue(csp_ver["valid"])
        self.assertTrue(sa_ver["valid"])
        self.assertEqual(sa_ver["entity_rule_violations"], 0)

        scorecard = opt_stats.to_dict()
        self.assertIn("entity_rules", scorecard)
        soft_list = scorecard["entity_rules"]["soft"]
        self.assertEqual(len(soft_list), 1)
        entry = soft_list[0]
        for field_name in (
            "rule_id",
            "rule_type",
            "target_type",
            "target_id",
            "weight",
            "before_violations",
            "after_violations",
            "before_penalty",
            "after_penalty",
            "delta_penalty",
        ):
            self.assertIn(field_name, entry)
        self.assertEqual(entry["rule_id"], rule_id)
        self.assertEqual(entry["target_id"], self.sampled_lecturer)
        self.assertEqual(entry["weight"], 85.0)

        # Verify co-lecturer sessions (including non-primary) are matched by the compiled soft rule index
        from src.csp.rules import EntityRuleIndex

        r_idx = EntityRuleIndex.from_schema(schema, sessions=self.sessions, venues=self.venues)
        non_primary_sids = [
            s["sessionId"]
            for s in self.sampled_lecturer_cotaught
            if len(s.get("lecturers", [])) >= 2 and self.sampled_lecturer in s["lecturers"][1:]
        ]
        for sid in non_primary_sids:
            matched_ids = [c.rule_id for c in r_idx.session_soft_rules.get(sid, ())]
            self.assertIn(rule_id, matched_ids, f"Co-lecturer session {sid} was not matched by {rule_id}")

        print(
            f"[PASS] 2. Soft Saturday rule for lecturer '{self.sampled_lecturer}': "
            f"violations {entry['before_violations']}->{entry['after_violations']}, "
            f"penalty {entry['before_penalty']}->{entry['after_penalty']}, "
            f"co-lecturer sessions matched={len(non_primary_sids)}"
        )

    # 3. Sample lecturer hard Saturday rule
    def test_03_sample_lecturer_hard_saturday_rule(self) -> None:
        schema = migrate_config(self.schema)
        rule_id = "hard_lec_block_sat"
        schema["entity_rules"] = [
            {
                "id": rule_id,
                "rule_type": "time_window_rule",
                "mode": "hard",
                "target_type": "lecturer",
                "target_id": self.sampled_lecturer,
                "effect": "block",
                "days": ["SAT"],
                "reason": "Lecturer unavailable on Saturdays",
            }
        ]
        preflight = run_preflight_checks(
            self.sessions, self.venues, schema, affinity_config=self.affinity_cfg
        )
        self.assertTrue(preflight["passed"], f"Unexpected preflight failure: {preflight['entity_rules_check']}")

        csp_asgn, opt_asgn, _, opt_stats, csp_ver, sa_ver = _solve_and_optimize(
            self.sessions, self.venues, schema, self.affinity_cfg, sa_iterations=10000
        )
        self.assertTrue(csp_ver["valid"])
        self.assertTrue(sa_ver["valid"])
        self.assertEqual(sa_ver["entity_rule_violations"], 0)
        self.assertEqual(opt_stats.to_dict()["entity_rules"]["hard_total_violations"], 0)

        # Confirm 0 Saturday sessions for sampled lecturer (including non-primary co-taught) in BOTH stages
        lec_sessions = [s for s in self.sessions if self.sampled_lecturer in (s.get("lecturers") or [])]
        self.assertGreater(len(lec_sessions), 0)
        for stage_label, asgn in (("Stage 1 CSP", csp_asgn), ("Stage 2 SA", opt_asgn)):
            sat_hits = [s["sessionId"] for s in lec_sessions if asgn[s["sessionId"]][0] == "SATURDAY"]
            self.assertEqual(sat_hits, [], f"{stage_label} placed blocked lecturer on SATURDAY: {sat_hits}")

        print(
            f"[PASS] 3. Hard Saturday block for lecturer '{self.sampled_lecturer}': "
            f"0/{len(lec_sessions)} sessions on Saturday across Stage 1 & Stage 2 SA "
            f"(including {len(self.sampled_lecturer_cotaught)} co-taught)"
        )

    # 4. Sample lecturer hard preflight overflow
    def test_04_sample_lecturer_hard_preflight_overflow(self) -> None:
        cloned_sessions = copy.deepcopy(self.sessions)
        lec_demand = sum(
            int(s["durationPeriods"])
            for s in cloned_sessions
            if self.sampled_lecturer in (s.get("lecturers") or [])
        )
        # Ensure lecturer has enough demand or block days so remaining slots < demand
        # Full-time day has 12 periods; blocking 5 days leaves 12 periods (1 day).
        # If sampled lecturer has <= 12 periods, add synthetic cloned sessions to force a crisp deficit.
        ft_day_periods = 12
        if lec_demand <= ft_day_periods:
            template = next(s for s in cloned_sessions if self.sampled_lecturer in (s.get("lecturers") or []))
            extra_needed = ft_day_periods - lec_demand + 4
            idx_add = 0
            while extra_needed > 0:
                idx_add += 1
                add_dur = min(2, extra_needed)
                syn = copy.deepcopy(template)
                syn["sessionId"] = f"SYN_OVF_{idx_add}"
                syn["durationPeriods"] = add_dur
                syn["isEveningStream"] = False
                syn["targetCohorts"] = [f"SYN_COH_{idx_add}"]
                syn["lecturers"] = [self.sampled_lecturer]
                cloned_sessions.append(syn)
                lec_demand += add_dur
                extra_needed -= add_dur

        schema = migrate_config(self.schema)
        # Block 5 of the 6 active days -> leaves only 12 FT periods (1 day) for the lecturer
        blocked_days = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"]
        schema["entity_rules"] = [
            {
                "id": "hard_lec_overflow_block",
                "rule_type": "time_window_rule",
                "mode": "hard",
                "target_type": "lecturer",
                "target_id": self.sampled_lecturer,
                "effect": "block",
                "days": blocked_days,
            }
        ]
        preflight = run_preflight_checks(
            cloned_sessions, self.venues, schema, affinity_config=self.affinity_cfg
        )
        self.assertFalse(preflight["passed"])
        deficits = preflight["entity_rules_check"]["capacity_deficits"]
        lec_deficits = [d for d in deficits if d["target_type"] == "lecturer" and d["target_id"] == self.sampled_lecturer]
        self.assertEqual(len(lec_deficits), 1, f"Expected lecturer capacity deficit finding, got {deficits}")
        expected_avail = 12  # Saturday FT periods (or 18 if evening too)
        lec_streams = {bool(s["isEveningStream"]) for s in cloned_sessions if self.sampled_lecturer in (s.get("lecturers") or [])}
        if lec_streams == {False}:
            self.assertEqual(lec_deficits[0]["available_periods"], expected_avail)
            self.assertEqual(lec_deficits[0]["deficit_periods"], lec_demand - expected_avail)
        else:
            self.assertGreater(lec_deficits[0]["deficit_periods"], 0)

        print(
            f"[PASS] 4. Hard preflight overflow caught for '{self.sampled_lecturer}': "
            f"demand={lec_deficits[0]['demand_periods']}p, avail={lec_deficits[0]['available_periods']}p, "
            f"deficit={lec_deficits[0]['deficit_periods']}p"
        )

    # 5. Sample cohort ground_floor clean pass (cloned CSV)
    def test_05_sample_cohort_ground_floor_clean_pass(self) -> None:
        cloned_venues = _clone_venues_via_temp_csv(self.venues)
        coh_sessions = [s for s in self.sessions if self.sampled_cohort in (s.get("targetCohorts") or [])]
        self.assertGreater(len(coh_sessions), 0)

        # Find baseline Tier-1 / assigned rooms used by sampled_cohort so we can intentionally leave
        # at least one usual room untagged to prove hard accessibility overrides Tier-1 affinity!
        baseline_used_by_tag: Dict[str, Set[int | str]] = defaultdict(set)
        for s in coh_sessions:
            rtag = get_session_required_tag(s, self.schema) or str(s["requiredVenueCategory"])
            vid = self.baseline_assignments[s["sessionId"]][2]
            baseline_used_by_tag[rtag].add(vid)

        tagged_vids: Set[int | str] = set()
        intentionally_untagged_baseline: Set[int | str] = set()

        for rtag, used_vids in baseline_used_by_tag.items():
            # All venues carrying this base required tag
            pool = [v for v in cloned_venues if rtag in get_venue_tags(v)]
            if len(pool) >= 2:
                # Intentionally leave one baseline-used venue untagged if >= 1 other venue exists in pool
                skip_vid = next((vid for vid in used_vids if any(v["venueId"] == vid for v in pool)), None)
                if skip_vid is not None:
                    intentionally_untagged_baseline.add(skip_vid)
                for v in pool:
                    if v["venueId"] != skip_vid:
                        v["tags"] = sorted(set(v["tags"]) | {"ground_floor"})
                        tagged_vids.add(v["venueId"])
            else:
                for v in pool:
                    v["tags"] = sorted(set(v["tags"]) | {"ground_floor"})
                    tagged_vids.add(v["venueId"])

        # Round-trip the mutated venues through a temp CSV to verify CSV-backed fixture path
        cloned_venues = _clone_venues_via_temp_csv(cloned_venues)

        schema = migrate_config(self.schema)
        schema["entity_rules"] = [
            {
                "id": "hard_coh_ground_floor",
                "rule_type": "venue_tag_rule",
                "mode": "hard",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "tags": ["ground_floor"],
                "match": "all",
                "include_shared_sessions": True,
                "reason": "Mobility accessibility requirement",
            }
        ]
        preflight = run_preflight_checks(
            self.sessions, cloned_venues, schema, affinity_config=self.affinity_cfg
        )
        self.assertTrue(preflight["passed"], f"Preflight unexpectedly failed: {preflight['entity_rules_check']}")

        csp_asgn, opt_asgn, _, opt_stats, csp_ver, sa_ver = _solve_and_optimize(
            self.sessions, cloned_venues, schema, self.affinity_cfg, sa_iterations=10000
        )
        self.assertTrue(csp_ver["valid"])
        self.assertTrue(sa_ver["valid"])
        self.assertEqual(sa_ver["entity_rule_violations"], 0)
        self.assertEqual(opt_stats.to_dict()["entity_rules"]["hard_total_violations"], 0)

        v_by_id = {v["venueId"]: v for v in cloned_venues}
        solo_checked = 0
        shared_checked = 0
        for s in coh_sessions:
            sid = s["sessionId"]
            is_shared = len(s.get("targetCohorts", [])) >= 2
            if is_shared:
                shared_checked += 1
            else:
                solo_checked += 1
            for stage, asgn in (("Stage 1", csp_asgn), ("Stage 2", opt_asgn)):
                vid = asgn[sid][2]
                self.assertIn(
                    "ground_floor",
                    get_venue_tags(v_by_id[vid]),
                    f"{stage} placed cohort session {sid} (shared={is_shared}) in untagged venue {vid}",
                )
                self.assertNotIn(
                    vid,
                    intentionally_untagged_baseline,
                    f"{stage} failed to override untagged baseline Tier-1 room {vid}",
                )

        print(
            f"[PASS] 5. Hard ground_floor for cohort '{self.sampled_cohort}': "
            f"0 untagged venues across {solo_checked} solo + {shared_checked} shared sessions "
            f"(overrode {len(intentionally_untagged_baseline)} untagged baseline Tier-1 room(s))"
        )

    # 6. Sample cohort ground_floor missing tag (on real unmodified dataset)
    def test_06_sample_cohort_missing_tag_metadata(self) -> None:
        all_tags = {t for v in self.venues for t in get_venue_tags(v)}
        missing_tag = "ground_floor" if "ground_floor" not in all_tags else "wheelchair_accessible"
        self.assertNotIn(missing_tag, all_tags)

        schema = migrate_config(self.schema)
        rule_id = "hard_coh_missing_tag"
        schema["entity_rules"] = [
            {
                "id": rule_id,
                "rule_type": "venue_tag_rule",
                "mode": "hard",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "tags": [missing_tag],
                "match": "all",
            }
        ]
        preflight = run_preflight_checks(
            self.sessions, self.venues, schema, affinity_config=self.affinity_cfg
        )
        self.assertFalse(preflight["passed"])
        er = preflight["entity_rules_check"]
        self.assertFalse(er["passed"])
        missing_findings = [f for f in er["missing_tag_metadata"] if f["code"] == "missing_tag_metadata"]
        self.assertEqual(len(missing_findings), 1)
        self.assertEqual(missing_findings[0]["rule_id"], rule_id)
        self.assertEqual(missing_findings[0]["target_id"], self.sampled_cohort)
        self.assertEqual(missing_findings[0]["missing_tags"], [missing_tag])

        print(
            f"[PASS] 6. Missing tag metadata preflight on unmodified dataset: "
            f"code='missing_tag_metadata', rule='{rule_id}', missing={missing_findings[0]['missing_tags']}"
        )

    # 7. Sample cohort tag-intersection & partial coverage (cloned fixture)
    def test_07_sample_cohort_tag_intersection_and_partial_coverage(self) -> None:
        cloned_venues = _clone_venues_via_temp_csv(self.venues)
        # Tag ONLY lecture rooms with ground_floor; leave all lab/computer-lab/workshop rooms untagged
        lecture_tagged = 0
        for v in cloned_venues:
            if "lecture" in get_venue_tags(v):
                v["tags"] = sorted(set(v["tags"]) | {"ground_floor"})
                lecture_tagged += 1
        self.assertGreater(lecture_tagged, 0)

        schema = migrate_config(self.schema)
        schema["entity_rules"] = [
            {
                "id": "hard_coh_partial_ground_floor",
                "rule_type": "venue_tag_rule",
                "mode": "hard",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "tags": ["ground_floor"],
                "match": "all",
                "include_shared_sessions": True,
            }
        ]
        preflight = run_preflight_checks(
            self.sessions, cloned_venues, schema, affinity_config=self.affinity_cfg
        )
        self.assertFalse(preflight["passed"])
        er = preflight["entity_rules_check"]
        # Tag exists on lecture venues -> NOT missing_tag_metadata
        self.assertEqual(len(er["missing_tag_metadata"]), 0)
        # Zero compatible venues reported for non-lecture practical sessions
        self.assertGreater(len(er["zero_compatible_venues"]), 0)
        # Partial coverage summary clearly separates covered lecture sessions from blocked practical types
        summaries = er["partial_coverage_summaries"]
        self.assertEqual(len(summaries), 1)
        summary = summaries[0]
        self.assertTrue(summary["is_partial_coverage"])
        self.assertEqual(summary["code"], "partial_tag_coverage")
        self.assertIn("lecture", summary["covered_session_types"])
        self.assertGreater(len(summary["blocked_session_types"]), 0)
        self.assertGreater(len(summary["sample_blocked_session_ids"]), 0)

        print(
            f"[PASS] 7. Partial tag coverage for '{self.sampled_cohort}': "
            f"covered={summary['covered_session_count']} ({summary['covered_session_types']}), "
            f"blocked={summary['blocked_session_count']} ({summary['blocked_session_types']}), "
            f"samples={summary['sample_blocked_session_ids'][:3]}"
        )

    # 8. venue_exclusion_rule (hard & soft, venue_ids + campus_zones)
    def test_08_venue_exclusion_rule_hard_and_soft(self) -> None:
        # Pick a venue ID actually assigned to sampled_cohort in the baseline CSP solve
        coh_sessions = [s for s in self.sessions if self.sampled_cohort in (s.get("targetCohorts") or [])]
        # Prefer a lecture session so plenty of alternate rooms exist
        lec_s = next(
            (s for s in coh_sessions if get_session_required_tag(s, self.schema) == "lecture"),
            coh_sessions[0],
        )
        excluded_vid = self.baseline_csp_assignments[lec_s["sessionId"]][2]

        # 8a. Hard venue_id exclusion
        schema_hard = migrate_config(self.schema)
        schema_hard["entity_rules"] = [
            {
                "id": "hard_excl_vid",
                "rule_type": "venue_exclusion_rule",
                "mode": "hard",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "venue_ids": [str(excluded_vid)],
            }
        ]
        csp_asgn, opt_asgn, _, opt_stats, csp_ver, sa_ver = _solve_and_optimize(
            self.sessions, self.venues, schema_hard, self.affinity_cfg, sa_iterations=6000
        )
        self.assertTrue(csp_ver["valid"])
        self.assertTrue(sa_ver["valid"])
        self.assertEqual(sa_ver["entity_rule_violations"], 0)
        for stage, asgn in (("Stage 1", csp_asgn), ("Stage 2", opt_asgn)):
            for s in coh_sessions:
                self.assertNotEqual(
                    str(asgn[s["sessionId"]][2]),
                    str(excluded_vid),
                    f"{stage} assigned excluded venue {excluded_vid} to {s['sessionId']}",
                )

        # 8b. Hard campus_zone exclusion on a cloned multi-zone venue pool
        cloned_venues = _clone_venues_via_temp_csv(self.venues)
        for v in cloned_venues:
            if str(v["venueId"]) == str(excluded_vid):
                v["zone"] = "Restricted_Annex"
        schema_zone = migrate_config(self.schema)
        schema_zone["entity_rules"] = [
            {
                "id": "hard_excl_zone",
                "rule_type": "venue_exclusion_rule",
                "mode": "hard",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "campus_zones": ["Restricted_Annex"],
            }
        ]
        _, opt_zone, _, _, _, sa_zone_ver = _solve_and_optimize(
            self.sessions, cloned_venues, schema_zone, self.affinity_cfg, sa_iterations=4000
        )
        self.assertTrue(sa_zone_ver["valid"])
        self.assertEqual(sa_zone_ver["entity_rule_violations"], 0)
        for s in coh_sessions:
            self.assertNotEqual(str(opt_zone[s["sessionId"]][2]), str(excluded_vid))

        # 8c. Soft venue_exclusion_rule penalty tracking
        schema_soft = migrate_config(self.schema)
        schema_soft["entity_rules"] = [
            {
                "id": "soft_excl_vid",
                "rule_type": "venue_exclusion_rule",
                "mode": "soft",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "venue_ids": [str(excluded_vid)],
                "weight": 65.0,
            }
        ]
        _, _, _, soft_stats, _, soft_ver = _solve_and_optimize(
            self.sessions, self.venues, schema_soft, self.affinity_cfg, sa_iterations=6000
        )
        self.assertTrue(soft_ver["valid"])
        soft_entries = soft_stats.to_dict()["entity_rules"]["soft"]
        self.assertEqual(len(soft_entries), 1)
        self.assertEqual(soft_entries[0]["rule_id"], "soft_excl_vid")
        self.assertGreater(soft_entries[0]["before_penalty"], 0.0)
        self.assertLess(soft_entries[0]["after_penalty"], soft_entries[0]["before_penalty"])

        print(
            f"[PASS] 8. venue_exclusion_rule for '{self.sampled_cohort}' (excluded venue={excluded_vid}): "
            f"hard vid & zone 0 violations, soft penalty {soft_entries[0]['before_penalty']}->{soft_entries[0]['after_penalty']}"
        )

    # 9. SA Delta-E parity check across single-session moves & pairwise swaps with active soft entity rules
    def test_09_sa_delta_e_parity_with_soft_entity_rules(self) -> None:
        cloned_venues = _clone_venues_via_temp_csv(self.venues)
        # Tag half of the venues with ground_floor so soft venue_tag_rule produces non-trivial deltas
        for idx, v in enumerate(cloned_venues):
            if idx % 2 == 0:
                v["tags"] = sorted(set(v["tags"]) | {"ground_floor"})

        coh_sessions = [s for s in self.sessions if self.sampled_cohort in (s.get("targetCohorts") or [])]
        sample_vid = self.baseline_assignments[coh_sessions[0]["sessionId"]][2]
        sample_venue_target = str(cloned_venues[0]["venueId"])

        schema = migrate_config(self.schema)
        schema["entity_rules"] = [
            {
                "id": "parity_tw_avoid",
                "rule_type": "time_window_rule",
                "mode": "soft",
                "target_type": "lecturer",
                "target_id": self.sampled_lecturer,
                "effect": "avoid",
                "days": ["FRIDAY", "SATURDAY"],
                "periods": [1, 2, 3, 4],
                "weight": 42.5,
            },
            {
                "id": "parity_tw_prefer",
                "rule_type": "time_window_rule",
                "mode": "soft",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "effect": "prefer",
                "days": ["MONDAY", "TUESDAY"],
                "weight": 17.5,
            },
            {
                "id": "parity_vtag",
                "rule_type": "venue_tag_rule",
                "mode": "soft",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "tags": ["ground_floor"],
                "match": "all",
                "weight": 33.0,
            },
            {
                "id": "parity_vexcl",
                "rule_type": "venue_exclusion_rule",
                "mode": "soft",
                "target_type": "cohort",
                "target_id": self.sampled_cohort,
                "venue_ids": [str(sample_vid)],
                "weight": 55.0,
            },
            {
                "id": "parity_venue_tw",
                "rule_type": "time_window_rule",
                "mode": "soft",
                "target_type": "venue",
                "target_id": sample_venue_target,
                "effect": "avoid",
                "days": ["WEDNESDAY"],
                "weight": 21.0,
            },
        ]

        solver = TimetableCSPSolver(
            sessions=self.sessions,
            venues=cloned_venues,
            schema=schema,
            affinity_config=self.affinity_cfg,
        )
        init_asgn, stats = solver.solve()
        self.assertEqual(stats.status, "SOLVED")

        opt = SimulatedAnnealingOptimizer(
            sessions=self.sessions,
            venues=cloned_venues,
            schema=schema,
            initial_assignments=init_asgn,
            compatible_venues=solver.compatible_venues,
            venue_tier_label=solver.venue_tier_label,
            affinity_config=self.affinity_cfg,
        )

        # Initial objective parity
        full_init = opt.engine.evaluate_full_breakdown(opt._export_current_assignments()).total_objective
        self.assertAlmostEqual(opt.current_objective, full_init, places=6)

        rng = random.Random(123)
        target_sids = list(
            {s["sessionId"] for s in coh_sessions}
            | {s["sessionId"] for s in self.sessions if self.sampled_lecturer in (s.get("lecturers") or [])}
        )
        # Test >= 25 accepted single-session moves
        single_checked = 0
        for _ in range(800):
            if single_checked >= 25:
                break
            sid = target_sids[rng.randrange(len(target_sids))]
            v_slots = opt.var_valid_slots[sid]
            if not v_slots:
                continue
            slot = v_slots[rng.randrange(len(v_slots))]
            before_full = opt.engine.evaluate_full_breakdown(opt._export_current_assignments()).total_objective
            accepted, inc_delta = opt._try_single_session_move(sid, slot, temperature=1e9, rng=rng)
            if accepted:
                after_full = opt.engine.evaluate_full_breakdown(opt._export_current_assignments()).total_objective
                true_delta = after_full - before_full
                self.assertLess(
                    abs(inc_delta - true_delta),
                    1e-6,
                    f"Single-move delta mismatch on {sid}: inc={inc_delta}, true={true_delta}",
                )
                self.assertLess(abs(opt.current_objective - after_full), 1e-6)
                single_checked += 1
        self.assertGreaterEqual(single_checked, 15, "Too few feasible single moves checked for parity")

        # Test >= 25 accepted pairwise swaps (involving entity-rule-matched sessions)
        swap_checked = 0
        for _ in range(1200):
            if swap_checked >= 25:
                break
            sid_a = target_sids[rng.randrange(len(target_sids))]
            grp = opt.sids_by_stream_dur[(opt.var_is_evening[sid_a], opt.var_duration[sid_a])]
            if len(grp) < 2:
                continue
            sid_b = grp[rng.randrange(len(grp))]
            if sid_a == sid_b:
                continue
            before_full = opt.engine.evaluate_full_breakdown(opt._export_current_assignments()).total_objective
            accepted, inc_delta = opt._try_pairwise_swap(sid_a, sid_b, temperature=1e9, rng=rng)
            if accepted:
                after_full = opt.engine.evaluate_full_breakdown(opt._export_current_assignments()).total_objective
                true_delta = after_full - before_full
                self.assertLess(
                    abs(inc_delta - true_delta),
                    1e-6,
                    f"Pairwise-swap delta mismatch on ({sid_a}, {sid_b}): inc={inc_delta}, true={true_delta}",
                )
                self.assertLess(abs(opt.current_objective - after_full), 1e-6)
                swap_checked += 1
        self.assertGreaterEqual(swap_checked, 15, "Too few feasible pairwise swaps checked for parity")

        print(
            f"[PASS] 9. SA Delta-E parity verified (< 1e-6): "
            f"{single_checked} single moves + {swap_checked} pairwise swaps across 5 soft entity rules"
        )

    # 10. Entity resolver (dynamic + cloned ambiguity)
    def test_10_entity_resolver_dynamic_and_ambiguity(self) -> None:
        resolver = EntityResolver.from_dataset(
            sessions=self.sessions,
            venues=self.venues,
            lecturers=self.lecturers,
        )

        # 10a. Unique surname resolves to canonical full name
        res_sur = resolver.resolve_lecturer(self.unique_surname)
        self.assertEqual(res_sur.status, "resolved", f"Expected resolved surname, got {res_sur}")
        self.assertEqual(res_sur.canonical_id, self.unique_surname_lecturer)

        # 10b. Cloned dataset with synthetic alternate lecturer sharing the sampled surname -> ambiguous!
        cloned_lecturers = copy.deepcopy(self.lecturers)
        synthetic_name = f"Synthetic Alternate {self.unique_surname}"
        cloned_lecturers.append({"lecturerId": "L_SYN_DUP", "name": synthetic_name, "department": "General"})
        ambig_resolver = EntityResolver.from_dataset(
            sessions=self.sessions,
            venues=self.venues,
            lecturers=cloned_lecturers,
        )
        res_ambig = ambig_resolver.resolve_lecturer(self.unique_surname)
        self.assertEqual(res_ambig.status, "ambiguous", f"Expected ambiguous surname, got {res_ambig}")
        cand_ids = {c["canonical_id"] for c in res_ambig.candidates}
        self.assertIn(self.unique_surname_lecturer, cand_ids)
        self.assertIn(synthetic_name, cand_ids)

        # 10c. Cohort variants: lowercased, space-separated, underscore-separated
        coh = self.sampled_cohort
        variants = [
            coh.lower(),
            coh.replace("-", " ").lower(),
            coh.replace("-", "_").lower(),
            f"  {coh.replace('-', '  ')}  ",
        ]
        for q in variants:
            r_coh = resolver.resolve_cohort(q)
            self.assertEqual(r_coh.status, "resolved", f"Cohort variant '{q}' failed: {r_coh}")
            self.assertEqual(r_coh.canonical_id, coh)

        # 10d. Venue tag: "wheelchair accessible" -> missing_tag_metadata when untagged, resolved when tagged
        res_wc_missing = resolver.resolve_venue_tag("wheelchair accessible")
        self.assertEqual(res_wc_missing.status, "missing_tag_metadata")
        self.assertIn("wheelchair_accessible", res_wc_missing.suggested_tags)

        cloned_venues = _clone_venues_via_temp_csv(self.venues)
        cloned_venues[0]["tags"] = sorted(set(cloned_venues[0]["tags"]) | {"wheelchair_accessible"})
        tagged_resolver = EntityResolver.from_dataset(
            sessions=self.sessions,
            venues=cloned_venues,
            lecturers=self.lecturers,
        )
        res_wc_ok = tagged_resolver.resolve_venue_tag("wheelchair accessible")
        self.assertEqual(res_wc_ok.status, "resolved")
        self.assertEqual(res_wc_ok.canonical_id, "wheelchair_accessible")

        # 10e. Session & module-code ambiguity + venue & zone resolution
        sample_session_id = self.sessions[0]["sessionId"]
        self.assertEqual(resolver.resolve_session(sample_session_id).status, "resolved")
        # Find a moduleCode shared by >= 2 sessions
        mod_counts = Counter(s["moduleCode"] for s in self.sessions)
        multi_mod = next((mc for mc, cnt in mod_counts.items() if cnt >= 2), None)
        if multi_mod:
            res_multi_mod = resolver.resolve_session(multi_mod)
            self.assertEqual(res_multi_mod.status, "ambiguous")
            self.assertGreaterEqual(len(res_multi_mod.candidates), 2)

        sample_venue = self.venues[0]
        res_ven = resolver.resolve_venue(sample_venue["name"])
        self.assertEqual(res_ven.status, "resolved")
        self.assertEqual(res_ven.canonical_id, str(sample_venue["venueId"]))

        sample_zone = next((v.get("zone") for v in self.venues if v.get("zone")), None)
        if sample_zone:
            res_zone = resolver.resolve_campus_zone(str(sample_zone).lower())
            self.assertEqual(res_zone.status, "resolved")
            self.assertEqual(res_zone.canonical_id, sample_zone)

        # 10f. Gibberish input -> not_found across all entity types
        gibberish = "xqzv9981_nonexistent_gibberish_xyz"
        self.assertEqual(resolver.resolve_entity(gibberish).status, "not_found")
        self.assertEqual(resolver.resolve_lecturer(gibberish).status, "not_found")
        self.assertEqual(resolver.resolve_cohort(gibberish).status, "not_found")
        self.assertEqual(resolver.resolve_venue_tag(gibberish).status, "not_found")

        print(
            f"[PASS] 10. EntityResolver verified: unique surname '{self.unique_surname}'->'{self.unique_surname_lecturer}', "
            f"cloned duplicate->ambiguous, cohort '{coh}' variants->resolved, "
            f"'wheelchair accessible'->missing_tag_metadata/resolved, gibberish->not_found"
        )

    # 11. Regression gate (default benchmark solve with empty entity_rules)
    def test_11_default_benchmark_regression_gate(self) -> None:
        base_schema = migrate_config(self.schema)
        base_schema["entity_rules"] = []
        preflight = run_preflight_checks(
            self.sessions, self.venues, base_schema, affinity_config=self.affinity_cfg
        )
        self.assertTrue(preflight["passed"])
        self.assertTrue(preflight["entity_rules_check"]["passed"])
        self.assertEqual(preflight["entity_rules_check"]["active_hard_rules"], 0)

        t0 = time.perf_counter()
        _, _, csp_st, opt_st, csp_ver, sa_ver = _solve_and_optimize(
            self.sessions, self.venues, base_schema, self.affinity_cfg
        )
        total_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(csp_ver["valid"])
        self.assertTrue(sa_ver["valid"])
        self.assertEqual(sa_ver["entity_rule_violations"], 0)
        self.assertLess(opt_st.final_objective, opt_st.initial_objective)
        print(
            f"[PASS] 11. Default benchmark regression gate (empty entity_rules): "
            f"CSP={csp_st.runtime_seconds*1000:.2f}ms, SA={opt_st.runtime_seconds*1000:.2f}ms, "
            f"wall={total_ms:.2f}ms, obj={opt_st.initial_objective:.2f}->{opt_st.final_objective:.2f} "
            f"(-{opt_st.improvement_pct:.2f}%)"
        )


def main() -> None:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestSprint3RulePrimitivesAndResolver)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    if not result.wasSuccessful():
        sys.exit(1)
    print("\nALL SPRINT 3 VERIFICATION CHECKS PASSED!")


if __name__ == "__main__":
    main()
