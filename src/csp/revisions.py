from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

ENGINE_VERSION = "4.6.0"

VALID_ACTIONS: Set[str] = {
    "init",
    "upload_csv",
    "update_settings",
    "pin_change",
    "solve",
    "chat_apply",
    "restore",
    "checkpoint",
}

_UNSET: Any = object()
_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: Dict[str, threading.RLock] = {}


class RevisionError(Exception):
    """Base exception for RevisionStore errors."""


class RevisionConflictError(RevisionError):
    """Raised when optimistic concurrency check (`expected_working_rev`) fails (HTTP 409)."""

    def __init__(self, expected: str, actual: Optional[str]) -> None:
        self.expected_working_rev = expected
        self.actual_working_rev = actual
        super().__init__(
            f"Revision conflict: expected working_rev='{expected}', but current working_rev is '{actual}'."
        )


class RevisionNotFoundError(RevisionError):
    """Raised when a requested rev_id does not exist (HTTP 404)."""


class RevisionValidationError(RevisionError):
    """Raised when a revision operation violates domain invariants (e.g. publishing with hard violations)."""


def _get_thread_lock(dir_key: str) -> threading.RLock:
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(dir_key)
        if lock is None:
            lock = threading.RLock()
            _PROCESS_LOCKS[dir_key] = lock
        return lock


def _sanitize_term_id(term_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(term_id or "").strip()).strip("._-")
    if not cleaned:
        raise RevisionValidationError("term_id must contain at least one alphanumeric character.")
    return cleaned


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _pretty_json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _extract_slot_tuple(entry: Any) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """Normalizes either a solver tuple `(day, start_p, vid)` or formatted assignment dict for diffing."""
    if isinstance(entry, dict):
        day = entry.get("day")
        sp = entry.get("start_period", entry.get("startPeriod"))
        vid = entry.get("venue_id", entry.get("venueId"))
        return (
            str(day) if day is not None else None,
            int(sp) if sp is not None else None,
            str(vid) if vid is not None else None,
        )
    if isinstance(entry, (list, tuple)) and len(entry) >= 3:
        return (
            str(entry[0]) if entry[0] is not None else None,
            int(entry[1]) if entry[1] is not None else None,
            str(entry[2]) if entry[2] is not None else None,
        )
    return (None, None, None)


def _extract_scorecard_metrics(
    scorecard: Optional[Dict[str, Any]],
    schedule: Optional[Dict[str, Any]],
    config: Optional[Dict[str, Any]],
    explicit_metrics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Extracts compact, stable numeric metrics from a revision's scorecard & schedule."""
    sc = scorecard if isinstance(scorecard, dict) else {}
    final_bd = sc.get("finalBreakdown") if isinstance(sc.get("finalBreakdown"), dict) else {}
    weighted_by_rule = (
        final_bd.get("weightedByRule") if isinstance(final_bd.get("weightedByRule"), dict) else {}
    )
    counts_by_rule = (
        final_bd.get("countsByRule") if isinstance(final_bd.get("countsByRule"), dict) else {}
    )
    er_sc = sc.get("entity_rules") if isinstance(sc.get("entity_rules"), dict) else {}

    total_penalty = sc.get("finalObjective", final_bd.get("totalObjective"))
    initial_penalty = sc.get("initialObjective")
    improvement_pct = sc.get("improvementPct")

    hard_violations: Optional[int] = None
    if isinstance(explicit_metrics, dict) and explicit_metrics.get("hard_violations") is not None:
        hard_violations = int(explicit_metrics["hard_violations"])
    elif sc.get("hard_violations") is not None:
        hard_violations = int(sc["hard_violations"])
    elif er_sc.get("hard_total_violations") is not None and not explicit_metrics:
        hard_violations = int(er_sc["hard_total_violations"])

    assigned_sessions = len(schedule) if isinstance(schedule, dict) else 0
    entity_rules_count = (
        len(config.get("entity_rules") or []) if isinstance(config, dict) else 0
    )

    metrics: Dict[str, Any] = {
        "assigned_sessions": assigned_sessions,
        "hard_violations": hard_violations if hard_violations is not None else 0,
        "total_penalty": round(float(total_penalty), 2) if total_penalty is not None else None,
        "initial_penalty": round(float(initial_penalty), 2) if initial_penalty is not None else None,
        "improvement_pct": round(float(improvement_pct), 2) if improvement_pct is not None else None,
        "saturday_theory": int(counts_by_rule.get("minimize_saturday_theory", 0)),
        "saturday_theory_penalty": round(float(weighted_by_rule.get("minimize_saturday_theory", 0.0)), 2),
        "cohort_idle_gaps": int(counts_by_rule.get("minimize_cohort_idle_gaps", 0)),
        "cohort_idle_gaps_penalty": round(float(weighted_by_rule.get("minimize_cohort_idle_gaps", 0.0)), 2),
        "entity_rules_count": entity_rules_count,
    }
    if isinstance(explicit_metrics, dict):
        for k, v in explicit_metrics.items():
            if v is not None:
                metrics[k] = v
    return metrics


def _migrate_config_dict(config: Dict[str, Any]) -> Dict[str, Any]:
    """Pure stdlib fallback + Sprint 3 migration compatibility when reading older config blobs."""
    migrated = deepcopy(config)
    raw_ver = migrated.get("schema_version")
    if not isinstance(raw_ver, str) or not raw_ver.strip() or raw_ver.strip().startswith("1."):
        migrated["schema_version"] = "2.0.0"
    if "entity_rules" not in migrated or migrated["entity_rules"] is None:
        migrated["entity_rules"] = []
    return migrated


class RevisionStore:
    """
    Append-only, content-addressed timetable revision store scoped per academic term.
    Pure Python stdlib only, using atomic temp-file + fsync + os.replace writes guarded
    by per-directory threading.RLock + POSIX fcntl.flock on `.lock`.
    """

    def __init__(
        self,
        base_dir: Optional[Path | str] = None,
        term_id: Optional[str] = None,
        engine_version: str = ENGINE_VERSION,
    ) -> None:
        env_base = os.environ.get("REVISIONS_DIR")
        resolved_base = (
            Path(base_dir)
            if base_dir is not None
            else (
                Path(env_base)
                if env_base
                else Path(__file__).resolve().parents[2] / "data" / "revisions"
            )
        )
        raw_term = term_id if term_id is not None else os.environ.get("DEFAULT_TERM_ID", "default")
        self.term_id: str = _sanitize_term_id(raw_term)
        self.engine_version: str = engine_version

        self.term_dir: Path = (resolved_base / self.term_id).resolve()
        self.blobs_dir: Path = self.term_dir / "blobs"
        self.revs_dir: Path = self.term_dir / "revs"
        self.refs_path: Path = self.term_dir / "refs.json"
        self.lock_path: Path = self.term_dir / ".lock"

        self._thread_lock: threading.RLock = _get_thread_lock(str(self.term_dir))
        self._ensure_layout()

    def _ensure_layout(self) -> None:
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.revs_dir.mkdir(parents=True, exist_ok=True)
        with self._locked():
            if not self.refs_path.exists():
                initial_refs = {
                    "term_id": self.term_id,
                    "working_rev": None,
                    "published_rev": None,
                    "tags": {},
                    "seq": 0,
                }
                _atomic_write_bytes(self.refs_path, _pretty_json_bytes(initial_refs))

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.term_dir.mkdir(parents=True, exist_ok=True)
        with self._thread_lock:
            with open(self.lock_path, "a+", encoding="utf-8") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _read_refs_unlocked(self) -> Dict[str, Any]:
        if not self.refs_path.exists():
            return {
                "term_id": self.term_id,
                "working_rev": None,
                "published_rev": None,
                "tags": {},
                "seq": 0,
            }
        with open(self.refs_path, "r", encoding="utf-8") as f:
            refs = json.load(f)
        refs.setdefault("term_id", self.term_id)
        refs.setdefault("working_rev", None)
        refs.setdefault("published_rev", None)
        refs.setdefault("tags", {})
        refs.setdefault("seq", 0)
        return refs

    def _write_refs_unlocked(self, refs: Dict[str, Any]) -> None:
        _atomic_write_bytes(self.refs_path, _pretty_json_bytes(refs))

    def _manifest_path(self, rev_id: str) -> Path:
        if not re.match(r"^rev_\d{4,}$", str(rev_id or "")):
            raise RevisionNotFoundError(f"Invalid revision id '{rev_id}'.")
        return self.revs_dir / f"{rev_id}.json"

    def _read_manifest_unlocked(self, rev_id: str) -> Dict[str, Any]:
        path = self._manifest_path(rev_id)
        if not path.exists():
            raise RevisionNotFoundError(f"Revision '{rev_id}' does not exist.")
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _write_json_blob_unlocked(self, obj: Any) -> str:
        raw = _canonical_json_bytes(obj)
        digest = _sha256_hex(raw)
        blob_path = self.blobs_dir / f"{digest}.json"
        if not blob_path.exists():
            _atomic_write_bytes(blob_path, raw)
        return digest

    def _write_raw_blob_unlocked(self, data: bytes, ext: str = "csv") -> str:
        clean_ext = ext.lstrip(".").lower() or "csv"
        digest = _sha256_hex(data)
        blob_path = self.blobs_dir / f"{digest}.{clean_ext}"
        if not blob_path.exists():
            _atomic_write_bytes(blob_path, data)
        return digest

    def _read_json_blob_unlocked(self, digest: Optional[str]) -> Any:
        if not digest:
            return None
        blob_path = self.blobs_dir / f"{digest}.json"
        if not blob_path.exists():
            return None
        with open(blob_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _read_raw_blob_unlocked(self, digest: Optional[str], ext: str = "csv") -> Optional[bytes]:
        if not digest:
            return None
        clean_ext = ext.lstrip(".").lower() or "csv"
        blob_path = self.blobs_dir / f"{digest}.{clean_ext}"
        if not blob_path.exists():
            return None
        return blob_path.read_bytes()

    def _tags_by_rev(self, refs: Dict[str, Any]) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for label, rid in sorted((refs.get("tags") or {}).items()):
            out.setdefault(rid, []).append(label)
        return out

    def _annotate_manifest(
        self,
        manifest: Dict[str, Any],
        refs: Dict[str, Any],
        tags_map: Optional[Dict[str, List[str]]] = None,
    ) -> Dict[str, Any]:
        annotated = deepcopy(manifest)
        rid = annotated["rev_id"]
        tmap = tags_map if tags_map is not None else self._tags_by_rev(refs)
        annotated["is_working"] = rid == refs.get("working_rev")
        annotated["is_published"] = rid == refs.get("published_rev")
        annotated["tags"] = list(tmap.get(rid, []))
        return annotated

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_refs(self) -> Dict[str, Any]:
        with self._locked():
            return deepcopy(self._read_refs_unlocked())

    def has_revisions(self) -> bool:
        with self._locked():
            refs = self._read_refs_unlocked()
            return refs.get("working_rev") is not None and int(refs.get("seq", 0)) > 0

    def commit(
        self,
        *,
        action: str,
        actor: str = "admin",
        summary: str = "",
        config: Any = _UNSET,
        pins: Any = _UNSET,
        schedule: Any = _UNSET,
        scorecard: Any = _UNSET,
        dataset_files: Optional[Dict[str, bytes]] = None,
        dataset_records: Optional[Dict[str, Any]] = None,
        metrics: Optional[Dict[str, Any]] = None,
        expected_working_rev: Optional[str] = None,
        restored_from: Optional[str] = None,
        solver_seed: Optional[int] = None,
        publish_if_valid: bool = False,
    ) -> Dict[str, Any]:
        """
        Appends a new immutable revision manifest and advances `working_rev`.
        Any omitted blob/dataset role inherits its SHA-256 pointer from `working_rev`.
        Raises `RevisionConflictError` if `expected_working_rev` does not match current HEAD.
        """
        if action not in VALID_ACTIONS:
            raise RevisionValidationError(
                f"Invalid revision action '{action}'. Valid actions: {sorted(VALID_ACTIONS)}."
            )

        with self._locked():
            refs = self._read_refs_unlocked()
            parent_rev = refs.get("working_rev")

            if expected_working_rev is not None and expected_working_rev != parent_rev:
                raise RevisionConflictError(expected_working_rev, parent_rev)

            parent_manifest = self._read_manifest_unlocked(parent_rev) if parent_rev else None
            parent_blobs = dict((parent_manifest or {}).get("blobs") or {})
            parent_datasets = dict((parent_manifest or {}).get("datasets") or {})
            parent_dataset_exts = dict((parent_manifest or {}).get("dataset_exts") or {})

            # Resolve blob pointers (inherit from parent unless explicitly supplied)
            blobs: Dict[str, Optional[str]] = {
                "config": parent_blobs.get("config"),
                "pins": parent_blobs.get("pins"),
                "schedule": parent_blobs.get("schedule"),
                "scorecard": parent_blobs.get("scorecard"),
            }

            resolved_config: Optional[Dict[str, Any]] = None
            if config is not _UNSET:
                if config is None:
                    blobs["config"] = None
                else:
                    resolved_config = _migrate_config_dict(config)
                    blobs["config"] = self._write_json_blob_unlocked(resolved_config)
            elif blobs["config"]:
                raw_cfg = self._read_json_blob_unlocked(blobs["config"])
                if isinstance(raw_cfg, dict):
                    resolved_config = _migrate_config_dict(raw_cfg)

            if pins is not _UNSET:
                blobs["pins"] = None if pins is None else self._write_json_blob_unlocked(pins)

            resolved_schedule: Optional[Dict[str, Any]] = None
            if schedule is not _UNSET:
                if schedule is None:
                    blobs["schedule"] = None
                else:
                    resolved_schedule = schedule
                    blobs["schedule"] = self._write_json_blob_unlocked(schedule)
            elif blobs["schedule"]:
                resolved_schedule = self._read_json_blob_unlocked(blobs["schedule"])

            resolved_scorecard: Optional[Dict[str, Any]] = None
            if scorecard is not _UNSET:
                if scorecard is None:
                    blobs["scorecard"] = None
                else:
                    resolved_scorecard = scorecard
                    blobs["scorecard"] = self._write_json_blob_unlocked(scorecard)
            elif blobs["scorecard"]:
                resolved_scorecard = self._read_json_blob_unlocked(blobs["scorecard"])

            # Resolve datasets (immutable CSV raw bytes and/or canonical JSON dataset snapshots)
            datasets = dict(parent_datasets)
            dataset_exts = dict(parent_dataset_exts)
            if dataset_files:
                for role, raw_bytes in dataset_files.items():
                    if raw_bytes is None:
                        datasets.pop(role, None)
                        dataset_exts.pop(role, None)
                        continue
                    ext = "csv"
                    if role.endswith(".json"):
                        role = role[:-5]
                        ext = "json"
                    elif role.endswith(".csv"):
                        role = role[:-4]
                        ext = "csv"
                    digest = self._write_raw_blob_unlocked(raw_bytes, ext=ext)
                    datasets[role] = digest
                    dataset_exts[role] = ext

            if dataset_records:
                for role, records_obj in dataset_records.items():
                    if records_obj is None:
                        datasets.pop(role, None)
                        dataset_exts.pop(role, None)
                        continue
                    digest = self._write_json_blob_unlocked(records_obj)
                    datasets[role] = digest
                    dataset_exts[role] = "json"

            # Compute compact metrics
            computed_metrics = _extract_scorecard_metrics(
                scorecard=resolved_scorecard,
                schedule=resolved_schedule,
                config=resolved_config,
                explicit_metrics=metrics,
            )

            schema_version = (
                str(resolved_config.get("schema_version", "2.0.0"))
                if isinstance(resolved_config, dict)
                else str((parent_manifest or {}).get("schema_version", "2.0.0"))
            )
            eff_seed = solver_seed
            if eff_seed is None and isinstance(resolved_config, dict):
                opt_seed = (resolved_config.get("optimizer") or {}).get("random_seed")
                if isinstance(opt_seed, int):
                    eff_seed = opt_seed

            next_seq = int(refs.get("seq", 0)) + 1
            rev_id = f"rev_{next_seq:04d}"
            timestamp = datetime.now(timezone.utc).isoformat()

            manifest: Dict[str, Any] = {
                "rev_id": rev_id,
                "seq": next_seq,
                "parent_rev_id": parent_rev,
                "restored_from": restored_from,
                "timestamp": timestamp,
                "action": action,
                "actor": actor or "admin",
                "summary": summary or action,
                "engine_version": self.engine_version,
                "schema_version": schema_version,
                "solver_seed": eff_seed,
                "blobs": blobs,
                "datasets": datasets,
                "dataset_exts": dataset_exts,
                "metrics": computed_metrics,
            }

            _atomic_write_bytes(self._manifest_path(rev_id), _pretty_json_bytes(manifest))
            refs["seq"] = next_seq
            refs["working_rev"] = rev_id

            if publish_if_valid:
                has_sched = bool(resolved_schedule) and len(resolved_schedule) > 0
                hv = int(computed_metrics.get("hard_violations") or 0)
                if has_sched and hv == 0:
                    refs["published_rev"] = rev_id

            self._write_refs_unlocked(refs)
            return self._annotate_manifest(manifest, refs)

    def restore(
        self,
        target_rev_id: str,
        *,
        actor: str = "admin",
        expected_working_rev: Optional[str] = None,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Append-only rollback: creates a new HEAD manifest carrying `target_rev_id`'s exact
        blob & dataset pointers (`restored_from=target_rev_id`, `action="restore"`).
        """
        with self._locked():
            refs = self._read_refs_unlocked()
            parent_rev = refs.get("working_rev")
            if expected_working_rev is not None and expected_working_rev != parent_rev:
                raise RevisionConflictError(expected_working_rev, parent_rev)

            target_manifest = self._read_manifest_unlocked(target_rev_id)
            next_seq = int(refs.get("seq", 0)) + 1
            rev_id = f"rev_{next_seq:04d}"
            timestamp = datetime.now(timezone.utc).isoformat()
            summary = f"Restored from {target_rev_id}" + (f": {note.strip()}" if note and note.strip() else "")

            new_manifest: Dict[str, Any] = {
                "rev_id": rev_id,
                "seq": next_seq,
                "parent_rev_id": parent_rev,
                "restored_from": target_rev_id,
                "timestamp": timestamp,
                "action": "restore",
                "actor": actor or "admin",
                "summary": summary,
                "engine_version": self.engine_version,
                "schema_version": target_manifest.get("schema_version", "2.0.0"),
                "solver_seed": target_manifest.get("solver_seed"),
                "blobs": deepcopy(target_manifest.get("blobs") or {}),
                "datasets": deepcopy(target_manifest.get("datasets") or {}),
                "dataset_exts": deepcopy(target_manifest.get("dataset_exts") or {}),
                "metrics": deepcopy(target_manifest.get("metrics") or {}),
            }

            _atomic_write_bytes(self._manifest_path(rev_id), _pretty_json_bytes(new_manifest))
            refs["seq"] = next_seq
            refs["working_rev"] = rev_id
            self._write_refs_unlocked(refs)
            return self._annotate_manifest(new_manifest, refs)

    def tag(self, rev_id: str, label: str) -> Dict[str, Any]:
        """Names a protected checkpoint in `refs.json['tags']`."""
        clean_label = str(label or "").strip()
        if not clean_label:
            raise RevisionValidationError("Checkpoint label must be a non-empty string.")
        if len(clean_label) > 80:
            raise RevisionValidationError("Checkpoint label must be <= 80 characters.")

        with self._locked():
            manifest = self._read_manifest_unlocked(rev_id)
            refs = self._read_refs_unlocked()
            refs.setdefault("tags", {})[clean_label] = rev_id
            self._write_refs_unlocked(refs)
            return self._annotate_manifest(manifest, refs)

    def publish(self, rev_id: str, *, allow_violations: bool = False) -> Dict[str, Any]:
        """
        Advances `published_rev` to `rev_id`.
        Raises `RevisionValidationError` if `hard_violations > 0` (unless `allow_violations=True`)
        or if the revision has no solved schedule.
        """
        with self._locked():
            manifest = self._read_manifest_unlocked(rev_id)
            blobs = manifest.get("blobs") or {}
            schedule = self._read_json_blob_unlocked(blobs.get("schedule"))
            scorecard = self._read_json_blob_unlocked(blobs.get("scorecard"))
            metrics = manifest.get("metrics") or {}

            if not allow_violations:
                if not schedule:
                    raise RevisionValidationError(
                        f"Cannot publish '{rev_id}': revision has no solved schedule."
                    )
                hv = metrics.get("hard_violations")
                if hv is None and isinstance(scorecard, dict):
                    hv = scorecard.get("hard_violations")
                    if hv is None and isinstance(scorecard.get("entity_rules"), dict):
                        hv = scorecard["entity_rules"].get("hard_total_violations", 0)
                if hv is not None and int(hv) > 0:
                    raise RevisionValidationError(
                        f"Cannot publish '{rev_id}': revision has {int(hv)} hard constraint violation(s)."
                    )

            refs = self._read_refs_unlocked()
            refs["published_rev"] = rev_id
            self._write_refs_unlocked(refs)
            return self._annotate_manifest(manifest, refs)

    def list_history(self, limit: int = 50) -> Dict[str, Any]:
        """Returns `{refs, revisions}` ordered newest-first up to `limit`."""
        eff_limit = max(1, int(limit))
        with self._locked():
            refs = self._read_refs_unlocked()
            tags_map = self._tags_by_rev(refs)
            manifests: List[Dict[str, Any]] = []
            for p in self.revs_dir.glob("rev_*.json"):
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        manifests.append(json.load(f))
                except Exception:
                    continue
            manifests.sort(key=lambda m: int(m.get("seq", 0)), reverse=True)
            items = [self._annotate_manifest(m, refs, tags_map) for m in manifests[:eff_limit]]
            return {
                "refs": deepcopy(refs),
                "revisions": items,
            }

    def get_revision(self, rev_id: str, include_payloads: bool = False) -> Dict[str, Any]:
        """Returns a single revision manifest, optionally hydrating its config/pins/schedule/scorecard blobs."""
        with self._locked():
            refs = self._read_refs_unlocked()
            manifest = self._read_manifest_unlocked(rev_id)
            out = self._annotate_manifest(manifest, refs)
            if include_payloads:
                blobs = manifest.get("blobs") or {}
                raw_cfg = self._read_json_blob_unlocked(blobs.get("config"))
                cfg = _migrate_config_dict(raw_cfg) if isinstance(raw_cfg, dict) else raw_cfg
                out["payloads"] = {
                    "config": cfg,
                    "pins": self._read_json_blob_unlocked(blobs.get("pins")),
                    "schedule": self._read_json_blob_unlocked(blobs.get("schedule")),
                    "scorecard": self._read_json_blob_unlocked(blobs.get("scorecard")),
                }
                # Also hydrate JSON dataset snapshots (e.g. sessions/venues/lecturers/cohorts) when stored as JSON
                ds_payloads: Dict[str, Any] = {}
                ds_exts = manifest.get("dataset_exts") or {}
                for role, digest in (manifest.get("datasets") or {}).items():
                    if ds_exts.get(role, "csv") == "json":
                        ds_payloads[role] = self._read_json_blob_unlocked(digest)
                if ds_payloads:
                    out["dataset_payloads"] = ds_payloads
            return out

    def get_dataset_blob_bytes(self, rev_id: str, role: str) -> Optional[bytes]:
        with self._locked():
            manifest = self._read_manifest_unlocked(rev_id)
            digest = (manifest.get("datasets") or {}).get(role)
            if not digest:
                return None
            ext = (manifest.get("dataset_exts") or {}).get(role, "csv")
            return self._read_raw_blob_unlocked(digest, ext=ext)

    def diff(self, from_rev: str, to_rev: str) -> Dict[str, Any]:
        """
        Computes a domain-semantic diff between `from_rev` and `to_rev`, using SHA-256
        blob equality for O(1) skips whenever a component is unchanged.
        """
        with self._locked():
            m_from = self._read_manifest_unlocked(from_rev)
            m_to = self._read_manifest_unlocked(to_rev)

            b_from = m_from.get("blobs") or {}
            b_to = m_to.get("blobs") or {}
            d_from = m_from.get("datasets") or {}
            d_to = m_to.get("datasets") or {}

            # 1. datasets_changed
            all_roles = sorted(set(d_from.keys()) | set(d_to.keys()))
            datasets_changed = [r for r in all_roles if d_from.get(r) != d_to.get(r)]

            # 2. config_diff
            schema_changed = (
                m_from.get("schema_version") != m_to.get("schema_version")
                or b_from.get("config") != b_to.get("config")
            )
            config_diff: Dict[str, Any] = {
                "global_soft_constraints": {},
                "entity_rules_added": [],
                "entity_rules_removed": [],
                "entity_rules_modified": [],
                "other_changes": [],
            }
            if b_from.get("config") != b_to.get("config"):
                cfg_a = _migrate_config_dict(self._read_json_blob_unlocked(b_from.get("config")) or {})
                cfg_b = _migrate_config_dict(self._read_json_blob_unlocked(b_to.get("config")) or {})

                sc_a = cfg_a.get("soft_constraints") or {}
                sc_b = cfg_b.get("soft_constraints") or {}
                for rname in sorted(set(sc_a.keys()) | set(sc_b.keys())):
                    if sc_a.get(rname) != sc_b.get(rname):
                        config_diff["global_soft_constraints"][rname] = {
                            "before": sc_a.get(rname),
                            "after": sc_b.get(rname),
                        }

                er_a = {r["id"]: r for r in (cfg_a.get("entity_rules") or []) if isinstance(r, dict) and "id" in r}
                er_b = {r["id"]: r for r in (cfg_b.get("entity_rules") or []) if isinstance(r, dict) and "id" in r}
                for rid in sorted(er_b.keys() - er_a.keys()):
                    config_diff["entity_rules_added"].append(er_b[rid])
                for rid in sorted(er_a.keys() - er_b.keys()):
                    config_diff["entity_rules_removed"].append(er_a[rid])
                for rid in sorted(er_a.keys() & er_b.keys()):
                    if er_a[rid] != er_b[rid]:
                        config_diff["entity_rules_modified"].append(
                            {"id": rid, "before": er_a[rid], "after": er_b[rid]}
                        )

                for top_k in sorted((set(cfg_a.keys()) | set(cfg_b.keys())) - {"soft_constraints", "entity_rules"}):
                    if cfg_a.get(top_k) != cfg_b.get(top_k):
                        config_diff["other_changes"].append(top_k)

            # 3. pin_diff
            pin_diff: Dict[str, Any] = {"added": {}, "removed": {}, "modified": {}}
            if b_from.get("pins") != b_to.get("pins"):
                pins_a = self._read_json_blob_unlocked(b_from.get("pins")) or {}
                pins_b = self._read_json_blob_unlocked(b_to.get("pins")) or {}
                for sid in sorted(set(pins_b.keys()) - set(pins_a.keys())):
                    pin_diff["added"][sid] = pins_b[sid]
                for sid in sorted(set(pins_a.keys()) - set(pins_b.keys())):
                    pin_diff["removed"][sid] = pins_a[sid]
                for sid in sorted(set(pins_a.keys()) & set(pins_b.keys())):
                    if pins_a[sid] != pins_b[sid]:
                        pin_diff["modified"][sid] = {"before": pins_a[sid], "after": pins_b[sid]}

            # 4. schedule_diff (capped at 200 moved entries)
            schedule_diff: Dict[str, Any] = {
                "moved_count": 0,
                "added": [],
                "removed": [],
                "moved": [],
                "truncated": False,
            }
            if b_from.get("schedule") != b_to.get("schedule"):
                sched_a = self._read_json_blob_unlocked(b_from.get("schedule")) or {}
                sched_b = self._read_json_blob_unlocked(b_to.get("schedule")) or {}
                keys_a = set(sched_a.keys())
                keys_b = set(sched_b.keys())
                schedule_diff["added"] = sorted(keys_b - keys_a)[:200]
                schedule_diff["removed"] = sorted(keys_a - keys_b)[:200]
                moved_all: List[Dict[str, Any]] = []
                for sid in sorted(keys_a & keys_b):
                    ta = _extract_slot_tuple(sched_a[sid])
                    tb = _extract_slot_tuple(sched_b[sid])
                    if ta != tb:
                        moved_all.append(
                            {
                                "session_id": sid,
                                "before": {"day": ta[0], "start_period": ta[1], "venue_id": ta[2]},
                                "after": {"day": tb[0], "start_period": tb[1], "venue_id": tb[2]},
                            }
                        )
                schedule_diff["moved_count"] = len(moved_all)
                schedule_diff["moved"] = moved_all[:200]
                schedule_diff["truncated"] = len(moved_all) > 200

            # 5. scorecard_delta
            met_a = m_from.get("metrics") or {}
            met_b = m_to.get("metrics") or {}
            scorecard_delta: Dict[str, Any] = {}
            for key in (
                "total_penalty",
                "saturday_theory",
                "saturday_theory_penalty",
                "cohort_idle_gaps",
                "cohort_idle_gaps_penalty",
                "hard_violations",
            ):
                va = met_a.get(key)
                vb = met_b.get(key)
                if va is not None or vb is not None:
                    fa = float(va) if va is not None else 0.0
                    fb = float(vb) if vb is not None else 0.0
                    scorecard_delta[key] = {
                        "before": va,
                        "after": vb,
                        "delta": round(fb - fa, 2),
                    }

            # Per-rule entity_rules scorecard comparison when present
            if b_from.get("scorecard") != b_to.get("scorecard") or b_to.get("scorecard"):
                sc_a_obj = self._read_json_blob_unlocked(b_from.get("scorecard")) or {}
                sc_b_obj = self._read_json_blob_unlocked(b_to.get("scorecard")) or {}
                er_a_list = ((sc_a_obj.get("entity_rules") or {}).get("soft") or []) if isinstance(sc_a_obj, dict) else []
                er_b_list = ((sc_b_obj.get("entity_rules") or {}).get("soft") or []) if isinstance(sc_b_obj, dict) else []
                er_a_map = {item["rule_id"]: item for item in er_a_list if isinstance(item, dict) and "rule_id" in item}
                er_b_map = {item["rule_id"]: item for item in er_b_list if isinstance(item, dict) and "rule_id" in item}
                er_deltas: Dict[str, Any] = {}
                for rid in sorted(set(er_a_map.keys()) | set(er_b_map.keys())):
                    pa = float((er_a_map.get(rid) or {}).get("after_penalty", 0.0))
                    pb = float((er_b_map.get(rid) or {}).get("after_penalty", 0.0))
                    va = int((er_a_map.get(rid) or {}).get("after_violations", 0))
                    vb = int((er_b_map.get(rid) or {}).get("after_violations", 0))
                    er_deltas[rid] = {
                        "before_penalty": round(pa, 2),
                        "after_penalty": round(pb, 2),
                        "delta_penalty": round(pb - pa, 2),
                        "before_violations": va,
                        "after_violations": vb,
                    }
                if er_deltas:
                    scorecard_delta["entity_rules"] = er_deltas

            return {
                "from_rev": from_rev,
                "to_rev": to_rev,
                "datasets_changed": datasets_changed,
                "config_diff": config_diff,
                "pin_diff": pin_diff,
                "schedule_diff": schedule_diff,
                "scorecard_delta": scorecard_delta,
                "schema_changed": schema_changed,
            }

    def prune_drafts(self, keep_recent: int = 40) -> Dict[str, Any]:
        """
        Retains `working_rev`, `published_rev`, all tagged checkpoints, and the `keep_recent`
        newest unstarred drafts. Removes older unreferenced manifests and garbage-collects
        any orphaned files in `blobs/`.
        """
        keep_n = max(0, int(keep_recent))
        with self._locked():
            refs = self._read_refs_unlocked()
            protected: Set[str] = set()
            if refs.get("working_rev"):
                protected.add(refs["working_rev"])
            if refs.get("published_rev"):
                protected.add(refs["published_rev"])
            for rid in (refs.get("tags") or {}).values():
                if rid:
                    protected.add(rid)

            all_manifests: List[Tuple[int, str, Path, Dict[str, Any]]] = []
            for p in self.revs_dir.glob("rev_*.json"):
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        m = json.load(f)
                    all_manifests.append((int(m.get("seq", 0)), m["rev_id"], p, m))
                except Exception:
                    continue

            all_manifests.sort(key=lambda item: item[0], reverse=True)

            unstarred_kept = 0
            kept_manifests: List[Dict[str, Any]] = []
            pruned_rev_ids: List[str] = []

            for _seq, rid, path, m in all_manifests:
                if rid in protected:
                    kept_manifests.append(m)
                elif unstarred_kept < keep_n:
                    kept_manifests.append(m)
                    unstarred_kept += 1
                else:
                    try:
                        path.unlink()
                        pruned_rev_ids.append(rid)
                    except OSError:
                        kept_manifests.append(m)

            # Collect all live blob filenames referenced by kept manifests
            referenced_blobs: Set[str] = set()
            for m in kept_manifests:
                for digest in (m.get("blobs") or {}).values():
                    if digest:
                        referenced_blobs.add(f"{digest}.json")
                ds_exts = m.get("dataset_exts") or {}
                for role, digest in (m.get("datasets") or {}).items():
                    if digest:
                        ext = ds_exts.get(role, "csv").lstrip(".").lower() or "csv"
                        referenced_blobs.add(f"{digest}.{ext}")

            pruned_blobs = 0
            for blob_file in self.blobs_dir.iterdir():
                if not blob_file.is_file() or blob_file.name.startswith("."):
                    continue
                if blob_file.name not in referenced_blobs:
                    try:
                        blob_file.unlink()
                        pruned_blobs += 1
                    except OSError:
                        pass

            return {
                "pruned_revisions": pruned_rev_ids,
                "pruned_blobs": pruned_blobs,
                "kept_revisions": len(kept_manifests),
            }
