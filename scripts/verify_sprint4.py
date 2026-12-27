"""
Automated Sprint 4 Verification Suite (Revision Store, AI Adapter & Neuro-Symbolic Chat Compiler).

Runnable directly via:
    python3 scripts/verify_sprint4.py
or via unittest / pytest:
    python3 -m unittest scripts/verify_sprint4.py

Optional live LLM smoke test (only when explicitly invoked with a configured API key):
    python3 scripts/verify_sprint4.py --live

All sample entities are selected dynamically from the loaded dataset at runtime and printed
for auditability. All tests run inside isolated `tempfile` workspaces with mocked LLM calls
by default (zero internet or API keys required, zero real benchmark files modified).
"""

from __future__ import annotations

import copy
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from src.api import llm_client
from src.api.auth import create_access_token
from src.api.chat_compiler import build_dataset_summary, build_system_prompt
from src.api.llm_client import LLMTranslatorError, PatchOp, PatchOutput, _enforce_strict_schema
from src.api.main import create_app
from src.api.state import AppStateManager
from src.csp.domain import get_session_required_tag, get_venue_tags, load_json
from src.csp.revisions import (
    RevisionConflictError,
    RevisionStore,
    RevisionValidationError,
)
from src.csp.solver import TimetableCSPSolver


def _discover_sample_entities(
    sessions: List[Dict[str, Any]],
    venues: List[Dict[str, Any]],
    lecturers: List[Dict[str, Any]],
    schema: Dict[str, Any],
) -> Dict[str, Any]:
    """Dynamically samples lecturer, cohort, and venue entities without hardcoding any real names."""
    # 1. Unique-surname lecturer
    names: Set[str] = {str(l["name"]).strip() for l in lecturers if isinstance(l, dict) and l.get("name")}
    for s in sessions:
        for l in s.get("lecturers") or []:
            if l and str(l).strip():
                names.add(str(l).strip())
    surname_map: Dict[str, List[str]] = defaultdict(list)
    for name in sorted(names):
        parts = [p for p in name.replace(".", " ").split() if len(p) >= 2]
        if len(parts) >= 2:
            surname_map[parts[-1].lower()].append(name)
    unique_lec = ""
    unique_surname = ""
    for _k, matched in sorted(surname_map.items()):
        if len(matched) == 1:
            cand = matched[0]
            sur = cand.replace(".", " ").split()[-1]
            if len(sur) >= 4:
                unique_lec = cand
                unique_surname = sur
                break
    assert unique_lec and unique_surname, "Could not find a lecturer with a unique surname."

    # 2. Sample cohort with both lecture and practical sessions
    coh_tags: Dict[str, Set[str]] = defaultdict(set)
    coh_periods: Counter = Counter()
    for s in sessions:
        rtag = get_session_required_tag(s, schema) or str(s.get("sessionType", "")).lower()
        dur = int(s["durationPeriods"])
        for c in s.get("targetCohorts") or []:
            coh_tags[c].add(rtag)
            coh_periods[c] += dur
    eligible_cohs = sorted(
        [c for c, tags in coh_tags.items() if "lecture" in tags and len(tags) >= 2 and coh_periods[c] <= 56],
        key=lambda c: (0 if "-" in c else 1, coh_periods[c], c),
    )
    if not eligible_cohs:
        eligible_cohs = sorted(coh_periods.keys())
    sampled_cohort = eligible_cohs[0]

    # 3. Sample session for pinning / diffs
    sample_session = sessions[0]
    return {
        "unique_lecturer": unique_lec,
        "unique_surname": unique_surname,
        "sampled_cohort": sampled_cohort,
        "sampled_cohort_tags": sorted(coh_tags[sampled_cohort]),
        "sample_session_id": sample_session["sessionId"],
    }


def _make_isolated_client(
    tmpdir: str,
    *,
    with_empty_schedule: bool = False,
) -> Tuple[TestClient, Dict[str, str], AppStateManager]:
    tmp = Path(tmpdir)
    state_path = tmp / "app_state.json"
    rev_dir = tmp / "revisions"

    if with_empty_schedule:
        # Pre-seed an app_state.json with NO solved assignments so bootstrap sets published_rev=None
        mgr_seed = AppStateManager(root=ROOT, state_path=state_path, revisions_dir=tmp / "_seed_revs")
        mgr_seed.state["assignments"] = {}
        mgr_seed.state["active_timetable"]["has_timetable"] = False
        mgr_seed.state["active_timetable"]["status"] = "EMPTY"
        mgr_seed.save()

    mgr = AppStateManager(root=ROOT, state_path=state_path, revisions_dir=rev_dir)
    mgr.uploads_dir = tmp / "uploads"
    app = create_app(state_manager=mgr)
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {create_access_token('admin')}"}
    return client, headers, mgr


def _venues_to_csv_bytes(venues: List[Dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["venue_id", "name", "capacity", "venue_type", "department_prefix", "tags", "zone"])
    for v in venues:
        writer.writerow(
            [
                v["venueId"],
                v.get("name", ""),
                v.get("capacity") if v.get("capacity") is not None else "",
                v.get("category", "Theory / Lecture Room"),
                v.get("departmentPrefix", ""),
                ";".join(get_venue_tags(v)),
                v.get("zone", "Main"),
            ]
        )
    return buf.getvalue().encode("utf-8")


class TestSprint4RevisionStoreAndChatCompiler(unittest.TestCase):
    samples: Dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            _, _, mgr = _make_isolated_client(tmpdir)
            cls.samples = _discover_sample_entities(
                mgr.state["sessions"],
                mgr.state["venues"],
                mgr.state["lecturers"],
                mgr.state["schema"],
            )
        print("\n=== Sprint 4 Dynamically Selected Sample Entities ===")
        print(f"  Sampled Lecturer (unique surname) : {cls.samples['unique_lecturer']} (surname='{cls.samples['unique_surname']}')")
        print(f"  Sampled Cohort (mixed)            : {cls.samples['sampled_cohort']} (tags={cls.samples['sampled_cohort_tags']})")
        print(f"  Sampled Session ID                : {cls.samples['sample_session_id']}")

    # 1. Revision store core unit & API guarantees
    def test_01_revision_store_dedup_restore_concurrency_publish_diff_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = RevisionStore(base_dir=Path(tmpdir) / "revs", term_id="2026_S1")
            csv_v1 = b"venue_id,name,capacity,venue_type,tags,zone\n1,Hall A,100,Theory / Lecture Room,lecture,Main\n"
            cfg_v1 = {
                "schema_version": "2.0.0",
                "soft_constraints": {"minimize_saturday_theory": {"enabled": True, "weight": 80.0, "params": {}}},
                "entity_rules": [],
            }
            sched_v1 = {
                "S1": {"day": "MONDAY", "start_period": 1, "venue_id": 1},
                "S2": {"day": "TUESDAY", "start_period": 3, "venue_id": 1},
            }
            sc_v1 = {
                "finalObjective": 120.0,
                "hard_violations": 0,
                "finalBreakdown": {
                    "totalObjective": 120.0,
                    "countsByRule": {"minimize_saturday_theory": 2, "minimize_cohort_idle_gaps": 3},
                    "weightedByRule": {"minimize_saturday_theory": 80.0, "minimize_cohort_idle_gaps": 40.0},
                },
            }
            r1 = store.commit(
                action="init",
                actor="tester",
                summary="Initial snapshot",
                config=cfg_v1,
                pins={},
                schedule=sched_v1,
                scorecard=sc_v1,
                dataset_files={"venues.csv": csv_v1},
                metrics={"hard_violations": 0},
            )
            self.assertEqual(r1["rev_id"], "rev_0001")
            csv_hash_1 = r1["datasets"]["venues"]
            csv_blobs_before = list(store.blobs_dir.glob("*.csv"))
            self.assertEqual(len(csv_blobs_before), 1)

            # Content-addressed dedup: changing only config reuses CSV blob hash
            cfg_v2 = copy.deepcopy(cfg_v1)
            cfg_v2["soft_constraints"]["minimize_saturday_theory"]["weight"] = 95.0
            cfg_v2["entity_rules"] = [
                {
                    "id": "r_demo",
                    "rule_type": "time_window_rule",
                    "mode": "soft",
                    "enabled": True,
                    "target_type": "lecturer",
                    "target_id": "Sample Lecturer",
                    "effect": "avoid",
                    "days": ["SATURDAY"],
                    "weight": 70.0,
                }
            ]
            sched_v2 = {
                "S1": {"day": "WEDNESDAY", "start_period": 5, "venue_id": 1},
                "S2": {"day": "TUESDAY", "start_period": 3, "venue_id": 1},
            }
            sc_v2 = {
                "finalObjective": 60.0,
                "hard_violations": 0,
                "finalBreakdown": {
                    "totalObjective": 60.0,
                    "countsByRule": {"minimize_saturday_theory": 0, "minimize_cohort_idle_gaps": 1},
                    "weightedByRule": {"minimize_saturday_theory": 0.0, "minimize_cohort_idle_gaps": 20.0},
                },
            }
            r2 = store.commit(
                action="solve",
                actor="tester",
                summary="Re-solved with higher Saturday weight",
                config=cfg_v2,
                pins={"S1": {"day": "WEDNESDAY", "start_period": 5, "venue_id": 1}},
                schedule=sched_v2,
                scorecard=sc_v2,
                dataset_files={"venues.csv": csv_v1},  # Identical CSV -> deduplicated!
                expected_working_rev="rev_0001",
                metrics={"hard_violations": 0},
            )
            self.assertEqual(r2["datasets"]["venues"], csv_hash_1)
            self.assertEqual(len(list(store.blobs_dir.glob("*.csv"))), 1)

            # Semantic diff check
            d12 = store.diff("rev_0001", "rev_0002")
            self.assertEqual(d12["datasets_changed"], [])
            self.assertIn("minimize_saturday_theory", d12["config_diff"]["global_soft_constraints"])
            self.assertEqual(len(d12["config_diff"]["entity_rules_added"]), 1)
            self.assertIn("S1", d12["pin_diff"]["added"])
            self.assertEqual(d12["schedule_diff"]["moved_count"], 1)
            self.assertEqual(d12["scorecard_delta"]["total_penalty"]["delta"], -60.0)
            self.assertEqual(d12["scorecard_delta"]["saturday_theory"]["delta"], -2.0)

            # Optimistic concurrency conflict
            with self.assertRaises(RevisionConflictError):
                store.commit(action="update_settings", config=cfg_v2, expected_working_rev="rev_0001")

            # Publish guard: reject hard_violations > 0, succeed when 0
            r3_bad = store.commit(
                action="solve",
                scorecard={"finalObjective": 99.0, "hard_violations": 3},
                metrics={"hard_violations": 3},
            )
            with self.assertRaises(RevisionValidationError):
                store.publish(r3_bad["rev_id"])
            pub_r2 = store.publish("rev_0002")
            self.assertTrue(pub_r2["is_published"])
            self.assertEqual(store.get_refs()["published_rev"], "rev_0002")

            # Append-only restore & double-restore (undoing an undo!)
            r4_restored = store.restore("rev_0001", actor="tester", expected_working_rev="rev_0003", note="Rollback test")
            self.assertEqual(r4_restored["rev_id"], "rev_0004")
            self.assertEqual(r4_restored["action"], "restore")
            self.assertEqual(r4_restored["restored_from"], "rev_0001")
            self.assertEqual(r4_restored["blobs"], r1["blobs"])

            r5_unrollback = store.restore("rev_0002", actor="tester", expected_working_rev="rev_0004")
            self.assertEqual(r5_unrollback["blobs"], r2["blobs"])

            # Tag + prune_drafts + blob garbage collection
            store.tag("rev_0001", "golden-baseline")
            orphan_cfg = copy.deepcopy(cfg_v1)
            for i in range(6):
                orphan_cfg["soft_constraints"]["minimize_saturday_theory"]["weight"] = float(10 + i)
                store.commit(action="update_settings", config=orphan_cfg, summary=f"draft {i}")

            blobs_before_prune = len(list(store.blobs_dir.iterdir()))
            prune_res = store.prune_drafts(keep_recent=2)
            self.assertGreater(len(prune_res["pruned_revisions"]), 0)
            self.assertGreater(prune_res["pruned_blobs"], 0)
            self.assertLess(len(list(store.blobs_dir.iterdir())), blobs_before_prune)

            # Protected revisions remain intact: working_rev, published_rev (rev_0002), tagged (rev_0001)
            refs_after = store.get_refs()
            remaining_ids = {m["rev_id"] for m in store.list_history(limit=100)["revisions"]}
            self.assertIn(refs_after["working_rev"], remaining_ids)
            self.assertIn("rev_0002", remaining_ids)
            self.assertIn("rev_0001", remaining_ids)

        print("[PASS] 1. RevisionStore core (dedup, diff, 409 concurrency, publish guard, append-only restore, prune+GC)")

    # 2. Public route pinning to published_rev + unauthenticated ?rev= rejection + upload pre-upload tag
    def test_02_public_published_pinning_empty_bootstrap_and_upload_autotag(self) -> None:
        # 2a. Empty schedule bootstrap -> published_rev is None, public endpoints don't crash
        with tempfile.TemporaryDirectory() as tmpdir:
            client, headers, mgr = _make_isolated_client(tmpdir, with_empty_schedule=True)
            self.assertIsNone(mgr.revisions.get_refs()["published_rev"])
            r_pub = client.get("/api/public/timetable")
            self.assertEqual(r_pub.status_code, 200)
            self.assertFalse(r_pub.json()["has_timetable"])
            self.assertEqual(r_pub.json()["sessions"], [])

            r_pdf = client.get(f"/api/public/export/pdf?lens=cohort&id={self.samples['sampled_cohort']}")
            self.assertEqual(r_pdf.status_code, 404)

        # 2b. Published vs draft working_rev separation + ?rev= auth guard + CSV upload pre-upload tag
        with tempfile.TemporaryDirectory() as tmpdir:
            client, headers, mgr = _make_isolated_client(tmpdir)
            refs = mgr.revisions.get_refs()
            self.assertEqual(refs["working_rev"], "rev_0001")
            self.assertEqual(refs["published_rev"], "rev_0001")

            # Unauthenticated ?rev= override must be rejected with 401
            self.assertEqual(client.get("/api/public/timetable?rev=rev_0001").status_code, 401)
            self.assertEqual(
                client.get(f"/api/public/export/pdf?lens=cohort&id={self.samples['sampled_cohort']}&rev=rev_0001").status_code,
                401,
            )

            # Create a new draft revision via settings update (working_rev -> rev_0002, published_rev stays rev_0001)
            new_schema = copy.deepcopy(mgr.state["schema"])
            new_schema["soft_constraints"]["balance_weekly_workload"]["weight"] = 11.0
            r_set = client.put("/api/settings/schema", json=new_schema, headers=headers)
            self.assertEqual(r_set.status_code, 200)
            self.assertEqual(mgr.revisions.get_refs()["working_rev"], "rev_0002")
            self.assertEqual(mgr.revisions.get_refs()["published_rev"], "rev_0001")

            # Public timetable serves published_rev (rev_0001), NOT working_rev (rev_0002)
            pub_default = client.get("/api/public/timetable")
            self.assertEqual(pub_default.status_code, 200)
            self.assertEqual(pub_default.json()["revision_id"], "rev_0001")

            # Authenticated registrar CAN preview draft rev_0002 via ?rev=
            pub_preview = client.get("/api/public/timetable?rev=rev_0002", headers=headers)
            self.assertEqual(pub_preview.status_code, 200)
            self.assertEqual(pub_preview.json()["revision_id"], "rev_0002")

            # Authenticated public PDF preview works too
            pdf_preview = client.get(
                f"/api/public/export/pdf?lens=cohort&id={self.samples['sampled_cohort']}&rev=rev_0002",
                headers=headers,
            )
            self.assertEqual(pdf_preview.status_code, 200)
            self.assertEqual(pdf_preview.headers["content-type"], "application/pdf")

            # CSV upload auto-tags prior working_rev (rev_0002) as pre-upload-*
            csv_bytes = _venues_to_csv_bytes(mgr.state["venues"])
            r_up = client.post(
                "/api/onboarding/upload/venues",
                files={"file": ("venues.csv", csv_bytes, "text/csv")},
                headers=headers,
            )
            self.assertEqual(r_up.status_code, 200)
            tags = mgr.revisions.get_refs()["tags"]
            pre_upload_tags = [k for k, v in tags.items() if k.startswith("pre-upload-") and v == "rev_0002"]
            self.assertEqual(len(pre_upload_tags), 1, f"Expected pre-upload-* tag on rev_0002, got {tags}")

            # Verify /api/revisions/diff matches cleanly (not swallowed by /{rev_id})
            r_diff = client.get("/api/revisions/diff?from=rev_0001&to=rev_0003", headers=headers)
            self.assertEqual(r_diff.status_code, 200)
            self.assertIn("venues", r_diff.json()["datasets_changed"])

            # Verify HTTP 409 on stale expected_working_rev at API layer
            r_conflict = client.post(
                "/api/revisions/rev_0001/restore",
                json={"expected_working_rev": "rev_0001"},
                headers=headers,
            )
            self.assertEqual(r_conflict.status_code, 409)

        print("[PASS] 2. Public published_rev pinning, unauth ?rev= 401 guard, empty bootstrap, upload pre-upload-* tag, HTTP 409")

    # 3. Auth guard across all /api/revisions/* and /api/chat/* routes
    def test_03_auth_guard_on_all_revision_and_chat_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client, _headers, _mgr = _make_isolated_client(tmpdir)
            protected_calls = [
                ("GET", "/api/revisions", None),
                ("GET", "/api/revisions/diff?from=rev_0001&to=rev_0001", None),
                ("GET", "/api/revisions/rev_0001", None),
                ("POST", "/api/revisions/checkpoint", {"label": "unauth"}),
                ("POST", "/api/revisions/rev_0001/restore", {}),
                ("POST", "/api/revisions/rev_0001/publish", {}),
                ("POST", "/api/chat/interpret", {"message": "hello"}),
                ("POST", "/api/chat/apply", {"proposed_patch": {}}),
                ("POST", "/api/chat/undo", {}),
            ]
            for method, path, body in protected_calls:
                resp = client.request(method, path, json=body)
                self.assertEqual(
                    resp.status_code,
                    401,
                    f"Expected 401 without bearer token on {method} {path}, got {resp.status_code}",
                )

        print(f"[PASS] 3. Auth guard verified: all {len(protected_calls)} /api/revisions/* and /api/chat/* routes return 401 unauthenticated")

    # 4. LLM adapter strict schema, error handling (502/503/504), and privacy minimization
    def test_04_llm_strict_schema_error_handling_and_privacy(self) -> None:
        strict = _enforce_strict_schema(PatchOutput.model_json_schema())

        def _assert_all_objects_strict(node: Any, path: str = "$") -> None:
            if isinstance(node, list):
                for i, item in enumerate(node):
                    _assert_all_objects_strict(item, f"{path}[{i}]")
                return
            if not isinstance(node, dict):
                return
            if node.get("type") == "object" or "properties" in node:
                props = node.get("properties")
                if isinstance(props, dict):
                    self.assertIs(node.get("additionalProperties"), False, f"{path} missing additionalProperties: False")
                    self.assertEqual(
                        set(node.get("required") or []),
                        set(props.keys()),
                        f"{path} required keys do not match properties",
                    )
                    for k, v in props.items():
                        _assert_all_objects_strict(v, f"{path}.{k}")
            for k in ("$defs", "definitions"):
                if isinstance(node.get(k), dict):
                    for dk, dv in node[k].items():
                        _assert_all_objects_strict(dv, f"{path}.{k}.{dk}")
            for k in ("items", "anyOf", "oneOf", "allOf"):
                if k in node:
                    _assert_all_objects_strict(node[k], f"{path}.{k}")

        _assert_all_objects_strict(strict)
        self.assertIn("PatchOp", strict.get("$defs", {}))
        self.assertIn("PinHint", strict.get("$defs", {}))

        with tempfile.TemporaryDirectory() as tmpdir:
            client, headers, mgr = _make_isolated_client(tmpdir)

            # Privacy check on build_system_prompt
            sensitive_note = "PRIVATE_MEDICAL_ACCOMMODATION_TOKEN_98765"
            schema_with_rule = copy.deepcopy(mgr.state["schema"])
            schema_with_rule["entity_rules"] = [
                {
                    "id": "er_privacy_test",
                    "rule_type": "time_window_rule",
                    "mode": "soft",
                    "enabled": True,
                    "target_type": "lecturer",
                    "target_id": self.samples["unique_lecturer"],
                    "effect": "avoid",
                    "days": ["SATURDAY"],
                    "weight": 50.0,
                    "reason": sensitive_note,
                }
            ]
            ds_summary = build_dataset_summary(mgr.state["sessions"], mgr.state["venues"])
            prompt = build_system_prompt(schema_with_rule, ds_summary)
            self.assertIn("minimize_saturday_theory", prompt)
            self.assertIn("er_privacy_test", prompt)
            self.assertIn("lecture", prompt)
            # Must NOT leak private reason note, lecturer names, or raw session IDs
            self.assertNotIn(sensitive_note, prompt)
            self.assertNotIn(self.samples["unique_lecturer"], prompt)
            self.assertNotIn(self.samples["sample_session_id"], prompt)

            # Missing API key -> clean 503 JSON
            with patch.dict(os.environ, {"LLM_PROVIDER": "groq", "GROQ_API_KEY": ""}, clear=False):
                r_nokey = client.post("/api/chat/interpret", json={"message": "avoid saturdays"}, headers=headers)
                self.assertEqual(r_nokey.status_code, 503)
                self.assertEqual(r_nokey.json()["detail"]["code"], "missing_api_key")

            # Timeout -> clean 504 JSON
            with patch.object(
                llm_client,
                "translate_constraint",
                side_effect=LLMTranslatorError("llm_timeout", "Timed out", retryable=True, http_status=504),
            ):
                r_to = client.post("/api/chat/interpret", json={"message": "avoid saturdays"}, headers=headers)
                self.assertEqual(r_to.status_code, 504)
                self.assertEqual(r_to.json()["detail"]["code"], "llm_timeout")

            # Rate limit 429 -> clean 503 JSON
            with patch.object(
                llm_client,
                "translate_constraint",
                side_effect=LLMTranslatorError("llm_rate_limited", "429 rate limited", retryable=True, http_status=503),
            ):
                r_429 = client.post("/api/chat/interpret", json={"message": "avoid saturdays"}, headers=headers)
                self.assertEqual(r_429.status_code, 503)
                self.assertEqual(r_429.json()["detail"]["code"], "llm_rate_limited")

        print("[PASS] 4. Strict schema recursive check, error HTTP 503/504 handling, and prompt data-minimization privacy check")

    # 5. Chat compiler & routes: soft warm-start, Swahili, clarification, clamping, ambiguity, missing tags, unsupported, hard override, undo, explain_scorecard
    def test_05_chat_compiler_and_routes_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client, headers, mgr = _make_isolated_client(tmpdir)
            self.assertEqual(mgr.revisions.get_refs()["working_rev"], "rev_0001")

            # Establish a freshly solved 0-violation baseline schedule (rev_0002)
            r_solve = client.post(
                "/api/solve",
                json={"use_pins": False, "max_iterations": 2000},
                headers=headers,
            )
            self.assertEqual(r_solve.status_code, 200, f"Baseline solve failed: {r_solve.text}")
            self.assertEqual(r_solve.json()["hard_violations"], 0)
            base_rev = mgr.revisions.get_refs()["working_rev"]
            self.assertEqual(base_rev, "rev_0002")

            # 5a. English global soft edit -> /interpret mutates 0 revisions; /apply uses sa_warm_start (CSP solve calls == 0)
            mock_en_soft = PatchOutput(
                action="update_soft_constraints",
                patch_ops=[
                    PatchOp(op_kind="global_soft", rule_id="balance_weekly_workload", weight=10.0, enabled=True),
                    PatchOp(op_kind="global_soft", rule_id="minimize_saturday_theory", weight=95.0, enabled=True),
                ],
                unsupported_requests=[],
                assistant_reply="I'll lower weekly workload balance to 10 and raise Saturday theory avoidance to 95.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_en_soft):
                r_int = client.post(
                    "/api/chat/interpret",
                    json={"message": "Lower workload balance and strongly avoid Saturday theory classes"},
                    headers=headers,
                )
            self.assertEqual(r_int.status_code, 200)
            body_int = r_int.json()
            self.assertTrue(body_int["can_apply"])
            self.assertEqual(mgr.revisions.get_refs()["working_rev"], base_rev)  # Zero mutation on interpret!

            with patch.object(TimetableCSPSolver, "solve", wraps=TimetableCSPSolver.solve) as spy_csp_solve:
                r_app = client.post(
                    "/api/chat/apply",
                    json={
                        "proposed_patch": body_int["proposed_patch"],
                        "summary": "Soft tuning via chat",
                        "expected_working_rev": base_rev,
                        "max_iterations": 4000,
                    },
                    headers=headers,
                )
                self.assertEqual(r_app.status_code, 200, f"Chat apply failed: {r_app.text}")
                self.assertEqual(spy_csp_solve.call_count, 0, "Soft-only patch must skip Stage 1 CSP!")

            body_app = r_app.json()
            self.assertEqual(body_app["solver_path"], "sa_warm_start")
            self.assertEqual(body_app["revision"]["action"], "chat_apply")
            self.assertEqual(body_app["revision"]["rev_id"], "rev_0003")
            self.assertEqual(body_app["schedule_summary"]["hard_violations"], 0)
            self.assertTrue(body_app["debrief"])
            self.assertIn("Moved", body_app["debrief"])

            # 5b. Swahili / code-switched prompt ("sitaki vipindi vya Jumamosi")
            mock_sw = PatchOutput(
                action="update_soft_constraints",
                patch_ops=[
                    PatchOp(op_kind="global_soft", rule_id="minimize_saturday_theory", weight=90.0, enabled=True),
                ],
                unsupported_requests=[],
                assistant_reply="Sawa, nitaongeza kipaumbele cha kuepuka vipindi vya Jumamosi (uzito 90).",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_sw):
                r_sw = client.post(
                    "/api/chat/interpret",
                    json={"message": "sitaki vipindi vya Jumamosi"},
                    headers=headers,
                )
            self.assertEqual(r_sw.status_code, 200)
            self.assertTrue(r_sw.json()["can_apply"])
            self.assertIn("minimize_saturday_theory", r_sw.json()["proposed_patch"]["global_soft_updates"])

            # 5c. Hard-vs-soft clarification -> needs_clarification=True, can_apply=False
            mock_clarify = PatchOutput(
                action="clarify_hard_vs_soft",
                patch_ops=[],
                unsupported_requests=[],
                clarification_question="Should this Saturday restriction be a strict hard ban or a soft preference?",
                assistant_reply="Please clarify whether this should be a hard ban or a soft preference.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_clarify):
                r_cl = client.post(
                    "/api/chat/interpret",
                    json={"message": f"Don't assign {self.samples['unique_surname']} on Saturday"},
                    headers=headers,
                )
            self.assertEqual(r_cl.status_code, 200)
            self.assertTrue(r_cl.json()["needs_clarification"])
            self.assertFalse(r_cl.json()["can_apply"])

            # 5d. Weight clamping (9999 -> 100.0 with warning) & unknown global rule_id rejection
            mock_clamp = PatchOutput(
                action="update_soft_constraints",
                patch_ops=[
                    PatchOp(op_kind="global_soft", rule_id="minimize_cohort_idle_gaps", weight=9999.0, enabled=True),
                ],
                unsupported_requests=[],
                assistant_reply="Maxing out idle gap minimization.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_clamp):
                r_clamp = client.post("/api/chat/interpret", json={"message": "max idle gaps"}, headers=headers)
            self.assertEqual(r_clamp.status_code, 200)
            self.assertEqual(
                r_clamp.json()["proposed_patch"]["global_soft_updates"]["minimize_cohort_idle_gaps"]["weight"],
                100.0,
            )
            self.assertTrue(any("clamped" in w.lower() for w in r_clamp.json()["warnings"]))

            mock_unknown_id = PatchOutput(
                action="update_soft_constraints",
                patch_ops=[
                    PatchOp(op_kind="global_soft", rule_id="hallucinated_rule_xyz", weight=50.0, enabled=True),
                ],
                unsupported_requests=[],
                assistant_reply="Updating unknown rule.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_unknown_id):
                r_unk = client.post("/api/chat/interpret", json={"message": "do magic"}, headers=headers)
            self.assertEqual(r_unk.status_code, 200)
            self.assertFalse(r_unk.json()["can_apply"])
            self.assertGreater(len(r_unk.json()["validation_errors"]), 0)

            # 5e. Ambiguous entity (synthetic duplicate surname) -> needs_clarification=True, candidates populated
            mgr.state["lecturers"].append(
                {
                    "lecturerId": "L_SYN_AMB",
                    "name": f"Synthetic Duplicate {self.samples['unique_surname']}",
                    "department": "General",
                }
            )
            mock_ambig = PatchOutput(
                action="add_or_update_entity_rule",
                patch_ops=[
                    PatchOp(
                        op_kind="entity_rule_upsert",
                        rule_type="time_window_rule",
                        mode="soft",
                        effect="avoid",
                        target_type="lecturer",
                        target_query=self.samples["unique_surname"],
                        days=["SAT"],
                        weight=80.0,
                    )
                ],
                unsupported_requests=[],
                assistant_reply="Adding Saturday preference.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_ambig):
                r_amb = client.post(
                    "/api/chat/interpret",
                    json={"message": f"Prefer no Saturday classes for {self.samples['unique_surname']}"},
                    headers=headers,
                )
            self.assertEqual(r_amb.status_code, 200)
            self.assertTrue(r_amb.json()["needs_clarification"])
            self.assertFalse(r_amb.json()["can_apply"])
            self.assertGreaterEqual(len(r_amb.json()["ambiguity_candidates"][0]["candidates"]), 2)

            # 5f. Missing tag metadata ("wheelchair accessible" on untagged fixture)
            mock_missing_tag = PatchOutput(
                action="apply_hard_override",
                patch_ops=[
                    PatchOp(
                        op_kind="entity_rule_upsert",
                        rule_type="venue_tag_rule",
                        mode="hard",
                        target_type="cohort",
                        target_query=self.samples["sampled_cohort"],
                        tags=["wheelchair accessible"],
                        match="all",
                    )
                ],
                unsupported_requests=[],
                assistant_reply="Requiring wheelchair accessible venues.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_missing_tag):
                r_mt = client.post(
                    "/api/chat/interpret",
                    json={"message": f"{self.samples['sampled_cohort']} must be in wheelchair accessible rooms"},
                    headers=headers,
                )
            self.assertEqual(r_mt.status_code, 200)
            self.assertFalse(r_mt.json()["can_apply"])
            self.assertEqual(r_mt.json()["missing_tag_metadata"][0]["code"], "missing_tag_metadata")
            self.assertIn("wheelchair_accessible", r_mt.json()["missing_tag_metadata"][0]["suggested_tags"])

            # 5g. Unsupported request -> surfaced in unsupported_requests, zero fake compliance
            mock_unsup = PatchOutput(
                action="reject_unsupported",
                patch_ops=[],
                unsupported_requests=["Increase lecturer salaries and change degree credit requirements"],
                assistant_reply="The timetable engine cannot modify salaries or degree credits.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_unsup):
                r_un = client.post(
                    "/api/chat/interpret",
                    json={"message": "Increase lecturer salaries and reduce degree credits"},
                    headers=headers,
                )
            self.assertEqual(r_un.status_code, 200)
            self.assertFalse(r_un.json()["can_apply"])
            self.assertEqual(len(r_un.json()["unsupported_requests"]), 1)

            # 5h. explain_scorecard -> reads grounded stored scorecard numbers with zero solve/commit
            rev_before_explain = mgr.revisions.get_refs()["working_rev"]
            mock_explain = PatchOutput(
                action="explain_scorecard",
                patch_ops=[],
                unsupported_requests=[],
                assistant_reply="Placeholder overridden by grounded scorecard formatter.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_explain):
                r_exp = client.post(
                    "/api/chat/interpret",
                    json={"message": "Explain the current scorecard"},
                    headers=headers,
                )
            self.assertEqual(r_exp.status_code, 200)
            self.assertFalse(r_exp.json()["can_apply"])
            self.assertIn("total_penalty=", r_exp.json()["assistant_reply"])
            self.assertIn("hard_violations=0", r_exp.json()["assistant_reply"])
            self.assertEqual(mgr.revisions.get_refs()["working_rev"], rev_before_explain)

            # 5i. Hard entity override (cloned tagged fixture) -> /apply runs full_csp_sa with 0 hard violations
            coh = self.samples["sampled_cohort"]
            coh_tags = set(self.samples["sampled_cohort_tags"])
            for v in mgr.state["venues"]:
                if set(get_venue_tags(v)) & coh_tags:
                    v["tags"] = sorted(set(get_venue_tags(v)) | {"ground_floor"})

            mock_hard = PatchOutput(
                action="apply_hard_override",
                patch_ops=[
                    PatchOp(
                        op_kind="entity_rule_upsert",
                        rule_id="chat_hard_ground_floor",
                        rule_type="venue_tag_rule",
                        mode="hard",
                        target_type="cohort",
                        target_query=coh,
                        tags=["ground floor"],
                        match="all",
                        include_shared_sessions=True,
                    )
                ],
                unsupported_requests=[],
                assistant_reply=f"Requiring ground_floor venues for {coh}.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_hard):
                r_hi = client.post(
                    "/api/chat/interpret",
                    json={"message": f"Strictly require ground floor rooms for {coh}"},
                    headers=headers,
                )
            self.assertEqual(r_hi.status_code, 200)
            self.assertTrue(r_hi.json()["can_apply"], f"Hard interpret blocked: {r_hi.json()}")

            r_ha = client.post(
                "/api/chat/apply",
                json={
                    "proposed_patch": r_hi.json()["proposed_patch"],
                    "summary": f"Hard ground_floor override for {coh}",
                    "expected_working_rev": "rev_0003",
                    "max_iterations": 4000,
                },
                headers=headers,
            )
            self.assertEqual(r_ha.status_code, 200, f"Hard apply failed: {r_ha.text}")
            body_ha = r_ha.json()
            self.assertEqual(body_ha["solver_path"], "full_csp_sa")
            self.assertEqual(body_ha["schedule_summary"]["hard_violations"], 0)
            self.assertEqual(body_ha["revision"]["rev_id"], "rev_0004")

            # Verify every session for coh uses a ground_floor room
            v_by_id = {v["venueId"]: v for v in mgr.state["venues"]}
            for s in mgr.state["sessions"]:
                if coh in (s.get("targetCohorts") or []):
                    vid = mgr.state["assignments"][s["sessionId"]]["venue_id"]
                    self.assertIn("ground_floor", get_venue_tags(v_by_id[vid]))

            # 5j. /api/chat/undo (append-only rollback -> rev_0005) + second undo reverses rollback (-> rev_0006)
            r_undo1 = client.post("/api/chat/undo", json={"expected_working_rev": "rev_0004"}, headers=headers)
            self.assertEqual(r_undo1.status_code, 200)
            u1 = r_undo1.json()
            self.assertEqual(u1["restored_revision"]["rev_id"], "rev_0005")
            self.assertEqual(u1["restored_revision"]["action"], "restore")
            self.assertEqual(u1["restored_revision"]["restored_from"], "rev_0003")
            self.assertEqual(len(mgr.state["schema"].get("entity_rules") or []), 0)

            r_undo2 = client.post("/api/chat/undo", json={"expected_working_rev": "rev_0005"}, headers=headers)
            self.assertEqual(r_undo2.status_code, 200)
            u2 = r_undo2.json()
            self.assertEqual(u2["restored_revision"]["rev_id"], "rev_0006")
            self.assertEqual(u2["restored_revision"]["restored_from"], "rev_0004")
            self.assertEqual(len(mgr.state["schema"].get("entity_rules") or []), 1)

        print(
            "[PASS] 5. Chat compiler & routes E2E (warm-start 0 CSP calls, Swahili, clarify, clamp, "
            "unknown rule reject, ambiguity, missing_tag_metadata, unsupported, explain_scorecard, "
            "hard full_csp_sa, double undo)"
        )


def run_live_smoke_tests() -> None:
    """Optional live LLM smoke test (invoked ONLY via `--live` with a real configured API key)."""
    provider = llm_client.get_active_provider()
    print(f"\n=== Running Live LLM Smoke Tests (provider={provider}) ===")
    with tempfile.TemporaryDirectory() as tmpdir:
        _, _, mgr = _make_isolated_client(tmpdir)
        ds_summary = build_dataset_summary(mgr.state["sessions"], mgr.state["venues"])
        sys_prompt = build_system_prompt(mgr.state["schema"], ds_summary)
        prompts = [
            "Strongly reduce Saturday theory classes and lower weekly workload balance priority.",
            "sitaki vipindi vya Jumamosi",
        ]
        for p in prompts:
            out = llm_client.translate_constraint(sys_prompt, p)
            print(f"  Prompt: {p!r} -> action={out.action}, ops={len(out.patch_ops)}")
            assert isinstance(out, PatchOutput)
    print("LIVE LLM SMOKE TESTS PASSED!")


def main() -> None:
    if "--live" in sys.argv:
        sys.argv.remove("--live")
        run_live_smoke_tests()
        return

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestSprint4RevisionStoreAndChatCompiler)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    if not result.wasSuccessful():
        sys.exit(1)
    print("\nALL SPRINT 4 VERIFICATION CHECKS PASSED!")


if __name__ == "__main__":
    main()
