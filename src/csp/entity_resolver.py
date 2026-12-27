from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Set, Tuple

ResolutionStatus = Literal[
    "resolved",
    "ambiguous",
    "not_found",
    "missing_tag_metadata",
]

HONORIFIC_TOKENS: Set[str] = {
    "dr",
    "prof",
    "professor",
    "eng",
    "engr",
    "mr",
    "mrs",
    "ms",
    "miss",
    "madam",
    "sir",
    "rev",
    "sr",
    "jr",
}

# Editable synonym dictionary mapping normalized facility/accessibility phrases to canonical candidate tags.
VENUE_TAG_SYNONYMS: Dict[str, List[str]] = {
    "wheelchair": ["wheelchair_accessible", "ground_floor", "step_free", "elevator_access"],
    "wheelchair accessible": ["wheelchair_accessible", "ground_floor", "step_free", "elevator_access"],
    "wheelchair access": ["wheelchair_accessible", "ground_floor", "step_free", "elevator_access"],
    "accessible": ["wheelchair_accessible", "ground_floor", "step_free"],
    "disability access": ["wheelchair_accessible", "ground_floor", "step_free"],
    "ada": ["wheelchair_accessible", "step_free"],
    "ground floor": ["ground_floor", "step_free", "wheelchair_accessible"],
    "ground level": ["ground_floor", "step_free"],
    "first floor": ["ground_floor"],
    "downstairs": ["ground_floor"],
    "step free": ["step_free", "ground_floor", "wheelchair_accessible"],
    "no stairs": ["step_free", "ground_floor", "wheelchair_accessible"],
    "without stairs": ["step_free", "ground_floor", "wheelchair_accessible"],
    "ramp": ["ramp_access", "wheelchair_accessible", "step_free"],
    "ramp access": ["ramp_access", "wheelchair_accessible", "step_free"],
    "elevator": ["elevator_access", "wheelchair_accessible"],
    "elevator access": ["elevator_access", "wheelchair_accessible"],
    "lift": ["elevator_access", "wheelchair_accessible"],
    "lift access": ["elevator_access", "wheelchair_accessible"],
    "ac": ["ac", "air_conditioned"],
    "a/c": ["ac", "air_conditioned"],
    "air conditioned": ["ac", "air_conditioned"],
    "air conditioning": ["ac", "air_conditioned"],
    "aircon": ["ac", "air_conditioned"],
    "computer lab": ["computer-lab", "computer_lab", "lab"],
    "comp lab": ["computer-lab", "computer_lab", "lab"],
    "digital lab": ["computer-lab", "computer_lab", "lab"],
    "ict lab": ["computer-lab", "computer_lab", "lab"],
    "pc lab": ["computer-lab", "computer_lab", "lab"],
    "lab": ["lab", "engineering-lab", "science-lab", "computer-lab"],
    "laboratory": ["lab", "engineering-lab", "science-lab", "computer-lab"],
    "science lab": ["science-lab", "lab"],
    "engineering lab": ["engineering-lab", "lab"],
    "lecture": ["lecture", "theory"],
    "lecture room": ["lecture", "theory"],
    "lecture hall": ["lecture", "theory"],
    "classroom": ["lecture", "theory"],
    "theory": ["lecture", "theory"],
    "tutorial": ["lecture", "tutorial"],
    "workshop": ["workshop"],
    "studio": ["studio"],
    "field": ["field"],
    "site": ["field"],
    "projector": ["projector", "av_equipped"],
    "smart board": ["smart_board", "projector", "av_equipped"],
}


@dataclass
class ResolutionResult:
    """Structured resolution outcome for local deterministic entity and tag lookups."""

    status: ResolutionStatus
    entity_type: str
    query: str
    canonical_id: Optional[str] = None
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    matched_on: Optional[str] = None
    confidence: float = 0.0
    message: str = ""
    suggested_tags: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "entity_type": self.entity_type,
            "query": self.query,
            "canonical_id": self.canonical_id,
            "candidates": list(self.candidates),
            "matched_on": self.matched_on,
            "confidence": round(float(self.confidence), 4),
            "message": self.message,
            "suggested_tags": list(self.suggested_tags),
        }


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _normalize_alnum_tokens(text: str) -> List[str]:
    cleaned = re.sub(r"[^a-z0-9]+", " ", text.strip().lower())
    return [tok for tok in cleaned.split() if tok]


def _normalize_compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.strip().lower())


def _normalize_tag_phrase(text: str) -> str:
    return re.sub(r"[\s_\-]+", " ", text.strip().lower()).strip()


def _extract_venue_tags(venue: Dict[str, Any]) -> List[str]:
    raw = venue.get("tags")
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(t).strip().lower() for t in raw if str(t).strip()]
    return [t.strip().lower() for t in str(raw).replace(",", ";").split(";") if t.strip()]


def _strip_honorifics(tokens: List[str]) -> List[str]:
    filtered = [t for t in tokens if t not in HONORIFIC_TOKENS]
    return filtered if filtered else tokens


def _seq_ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


class EntityResolver:
    """
    Pure-Python (stdlib-only) deterministic entity and semantic tag resolver.
    Initialized dynamically from loaded dataset records without hardcoded institution data.
    """

    FUZZY_LECTURER_THRESHOLD: float = 0.80
    FUZZY_COHORT_THRESHOLD: float = 0.84
    FUZZY_VENUE_THRESHOLD: float = 0.80
    FUZZY_ZONE_THRESHOLD: float = 0.80
    FUZZY_SESSION_THRESHOLD: float = 0.84
    FUZZY_TAG_THRESHOLD: float = 0.82
    AMBIGUITY_MARGIN: float = 0.06

    def __init__(
        self,
        sessions: Optional[Sequence[Dict[str, Any]]] = None,
        venues: Optional[Sequence[Dict[str, Any]]] = None,
        lecturers: Optional[Sequence[Any]] = None,
        cohorts: Optional[Any] = None,
        tag_synonyms: Optional[Dict[str, List[str]]] = None,
    ) -> None:
        self.sessions: List[Dict[str, Any]] = list(sessions or [])
        self.venues: List[Dict[str, Any]] = list(venues or [])
        self.tag_synonyms: Dict[str, List[str]] = {
            _normalize_tag_phrase(k): [t.strip().lower() for t in v if t.strip()]
            for k, v in (tag_synonyms if tag_synonyms is not None else VENUE_TAG_SYNONYMS).items()
        }
        # Also map canonical tag values themselves (normalized phrase -> [canonical_tag])
        self._known_tag_concepts: Dict[str, List[str]] = dict(self.tag_synonyms)
        for cand_list in self.tag_synonyms.values():
            for tag_val in cand_list:
                phrase = _normalize_tag_phrase(tag_val)
                if phrase not in self._known_tag_concepts:
                    self._known_tag_concepts[phrase] = [tag_val]
                elif tag_val not in self._known_tag_concepts[phrase]:
                    self._known_tag_concepts[phrase].insert(0, tag_val)

        self._index_lecturers(lecturers)
        self._index_cohorts(cohorts)
        self._index_venues_and_zones_and_tags()
        self._index_sessions()

    @classmethod
    def from_dataset(
        cls,
        sessions: Optional[Sequence[Dict[str, Any]]] = None,
        venues: Optional[Sequence[Dict[str, Any]]] = None,
        lecturers: Optional[Sequence[Any]] = None,
        cohorts: Optional[Any] = None,
        tag_synonyms: Optional[Dict[str, List[str]]] = None,
    ) -> "EntityResolver":
        return cls(
            sessions=sessions,
            venues=venues,
            lecturers=lecturers,
            cohorts=cohorts,
            tag_synonyms=tag_synonyms,
        )

    # ------------------------------------------------------------------
    # Indexing helpers
    # ------------------------------------------------------------------

    def _index_lecturers(self, lecturers: Optional[Sequence[Any]]) -> None:
        by_canonical_lower: Dict[str, Dict[str, Any]] = {}

        def _add_lecturer(name: str, lecturer_id: Optional[str] = None) -> None:
            clean = _normalize_whitespace(name)
            if not clean:
                return
            key = clean.lower()
            if key not in by_canonical_lower:
                tokens = _strip_honorifics(_normalize_alnum_tokens(clean))
                surname = tokens[-1] if tokens else ""
                by_canonical_lower[key] = {
                    "canonical_id": clean,
                    "display_name": clean,
                    "lecturer_ids": set(),
                    "tokens": tokens,
                    "norm_full": " ".join(tokens),
                    "surname": surname,
                }
            if lecturer_id:
                by_canonical_lower[key]["lecturer_ids"].add(str(lecturer_id).strip().lower())

        for item in lecturers or []:
            if isinstance(item, str):
                _add_lecturer(item)
            elif isinstance(item, dict):
                name = str(item.get("name", "") or "").strip()
                lid = item.get("lecturerId", item.get("lecturer_id"))
                if name:
                    _add_lecturer(name, str(lid) if lid is not None else None)

        for s in self.sessions:
            for lec in s.get("lecturers") or []:
                if isinstance(lec, str) and lec.strip():
                    _add_lecturer(lec)

        self._lecturers: List[Dict[str, Any]] = sorted(
            by_canonical_lower.values(), key=lambda x: x["canonical_id"].lower()
        )

    def _index_cohorts(self, cohorts: Optional[Any]) -> None:
        by_lower: Dict[str, Dict[str, Any]] = {}

        def _add_cohort(cid: str, display_name: Optional[str] = None) -> None:
            clean = str(cid or "").strip()
            if not clean:
                return
            key = clean.lower()
            if key not in by_lower:
                by_lower[key] = {
                    "canonical_id": clean,
                    "display_name": (display_name or clean).strip(),
                    "compact": _normalize_compact(clean),
                    "spaced": " ".join(_normalize_alnum_tokens(clean)),
                }

        if isinstance(cohorts, dict):
            for cid, meta in cohorts.items():
                dname = meta.get("name") if isinstance(meta, dict) else None
                _add_cohort(str(cid), str(dname) if dname else None)
        elif isinstance(cohorts, (list, tuple, set)):
            for item in cohorts:
                if isinstance(item, str):
                    _add_cohort(item)
                elif isinstance(item, dict):
                    cid = item.get("cohort_id", item.get("cohortId", item.get("id", "")))
                    _add_cohort(str(cid), item.get("name"))

        for s in self.sessions:
            for coh in s.get("targetCohorts") or []:
                if isinstance(coh, str) and coh.strip():
                    _add_cohort(coh)

        self._cohorts: List[Dict[str, Any]] = sorted(
            by_lower.values(), key=lambda x: x["canonical_id"].lower()
        )

    def _index_venues_and_zones_and_tags(self) -> None:
        self._venues_idx: List[Dict[str, Any]] = []
        zones_by_lower: Dict[str, str] = {}
        tags_set: Set[str] = set()

        for v in self.venues:
            vid = v.get("venueId", v.get("venue_id"))
            if vid is None:
                continue
            vid_str = str(vid).strip()
            name = _normalize_whitespace(str(v.get("name", "") or vid_str))
            zone = _normalize_whitespace(str(v.get("zone", "") or ""))
            v_tags = _extract_venue_tags(v)
            if zone and zone.lower() not in zones_by_lower:
                zones_by_lower[zone.lower()] = zone
            tags_set.update(v_tags)
            self._venues_idx.append(
                {
                    "canonical_id": vid_str,
                    "venue_id": vid,
                    "display_name": name,
                    "name_lower": name.lower(),
                    "name_compact": _normalize_compact(name),
                    "name_tokens": _normalize_alnum_tokens(name),
                    "zone": zone,
                    "tags": v_tags,
                }
            )

        self._zones: List[Dict[str, Any]] = [
            {
                "canonical_id": canonical,
                "lower": low,
                "compact": _normalize_compact(canonical),
                "tokens": _normalize_alnum_tokens(canonical),
            }
            for low, canonical in sorted(zones_by_lower.items())
        ]

        self._loaded_tags: List[str] = sorted(tags_set)
        self._loaded_tags_set: Set[str] = set(tags_set)
        self._loaded_tag_by_phrase: Dict[str, List[str]] = {}
        self._loaded_tag_by_compact: Dict[str, List[str]] = {}
        for t in self._loaded_tags:
            ph = _normalize_tag_phrase(t)
            cp = _normalize_compact(t)
            self._loaded_tag_by_phrase.setdefault(ph, []).append(t)
            self._loaded_tag_by_compact.setdefault(cp, []).append(t)

    def _index_sessions(self) -> None:
        self._sessions_idx: List[Dict[str, Any]] = []
        self._sessions_by_id_lower: Dict[str, Dict[str, Any]] = {}
        self._sessions_by_mod_compact: Dict[str, List[Dict[str, Any]]] = {}

        for s in self.sessions:
            sid = str(s.get("sessionId", "") or "").strip()
            if not sid:
                continue
            mod_code = _normalize_whitespace(str(s.get("moduleCode", "") or ""))
            mod_codes = list(s.get("moduleCodes") or [])
            if mod_code and mod_code not in mod_codes:
                mod_codes.insert(0, mod_code)
            mod_name = _normalize_whitespace(str(s.get("moduleName", "") or ""))
            entry = {
                "canonical_id": sid,
                "display_name": f"{sid} ({mod_code or mod_name})".strip(),
                "module_code": mod_code,
                "module_codes": mod_codes,
                "module_name": mod_name,
                "session_type": str(s.get("sessionType", "") or ""),
                "cohorts": list(s.get("targetCohorts") or []),
                "lecturers": list(s.get("lecturers") or []),
            }
            self._sessions_idx.append(entry)
            self._sessions_by_id_lower[sid.lower()] = entry
            for mc in mod_codes:
                mc_compact = _normalize_compact(str(mc))
                if mc_compact:
                    self._sessions_by_mod_compact.setdefault(mc_compact, []).append(entry)

    # ------------------------------------------------------------------
    # Entity Resolvers
    # ------------------------------------------------------------------

    def resolve_lecturer(self, query: str) -> ResolutionResult:
        q = _normalize_whitespace(str(query or ""))
        if not q:
            return ResolutionResult(
                status="not_found",
                entity_type="lecturer",
                query=q,
                message="Empty lecturer query.",
            )
        q_lower = q.lower()

        # 1. Exact case-insensitive match on canonical name or lecturerId
        exact_matches = [
            rec
            for rec in self._lecturers
            if rec["canonical_id"].lower() == q_lower or q_lower in rec["lecturer_ids"]
        ]
        if len(exact_matches) == 1:
            rec = exact_matches[0]
            return ResolutionResult(
                status="resolved",
                entity_type="lecturer",
                query=q,
                canonical_id=rec["canonical_id"],
                matched_on="exact",
                confidence=1.0,
                message=f"Resolved lecturer '{q}' to '{rec['canonical_id']}'.",
            )
        if len(exact_matches) > 1:
            return ResolutionResult(
                status="ambiguous",
                entity_type="lecturer",
                query=q,
                candidates=[
                    {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 1.0, "matched_on": "exact"}
                    for r in exact_matches
                ],
                matched_on="exact",
                confidence=1.0,
                message=f"Ambiguous lecturer query '{q}' matched {len(exact_matches)} records.",
            )

        q_tokens = _strip_honorifics(_normalize_alnum_tokens(q))
        q_norm_full = " ".join(q_tokens)

        # 2. Normalized full name match (honorific/punctuation insensitive)
        if q_norm_full:
            norm_matches = [rec for rec in self._lecturers if rec["norm_full"] == q_norm_full]
            if len(norm_matches) == 1:
                rec = norm_matches[0]
                return ResolutionResult(
                    status="resolved",
                    entity_type="lecturer",
                    query=q,
                    canonical_id=rec["canonical_id"],
                    matched_on="normalized",
                    confidence=0.97,
                    message=f"Resolved lecturer '{q}' to '{rec['canonical_id']}' via normalized name.",
                )
            if len(norm_matches) > 1:
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="lecturer",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 0.97, "matched_on": "normalized"}
                        for r in norm_matches
                    ],
                    matched_on="normalized",
                    confidence=0.97,
                    message=f"Ambiguous normalized lecturer name '{q}' matched {len(norm_matches)} lecturers.",
                )

        # 3. Surname / token match (never guess on duplicates!)
        if len(q_tokens) == 1:
            tok = q_tokens[0]
            surname_matches = [rec for rec in self._lecturers if rec["surname"] == tok]
            if len(surname_matches) == 1:
                rec = surname_matches[0]
                return ResolutionResult(
                    status="resolved",
                    entity_type="lecturer",
                    query=q,
                    canonical_id=rec["canonical_id"],
                    matched_on="surname",
                    confidence=0.92,
                    message=f"Resolved lecturer surname '{q}' to '{rec['canonical_id']}'.",
                )
            if len(surname_matches) > 1:
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="lecturer",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 0.92, "matched_on": "surname"}
                        for r in surname_matches
                    ],
                    matched_on="surname",
                    confidence=0.92,
                    message=f"Ambiguous surname '{q}' matches {len(surname_matches)} lecturers.",
                )

            token_matches = [rec for rec in self._lecturers if tok in rec["tokens"]]
            if len(token_matches) == 1:
                rec = token_matches[0]
                return ResolutionResult(
                    status="resolved",
                    entity_type="lecturer",
                    query=q,
                    canonical_id=rec["canonical_id"],
                    matched_on="token",
                    confidence=0.88,
                    message=f"Resolved lecturer token '{q}' to '{rec['canonical_id']}'.",
                )
            if len(token_matches) > 1:
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="lecturer",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 0.88, "matched_on": "token"}
                        for r in token_matches
                    ],
                    matched_on="token",
                    confidence=0.88,
                    message=f"Ambiguous lecturer token '{q}' matches {len(token_matches)} lecturers.",
                )
        elif len(q_tokens) > 1:
            q_set = set(q_tokens)
            subset_matches = [rec for rec in self._lecturers if q_set.issubset(set(rec["tokens"]))]
            if len(subset_matches) == 1:
                rec = subset_matches[0]
                return ResolutionResult(
                    status="resolved",
                    entity_type="lecturer",
                    query=q,
                    canonical_id=rec["canonical_id"],
                    matched_on="token_subset",
                    confidence=0.93,
                    message=f"Resolved lecturer '{q}' to '{rec['canonical_id']}'.",
                )
            if len(subset_matches) > 1:
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="lecturer",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 0.93, "matched_on": "token_subset"}
                        for r in subset_matches
                    ],
                    matched_on="token_subset",
                    confidence=0.93,
                    message=f"Ambiguous lecturer query '{q}' matches {len(subset_matches)} lecturers.",
                )

        # 4. High-confidence difflib fuzzy match with ambiguity guard
        if q_norm_full:
            scored: List[Tuple[float, Dict[str, Any]]] = []
            for rec in self._lecturers:
                s_full = _seq_ratio(q_norm_full, rec["norm_full"])
                if len(q_tokens) == 1 and rec["surname"]:
                    s_sur = _seq_ratio(q_tokens[0], rec["surname"])
                    score = max(s_full, s_sur)
                else:
                    score = s_full
                if score >= self.FUZZY_LECTURER_THRESHOLD:
                    scored.append((score, rec))
            scored.sort(key=lambda x: (-x[0], x[1]["canonical_id"].lower()))
            if scored:
                top_score, top_rec = scored[0]
                close = [
                    (sc, r) for sc, r in scored if top_score - sc <= self.AMBIGUITY_MARGIN
                ]
                if len(close) == 1:
                    return ResolutionResult(
                        status="resolved",
                        entity_type="lecturer",
                        query=q,
                        canonical_id=top_rec["canonical_id"],
                        matched_on="fuzzy",
                        confidence=top_score,
                        message=f"Fuzzy-resolved lecturer '{q}' to '{top_rec['canonical_id']}'.",
                    )
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="lecturer",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": round(sc, 4), "matched_on": "fuzzy"}
                        for sc, r in close[:10]
                    ],
                    matched_on="fuzzy",
                    confidence=top_score,
                    message=f"Ambiguous fuzzy lecturer match for '{q}' ({len(close)} close candidates).",
                )

        return ResolutionResult(
            status="not_found",
            entity_type="lecturer",
            query=q,
            message=f"No lecturer matched '{q}'.",
        )

    def resolve_cohort(self, query: str) -> ResolutionResult:
        q = _normalize_whitespace(str(query or ""))
        if not q:
            return ResolutionResult(
                status="not_found",
                entity_type="cohort",
                query=q,
                message="Empty cohort query.",
            )
        q_lower = q.lower()
        q_compact = _normalize_compact(q)

        # 1. Exact case-insensitive match
        exact = [rec for rec in self._cohorts if rec["canonical_id"].lower() == q_lower]
        if len(exact) == 1:
            rec = exact[0]
            return ResolutionResult(
                status="resolved",
                entity_type="cohort",
                query=q,
                canonical_id=rec["canonical_id"],
                matched_on="exact",
                confidence=1.0,
                message=f"Resolved cohort '{q}' to '{rec['canonical_id']}'.",
            )

        # 2. Separator-insensitive normalized match (lowercase / spaces / underscores / hyphens)
        if q_compact:
            norm = [rec for rec in self._cohorts if rec["compact"] == q_compact]
            if len(norm) == 1:
                rec = norm[0]
                return ResolutionResult(
                    status="resolved",
                    entity_type="cohort",
                    query=q,
                    canonical_id=rec["canonical_id"],
                    matched_on="normalized",
                    confidence=0.96,
                    message=f"Resolved cohort '{q}' to '{rec['canonical_id']}' via normalized ID.",
                )
            if len(norm) > 1:
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="cohort",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 0.96, "matched_on": "normalized"}
                        for r in norm
                    ],
                    matched_on="normalized",
                    confidence=0.96,
                    message=f"Ambiguous cohort '{q}' matched {len(norm)} cohorts.",
                )

            # 3. Prefix match (with ambiguity protection)
            if len(q_compact) >= 2:
                prefix_matches = [
                    rec for rec in self._cohorts if rec["compact"].startswith(q_compact)
                ]
                if len(prefix_matches) == 1:
                    rec = prefix_matches[0]
                    return ResolutionResult(
                        status="resolved",
                        entity_type="cohort",
                        query=q,
                        canonical_id=rec["canonical_id"],
                        matched_on="prefix",
                        confidence=0.88,
                        message=f"Resolved cohort prefix '{q}' to '{rec['canonical_id']}'.",
                    )
                if len(prefix_matches) > 1:
                    return ResolutionResult(
                        status="ambiguous",
                        entity_type="cohort",
                        query=q,
                        candidates=[
                            {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 0.88, "matched_on": "prefix"}
                            for r in prefix_matches[:15]
                        ],
                        matched_on="prefix",
                        confidence=0.88,
                        message=f"Ambiguous cohort prefix '{q}' matches {len(prefix_matches)} cohorts.",
                    )

            # 4. High-confidence fuzzy match
            scored: List[Tuple[float, Dict[str, Any]]] = []
            for rec in self._cohorts:
                sc = _seq_ratio(q_compact, rec["compact"])
                if sc >= self.FUZZY_COHORT_THRESHOLD:
                    scored.append((sc, rec))
            scored.sort(key=lambda x: (-x[0], x[1]["canonical_id"].lower()))
            if scored:
                top_score, top_rec = scored[0]
                close = [
                    (sc, r) for sc, r in scored if top_score - sc <= self.AMBIGUITY_MARGIN
                ]
                if len(close) == 1:
                    return ResolutionResult(
                        status="resolved",
                        entity_type="cohort",
                        query=q,
                        canonical_id=top_rec["canonical_id"],
                        matched_on="fuzzy",
                        confidence=top_score,
                        message=f"Fuzzy-resolved cohort '{q}' to '{top_rec['canonical_id']}'.",
                    )
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="cohort",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": round(sc, 4), "matched_on": "fuzzy"}
                        for sc, r in close[:10]
                    ],
                    matched_on="fuzzy",
                    confidence=top_score,
                    message=f"Ambiguous fuzzy cohort match for '{q}'.",
                )

        return ResolutionResult(
            status="not_found",
            entity_type="cohort",
            query=q,
            message=f"No cohort matched '{q}'.",
        )

    def resolve_venue(self, query: str) -> ResolutionResult:
        q = _normalize_whitespace(str(query or ""))
        if not q:
            return ResolutionResult(
                status="not_found",
                entity_type="venue",
                query=q,
                message="Empty venue query.",
            )
        q_lower = q.lower()
        q_compact = _normalize_compact(q)

        # 1. Exact venueId match
        id_matches = [rec for rec in self._venues_idx if rec["canonical_id"].lower() == q_lower]
        if len(id_matches) == 1:
            rec = id_matches[0]
            return ResolutionResult(
                status="resolved",
                entity_type="venue",
                query=q,
                canonical_id=rec["canonical_id"],
                matched_on="venue_id",
                confidence=1.0,
                message=f"Resolved venue ID '{q}' to '{rec['canonical_id']}' ({rec['display_name']}).",
            )

        # 2. Exact case-insensitive room name match
        name_exact = [rec for rec in self._venues_idx if rec["name_lower"] == q_lower]
        if len(name_exact) == 1:
            rec = name_exact[0]
            return ResolutionResult(
                status="resolved",
                entity_type="venue",
                query=q,
                canonical_id=rec["canonical_id"],
                matched_on="venue_name",
                confidence=1.0,
                message=f"Resolved venue '{q}' to '{rec['canonical_id']}' ({rec['display_name']}).",
            )
        if len(name_exact) > 1:
            return ResolutionResult(
                status="ambiguous",
                entity_type="venue",
                query=q,
                candidates=[
                    {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 1.0, "matched_on": "venue_name"}
                    for r in name_exact
                ],
                matched_on="venue_name",
                confidence=1.0,
                message=f"Ambiguous venue name '{q}' matched {len(name_exact)} venues.",
            )

        # 3. Normalized compact room name match
        if q_compact:
            norm = [rec for rec in self._venues_idx if rec["name_compact"] == q_compact]
            if len(norm) == 1:
                rec = norm[0]
                return ResolutionResult(
                    status="resolved",
                    entity_type="venue",
                    query=q,
                    canonical_id=rec["canonical_id"],
                    matched_on="normalized",
                    confidence=0.95,
                    message=f"Resolved venue '{q}' to '{rec['canonical_id']}' ({rec['display_name']}).",
                )
            if len(norm) > 1:
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="venue",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 0.95, "matched_on": "normalized"}
                        for r in norm
                    ],
                    matched_on="normalized",
                    confidence=0.95,
                    message=f"Ambiguous venue '{q}' matched {len(norm)} venues.",
                )

        # 4. Token-subset match
        q_tokens = _normalize_alnum_tokens(q)
        if q_tokens:
            q_set = set(q_tokens)
            tok_matches = [rec for rec in self._venues_idx if q_set.issubset(set(rec["name_tokens"]))]
            if len(tok_matches) == 1:
                rec = tok_matches[0]
                return ResolutionResult(
                    status="resolved",
                    entity_type="venue",
                    query=q,
                    canonical_id=rec["canonical_id"],
                    matched_on="token",
                    confidence=0.88,
                    message=f"Resolved venue '{q}' to '{rec['canonical_id']}' ({rec['display_name']}).",
                )
            if len(tok_matches) > 1:
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="venue",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": 0.88, "matched_on": "token"}
                        for r in tok_matches[:15]
                    ],
                    matched_on="token",
                    confidence=0.88,
                    message=f"Ambiguous venue query '{q}' matches {len(tok_matches)} venues.",
                )

        # 5. Fuzzy match
        if q_compact:
            scored: List[Tuple[float, Dict[str, Any]]] = []
            for rec in self._venues_idx:
                sc = max(_seq_ratio(q_lower, rec["name_lower"]), _seq_ratio(q_compact, rec["name_compact"]))
                if sc >= self.FUZZY_VENUE_THRESHOLD:
                    scored.append((sc, rec))
            scored.sort(key=lambda x: (-x[0], x[1]["display_name"].lower()))
            if scored:
                top_score, top_rec = scored[0]
                close = [(sc, r) for sc, r in scored if top_score - sc <= self.AMBIGUITY_MARGIN]
                if len(close) == 1:
                    return ResolutionResult(
                        status="resolved",
                        entity_type="venue",
                        query=q,
                        canonical_id=top_rec["canonical_id"],
                        matched_on="fuzzy",
                        confidence=top_score,
                        message=f"Fuzzy-resolved venue '{q}' to '{top_rec['canonical_id']}' ({top_rec['display_name']}).",
                    )
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="venue",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": round(sc, 4), "matched_on": "fuzzy"}
                        for sc, r in close[:10]
                    ],
                    matched_on="fuzzy",
                    confidence=top_score,
                    message=f"Ambiguous fuzzy venue match for '{q}'.",
                )

        return ResolutionResult(
            status="not_found",
            entity_type="venue",
            query=q,
            message=f"No venue matched '{q}'.",
        )

    def resolve_campus_zone(self, query: str) -> ResolutionResult:
        q = _normalize_whitespace(str(query or ""))
        if not q:
            return ResolutionResult(
                status="not_found",
                entity_type="campus_zone",
                query=q,
                message="Empty campus zone query.",
            )
        q_lower = q.lower()
        q_compact = _normalize_compact(q)

        exact = [z for z in self._zones if z["lower"] == q_lower]
        if len(exact) == 1:
            return ResolutionResult(
                status="resolved",
                entity_type="campus_zone",
                query=q,
                canonical_id=exact[0]["canonical_id"],
                matched_on="exact",
                confidence=1.0,
                message=f"Resolved campus zone '{q}' to '{exact[0]['canonical_id']}'.",
            )

        if q_compact:
            norm = [z for z in self._zones if z["compact"] == q_compact]
            if len(norm) == 1:
                return ResolutionResult(
                    status="resolved",
                    entity_type="campus_zone",
                    query=q,
                    canonical_id=norm[0]["canonical_id"],
                    matched_on="normalized",
                    confidence=0.95,
                    message=f"Resolved campus zone '{q}' to '{norm[0]['canonical_id']}'.",
                )
            if len(norm) > 1:
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="campus_zone",
                    query=q,
                    candidates=[
                        {"canonical_id": z["canonical_id"], "display_name": z["canonical_id"], "score": 0.95, "matched_on": "normalized"}
                        for z in norm
                    ],
                    matched_on="normalized",
                    confidence=0.95,
                    message=f"Ambiguous campus zone '{q}'.",
                )

            if len(q_compact) >= 2:
                pref = [z for z in self._zones if z["compact"].startswith(q_compact)]
                if len(pref) == 1:
                    return ResolutionResult(
                        status="resolved",
                        entity_type="campus_zone",
                        query=q,
                        canonical_id=pref[0]["canonical_id"],
                        matched_on="prefix",
                        confidence=0.88,
                        message=f"Resolved campus zone prefix '{q}' to '{pref[0]['canonical_id']}'.",
                    )
                if len(pref) > 1:
                    return ResolutionResult(
                        status="ambiguous",
                        entity_type="campus_zone",
                        query=q,
                        candidates=[
                            {"canonical_id": z["canonical_id"], "display_name": z["canonical_id"], "score": 0.88, "matched_on": "prefix"}
                            for z in pref
                        ],
                        matched_on="prefix",
                        confidence=0.88,
                        message=f"Ambiguous campus zone prefix '{q}'.",
                    )

            scored: List[Tuple[float, Dict[str, Any]]] = []
            for z in self._zones:
                sc = max(_seq_ratio(q_lower, z["lower"]), _seq_ratio(q_compact, z["compact"]))
                if sc >= self.FUZZY_ZONE_THRESHOLD:
                    scored.append((sc, z))
            scored.sort(key=lambda x: (-x[0], x[1]["lower"]))
            if scored:
                top_score, top_z = scored[0]
                close = [(sc, z) for sc, z in scored if top_score - sc <= self.AMBIGUITY_MARGIN]
                if len(close) == 1:
                    return ResolutionResult(
                        status="resolved",
                        entity_type="campus_zone",
                        query=q,
                        canonical_id=top_z["canonical_id"],
                        matched_on="fuzzy",
                        confidence=top_score,
                        message=f"Fuzzy-resolved campus zone '{q}' to '{top_z['canonical_id']}'.",
                    )
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="campus_zone",
                    query=q,
                    candidates=[
                        {"canonical_id": z["canonical_id"], "display_name": z["canonical_id"], "score": round(sc, 4), "matched_on": "fuzzy"}
                        for sc, z in close
                    ],
                    matched_on="fuzzy",
                    confidence=top_score,
                    message=f"Ambiguous fuzzy campus zone match for '{q}'.",
                )

        return ResolutionResult(
            status="not_found",
            entity_type="campus_zone",
            query=q,
            message=f"No campus zone matched '{q}'.",
        )

    def resolve_session(self, query: str) -> ResolutionResult:
        q = _normalize_whitespace(str(query or ""))
        if not q:
            return ResolutionResult(
                status="not_found",
                entity_type="session",
                query=q,
                message="Empty session query.",
            )
        q_lower = q.lower()
        q_compact = _normalize_compact(q)

        # 1. Exact sessionId match
        exact = self._sessions_by_id_lower.get(q_lower)
        if exact is not None:
            return ResolutionResult(
                status="resolved",
                entity_type="session",
                query=q,
                canonical_id=exact["canonical_id"],
                matched_on="session_id",
                confidence=1.0,
                message=f"Resolved session '{q}' to '{exact['canonical_id']}'.",
            )

        # 2. Module code match (returns ambiguous when module maps to multiple split sessions)
        if q_compact and q_compact in self._sessions_by_mod_compact:
            matches = self._sessions_by_mod_compact[q_compact]
            if len(matches) == 1:
                rec = matches[0]
                return ResolutionResult(
                    status="resolved",
                    entity_type="session",
                    query=q,
                    canonical_id=rec["canonical_id"],
                    matched_on="module_code",
                    confidence=0.94,
                    message=f"Resolved module code '{q}' to unique session '{rec['canonical_id']}'.",
                )
            return ResolutionResult(
                status="ambiguous",
                entity_type="session",
                query=q,
                candidates=[
                    {
                        "canonical_id": r["canonical_id"],
                        "display_name": r["display_name"],
                        "module_code": r["module_code"],
                        "session_type": r["session_type"],
                        "cohorts": r["cohorts"],
                        "score": 0.94,
                        "matched_on": "module_code",
                    }
                    for r in matches[:20]
                ],
                matched_on="module_code",
                confidence=0.94,
                message=f"Module code '{q}' maps to {len(matches)} split sessions.",
            )

        # 3. Fuzzy match against session IDs and module codes
        if q_compact:
            scored: List[Tuple[float, Dict[str, Any]]] = []
            for rec in self._sessions_idx:
                sc_id = _seq_ratio(q_lower, rec["canonical_id"].lower())
                sc_mc = _seq_ratio(q_compact, _normalize_compact(rec["module_code"])) if rec["module_code"] else 0.0
                sc = max(sc_id, sc_mc)
                if sc >= self.FUZZY_SESSION_THRESHOLD:
                    scored.append((sc, rec))
            scored.sort(key=lambda x: (-x[0], x[1]["canonical_id"]))
            if scored:
                top_score, top_rec = scored[0]
                close = [(sc, r) for sc, r in scored if top_score - sc <= self.AMBIGUITY_MARGIN]
                if len(close) == 1:
                    return ResolutionResult(
                        status="resolved",
                        entity_type="session",
                        query=q,
                        canonical_id=top_rec["canonical_id"],
                        matched_on="fuzzy",
                        confidence=top_score,
                        message=f"Fuzzy-resolved session '{q}' to '{top_rec['canonical_id']}'.",
                    )
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="session",
                    query=q,
                    candidates=[
                        {"canonical_id": r["canonical_id"], "display_name": r["display_name"], "score": round(sc, 4), "matched_on": "fuzzy"}
                        for sc, r in close[:15]
                    ],
                    matched_on="fuzzy",
                    confidence=top_score,
                    message=f"Ambiguous fuzzy session match for '{q}'.",
                )

        return ResolutionResult(
            status="not_found",
            entity_type="session",
            query=q,
            message=f"No session matched '{q}'.",
        )

    def resolve_venue_tag(self, query: str) -> ResolutionResult:
        q = _normalize_whitespace(str(query or ""))
        if not q:
            return ResolutionResult(
                status="not_found",
                entity_type="venue_tag",
                query=q,
                message="Empty venue tag query.",
            )
        q_lower = q.lower()
        q_phrase = _normalize_tag_phrase(q)
        q_compact = _normalize_compact(q)

        # 1. Exact match against loaded venue tags
        if q_lower in self._loaded_tags_set:
            return ResolutionResult(
                status="resolved",
                entity_type="venue_tag",
                query=q,
                canonical_id=q_lower,
                matched_on="exact",
                confidence=1.0,
                message=f"Resolved venue tag '{q}' to '{q_lower}'.",
            )

        # 2. Normalized separator-insensitive match against loaded venue tags
        phrase_hits = self._loaded_tag_by_phrase.get(q_phrase, [])
        if len(phrase_hits) == 1:
            return ResolutionResult(
                status="resolved",
                entity_type="venue_tag",
                query=q,
                canonical_id=phrase_hits[0],
                matched_on="normalized",
                confidence=0.97,
                message=f"Resolved venue tag '{q}' to '{phrase_hits[0]}'.",
            )
        if len(phrase_hits) > 1:
            return ResolutionResult(
                status="ambiguous",
                entity_type="venue_tag",
                query=q,
                candidates=[
                    {"canonical_id": t, "display_name": t, "score": 0.97, "matched_on": "normalized"}
                    for t in phrase_hits
                ],
                matched_on="normalized",
                confidence=0.97,
                message=f"Ambiguous venue tag '{q}' matched {phrase_hits}.",
            )

        if q_compact:
            compact_hits = self._loaded_tag_by_compact.get(q_compact, [])
            if len(compact_hits) == 1:
                return ResolutionResult(
                    status="resolved",
                    entity_type="venue_tag",
                    query=q,
                    canonical_id=compact_hits[0],
                    matched_on="normalized",
                    confidence=0.95,
                    message=f"Resolved venue tag '{q}' to '{compact_hits[0]}'.",
                )

        # 3. Known synonym/concept dictionary lookup
        concept_cands = self._known_tag_concepts.get(q_phrase)
        if concept_cands is None and q_compact:
            for k_phrase, vals in self._known_tag_concepts.items():
                if _normalize_compact(k_phrase) == q_compact:
                    concept_cands = vals
                    break

        if concept_cands is not None:
            present = [t for t in concept_cands if t in self._loaded_tags_set]
            if len(present) == 1:
                return ResolutionResult(
                    status="resolved",
                    entity_type="venue_tag",
                    query=q,
                    canonical_id=present[0],
                    matched_on="synonym",
                    confidence=0.92,
                    message=f"Resolved venue tag '{q}' via synonym to loaded tag '{present[0]}'.",
                )
            if len(present) > 1:
                # If the top priority canonical tag literally matches the phrase (e.g. "ground floor" -> "ground_floor"), prefer it
                if _normalize_tag_phrase(present[0]) == q_phrase:
                    return ResolutionResult(
                        status="resolved",
                        entity_type="venue_tag",
                        query=q,
                        canonical_id=present[0],
                        matched_on="synonym",
                        confidence=0.95,
                        message=f"Resolved venue tag '{q}' to '{present[0]}'.",
                    )
                return ResolutionResult(
                    status="ambiguous",
                    entity_type="venue_tag",
                    query=q,
                    candidates=[
                        {"canonical_id": t, "display_name": t, "score": 0.90, "matched_on": "synonym"}
                        for t in present
                    ],
                    matched_on="synonym",
                    confidence=0.90,
                    message=f"Venue tag '{q}' matches multiple loaded tags: {present}.",
                )
            # Known concept, but ZERO loaded venues carry any matching tag!
            return ResolutionResult(
                status="missing_tag_metadata",
                entity_type="venue_tag",
                query=q,
                canonical_id=None,
                candidates=[
                    {"canonical_id": t, "display_name": t, "score": 0.90, "matched_on": "synonym_missing"}
                    for t in concept_cands
                ],
                matched_on="synonym",
                confidence=0.90,
                suggested_tags=list(concept_cands),
                message=(
                    f"Recognized tag concept '{q}', but 0 loaded venues carry any matching tag. "
                    f"Suggested tag(s) to add to venues: {concept_cands}."
                ),
            )

        # 4. Fuzzy match against loaded venue tags
        scored_loaded: List[Tuple[float, str]] = []
        for t in self._loaded_tags:
            sc = max(_seq_ratio(q_phrase, _normalize_tag_phrase(t)), _seq_ratio(q_compact, _normalize_compact(t)))
            if sc >= self.FUZZY_TAG_THRESHOLD:
                scored_loaded.append((sc, t))
        scored_loaded.sort(key=lambda x: (-x[0], x[1]))
        if scored_loaded:
            top_score, top_tag = scored_loaded[0]
            close = [(sc, t) for sc, t in scored_loaded if top_score - sc <= self.AMBIGUITY_MARGIN]
            if len(close) == 1:
                return ResolutionResult(
                    status="resolved",
                    entity_type="venue_tag",
                    query=q,
                    canonical_id=top_tag,
                    matched_on="fuzzy",
                    confidence=top_score,
                    message=f"Fuzzy-resolved venue tag '{q}' to '{top_tag}'.",
                )
            return ResolutionResult(
                status="ambiguous",
                entity_type="venue_tag",
                query=q,
                candidates=[
                    {"canonical_id": t, "display_name": t, "score": round(sc, 4), "matched_on": "fuzzy"}
                    for sc, t in close
                ],
                matched_on="fuzzy",
                confidence=top_score,
                message=f"Ambiguous fuzzy venue tag match for '{q}'.",
            )

        # 5. Fuzzy match against known synonym phrases -> missing_tag_metadata if untagged
        best_syn_score = 0.0
        best_syn_cands: Optional[List[str]] = None
        for k_phrase, vals in self._known_tag_concepts.items():
            sc = _seq_ratio(q_phrase, k_phrase)
            if sc > best_syn_score:
                best_syn_score = sc
                best_syn_cands = vals
        if best_syn_cands is not None and best_syn_score >= 0.86:
            present = [t for t in best_syn_cands if t in self._loaded_tags_set]
            if len(present) == 1:
                return ResolutionResult(
                    status="resolved",
                    entity_type="venue_tag",
                    query=q,
                    canonical_id=present[0],
                    matched_on="fuzzy_synonym",
                    confidence=best_syn_score,
                    message=f"Fuzzy-resolved venue tag '{q}' via synonym to '{present[0]}'.",
                )
            if not present:
                return ResolutionResult(
                    status="missing_tag_metadata",
                    entity_type="venue_tag",
                    query=q,
                    canonical_id=None,
                    matched_on="fuzzy_synonym",
                    confidence=best_syn_score,
                    suggested_tags=list(best_syn_cands),
                    message=(
                        f"Recognized tag concept '{q}', but 0 loaded venues carry matching metadata. "
                        f"Suggested tag(s): {best_syn_cands}."
                    ),
                )

        return ResolutionResult(
            status="not_found",
            entity_type="venue_tag",
            query=q,
            message=f"No venue tag or known tag synonym matched '{q}'.",
        )

    def resolve_entity(
        self,
        query: str,
        entity_type: Optional[str] = None,
    ) -> ResolutionResult:
        """Convenience router resolving a query for a specific entity_type or across all entity types."""
        if entity_type is not None:
            et = entity_type.strip().lower()
            dispatch = {
                "lecturer": self.resolve_lecturer,
                "cohort": self.resolve_cohort,
                "venue": self.resolve_venue,
                "campus_zone": self.resolve_campus_zone,
                "zone": self.resolve_campus_zone,
                "session": self.resolve_session,
                "venue_tag": self.resolve_venue_tag,
                "tag": self.resolve_venue_tag,
            }
            fn = dispatch.get(et)
            if fn is None:
                raise ValueError(
                    f"Unknown entity_type '{entity_type}'. Supported: {sorted(dispatch.keys())}."
                )
            return fn(query)

        results = [
            self.resolve_lecturer(query),
            self.resolve_cohort(query),
            self.resolve_venue(query),
            self.resolve_campus_zone(query),
            self.resolve_session(query),
            self.resolve_venue_tag(query),
        ]

        resolved = [r for r in results if r.status == "resolved"]
        if len(resolved) == 1:
            return resolved[0]
        if len(resolved) > 1:
            resolved.sort(key=lambda r: -r.confidence)
            if resolved[0].confidence - resolved[1].confidence > self.AMBIGUITY_MARGIN:
                return resolved[0]
            return ResolutionResult(
                status="ambiguous",
                entity_type="any",
                query=_normalize_whitespace(str(query or "")),
                candidates=[
                    {
                        "entity_type": r.entity_type,
                        "canonical_id": r.canonical_id,
                        "score": round(r.confidence, 4),
                        "matched_on": r.matched_on,
                    }
                    for r in resolved
                ],
                matched_on="multi_entity",
                confidence=resolved[0].confidence,
                message=f"Query '{query}' matched multiple entity types.",
            )

        ambiguous = [r for r in results if r.status == "ambiguous"]
        if ambiguous:
            ambiguous.sort(key=lambda r: -r.confidence)
            return ambiguous[0]

        missing_tag = [r for r in results if r.status == "missing_tag_metadata"]
        if missing_tag:
            return missing_tag[0]

        return ResolutionResult(
            status="not_found",
            entity_type="any",
            query=_normalize_whitespace(str(query or "")),
            message=f"No entity or tag matched '{query}'.",
        )
