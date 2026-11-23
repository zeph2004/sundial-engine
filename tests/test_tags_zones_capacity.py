from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from src.api.auth import create_access_token
from src.api.main import create_app
from src.api.state import AppStateManager
from src.csp.domain import build_domains, get_compatible_venues, load_json
from src.csp.optimizer import SimulatedAnnealingOptimizer
from src.csp.solver import TimetableCSPSolver, verify_solution


class TestTagsZonesAndCapacity(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.base_schema = load_json(self.root / "configs" / "institution_schema.json")

    def _make_client(self, tmpdir: str) -> tuple[TestClient, dict[str, str], AppStateManager]:
        mgr = AppStateManager(root=self.root, state_path=Path(tmpdir) / "app_state.json")
        mgr.uploads_dir = Path(tmpdir) / "uploads"
        client = TestClient(create_app(state_manager=mgr))
        headers = {"Authorization": f"Bearer {create_access_token('admin')}"}
        return client, headers, mgr

    def test_hard_tag_exclusion_prevents_lecture_in_masonry_workshop(self) -> None:
        schema = copy.deepcopy(self.base_schema)
        venues = [
            {"venueId": 1, "name": "Hall A", "category": "Theory / Lecture Room", "capacity": 100, "tags": ["lecture"], "zone": "Main"},
            {"venueId": 2, "name": "Masonry Workshop", "category": "Workshop", "capacity": 100, "tags": ["masonry-workshop"], "zone": "Main"},
        ]
        # Two Theory sessions requiring tag "lecture"
        sessions = [
            {
                "sessionId": "T1",
                "moduleCode": "CS 101",
                "moduleName": "Intro CS",
                "sessionType": "Theory",
                "requiredVenueCategory": "Theory / Lecture Room",
                "requiredTag": "lecture",
                "durationPeriods": 2,
                "targetCohorts": ["C1"],
                "lecturers": ["Dr. A"],
                "isEveningStream": False,
                "preferredVenue": None,
            },
            {
                "sessionId": "T2",
                "moduleCode": "CS 102",
                "moduleName": "Discrete Math",
                "sessionType": "Theory",
                "requiredVenueCategory": "Theory / Lecture Room",
                "requiredTag": "lecture",
                "durationPeriods": 2,
                "targetCohorts": ["C2"],
                "lecturers": ["Dr. B"],
                "isEveningStream": False,
                "preferredVenue": None,
            },
        ]
        compat_t1 = get_compatible_venues("Theory / Lecture Room", venues, schema, session=sessions[0])
        self.assertEqual(compat_t1, [1])
        self.assertNotIn(2, compat_t1)

        solver = TimetableCSPSolver(sessions=sessions, venues=venues, schema=schema)
        assignments, stats = solver.solve()
        self.assertEqual(stats.status, "SOLVED")
        for sid, (_d, _sp, vid) in assignments.items():
            self.assertEqual(vid, 1, f"{sid} must never be placed in Masonry Workshop (vid=2)")

    def test_shared_cohort_capacity_tolerance_and_preferred_venue_override(self) -> None:
        schema = copy.deepcopy(self.base_schema)
        schema["venue_rules"]["enforce_capacity"] = True
        schema["venue_rules"]["capacity_overflow_tolerance"] = 0.05

        venues = [
            {"venueId": 1, "name": "Small Room", "category": "Theory / Lecture Room", "capacity": 100, "tags": ["lecture"], "zone": "Main"},
            {"venueId": 2, "name": "Mid Room", "category": "Theory / Lecture Room", "capacity": 145, "tags": ["lecture"], "zone": "Main"},
            {"venueId": 3, "name": "Large Hall", "category": "Theory / Lecture Room", "capacity": 160, "tags": ["lecture"], "zone": "Main"},
        ]
        cohorts_meta = {
            "L5CS": {"cohort_id": "L5CS", "name": "L5 CS", "student_count": 80, "home_zone": "Main"},
            "L5IT": {"cohort_id": "L5IT", "name": "L5 IT", "student_count": 70, "home_zone": "Main"},
        }
        # Shared cohort session: 80 + 70 = 150 seats required
        # Small Room (100 * 1.05 = 105 < 150) -> excluded
        # Mid Room (145 * 1.05 = 152.25 >= 150) -> accepted via 5% tolerance!
        # Large Hall (160 >= 150) -> accepted
        shared_session = {
            "sessionId": "S_SHARED",
            "moduleCode": "CS 201",
            "sessionType": "Theory",
            "requiredVenueCategory": "Theory / Lecture Room",
            "requiredTag": "lecture",
            "durationPeriods": 2,
            "targetCohorts": ["L5CS", "L5IT"],
            "lecturers": ["Dr. A"],
            "isEveningStream": False,
            "preferredVenue": None,
        }
        eligible = get_compatible_venues(
            "Theory / Lecture Room", venues, schema, session=shared_session, cohorts_meta=cohorts_meta
        )
        self.assertNotIn(1, eligible)
        self.assertIn(2, eligible)
        self.assertIn(3, eligible)

        # Strict 0% tolerance excludes Mid Room (145 < 150), leaves only Large Hall (160)
        schema_strict = copy.deepcopy(schema)
        schema_strict["venue_rules"]["capacity_overflow_tolerance"] = 0.0
        eligible_strict = get_compatible_venues(
            "Theory / Lecture Room", venues, schema_strict, session=shared_session, cohorts_meta=cohorts_meta
        )
        self.assertEqual(eligible_strict, [3])

        # preferred_venue override ALWAYS includes Small Room even though 100 < 150
        override_session = {**shared_session, "preferredVenue": "Small Room"}
        eligible_override = get_compatible_venues(
            "Theory / Lecture Room", venues, schema_strict, session=override_session, cohorts_meta=cohorts_meta
        )
        self.assertIn(1, eligible_override)
        self.assertIn(3, eligible_override)

    def test_multi_zone_travel_forbids_adjacent_without_break_but_allows_across_break(self) -> None:
        schema = copy.deepcopy(self.base_schema)
        schema["calendar_grid"]["active_days"] = ["MONDAY"]
        schema["calendar_grid"]["periods_per_day"] = 6
        schema["calendar_grid"]["breaks_after_periods"] = [4]  # Tea break after P4
        schema["streams"]["full_time"]["min_period"] = 1
        schema["streams"]["full_time"]["max_period"] = 6
        schema["venue_rules"]["forbid_adjacent_zone_switch"] = True

        venues = [
            {"venueId": 1, "name": "CIVE Hall", "category": "Theory / Lecture Room", "capacity": 100, "tags": ["cive-room"], "zone": "CIVE"},
            {"venueId": 2, "name": "CHSS Hall", "category": "Theory / Lecture Room", "capacity": 100, "tags": ["chss-room"], "zone": "CHSS"},
        ]
        # Cohort C1 has 2 sessions: S1 (P1-P2 or P3-P4, CIVE) and S2 (CHSS).
        # With only MONDAY P1..P6 and break after P4:
        # Valid 2p slots are P1-P2, P3-P4, and P5-P6.
        # P1-P2 and P3-P4 are adjacent with NO break -> cannot switch CIVE <-> CHSS!
        # So S1 and S2 MUST be separated by the Tea Break after P4 (one in P1-P2/P3-P4, the other in P5-P6)!
        sessions = [
            {
                "sessionId": "S1",
                "moduleCode": "CS 101",
                "sessionType": "Theory",
                "requiredVenueCategory": "Theory / Lecture Room",
                "requiredTag": "cive-room",
                "durationPeriods": 2,
                "targetCohorts": ["C1"],
                "lecturers": ["Dr. A"],
                "isEveningStream": False,
                "preferredVenue": None,
            },
            {
                "sessionId": "S2",
                "moduleCode": "DS 101",
                "sessionType": "Theory",
                "requiredVenueCategory": "Theory / Lecture Room",
                "requiredTag": "chss-room",
                "durationPeriods": 2,
                "targetCohorts": ["C1"],
                "lecturers": ["Dr. B"],
                "isEveningStream": False,
                "preferredVenue": None,
            },
        ]

        # Pin S1 to MONDAY P3-P4 (CIVE): S2 (CHSS) cannot be placed at P1-P2 (adjacent without break),
        # so it MUST be placed at P5-P6 (across the Tea Break after P4)!
        solver = TimetableCSPSolver(sessions=sessions, venues=venues, schema=schema)
        assignments, stats = solver.solve(pinned_assignments={"S1": (0, 3, 1)})
        self.assertEqual(stats.status, "SOLVED")
        self.assertEqual(assignments["S1"], ("MONDAY", 3, 1))
        self.assertEqual(assignments["S2"], ("MONDAY", 5, 2))

        domains = build_domains(sessions, venues, schema)
        ver = verify_solution(sessions, assignments, domains, venues=venues, schema=schema)
        self.assertTrue(ver["valid"])
        self.assertEqual(ver["zone_switch_violations"], 0)

        # Verify SA preserves 0 zone_switch_violations
        opt = SimulatedAnnealingOptimizer(
            sessions=sessions,
            venues=venues,
            schema=schema,
            initial_assignments=assignments,
            compatible_venues=solver.compatible_venues,
            venue_tier_label=solver.venue_tier_label,
            pinned_session_ids={"S1"},
        )
        opt_assignments, _ = opt.optimize(max_iterations=500)
        ver_opt = verify_solution(sessions, opt_assignments, domains, venues=venues, schema=schema)
        self.assertTrue(ver_opt["valid"])
        self.assertEqual(ver_opt["zone_switch_violations"], 0)

    def test_prefer_home_zone_soft_constraint_and_sa_delta_parity(self) -> None:
        schema = copy.deepcopy(self.base_schema)
        schema["soft_constraints"]["prefer_home_zone"] = {"enabled": True, "weight": 80.0, "params": {}}

        venues = [
            {"venueId": 1, "name": "CHSS Hall", "category": "Theory / Lecture Room", "capacity": 100, "tags": ["lecture"], "zone": "CHSS"},
            {"venueId": 2, "name": "CIVE Hall", "category": "Theory / Lecture Room", "capacity": 100, "tags": ["lecture"], "zone": "CIVE"},
        ]
        cohorts_meta = {
            "C_CIVE": {"cohort_id": "C_CIVE", "name": "CIVE Cohort", "student_count": 50, "home_zone": "CIVE"},
        }
        sessions = [
            {
                "sessionId": "Z1",
                "moduleCode": "CS 101",
                "sessionType": "Theory",
                "requiredVenueCategory": "Theory / Lecture Room",
                "requiredTag": "lecture",
                "durationPeriods": 2,
                "targetCohorts": ["C_CIVE"],
                "lecturers": ["Dr. A"],
                "isEveningStream": False,
                "preferredVenue": None,
            },
            {
                "sessionId": "Z2",
                "moduleCode": "CS 102",
                "sessionType": "Theory",
                "requiredVenueCategory": "Theory / Lecture Room",
                "requiredTag": "lecture",
                "durationPeriods": 2,
                "targetCohorts": ["C_CIVE"],
                "lecturers": ["Dr. B"],
                "isEveningStream": False,
                "preferredVenue": None,
            },
        ]

        # Deliberately start both sessions in the wrong zone (CHSS, vid=1)
        init_assignments = {
            "Z1": ("MONDAY", 1, 1),
            "Z2": ("TUESDAY", 1, 1),
        }
        solver = TimetableCSPSolver(sessions=sessions, venues=venues, schema=schema, cohorts_meta=cohorts_meta)
        opt = SimulatedAnnealingOptimizer(
            sessions=sessions,
            venues=venues,
            schema=schema,
            initial_assignments=init_assignments,
            compatible_venues=solver.compatible_venues,
            venue_tier_label=solver.venue_tier_label,
            cohorts_meta=cohorts_meta,
        )
        opt_assignments, opt_stats = opt.optimize(max_iterations=2000)

        # Exact SA incremental-vs-full parity
        full_eval = opt.engine.evaluate_full_breakdown(opt_assignments)
        self.assertAlmostEqual(opt_stats.final_objective, full_eval.total_objective, places=2)
        # Should pull sessions into their home zone CIVE (vid=2)
        self.assertLess(opt_stats.final_objective, opt_stats.initial_objective)
        self.assertEqual(full_eval.counts_by_rule["prefer_home_zone"], 0)
        for sid, (_d, _sp, vid) in opt_assignments.items():
            self.assertEqual(vid, 2, f"{sid} should be pulled into CIVE home zone")

    def test_preflight_catches_missing_tag_and_capacity_bottlenecks_and_cohorts_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            client, headers, mgr = self._make_client(tmpdir)

            # 1. Cohorts template + upload + status + delete
            tpl = client.get("/api/onboarding/templates/cohorts", headers=headers)
            self.assertEqual(tpl.status_code, 200)
            self.assertIn(b"cohort_id,name,student_count,home_zone", tpl.content)

            cohorts_csv = (
                "cohort_id,name,student_count,home_zone\n"
                "L5CS,Level 5 CS,80,CIVE\n"
                "L5IT,Level 5 IT,70,CIVE\n"
            ).encode("utf-8")
            up_c = client.post(
                "/api/onboarding/upload/cohorts",
                headers=headers,
                files={"file": ("cohorts.csv", cohorts_csv, "text/csv")},
            )
            self.assertEqual(up_c.status_code, 200, up_c.text)
            self.assertEqual(up_c.json()["rows_loaded"], 2)

            st = client.get("/api/onboarding/status", headers=headers).json()
            self.assertTrue(st["entities"]["cohorts"]["optional"])
            self.assertEqual(st["entities"]["cohorts"]["row_count"], 2)

            # 2. Upload venues with small room (100 seats, tag=lecture) and NO robotics-lab tag
            venues_csv = (
                "venue_id,name,capacity,venue_type,department_prefix,tags,zone\n"
                "1,Small Lecture Room,100,Theory / Lecture Room,GEN,lecture,CIVE\n"
            ).encode("utf-8")
            lecturers_csv = (
                "lecturer_id,name,department\n"
                "L1,Dr. Juma,CS\n"
            ).encode("utf-8")
            sessions_csv = (
                "module_code,module_name,session_type,hours_per_week,cohorts,lecturers,is_evening_stream,preferred_venue,split_override,required_tag\n"
                "CS 101,Combined Lecture,Theory,1.5,L5CS;L5IT,Dr. Juma,false,,,lecture\n"
                "CS 102,Robotics Practical,Lab,1.5,L5CS,Dr. Juma,false,,,robotics-lab\n"
                "CS 103,Override Lecture,Theory,1.5,L5CS;L5IT,Dr. Juma,false,Small Lecture Room,,lecture\n"
            ).encode("utf-8")

            self.assertEqual(
                client.post("/api/onboarding/upload/venues", headers=headers, files={"file": ("venues.csv", venues_csv, "text/csv")}).status_code,
                200,
            )
            self.assertEqual(
                client.post("/api/onboarding/upload/lecturers", headers=headers, files={"file": ("lecturers.csv", lecturers_csv, "text/csv")}).status_code,
                200,
            )
            self.assertEqual(
                client.post("/api/onboarding/upload/sessions", headers=headers, files={"file": ("sessions.csv", sessions_csv, "text/csv")}).status_code,
                200,
            )

            # Enable enforce_capacity=True via schema update
            schema = copy.deepcopy(mgr.state["schema"])
            schema["venue_rules"]["enforce_capacity"] = True
            upd = client.put("/api/settings/schema", headers=headers, json={"schema_config": schema})
            self.assertEqual(upd.status_code, 200, upd.text)

            # Run pre-flight validation -> should catch MISSING_TAG_VENUE, CAPACITY_EXCEEDED, and PREFERRED_VENUE_UNDERSIZED warning!
            val = client.post("/api/onboarding/validate", headers=headers).json()
            self.assertFalse(val["passed"])
            err_codes = {e["code"] for e in val["errors"]}
            warn_codes = {w["code"] for w in val["warnings"]}
            self.assertIn("MISSING_TAG_VENUE", err_codes, val["errors"])
            self.assertIn("CAPACITY_EXCEEDED", err_codes, val["errors"])
            self.assertIn("PREFERRED_VENUE_UNDERSIZED", warn_codes, val["warnings"])

            # 3. Clear cohorts via DELETE /api/onboarding/cohorts
            del_c = client.delete("/api/onboarding/cohorts", headers=headers)
            self.assertEqual(del_c.status_code, 200)
            st_after = client.get("/api/onboarding/status", headers=headers).json()
            self.assertEqual(st_after["entities"]["cohorts"]["row_count"], 0)


if __name__ == "__main__":
    unittest.main()
