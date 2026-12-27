from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from src.api import llm_client
from src.api.auth import get_admin_pass, get_admin_user
from src.api.llm_client import PatchOp, PatchOutput
from src.api.main import create_app
from src.api.state import AppStateManager

RETIRED_HEX_CODES = (
    "#1F2A6B",
    "#F4F1EA",
    "#F2A71B",
    "#11151C",
    "#A63429",
    "#1F4E79",
    "#FAF8F5",
)


def _synthetic_csv_fixtures() -> tuple[bytes, bytes, bytes]:
    """Tiny institution-agnostic CSV fixtures for fresh-workspace E2E lifecycle testing."""
    venues_csv = (
        "venue_id,name,capacity,venue_type,department_prefix,tags,zone\n"
        "101,Lecture Room A1,60,Theory / Lecture Room,GEN,lecture,Main\n"
        "102,Lecture Room A2,60,Theory / Lecture Room,GEN,lecture,Main\n"
        "201,Computing Lab B1,40,Computer / Digital Lab,CS,computer-lab;lab,Main\n"
    ).encode("utf-8")

    lecturers_csv = (
        "lecturer_id,name,department\n"
        "L01,Dr. Alex Morgan,Computing\n"
        "L02,Dr. Priya Nair,Mathematics\n"
    ).encode("utf-8")

    sessions_csv = (
        "module_code,module_name,session_type,hours_per_week,cohorts,lecturers,is_evening_stream,preferred_venue,split_override,required_tag\n"
        "CS-101,Algorithms,Theory,3,COH-A,Dr. Alex Morgan,false,,,lecture\n"
        "CS-102,Systems Lab,Lab,2,COH-A,Dr. Alex Morgan,false,,,computer-lab\n"
        "MA-101,Discrete Math,Theory,3,COH-A,Dr. Priya Nair,false,,,lecture\n"
    ).encode("utf-8")
    return venues_csv, lecturers_csv, sessions_csv


def check_e2e_studio_lifecycle() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        state_path = tmp_path / "app_state.json"
        revs_dir = tmp_path / "revisions"
        schema_path = ROOT / "configs" / "institution_schema.json"
        base_schema = json.loads(schema_path.read_text(encoding="utf-8"))

        # Seed a fresh empty workspace (0 assignments -> published_rev bootstraps as None)
        state_path.write_text(
            json.dumps(
                {
                    "version": "1.0",
                    "dataset_mode": "custom_upload",
                    "branding": {
                        "institution_name": "Meridian Test Institute",
                        "semester_title": "Academic Year 2026/27 — Term 1",
                        "logo_url": None,
                    },
                    "schema": base_schema,
                    "teaching_periods": [],
                    "venues": [],
                    "lecturers": [],
                    "sessions": [],
                    "cohorts": [],
                    "pinned_assignments": {},
                    "assignments": {},
                    "active_timetable": {"has_timetable": False},
                    "onboarding_meta": {},
                }
            ),
            encoding="utf-8",
        )

        prev_revs = os.environ.get("REVISIONS_DIR")
        os.environ["REVISIONS_DIR"] = str(revs_dir)
        try:
            manager = AppStateManager(root=ROOT, state_path=state_path)
            manager.uploads_dir = tmp_path / "uploads"
            app = create_app(state_manager=manager)
            client = TestClient(app)

            # 1. Admin login via /api/auth/login
            login_res = client.post(
                "/api/auth/login",
                json={"username": get_admin_user(), "password": get_admin_pass()},
            )
            assert login_res.status_code == 200, f"Login failed: {login_res.text}"
            token = login_res.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 2. Fresh empty workspace -> published_rev is None; public routes return clean non-500 responses
            refs_init = manager.revisions.get_refs()
            assert refs_init["published_rev"] is None, f"Expected unpublished fresh workspace, got {refs_init}"
            pub_empty = client.get("/api/public/timetable")
            assert pub_empty.status_code == 200 and pub_empty.json()["has_timetable"] is False
            pdf_empty = client.get("/api/public/export/pdf", params={"lens": "cohort", "id": "COH-A"})
            assert pdf_empty.status_code == 404, f"Expected clean 404 on unpublished PDF, got {pdf_empty.status_code}"

            # 3. CSV uploads commit upload_csv revisions while keeping published_rev == None
            venues_csv, lecturers_csv, sessions_csv = _synthetic_csv_fixtures()
            for role, fname, payload_bytes in (
                ("venues", "venues.csv", venues_csv),
                ("lecturers", "lecturers.csv", lecturers_csv),
                ("sessions", "sessions.csv", sessions_csv),
            ):
                up_res = client.post(
                    f"/api/onboarding/upload/{role}",
                    files={"file": (fname, payload_bytes, "text/csv")},
                    headers=headers,
                )
                assert up_res.status_code == 200, f"Upload {role} failed: {up_res.text}"

            rev_list_after_upload = client.get("/api/revisions?limit=50", headers=headers).json()
            assert rev_list_after_upload["refs"]["published_rev"] is None
            assert rev_list_after_upload["revisions"][0]["action"] == "upload_csv"
            assert client.get("/api/public/timetable").json()["has_timetable"] is False

            # 4. Baseline solve updates working_rev with 0 hard violations; public STILL unpublished
            working_before_solve = rev_list_after_upload["refs"]["working_rev"]
            solve_res = client.post(
                "/api/solve",
                json={
                    "use_pins": True,
                    "run_optimizer": True,
                    "max_iterations": 1500,
                    "expected_working_rev": working_before_solve,
                },
                headers=headers,
            )
            assert solve_res.status_code == 200, f"Baseline solve failed: {solve_res.text}"
            assert solve_res.json()["hard_violations"] == 0
            refs_solved = client.get("/api/revisions?limit=50", headers=headers).json()["refs"]
            solved_rev = refs_solved["working_rev"]
            assert solved_rev != working_before_solve
            assert refs_solved["published_rev"] is None
            assert client.get("/api/public/timetable").json()["has_timetable"] is False

            # 5. Publish -> published_rev === working_rev; public timetable & public PDF serve that revision
            pub_action = client.post(
                f"/api/revisions/{solved_rev}/publish",
                json={"allow_violations": False},
                headers=headers,
            )
            assert pub_action.status_code == 200, f"Publish failed: {pub_action.text}"
            pub_tt = client.get("/api/public/timetable")
            assert pub_tt.status_code == 200
            pub_json = pub_tt.json()
            assert pub_json["has_timetable"] is True
            assert pub_json["revision_id"] == solved_rev
            sample_cohort = pub_json["entities"]["cohorts"][0]["id"]
            print(f"    -> E2E synthetic cohort selected: {sample_cohort} (published_rev={solved_rev})")

            pub_pdf = client.get(
                "/api/public/export/pdf",
                params={"lens": "cohort", "id": sample_cohort},
            )
            assert pub_pdf.status_code == 200 and pub_pdf.content.startswith(b"%PDF-")

            # 6. Mocked soft chat prompt -> /interpret (0 commits) -> /apply (sa_warm_start, DRAFT)
            mock_patch_output = PatchOutput(
                action="update_soft_constraints",
                patch_ops=[
                    PatchOp(
                        op_kind="global_soft",
                        rule_id="minimize_cohort_idle_gaps",
                        enabled=True,
                        weight=92.0,
                    )
                ],
                pin_hint=None,
                unsupported_requests=[],
                clarification_question=None,
                assistant_reply="Increased idle gap priority to 92.0.",
            )
            with patch.object(llm_client, "translate_constraint", return_value=mock_patch_output):
                interp_res = client.post(
                    "/api/chat/interpret",
                    json={
                        "message": "Tighten idle gaps between lectures",
                        "expected_working_rev": solved_rev,
                    },
                    headers=headers,
                )
            assert interp_res.status_code == 200, f"Interpret failed: {interp_res.text}"
            interp_data = interp_res.json()
            assert interp_data["can_apply"] is True
            # Zero revision commit on /interpret
            assert manager.revisions.get_refs()["working_rev"] == solved_rev

            apply_res = client.post(
                "/api/chat/apply",
                json={
                    "proposed_patch": interp_data["proposed_patch"],
                    "summary": "Tighten idle gaps between lectures",
                    "expected_working_rev": solved_rev,
                    "max_iterations": 1500,
                },
                headers=headers,
            )
            assert apply_res.status_code == 200, f"Chat apply failed: {apply_res.text}"
            apply_data = apply_res.json()
            assert apply_data["solver_path"] == "sa_warm_start"
            chat_rev = apply_data["revision"]["rev_id"]
            assert chat_rev != solved_rev

            # Public still serves older published_rev; authenticated ?rev=<draft> PDF works
            assert client.get("/api/public/timetable").json()["revision_id"] == solved_rev
            draft_pdf = client.get(
                "/api/public/export/pdf",
                params={"lens": "cohort", "id": sample_cohort, "rev": chat_rev},
                headers=headers,
            )
            assert draft_pdf.status_code == 200 and draft_pdf.content.startswith(b"%PDF-")

            # 7. Checkpoint tag + semantic diff
            tag_res = client.post(
                "/api/revisions/checkpoint",
                json={"label": "chat-draft-check", "rev_id": chat_rev},
                headers=headers,
            )
            assert tag_res.status_code == 200, f"Checkpoint failed: {tag_res.text}"

            diff_res = client.get(
                f"/api/revisions/diff?from={solved_rev}&to={chat_rev}",
                headers=headers,
            )
            assert diff_res.status_code == 200, f"Diff failed: {diff_res.text}"
            diff_data = diff_res.json()
            assert "minimize_cohort_idle_gaps" in diff_data["config_diff"]["global_soft_constraints"]
            assert "scorecard_delta" in diff_data and "schedule_diff" in diff_data

            # 8. Append-only restore back to published_rev, then restore rollback back to chat draft
            r_back = client.post(
                f"/api/revisions/{solved_rev}/restore",
                json={"expected_working_rev": chat_rev, "note": "Rollback to published"},
                headers=headers,
            )
            assert r_back.status_code == 200, f"Restore failed: {r_back.text}"
            rollback_rev = r_back.json()["revision"]["rev_id"]
            assert r_back.json()["revision"]["action"] == "restore"
            assert r_back.json()["revision"]["restored_from"] == solved_rev

            r_fwd = client.post(
                f"/api/revisions/{chat_rev}/restore",
                json={"expected_working_rev": rollback_rev, "note": "Restore chat draft"},
                headers=headers,
            )
            assert r_fwd.status_code == 200, f"Second restore failed: {r_fwd.text}"
            latest_rev = r_fwd.json()["revision"]["rev_id"]
            assert r_fwd.json()["revision"]["restored_from"] == chat_rev

            # 9. Stale expected_working_rev -> HTTP 409 on both restore and chat/apply
            stale_restore = client.post(
                f"/api/revisions/{solved_rev}/restore",
                json={"expected_working_rev": solved_rev},
                headers=headers,
            )
            assert stale_restore.status_code == 409, f"Expected 409 on stale restore, got {stale_restore.status_code}"

            stale_apply = client.post(
                "/api/chat/apply",
                json={
                    "proposed_patch": interp_data["proposed_patch"],
                    "expected_working_rev": solved_rev,
                },
                headers=headers,
            )
            assert stale_apply.status_code == 409, f"Expected 409 on stale chat/apply, got {stale_apply.status_code}"

            # 10. Publishing a revision with hard_violations > 0 is rejected (422)
            bad_rev = manager.revisions.commit(
                action="solve",
                actor="tester",
                summary="Simulated broken schedule",
                config=copy.deepcopy(manager.state["schema"]),
                pins={},
                schedule=copy.deepcopy(manager.state["assignments"]),
                scorecard={"hard_violations": 3, "finalObjective": 999.0},
                metrics={"hard_violations": 3},
            )
            bad_pub = client.post(
                f"/api/revisions/{bad_rev['rev_id']}/publish",
                json={"allow_violations": False},
                headers=headers,
            )
            assert bad_pub.status_code in (400, 422), f"Expected 400/422 on violating publish, got {bad_pub.status_code}"

            # 11. Unauthenticated ?rev=<draft> and protected routes return 401
            assert client.get(f"/api/public/timetable?rev={chat_rev}").status_code == 401
            assert (
                client.get(
                    f"/api/public/export/pdf?lens=cohort&id={sample_cohort}&rev={chat_rev}"
                ).status_code
                == 401
            )
            for method, path, body in (
                ("GET", "/api/revisions", None),
                ("GET", f"/api/revisions/{solved_rev}", None),
                ("GET", f"/api/revisions/diff?from={solved_rev}&to={chat_rev}", None),
                ("POST", "/api/revisions/checkpoint", {"label": "unauth"}),
                ("POST", f"/api/revisions/{solved_rev}/restore", {}),
                ("POST", f"/api/revisions/{solved_rev}/publish", {}),
                ("POST", "/api/chat/interpret", {"message": "test"}),
                ("POST", "/api/chat/apply", {"proposed_patch": {}}),
                ("POST", "/api/chat/undo", {}),
            ):
                resp = (
                    client.get(path)
                    if method == "GET"
                    else client.post(path, json=body)
                )
                assert resp.status_code == 401, f"Expected 401 on unauth {method} {path}, got {resp.status_code}"
        finally:
            if prev_revs is None:
                os.environ.pop("REVISIONS_DIR", None)
            else:
                os.environ["REVISIONS_DIR"] = prev_revs

    print(
        "[PASS] 1. Full Backend E2E Studio Lifecycle: fresh upload -> unpublished public -> solve -> publish -> "
        "chat warm-start draft -> checkpoint & diff -> reversible restore -> 409 conflicts -> 422 bad publish -> 401 auth guards"
    )


def check_frontend_contracts_and_theme() -> None:
    history_path = ROOT / "frontend" / "src" / "components" / "HistoryDrawer.tsx"
    diff_path = ROOT / "frontend" / "src" / "components" / "DiffPanel.tsx"
    shell_path = ROOT / "frontend" / "src" / "pages" / "StudioShell.tsx"
    solver_path = ROOT / "frontend" / "src" / "pages" / "SolverStudio.tsx"
    drawer_path = ROOT / "frontend" / "src" / "components" / "ConstraintDrawer.tsx"
    client_path = ROOT / "frontend" / "src" / "api" / "client.ts"
    public_path = ROOT / "frontend" / "src" / "pages" / "PublicLookup.tsx"
    styles_path = ROOT / "frontend" / "src" / "styles.css"

    for p in (history_path, diff_path, shell_path, drawer_path, client_path, public_path, styles_path):
        assert p.is_file(), f"Required frontend file missing: {p}"

    history_txt = history_path.read_text(encoding="utf-8")
    diff_txt = diff_path.read_text(encoding="utf-8")
    shell_txt = shell_path.read_text(encoding="utf-8")
    solver_txt = solver_path.read_text(encoding="utf-8")
    drawer_txt = drawer_path.read_text(encoding="utf-8")
    client_txt = client_path.read_text(encoding="utf-8")
    public_txt = public_path.read_text(encoding="utf-8")
    styles_txt = styles_path.read_text(encoding="utf-8")

    # All /api/revisions* endpoints wired cleanly in client.ts and consumed by HistoryDrawer/DiffPanel
    for endpoint in (
        "/api/revisions?limit=",
        "/api/revisions/diff?from=",
        "/api/revisions/checkpoint",
        "/restore",
        "/publish",
    ):
        assert endpoint in client_txt, f"client.ts missing revisions endpoint '{endpoint}'"

    for symbol in ("getRevisions", "diffRevisions", "createCheckpoint", "restoreRevision", "publishRevision", "previewRevisionPdf"):
        assert symbol in history_txt, f"HistoryDrawer.tsx missing call to '{symbol}'"

    for diff_marker in ("Scorecard Deltas", "Rule &amp; Config Changes", "Pin Changes", "Schedule Moves", "No functional differences"):
        assert diff_marker in diff_txt, f"DiffPanel.tsx missing expected section '{diff_marker}'"

    # Unified 409 conflict banner & HistoryDrawer in StudioShell + consolidated History status button in SolverStudio
    for shell_marker in ("studio-conflict-bar", "Reload & Sync", "HistoryDrawer", '<BrandMark variant="light"'):
        assert shell_marker in shell_txt, f"StudioShell.tsx missing Sprint 6 element '{shell_marker}'"
    for solver_marker in ("history-trigger-btn", "PUBLISHED", "DRAFT", "UNPUBLISHED", "GraduationCap", "Building2", "solver-entity-strip"):
        assert solver_marker in solver_txt, f"SolverStudio.tsx missing expected UI element '{solver_marker}'"

    # PublicLookup stays strictly isolated from draft ?rev= overrides
    assert "rev=" not in public_txt and "workingRev" not in public_txt, (
        "PublicLookup.tsx must never reference draft workingRev or ?rev= overrides"
    )
    assert "No timetable has been published yet." in public_txt

    # Confirm zero raw <a href=".../export/pdf?...rev=..."> unauthenticated draft links anywhere in frontend/src
    raw_rev_link_re = re.compile(r'<a[^>]+href=[^>]+export/pdf[^>]+rev=', re.IGNORECASE)
    for tsx in (ROOT / "frontend" / "src").rglob("*.tsx"):
        txt = tsx.read_text(encoding="utf-8")
        assert not raw_rev_link_re.search(txt), f"Unauthenticated raw draft PDF <a> link found in {tsx}"

    # Sliders | Chat intact (no reintroduced editable JSON editor)
    assert "ConstraintChat" in drawer_txt
    for legacy in ("soft-constraints-json", "json-editor-area", "handleRawJsonChange"):
        assert legacy not in drawer_txt, f"Legacy JSON editor symbol '{legacy}' reappeared in ConstraintDrawer.tsx"

    # v2.1 light header & retired-hex protection
    header_match = re.search(r"\.studio-header\s*\{([^}]*)\}", styles_txt, re.DOTALL)
    assert header_match is not None and "background: var(--sd-paper)" in header_match.group(1)

    for path in (history_path, diff_path, shell_path, drawer_path, client_path, styles_path):
        txt = path.read_text(encoding="utf-8")
        for hx in RETIRED_HEX_CODES:
            assert hx.lower() not in txt.lower(), f"Retired v1 hex {hx} found in {path.relative_to(ROOT)}"

    print(
        "[PASS] 2. Frontend Static & Contract Checks: HistoryDrawer + DiffPanel wired to /api/revisions*, "
        "Header Status Pill + 409 banner present, zero raw draft PDF links, PublicLookup isolated, v2.1 theme intact"
    )


def check_frontend_build() -> None:
    frontend_dir = ROOT / "frontend"
    if not (frontend_dir / "node_modules").exists():
        print("[SKIP] 3. Frontend build skipped (frontend/node_modules not installed)")
        return

    tsc = subprocess.run(
        ["npx", "tsc", "--noEmit"],
        cwd=str(frontend_dir),
        capture_output=True,
        text=True,
    )
    assert tsc.returncode == 0, f"TypeScript check failed:\n{tsc.stdout}\n{tsc.stderr}"

    build = subprocess.run(
        ["npm", "run", "build"],
        cwd=str(frontend_dir),
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, f"Vite production build failed:\n{build.stdout}\n{build.stderr}"
    print("[PASS] 3. Frontend build: npx tsc --noEmit + npm run build succeeded with 0 errors")


def main() -> None:
    print("=== Sundial Engine — Sprint 6 (History & Diff UI + Studio QA) Verification ===")
    check_e2e_studio_lifecycle()
    check_frontend_contracts_and_theme()
    check_frontend_build()
    print("=== ALL SPRINT 6 CHECKS PASSED ===")


if __name__ == "__main__":
    main()
