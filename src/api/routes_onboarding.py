from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import Response

from src.api.auth import require_admin
from src.api.chunker import (
    chunk_weekly_periods,
    expand_allocation_to_sessions,
    get_period_duration_minutes,
    hours_to_weekly_periods,
    merge_duplicate_allocation_rows,
)
from src.api.state import AppStateManager

router = APIRouter(tags=["Data Onboarding & Validation"])

ALLOWED_ENTITIES = ("venues", "lecturers", "sessions", "cohorts")

CSV_TEMPLATES: Dict[str, Tuple[List[str], List[List[str]]]] = {
    "venues": (
        ["venue_id", "name", "capacity", "venue_type", "department_prefix", "tags", "zone"],
        [
            ["101", "Lecture Hall A1", "120", "Theory / Lecture Room", "GEN", "lecture", "Main"],
            ["102", "Computer Lab R42", "45", "Computer / Digital Lab", "CS", "computer-lab", "Main"],
        ],
    ),
    "lecturers": (
        ["lecturer_id", "name", "department"],
        [
            ["L001", "Dr. Amina K. Hassan", "Computer Science"],
            ["L002", "Eng. Joseph M. Mollel", "Civil Engineering"],
        ],
    ),
    "cohorts": (
        ["cohort_id", "name", "student_count", "home_zone"],
        [
            ["L5CS", "Level 5 Computer Science", "85", "Main"],
            ["L5IT", "Level 5 Information Technology", "75", "Main"],
        ],
    ),
    "sessions": (
        [
            "module_code",
            "module_name",
            "session_type",
            "hours_per_week",
            "cohorts",
            "lecturers",
            "is_evening_stream",
            "preferred_venue",
            "split_override",
            "required_tag",
        ],
        [
            [
                "CST 05102",
                "Computer Networks",
                "Theory",
                "3",
                "L5CS",
                "Dr. Juma",
                "false",
                "",
                "",
                "lecture",
            ],
            [
                "CST 05102",
                "Computer Networks",
                "Lab",
                "3",
                "L5CS",
                "Mr. Bakari",
                "false",
                "Comp R32/33 Lab",
                "",
                "computer-lab",
            ],
        ],
    ),
}

VENUE_TYPE_TO_CATEGORY: Dict[str, str] = {
    "theory": "Theory / Lecture Room",
    "lecture": "Theory / Lecture Room",
    "lecture room": "Theory / Lecture Room",
    "theory / lecture room": "Theory / Lecture Room",
    "computer lab": "Computer / Digital Lab",
    "digital lab": "Computer / Digital Lab",
    "computer / digital lab": "Computer / Digital Lab",
    "lab": "Engineering / Science Lab",
    "science lab": "Engineering / Science Lab",
    "engineering lab": "Engineering / Science Lab",
    "engineering / science lab": "Engineering / Science Lab",
    "workshop": "Workshop",
    "field": "Field / Site",
    "site": "Field / Site",
    "field / site": "Field / Site",
    "studio": "Studio",
}


def _get_manager(request: Request) -> AppStateManager:
    return request.app.state.manager


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    s = str(raw or "").strip().lower()
    return s in ("true", "1", "yes", "y")


def _split_semicolon(raw: Any) -> List[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [part.strip() for part in str(raw or "").split(";") if part.strip()]


def _normalize_venue_category(raw_type: str) -> str:
    cleaned = raw_type.strip()
    if not cleaned:
        return "Theory / Lecture Room"
    return VENUE_TYPE_TO_CATEGORY.get(cleaned.lower(), cleaned)


def _infer_required_category(
    session_type: str,
    raw_category: str = "",
    preferred_venue: str | None = None,
    venues: List[Dict[str, Any]] | None = None,
    module_code: str = "",
) -> str:
    if raw_category.strip():
        return _normalize_venue_category(raw_category)
    # If preferred_venue matches a known venue in the workspace, inherit its exact category
    if preferred_venue and venues:
        pv_str = str(preferred_venue).strip()
        pv_lower = pv_str.lower()
        for v in venues:
            if str(v.get("venueId", "")) == pv_str or str(v.get("name", "")).strip().lower() == pv_lower:
                v_cat = str(v.get("category", "")).strip()
                if v_cat:
                    return v_cat
    st = session_type.strip().lower()
    if st in ("theory", "lecture", "tutorial"):
        return "Theory / Lecture Room"
    if "comp" in st or "digital" in st:
        return "Computer / Digital Lab"
    if "workshop" in st:
        return "Workshop"
    if "studio" in st:
        return "Studio"
    if "field" in st or "site" in st:
        return "Field / Site"
    # Computing/IT module labs default to Computer / Digital Lab
    mc_upper = str(module_code or "").strip().upper()
    if any(mc_upper.startswith(p) for p in ("CS", "IT", "ICT", "SE", "IS")):
        return "Computer / Digital Lab"
    return "Engineering / Science Lab"


def _derive_default_venue_tags(venue_type: str, category: str) -> List[str]:
    """Derives fallback lowercase tags from venue_type/category when `tags` is blank."""
    raw = f"{venue_type} {category}".strip().lower()
    if any(k in raw for k in ("theory", "lecture", "hall", "general", "classroom")):
        return ["lecture"]
    if "workshop" in raw:
        return ["workshop"]
    if "lab" in raw:
        return ["lab"]
    cleaned = venue_type.strip().lower() or category.strip().lower()
    return [cleaned] if cleaned else ["lecture"]


def _parse_tags(raw: Any, venue_type: str, category: str) -> List[str]:
    if isinstance(raw, list):
        tokens = [str(x).strip().lower() for x in raw if str(x).strip()]
    else:
        tokens = [
            part.strip().lower()
            for part in str(raw or "").replace(",", ";").split(";")
            if part.strip()
        ]
    seen: List[str] = []
    for t in tokens:
        if t not in seen:
            seen.append(t)
    return seen if seen else _derive_default_venue_tags(venue_type, category)


def _derive_required_tag(
    session_type: str,
    raw_required_tag: Any,
    schema_config: Dict[str, Any] | None = None,
) -> str:
    explicit = str(raw_required_tag or "").strip().lower()
    if explicit:
        return explicit
    default_map = (
        (schema_config or {}).get("venue_rules", {}).get("default_tag_by_session_type", {})
    )
    st_lower = str(session_type or "Theory").strip().lower()
    if isinstance(default_map, dict):
        for k, v in default_map.items():
            if str(k).strip().lower() == st_lower and str(v).strip():
                return str(v).strip().lower()
    return st_lower or "lecture"


def _parse_venues_rows(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    normalized: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for idx, row in enumerate(rows, start=1):
        vid_raw = row.get("venue_id", row.get("venueId"))
        name = str(row.get("name", "")).strip()
        if vid_raw is None or str(vid_raw).strip() == "":
            raise ValueError(f"venues row {idx}: missing required field 'venue_id'.")
        if not name:
            raise ValueError(f"venues row {idx}: missing required field 'name'.")

        vid_str = str(vid_raw).strip()
        vid: int | str = int(vid_str) if vid_str.isdigit() else vid_str

        cap_raw = row.get("capacity")
        cap: int | None = None
        if cap_raw is not None and str(cap_raw).strip() != "":
            try:
                cap = int(float(str(cap_raw).strip()))
            except ValueError as exc:
                raise ValueError(
                    f"venues row {idx}: invalid capacity '{cap_raw}' (must be an integer)."
                ) from exc

        vtype = str(row.get("venue_type", row.get("category", "Theory / Lecture Room"))).strip()
        cat = _normalize_venue_category(vtype)
        dept_pref = str(row.get("department_prefix", row.get("departmentPrefix", ""))).strip().upper()
        tags = _parse_tags(row.get("tags"), vtype, cat)
        zone = str(row.get("zone", "") or "").strip()

        normalized.append(
            {
                "venueId": vid,
                "name": name,
                "rawName": name,
                "category": cat,
                "upstreamType": "Theory" if cat == "Theory / Lecture Room" else "Lab",
                "capacity": cap,
                "departmentPrefix": dept_pref,
                "tags": tags,
                "zone": zone,
                "location": str(row.get("location", "")).strip(),
            }
        )
    return normalized, warnings


def _parse_cohorts_rows(
    rows: List[Dict[str, Any]],
) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    cohorts_map: Dict[str, Dict[str, Any]] = {}
    warnings: List[str] = []
    for idx, row in enumerate(rows, start=1):
        cid = str(row.get("cohort_id", row.get("cohortId", "")) or "").strip()
        if not cid:
            raise ValueError(f"cohorts row {idx}: missing required field 'cohort_id'.")
        name = str(row.get("name", "") or "").strip() or cid
        sc_raw = row.get("student_count", row.get("studentCount"))
        student_count: int | None = None
        if sc_raw is not None and str(sc_raw).strip() != "":
            try:
                sc_val = int(float(str(sc_raw).strip()))
                if sc_val < 0:
                    raise ValueError("must be >= 0")
                student_count = sc_val if sc_val > 0 else None
            except ValueError as exc:
                raise ValueError(
                    f"cohorts row {idx}: invalid student_count '{sc_raw}' (must be a non-negative integer)."
                ) from exc
        home_zone = str(row.get("home_zone", row.get("homeZone", "")) or "").strip() or None
        cohorts_map[cid] = {
            "cohort_id": cid,
            "name": name,
            "student_count": student_count,
            "home_zone": home_zone,
        }
    return cohorts_map, warnings


def _parse_lecturers_rows(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    normalized: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for idx, row in enumerate(rows, start=1):
        lid = str(row.get("lecturer_id", row.get("lecturerId", ""))).strip()
        name = str(row.get("name", "")).strip()
        if not lid:
            raise ValueError(f"lecturers row {idx}: missing required field 'lecturer_id'.")
        if not name:
            raise ValueError(f"lecturers row {idx}: missing required field 'name'.")
        dept = str(row.get("department", "")).strip()
        normalized.append(
            {
                "lecturerId": lid,
                "name": name,
                "department": dept,
            }
        )
    return normalized, warnings


def _detect_sessions_mode(rows: List[Dict[str, Any]]) -> str:
    keys: set[str] = set()
    for r in rows[:5]:
        keys.update(r.keys())
    if "hours_per_week" in keys or "hoursPerWeek" in keys:
        return "allocations_hours"
    if "weekly_periods" in keys or "weeklyPeriods" in keys:
        return "allocations_periods"
    return "legacy_sessions"


def _parse_sessions_rows(
    rows: List[Dict[str, Any]],
    schema_config: Dict[str, Any] | None = None,
    venues: List[Dict[str, Any]] | None = None,
) -> Tuple[List[Dict[str, Any]], List[str], str, int]:
    mode = _detect_sessions_mode(rows)
    period_duration = get_period_duration_minutes(schema_config)
    normalized: List[Dict[str, Any]] = []
    warnings: List[str] = []

    if mode == "legacy_sessions":
        for idx, row in enumerate(rows, start=1):
            sid = str(row.get("session_id", row.get("sessionId", ""))).strip()
            mod_code = str(row.get("module_code", row.get("moduleCode", ""))).strip()
            if not sid:
                raise ValueError(f"sessions row {idx}: missing required field 'session_id'.")
            if not mod_code:
                raise ValueError(f"sessions row {idx}: missing required field 'module_code'.")

            dur_raw = row.get("duration_periods", row.get("durationPeriods"))
            if dur_raw is None or str(dur_raw).strip() == "":
                raise ValueError(f"sessions row {idx}: missing required field 'duration_periods'.")
            try:
                dur = int(str(dur_raw).strip())
                if dur < 1:
                    raise ValueError("must be >= 1")
            except ValueError as exc:
                raise ValueError(
                    f"sessions row {idx}: invalid duration_periods '{dur_raw}' (must be a positive integer)."
                ) from exc

            mod_name = str(row.get("module_name", row.get("moduleName", mod_code))).strip() or mod_code
            stype = str(row.get("session_type", row.get("sessionType", "Theory"))).strip() or "Theory"
            cohorts = _split_semicolon(row.get("cohorts", row.get("targetCohorts", [])))
            lecturers = _split_semicolon(row.get("lecturers", []))
            is_eve = _parse_bool(row.get("is_evening_stream", row.get("isEveningStream", False)))
            pref_venue = str(row.get("preferred_venue", row.get("preferredVenue", ""))).strip() or None
            req_cat = _infer_required_category(
                stype,
                str(row.get("required_venue_category", row.get("requiredVenueCategory", ""))),
                preferred_venue=pref_venue,
                venues=venues,
                module_code=mod_code,
            )
            req_tag = _derive_required_tag(
                stype,
                row.get("required_tag", row.get("requiredTag")),
                schema_config=schema_config,
            )

            if not cohorts:
                warnings.append(f"Session '{sid}' (row {idx}) has no cohorts assigned.")
            if not lecturers:
                warnings.append(f"Session '{sid}' (row {idx}) has no lecturers assigned.")

            normalized.append(
                {
                    "sessionId": sid,
                    "moduleCode": mod_code,
                    "moduleCodes": [mod_code],
                    "moduleName": mod_name,
                    "sessionType": stype,
                    "requiredVenueCategory": req_cat,
                    "requiredTag": req_tag,
                    "durationPeriods": dur,
                    "targetCohorts": cohorts,
                    "cohortRaw": " + ".join(cohorts),
                    "cohortLevel": str(row.get("cohortLevel", "")),
                    "lecturers": lecturers,
                    "isEveningStream": is_eve,
                    "preferredVenue": pref_venue,
                    "groundTruth": row.get("groundTruth")
                    or {
                        "scheduledDay": "MONDAY",
                        "startPeriod": 1,
                        "endPeriod": dur,
                        "venueId": None,
                        "venueName": pref_venue or "",
                    },
                }
            )
        return normalized, warnings, mode, period_duration

    # Course Allocations mode: merge duplicate un-overridden rows first to prevent 1-period fragments
    try:
        deduped_rows = merge_duplicate_allocation_rows(rows, mode)
    except ValueError:
        deduped_rows = rows

    for idx, row in enumerate(deduped_rows, start=1):
        mod_code = str(row.get("module_code", row.get("moduleCode", ""))).strip()
        if not mod_code:
            raise ValueError(f"sessions row {idx}: missing required field 'module_code'.")

        base_id = (
            str(row.get("session_id", row.get("sessionId", ""))).strip()
            or f"ALLOC_{idx:03d}"
        )
        mod_name = str(row.get("module_name", row.get("moduleName", mod_code))).strip() or mod_code
        stype = str(row.get("session_type", row.get("sessionType", "Theory"))).strip() or "Theory"
        cohorts = _split_semicolon(row.get("cohorts", row.get("targetCohorts", [])))
        lecturers = _split_semicolon(row.get("lecturers", []))
        is_eve = _parse_bool(row.get("is_evening_stream", row.get("isEveningStream", False)))
        pref_venue = str(row.get("preferred_venue", row.get("preferredVenue", ""))).strip() or None
        split_override = row.get("split_override", row.get("splitOverride"))
        req_cat = _infer_required_category(
            stype,
            str(row.get("required_venue_category", row.get("requiredVenueCategory", ""))),
            preferred_venue=pref_venue,
            venues=venues,
            module_code=mod_code,
        )
        req_tag = _derive_required_tag(
            stype,
            row.get("required_tag", row.get("requiredTag")),
            schema_config=schema_config,
        )

        if mode == "allocations_hours":
            hrs_raw = row.get("hours_per_week", row.get("hoursPerWeek"))
            if hrs_raw is None or str(hrs_raw).strip() == "":
                raise ValueError(f"Row {idx} ({mod_code}): missing required field 'hours_per_week'.")
            try:
                hrs_val = float(str(hrs_raw).strip())
            except ValueError as exc:
                raise ValueError(
                    f"Row {idx} ({mod_code}): invalid hours_per_week '{hrs_raw}' (must be a positive number)."
                ) from exc
            weekly_periods, round_warn = hours_to_weekly_periods(
                hrs_val,
                period_duration,
                row_num=idx,
                module_code=mod_code,
            )
            if round_warn:
                warnings.append(round_warn)
        else:
            wp_raw = row.get("weekly_periods", row.get("weeklyPeriods"))
            if wp_raw is None or str(wp_raw).strip() == "":
                raise ValueError(f"Row {idx} ({mod_code}): missing required field 'weekly_periods'.")
            try:
                weekly_periods = int(str(wp_raw).strip())
                if weekly_periods < 1:
                    raise ValueError("must be >= 1")
            except ValueError as exc:
                raise ValueError(
                    f"Row {idx} ({mod_code}): invalid weekly_periods '{wp_raw}' (must be a positive integer)."
                ) from exc

        chunking_cfg = (
            schema_config.get("session_chunking")
            if isinstance(schema_config, dict)
            else None
        )
        chunks = chunk_weekly_periods(
            weekly_periods=weekly_periods,
            session_type=stype,
            split_override=str(split_override) if split_override is not None else None,
            row_label=f"Row {idx} ({mod_code})",
            chunking_config=chunking_cfg,
        )

        if not cohorts:
            warnings.append(f"Row {idx} ({mod_code}) has no cohorts assigned.")
        if not lecturers:
            warnings.append(f"Row {idx} ({mod_code}) has no lecturers assigned.")

        normalized.extend(
            expand_allocation_to_sessions(
                base_id=base_id,
                chunks=chunks,
                module_code=mod_code,
                module_name=mod_name,
                session_type=stype,
                required_venue_category=req_cat,
                cohorts=cohorts,
                lecturers=lecturers,
                is_evening_stream=is_eve,
                preferred_venue=pref_venue,
                cohort_level=str(row.get("cohortLevel", "")),
                required_tag=req_tag,
            )
        )

    return normalized, warnings, mode, period_duration


def _read_uploaded_records(entity: str, filename: str, raw_bytes: bytes) -> List[Dict[str, Any]]:
    ext = Path(filename).suffix.lower()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"File '{filename}' is not valid UTF-8 text: {exc}") from exc

    if ext == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed JSON in '{filename}': {exc}") from exc
        if isinstance(data, dict) and entity in data and isinstance(data[entity], list):
            records = data[entity]
        elif isinstance(data, list):
            records = data
        else:
            raise ValueError(
                f"JSON upload for '{entity}' must be a JSON array or an object containing a '{entity}' array."
            )
        if not records:
            raise ValueError(f"Uploaded JSON for '{entity}' contains 0 records.")
        if not all(isinstance(r, dict) for r in records):
            raise ValueError(f"Every item in '{entity}' JSON array must be an object.")
        return records

    if ext == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ValueError(f"CSV file '{filename}' is missing a header row.")
        headers = {h.strip() for h in reader.fieldnames if h}
        if entity == "sessions":
            base_required = {"module_code", "session_type", "cohorts", "lecturers"}
            has_sizing_col = bool(
                headers & {"hours_per_week", "weekly_periods", "duration_periods"}
            )
            missing = sorted(base_required - headers)
            if not has_sizing_col:
                missing.append("hours_per_week (or weekly_periods / duration_periods)")
            if "duration_periods" in headers and "hours_per_week" not in headers and "weekly_periods" not in headers:
                if "session_id" not in headers:
                    missing.append("session_id")
            if missing:
                raise ValueError(
                    f"CSV file '{filename}' is missing required column(s) for 'sessions': {missing}. "
                    f"Found columns: {sorted(headers)}."
                )
        else:
            required_cols = set(CSV_TEMPLATES[entity][0])
            # Allow optional columns to be omitted
            optional_cols = {
                "preferred_venue",
                "department_prefix",
                "department",
                "module_name",
                "tags",
                "zone",
                "name",
                "student_count",
                "home_zone",
            }
            if entity == "venues":
                optional_cols.discard("name")
            if entity == "lecturers":
                optional_cols.discard("name")
            missing = sorted((required_cols - optional_cols) - headers)
            if missing:
                raise ValueError(
                    f"CSV file '{filename}' is missing required column(s) for '{entity}': {missing}. "
                    f"Found columns: {sorted(headers)}."
                )
        records = [
            {k.strip(): v for k, v in row.items() if k is not None}
            for row in reader
            if any(str(v or "").strip() for v in row.values())
        ]
        if not records:
            raise ValueError(f"CSV file '{filename}' contains header only and 0 data rows.")
        return records

    raise ValueError(
        f"Unsupported file extension '{ext or '(none)'}'. Please upload a .csv or .json file."
    )


@router.get("/api/onboarding/status")
def get_onboarding_status(
    request: Request,
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    sources = dict(manager.state.get("onboarding_sources", {}))
    if "cohorts" not in sources:
        sources["cohorts"] = {
            "filename": None,
            "row_count": len(manager.state.get("cohorts") or {}),
            "updated_at": None,
            "source": "optional_empty",
            "optional": True,
        }
    else:
        sources["cohorts"] = {**sources["cohorts"], "optional": True}
    return {
        "dataset_mode": manager.state.get("dataset_mode", "1233_clean"),
        "entities": sources,
    }


@router.get("/api/onboarding/templates/{entity}")
def download_onboarding_template(
    entity: str,
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Response:
    if entity not in CSV_TEMPLATES:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown entity '{entity}'. Valid entities: {list(ALLOWED_ENTITIES)}.",
        )

    headers, sample_rows = CSV_TEMPLATES[entity]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in sample_rows:
        writer.writerow(row)

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{entity}_template.csv"'
        },
    )


def _auto_tag_before_upload(manager: AppStateManager) -> Optional[str]:
    """Auto-tags the current working_rev as `pre-upload-<UTC timestamp>` before committing a CSV upload."""
    refs = manager.revisions.get_refs()
    prior_rev = refs.get("working_rev")
    if not prior_rev:
        return None
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    label = f"pre-upload-{ts}"
    existing_tags = refs.get("tags") or {}
    if label in existing_tags:
        suffix = 2
        while f"{label}-{suffix}" in existing_tags:
            suffix += 1
        label = f"{label}-{suffix}"
    manager.revisions.tag(prior_rev, label)
    return label


@router.post("/api/onboarding/upload/{entity}")
async def upload_onboarding_entity(
    entity: str,
    request: Request,
    file: UploadFile = File(...),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    if entity not in ALLOWED_ENTITIES:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown entity '{entity}'. Valid entities: {list(ALLOWED_ENTITIES)}.",
        )

    manager = _get_manager(request)
    filename = file.filename or f"{entity}.csv"
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Uploaded file '{filename}' is empty.",
        )

    try:
        raw_records = _read_uploaded_records(entity, filename, raw_bytes)
        if entity == "cohorts":
            cohorts_map, warnings = _parse_cohorts_rows(raw_records)
            manager.uploads_dir.mkdir(parents=True, exist_ok=True)
            out_file = manager.uploads_dir / "cohorts.json"
            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(cohorts_map, f, indent=2)
                f.write("\n")
            manager.update_cohorts_data(cohorts_map=cohorts_map, filename=filename)
            _auto_tag_before_upload(manager)
            ext = Path(filename).suffix.lower()
            ds_key = f"cohorts{ext}" if ext in (".csv", ".json") else "cohorts.csv"
            manager.commit_revision(
                action="upload_csv",
                actor=str(_admin.get("sub", "admin")),
                summary=f"Uploaded cohorts dataset ({filename}, {len(cohorts_map)} row(s))",
                dataset_files={ds_key: raw_bytes},
            )
            return {
                "entity": "cohorts",
                "rows_loaded": len(cohorts_map),
                "warnings": warnings,
            }
        if entity == "venues":
            normalized, warnings = _parse_venues_rows(raw_records)
            session_mode = None
            period_duration = None
        elif entity == "lecturers":
            normalized, warnings = _parse_lecturers_rows(raw_records)
            session_mode = None
            period_duration = None
        else:
            normalized, warnings, session_mode, period_duration = _parse_sessions_rows(
                raw_records,
                schema_config=manager.state.get("schema"),
                venues=manager.state.get("venues", []),
            )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    # Save normalized JSON to data/uploads/{entity}.json
    manager.uploads_dir.mkdir(parents=True, exist_ok=True)
    out_file = manager.uploads_dir / f"{entity}.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(normalized, f, indent=2)
        f.write("\n")

    extra_meta: Dict[str, Any] | None = None
    if entity == "sessions":
        extra_meta = {
            "mode": session_mode,
            "period_duration_minutes": period_duration,
        }
        if session_mode != "legacy_sessions":
            extra_meta["input_rows"] = len(raw_records)

    manager.update_entity_data(
        entity=entity,
        rows=normalized,
        filename=filename,
        extra_meta=extra_meta,
    )
    _auto_tag_before_upload(manager)
    ext = Path(filename).suffix.lower()
    ds_key = f"{entity}{ext}" if ext in (".csv", ".json") else f"{entity}.csv"
    manager.commit_revision(
        action="upload_csv",
        actor=str(_admin.get("sub", "admin")),
        summary=f"Uploaded {entity} dataset ({filename}, {len(normalized)} row(s))",
        dataset_files={ds_key: raw_bytes},
    )

    if entity == "sessions":
        return {
            "entity": "sessions",
            "mode": session_mode,
            "input_rows": len(raw_records),
            "rows_loaded": len(normalized),
            "period_duration_minutes": period_duration,
            "warnings": warnings,
        }

    return {
        "entity": entity,
        "rows_loaded": len(normalized),
        "warnings": warnings,
    }


@router.delete("/api/onboarding/cohorts")
def clear_onboarding_cohorts(
    request: Request,
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    manager.clear_cohorts_data()
    return {"status": "cleared", "entity": "cohorts", "rows_loaded": 0}


@router.post("/api/onboarding/validate")
def validate_onboarding_data(
    request: Request,
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    manager = _get_manager(request)
    return manager.validate_active_dataset()
