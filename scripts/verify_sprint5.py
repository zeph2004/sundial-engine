from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from src.api.auth import create_access_token
from src.api.main import create_app
from src.api.pdf_export import (
    MIN_PDF_FONT_SIZE,
    format_lecturer_line,
    get_cell_visual_style,
    load_brand_mark_flowable,
    render_single_timetable_pdf,
)
from src.api.routes_chat import (
    ChatApplyRequest,
    ChatInterpretRequest,
    ChatUndoRequest,
)
from src.api.routes_solve import build_public_sessions_list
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


def _srgb_channel(byte_val: int) -> float:
    c = byte_val / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    assert len(h) == 6, f"Expected 6-digit hex color, got {hex_color}"
    r = _srgb_channel(int(h[0:2], 16))
    g = _srgb_channel(int(h[2:4], 16))
    b = _srgb_channel(int(h[4:6], 16))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


def check_wcag_contrast() -> None:
    aa_pairs: List[Tuple[str, str, str]] = [
        ("#0F172A", "#FFFFFF", "Ink on Paper"),
        ("#0F172A", "#F1F5F9", "Ink on Chalk"),
        ("#475569", "#FFFFFF", "Graphite on Paper"),
        ("#0F172A", "#FFD400", "Ink on Meridian Yellow"),
        ("#0F172A", "#FFF6CC", "Ink on Sunlight Wash"),
        ("#7A5C00", "#FFFFFF", "Ochre/Caution on Paper"),
        ("#1D4ED8", "#FFFFFF", "Cobalt on Paper"),
        ("#0F766E", "#FFFFFF", "Teal on Paper"),
        ("#6D28D9", "#FFFFFF", "Violet on Paper"),
        ("#047857", "#FFFFFF", "Emerald/Clear on Paper"),
        ("#C81E1E", "#FFFFFF", "Crimson/Clash on Paper"),
    ]
    for fg, bg, label in aa_pairs:
        ratio = contrast_ratio(fg, bg)
        assert ratio >= 4.5, f"WCAG AA failure for {label} ({fg} on {bg}): {ratio:.2f}:1 < 4.5:1"

    forbidden_ratio = contrast_ratio("#FFD400", "#FFFFFF")
    assert (
        forbidden_ratio < 2.0
    ), f"Expected #FFD400 on #FFFFFF to be < 2.0:1, got {forbidden_ratio:.2f}:1"
    print(
        f"[PASS] 1. WCAG 2.1 v2.1 contrast checks: all {len(aa_pairs)} AA pairs >= 4.5:1; "
        f"forbidden #FFD400 on #FFFFFF = {forbidden_ratio:.2f}:1 (< 2.0:1)"
    )


def check_v21_palette_header_and_radii() -> None:
    brand_doc = ROOT / "BRAND_GUIDELINES.md"
    assert brand_doc.is_file(), "BRAND_GUIDELINES.md is missing at repo root"
    doc_text = brand_doc.read_text(encoding="utf-8")
    for token in (
        "#FFFFFF",
        "#F6F7F9",
        "#F1F5F9",
        "#E2E8F0",
        "#CBD5E1",
        "#0F172A",
        "#475569",
        "#FFD400",
        "#FFF6CC",
        "#1D4ED8",
        "#0F766E",
        "#6D28D9",
    ):
        assert token in doc_text, f"BRAND_GUIDELINES.md missing v2.1 hex token {token}"

    tokens_css = ROOT / "frontend" / "src" / "styles" / "tokens.css"
    assert tokens_css.is_file(), "frontend/src/styles/tokens.css is missing"
    tokens_text = tokens_css.read_text(encoding="utf-8")
    for var_name in (
        "--sd-paper",
        "--sd-mist",
        "--sd-chalk",
        "--sd-rule",
        "--sd-border",
        "--sd-ink",
        "--sd-graphite",
        "--sd-yellow",
        "--sd-yellow-hover",
        "--sd-yellow-wash",
        "--sd-ochre",
        "--sd-cobalt",
        "--sd-cobalt-wash",
        "--sd-teal",
        "--sd-teal-wash",
        "--sd-violet",
        "--sd-violet-wash",
        "--sd-clear",
        "--sd-clash",
        "--sd-caution",
        "--sd-radius-xs: 6px",
        "--sd-radius-sm: 8px",
        "--sd-radius-md: 12px",
        "--sd-radius-lg: 16px",
        "--sd-radius-full: 9999px",
        "--sd-shadow-card",
        "--sd-shadow-panel",
    ):
        assert var_name in tokens_text, f"tokens.css missing required v2.1 token '{var_name}'"

    # Verify light main menu bar (non-black) and light BrandMark variant in StudioShell
    styles_text = (ROOT / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")
    header_match = re.search(r"\.studio-header\s*\{([^}]*)\}", styles_text, re.DOTALL)
    assert header_match is not None, ".studio-header block missing in styles.css"
    header_body = header_match.group(1)
    assert "background: var(--sd-paper)" in header_body, (
        f".studio-header must use light --sd-paper background, got:\n{header_body}"
    )
    assert "background: var(--sd-ink)" not in header_body, (
        ".studio-header must not use black/dark --sd-ink background"
    )

    shell_text = (ROOT / "frontend" / "src" / "pages" / "StudioShell.tsx").read_text(encoding="utf-8")
    assert '<BrandMark variant="light"' in shell_text, (
        "StudioShell.tsx main header must render <BrandMark variant=\"light\" />"
    )

    scan_paths: List[Path] = [
        ROOT / "frontend" / "index.html",
        ROOT / "src" / "api" / "pdf_export.py",
    ]
    scan_paths.extend((ROOT / "frontend" / "src").rglob("*.css"))
    scan_paths.extend((ROOT / "frontend" / "src").rglob("*.ts"))
    scan_paths.extend((ROOT / "frontend" / "src").rglob("*.tsx"))

    retired_hits: List[str] = []
    heavy_shadow_hits: List[str] = []
    yellow_text_hits: List[str] = []
    sharp_radius_hits: List[str] = []

    heavy_shadow_re = re.compile(r"\bshadow-(?:md|lg|xl|2xl)\b")
    yellow_text_re = re.compile(r"\btext-sd-yellow\b")
    sharp_radius_re = re.compile(r"\brounded-none\b|rounded-\[2px\]|border-radius:\s*2px\b")

    for path in scan_paths:
        content = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT)
        for hx in RETIRED_HEX_CODES:
            if hx.lower() in content.lower():
                retired_hits.append(f"{rel}: {hx}")
        if heavy_shadow_re.search(content):
            heavy_shadow_hits.append(str(rel))
        if yellow_text_re.search(content):
            yellow_text_hits.append(str(rel))
        if path.suffix in {".css", ".ts", ".tsx"} and sharp_radius_re.search(content):
            sharp_radius_hits.append(str(rel))

    assert not retired_hits, f"Retired v1 hex codes still present: {retired_hits}"
    assert not heavy_shadow_hits, f"Heavy drop-shadow utility classes found: {heavy_shadow_hits}"
    assert not yellow_text_hits, f"Forbidden text-sd-yellow class found: {yellow_text_hits}"
    assert not sharp_radius_hits, f"Sharp 2px/rounded-none radius remnants found: {sharp_radius_hits}"

    print(
        f"[PASS] 2. v2.1 light header, palette & radii sweep across {len(scan_paths)} active files: "
        "light #FFFFFF nav + BrandMark light, 0 retired hexes, 0 sharp 2px radii, 0 forbidden yellow-on-white"
    )


def check_chat_replaces_json_editor() -> None:
    drawer_path = ROOT / "frontend" / "src" / "components" / "ConstraintDrawer.tsx"
    chat_path = ROOT / "frontend" / "src" / "components" / "ConstraintChat.tsx"
    client_path = ROOT / "frontend" / "src" / "api" / "client.ts"

    assert drawer_path.is_file(), "ConstraintDrawer.tsx missing"
    assert chat_path.is_file(), "ConstraintChat.tsx missing"

    drawer_text = drawer_path.read_text(encoding="utf-8")
    chat_text = chat_path.read_text(encoding="utf-8")
    client_text = client_path.read_text(encoding="utf-8")

    # Confirm old editable JSON editor has been removed from Soft Constraints Drawer
    for legacy in ("soft-constraints-json", "json-editor-area", "handleRawJsonChange", "customJsonActive"):
        assert legacy not in drawer_text, f"Legacy JSON editor symbol '{legacy}' still in ConstraintDrawer.tsx"
    assert "ConstraintChat" in drawer_text, "ConstraintDrawer.tsx must mount ConstraintChat"
    assert "Sliders" in drawer_text and "Chat" in drawer_text, "ConstraintDrawer.tsx must expose Sliders | Chat tabs"

    # Confirm Chat UI hooks and UX controls exist
    for expected in (
        "chatInterpret",
        "chatApply",
        "chatUndo",
        "Inspect raw patch",
        "Apply &amp; Optimize",
        "Undo last change",
        "Reload & Sync",
        "Switch to Sliders",
        "Export A4 PDF",
    ):
        assert expected in chat_text, f"ConstraintChat.tsx missing expected UI flow '{expected}'"

    # Confirm client.ts endpoints match Sprint 4 backend routes
    for route in ("/api/chat/interpret", "/api/chat/apply", "/api/chat/undo", "/api/revisions"):
        assert route in client_text, f"client.ts missing route '{route}'"

    # Validate exact Pydantic request payload compatibility against backend models
    ChatInterpretRequest.model_validate(
        {"message": "Reduce Saturday theory classes", "expected_working_rev": "rev_0001"}
    )
    ChatApplyRequest.model_validate(
        {
            "proposed_patch": {
                "global_soft_updates": {"minimize_saturday_theory": {"weight": 90.0}},
                "entity_rules_upsert": [],
                "entity_rules_remove": [],
                "pin_hint": None,
            },
            "summary": "Reduce Saturday theory classes",
            "expected_working_rev": "rev_0001",
        }
    )
    ChatUndoRequest.model_validate(
        {"expected_working_rev": "rev_0002", "note": "Undo from Soft Constraints Chat"}
    )

    print(
        "[PASS] 3. Soft Constraints Chat UI: editable JSON editor removed, Sliders | Chat wired to "
        "/api/chat/{interpret,apply,undo} with verified Pydantic payload parity"
    )


def check_swappable_logo_contract() -> None:
    brand_dir = ROOT / "frontend" / "public" / "brand"
    required_svgs = ("mark-light.svg", "mark-dark.svg", "mark-print.svg", "favicon.svg")
    for fname in required_svgs:
        fpath = brand_dir / fname
        assert fpath.is_file(), f"Missing required brand asset: {fpath}"
        root = ET.parse(str(fpath)).getroot()
        tag = root.tag.split("}", 1)[-1]
        assert tag == "svg", f"{fname} root element is not <svg>"
        vb = root.attrib.get("viewBox", "")
        assert len(vb.split()) == 4, f"{fname} missing valid 4-part viewBox attribute"

    readme = brand_dir / "README.md"
    assert readme.is_file(), "Missing frontend/public/brand/README.md"

    brand_mark_tsx = ROOT / "frontend" / "src" / "components" / "BrandMark.tsx"
    assert brand_mark_tsx.is_file(), "Missing frontend/src/components/BrandMark.tsx"
    bm_text = brand_mark_tsx.read_text(encoding="utf-8")
    assert "/brand/mark-${variant}.svg" in bm_text, "BrandMark.tsx must reference /brand/mark-${variant}.svg"
    assert "<svg" not in bm_text.lower(), "BrandMark.tsx must not inline raw <svg> paths"

    brand_mark_usages = 0
    inline_svg_files: List[str] = []
    for tsx in (ROOT / "frontend" / "src").rglob("*.tsx"):
        text = tsx.read_text(encoding="utf-8")
        if "BrandMark" in text and tsx != brand_mark_tsx:
            brand_mark_usages += 1
        if "<svg" in text.lower():
            inline_svg_files.append(str(tsx.relative_to(ROOT)))

    assert brand_mark_usages >= 2, f"Expected BrandMark to be used in UI pages, found {brand_mark_usages}"
    assert not inline_svg_files, f"Unexpected inline <svg> markup found in: {inline_svg_files}"

    index_html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert '/brand/favicon.svg' in index_html, "frontend/index.html must link /brand/favicon.svg"

    pdf_src = (ROOT / "src" / "api" / "pdf_export.py").read_text(encoding="utf-8")
    assert "BRAND_ASSETS_DIR" in pdf_src, "pdf_export.py must support BRAND_ASSETS_DIR"
    assert MIN_PDF_FONT_SIZE >= 8.0, f"MIN_PDF_FONT_SIZE must be >= 8.0, got {MIN_PDF_FONT_SIZE}"

    sub_8_sizes: List[str] = []
    for pat in (
        r"fontSize\s*=\s*([0-9]+(?:\.[0-9]+)?)",
        r"size=['\"]([0-9]+(?:\.[0-9]+)?)['\"]",
    ):
        for match in re.finditer(pat, pdf_src):
            val = float(match.group(1))
            if val < 8.0:
                sub_8_sizes.append(match.group(0))
    assert not sub_8_sizes, f"Sub-8pt font sizes found in pdf_export.py: {sub_8_sizes}"

    print(
        f"[PASS] 4. Swappable logo contract: 4 valid XML SVGs with viewBox + README.md; "
        f"BrandMark used in {brand_mark_usages} components; 0 inline logo SVGs; "
        f"pdf_export.py font floor = {MIN_PDF_FONT_SIZE:.1f}pt"
    )


def check_pdf_and_dynamic_logo_swap() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        state_path = tmp_path / "app_state.json"
        revs_dir = tmp_path / "revisions"
        prev_revs_env = os.environ.get("REVISIONS_DIR")
        os.environ["REVISIONS_DIR"] = str(revs_dir)
        try:
            manager = AppStateManager(root=ROOT, state_path=state_path)
            manager.uploads_dir = tmp_path / "uploads"

            scheduled = build_public_sessions_list(
                sessions=manager.state.get("sessions", []),
                assignments=manager.state.get("assignments", {}),
                pinned_ids=set((manager.state.get("pinned_assignments") or {}).keys()),
            )
            cohorts = sorted({c for s in scheduled for c in s.get("cohorts", [])})
            assert cohorts, "Loaded fixture has no scheduled cohorts"
            sample_cohort = cohorts[0]
            for cid in cohorts:
                types = {
                    str(s.get("session_type", "")).lower()
                    for s in scheduled
                    if cid in s.get("cohorts", [])
                }
                if any("lab" in t or "practical" in t for t in types) and any(
                    "lect" in t or "theory" in t for t in types
                ):
                    sample_cohort = cid
                    break
            print(f"    -> Dynamically sampled cohort for PDF checks: {sample_cohort}")

            pdf_original = render_single_timetable_pdf(
                state=manager.state,
                lens="cohort",
                entity_id=sample_cohort,
            )
            assert pdf_original.startswith(b"%PDF-"), "PDF missing %PDF- header"
            assert len(pdf_original) > 1500, f"PDF suspiciously small: {len(pdf_original)} bytes"
            mbox_match = re.search(rb"/MediaBox\s*\[\s*([0-9.\s]+)\]", pdf_original)
            assert mbox_match is not None, "PDF missing /MediaBox"
            mbox = [float(x) for x in mbox_match.group(1).split()]
            assert len(mbox) == 4, f"Unexpected /MediaBox values: {mbox}"
            width_pt, height_pt = mbox[2] - mbox[0], mbox[3] - mbox[1]
            assert 838.0 <= width_pt <= 846.0 and 592.0 <= height_pt <= 599.0, (
                f"Expected A4 landscape (~841.9 x 595.3 pt), got {width_pt:.1f} x {height_pt:.1f} pt"
            )

            alt_brand_dir = tmp_path / "alt_brand"
            alt_brand_dir.mkdir(parents=True, exist_ok=True)
            (alt_brand_dir / "mark-print.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
                '<rect x="4" y="4" width="56" height="56" fill="#000000"/>'
                '<rect x="16" y="16" width="32" height="32" fill="#FFFFFF"/>'
                "</svg>",
                encoding="utf-8",
            )
            prev_brand_env = os.environ.get("BRAND_ASSETS_DIR")
            os.environ["BRAND_ASSETS_DIR"] = str(alt_brand_dir)
            try:
                pdf_swapped = render_single_timetable_pdf(
                    state=manager.state,
                    lens="cohort",
                    entity_id=sample_cohort,
                )
            finally:
                if prev_brand_env is None:
                    os.environ.pop("BRAND_ASSETS_DIR", None)
                else:
                    os.environ["BRAND_ASSETS_DIR"] = prev_brand_env

            assert pdf_swapped.startswith(b"%PDF-"), "Swapped-logo PDF invalid"
            assert (
                pdf_swapped != pdf_original
            ), "Swapping BRAND_ASSETS_DIR/mark-print.svg did not change rendered PDF bytes"

            bad_brand_dir = tmp_path / "unsupported_brand"
            bad_brand_dir.mkdir(parents=True, exist_ok=True)
            (bad_brand_dir / "mark-print.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
                "<defs><filter id='blur'><feGaussianBlur stdDeviation='3'/></filter></defs>"
                '<circle cx="32" cy="32" r="24" filter="url(#blur)"/>'
                "</svg>",
                encoding="utf-8",
            )
            empty_brand_dir = tmp_path / "empty_brand"
            empty_brand_dir.mkdir(parents=True, exist_ok=True)

            pdf_logger = logging.getLogger("src.api.pdf_export")
            prev_level = pdf_logger.level
            pdf_logger.setLevel(logging.ERROR)
            try:
                mark_bad = load_brand_mark_flowable(size_pt=28.0, assets_dir=bad_brand_dir)
                mark_empty = load_brand_mark_flowable(size_pt=28.0, assets_dir=empty_brand_dir)
                assert mark_bad is not None and mark_empty is not None
                pdf_fallback = render_single_timetable_pdf(
                    state=manager.state,
                    lens="cohort",
                    entity_id=sample_cohort,
                    brand_assets_dir=bad_brand_dir,
                )
                pdf_mono = render_single_timetable_pdf(
                    state=manager.state,
                    lens="cohort",
                    entity_id=sample_cohort,
                    monochrome=True,
                )
            finally:
                pdf_logger.setLevel(prev_level)

            assert pdf_fallback.startswith(b"%PDF-"), "Fallback PDF export failed on unsupported SVG"
            assert pdf_mono.startswith(b"%PDF-"), "Monochrome PDF export failed"

            # 5b. Clean minimal clutter-regression & dense synthetic fixture checks
            pdf_src = (ROOT / "src" / "api" / "pdf_export.py").read_text(encoding="utf-8")
            assert "setDash(" not in pdf_src, "Dashed grid borders should not exist in clean minimal pdf_export.py"
            assert get_cell_visual_style("lecture").short_tag == "LEC"
            assert get_cell_visual_style("lab").short_tag == "LAB"
            assert get_cell_visual_style("tutorial").short_tag == "TUT"

            # Smart lecturer shortening & long-name truncation guard
            shortened = format_lecturer_line(
                ["Dr. Bartholomew Maximillian Christopher-Harrington"],
                "Helvetica",
                8.0,
                75.0,
            )
            assert shortened and len(shortened) < 30, f"Expected shortened lecturer name, got {shortened!r}"

            # Dense synthetic cohort fixture (lecture + lab + tutorial + pinned + merged + very long names)
            dense_sessions = [
                {
                    "sessionId": "SYN01",
                    "moduleCode": "CS-101",
                    "moduleName": "Algorithms",
                    "sessionType": "Lecture",
                    "durationPeriods": 2,
                    "targetCohorts": ["SYN-COHORT"],
                    "lecturers": ["Prof. Alexandra Victoria Montgomery-Fitzwilliam"],
                    "isEveningStream": False,
                },
                {
                    "sessionId": "SYN02",
                    "moduleCode": "CS-101",
                    "moduleName": "Algorithms",
                    "sessionType": "Lecture",
                    "durationPeriods": 2,
                    "targetCohorts": ["SYN-COHORT"],
                    "lecturers": ["Prof. Alexandra Victoria Montgomery-Fitzwilliam"],
                    "isEveningStream": False,
                },
                {
                    "sessionId": "SYN03",
                    "moduleCode": "CS-204",
                    "moduleName": "Systems Lab",
                    "sessionType": "Lab",
                    "durationPeriods": 2,
                    "targetCohorts": ["SYN-COHORT"],
                    "lecturers": ["Dr. Samuel Okafor", "Eng. Beatrice Njoroge"],
                    "isEveningStream": False,
                },
                {
                    "sessionId": "SYN04",
                    "moduleCode": "MA-112",
                    "moduleName": "Discrete Math",
                    "sessionType": "Tutorial",
                    "durationPeriods": 2,
                    "targetCohorts": ["SYN-COHORT"],
                    "lecturers": ["J. Mensah"],
                    "isEveningStream": False,
                },
                {
                    "sessionId": "SYN05",
                    "moduleCode": "SE-310",
                    "moduleName": "Design Studio",
                    "sessionType": "Workshop",
                    "durationPeriods": 2,
                    "targetCohorts": ["SYN-COHORT"],
                    "lecturers": ["C. Lindholm"],
                    "isEveningStream": False,
                },
            ]
            dense_assignments = {
                "SYN01": {
                    "day": "MONDAY",
                    "day_idx": 0,
                    "start_period": 1,
                    "venue_id": "V1",
                    "venue_name": "North Wing Engineering Auditorium Hall 402-B",
                },
                "SYN02": {
                    "day": "MONDAY",
                    "day_idx": 0,
                    "start_period": 3,
                    "venue_id": "V1",
                    "venue_name": "North Wing Engineering Auditorium Hall 402-B",
                },
                "SYN03": {
                    "day": "TUESDAY",
                    "day_idx": 1,
                    "start_period": 5,
                    "venue_id": "V2",
                    "venue_name": "Computing Lab B12",
                },
                "SYN04": {
                    "day": "WEDNESDAY",
                    "day_idx": 2,
                    "start_period": 7,
                    "venue_id": "V3",
                    "venue_name": "Seminar Room 204",
                },
                "SYN05": {
                    "day": "FRIDAY",
                    "day_idx": 4,
                    "start_period": 9,
                    "venue_id": "V4",
                    "venue_name": "Studio Annex 105",
                },
            }
            dense_state = {
                "branding": {
                    "institution_name": "Meridian Institute of Technology",
                    "semester_title": "Academic Year 2026/27 — Semester 1",
                },
                "schema": manager.state.get("schema", {}),
                "teaching_periods": manager.state.get("teaching_periods", []),
                "venues": [
                    {"venueId": "V1", "name": "North Wing Engineering Auditorium Hall 402-B", "category": "Lecture"},
                    {"venueId": "V2", "name": "Computing Lab B12", "category": "Lab"},
                    {"venueId": "V3", "name": "Seminar Room 204", "category": "Tutorial"},
                    {"venueId": "V4", "name": "Studio Annex 105", "category": "Workshop"},
                ],
                "sessions": dense_sessions,
                "assignments": dense_assignments,
                "pinned_assignments": {"SYN03": dense_assignments["SYN03"]},
                "active_timetable": {
                    "generated_at": "2026-12-27T12:00:00Z",
                    "revision_id": "rev_0007",
                },
            }
            pdf_dense = render_single_timetable_pdf(dense_state, "cohort", "SYN-COHORT")
            assert pdf_dense.startswith(b"%PDF-"), "Dense synthetic PDF failed"
            dense_pages = len(re.findall(rb"/Type\s*/Page\b", pdf_dense))
            assert dense_pages == 1, f"Expected single-page A4 sheet for dense cohort, got {dense_pages} pages"

            # Verify typical real cohort also stays single-page with zero overflow pages
            orig_pages = len(re.findall(rb"/Type\s*/Page\b", pdf_original))
            assert orig_pages == 1, f"Expected single-page A4 sheet for {sample_cohort}, got {orig_pages} pages"

            app = create_app(state_manager=manager)
            client = TestClient(app)

            pub_res = client.get(
                "/api/public/export/pdf",
                params={"lens": "cohort", "id": sample_cohort},
            )
            assert pub_res.status_code == 200, f"Public PDF export failed: {pub_res.status_code}"
            assert pub_res.content.startswith(b"%PDF-")

            unauth_rev = client.get(
                "/api/public/export/pdf",
                params={"lens": "cohort", "id": sample_cohort, "rev": "rev_0001"},
            )
            assert unauth_rev.status_code in (401, 403), (
                f"Expected 401/403 for unauthenticated ?rev= PDF preview, got {unauth_rev.status_code}"
            )

            token = create_access_token("admin")
            auth_rev = client.get(
                "/api/public/export/pdf",
                params={"lens": "cohort", "id": sample_cohort, "rev": "rev_0001"},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert auth_rev.status_code == 200 and auth_rev.content.startswith(b"%PDF-")
        finally:
            if prev_revs_env is None:
                os.environ.pop("REVISIONS_DIR", None)
            else:
                os.environ["REVISIONS_DIR"] = prev_revs_env

    print(
        f"[PASS] 5. ReportLab PDF v2: A4 landscape ({width_pt:.1f} x {height_pt:.1f} pt), "
        "dynamic BRAND_ASSETS_DIR logo swap verified, graceful unsupported-SVG/empty fallback verified, "
        "published_rev auth guard intact"
    )


def check_frontend_build() -> None:
    frontend_dir = ROOT / "frontend"
    node_modules = frontend_dir / "node_modules"
    if not node_modules.exists():
        print("[SKIP] 6. Frontend build skipped (frontend/node_modules not installed locally)")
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
    print("[PASS] 6. Frontend build: npx tsc --noEmit + npm run build succeeded with 0 errors")


def main() -> None:
    print("=== Sundial Engine — Sprint 5 (v2.1 Polish + Chat UI) Verification ===")
    check_wcag_contrast()
    check_v21_palette_header_and_radii()
    check_chat_replaces_json_editor()
    check_swappable_logo_contract()
    check_pdf_and_dynamic_logo_swap()
    check_frontend_build()
    print("=== ALL SPRINT 5 CHECKS PASSED ===")


if __name__ == "__main__":
    main()
