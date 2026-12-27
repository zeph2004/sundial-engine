from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Dict, FrozenSet, List, Literal, Optional, Sequence, Set, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

SCHEMA_VERSION_V2 = "2.0.0"

DAY_ALIASES: Dict[str, str] = {
    "MON": "MONDAY",
    "MONDAY": "MONDAY",
    "TUE": "TUESDAY",
    "TUES": "TUESDAY",
    "TUESDAY": "TUESDAY",
    "WED": "WEDNESDAY",
    "WEDNESDAY": "WEDNESDAY",
    "THU": "THURSDAY",
    "THUR": "THURSDAY",
    "THURS": "THURSDAY",
    "THURSDAY": "THURSDAY",
    "FRI": "FRIDAY",
    "FRIDAY": "FRIDAY",
    "SAT": "SATURDAY",
    "SATURDAY": "SATURDAY",
    "SUN": "SUNDAY",
    "SUNDAY": "SUNDAY",
}

MAX_SUPPORTED_PERIODS = 30


def normalize_day_name(raw_day: str) -> str:
    """Normalizes a day name or 3-letter abbreviation to canonical uppercase (e.g. 'SAT' -> 'SATURDAY')."""
    if not isinstance(raw_day, str) or not raw_day.strip():
        raise ValueError("Day name must be a non-empty string.")
    key = raw_day.strip().upper()
    canonical = DAY_ALIASES.get(key)
    if canonical is None:
        raise ValueError(
            f"Invalid day '{raw_day}'. Expected a weekday name or abbreviation (e.g. MON..SUN or MONDAY..SUNDAY)."
        )
    return canonical


def _validate_period_index(p: Any, max_period: int = MAX_SUPPORTED_PERIODS) -> int:
    if isinstance(p, bool) or not isinstance(p, int):
        raise ValueError(f"Period index '{p}' must be an integer.")
    if p < 1 or p > max_period:
        raise ValueError(f"Period index {p} out of range (must be between 1 and {max_period}).")
    return p


class BaseEntityRule(BaseModel):
    """Common validated fields shared by all parameterized entity-level rule primitives."""

    model_config = ConfigDict(extra="forbid")

    id: str
    mode: Literal["hard", "soft"]
    enabled: bool = True
    target_id: str
    weight: float = 0.0
    include_shared_sessions: bool = True
    reason: Optional[str] = None

    @field_validator("id", "target_id", mode="before")
    @classmethod
    def _validate_non_empty_str(cls, v: Any) -> str:
        if isinstance(v, int) and not isinstance(v, bool):
            v = str(v)
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Field must be a non-empty string.")
        return v.strip()

    @field_validator("weight", mode="before")
    @classmethod
    def _validate_weight(cls, v: Any) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("weight must be a finite number between 0.0 and 100.0.")
        fval = float(v)
        if math.isnan(fval) or math.isinf(fval) or fval < 0.0 or fval > 100.0:
            raise ValueError(f"weight must be between 0.0 and 100.0, got {v}.")
        return fval

    @field_validator("reason", mode="before")
    @classmethod
    def _normalize_reason(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        return s if s else None


class TimeWindowRule(BaseEntityRule):
    """Blocks, avoids, or prefers specific (day, period) windows for a lecturer, cohort, venue, or session."""

    rule_type: Literal["time_window_rule"] = "time_window_rule"
    target_type: Literal["lecturer", "cohort", "venue", "session"]
    effect: Literal["block", "avoid", "prefer"]
    days: List[str] = Field(default_factory=list)
    periods: Optional[List[int]] = None
    day_periods: Optional[List[Tuple[str, int]]] = None

    @field_validator("days", mode="before")
    @classmethod
    def _validate_days(cls, v: Any) -> List[str]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("'days' must be a list of day strings.")
        seen: List[str] = []
        for item in v:
            canonical = normalize_day_name(item)
            if canonical not in seen:
                seen.append(canonical)
        return seen

    @field_validator("periods", mode="before")
    @classmethod
    def _validate_periods(cls, v: Any) -> Optional[List[int]]:
        if v is None:
            return None
        if not isinstance(v, list) or len(v) == 0:
            raise ValueError("'periods' must be None or a non-empty list of 1-indexed integers.")
        normalized = sorted({_validate_period_index(p) for p in v})
        return normalized

    @field_validator("day_periods", mode="before")
    @classmethod
    def _validate_day_periods(cls, v: Any) -> Optional[List[Tuple[str, int]]]:
        if v is None:
            return None
        if not isinstance(v, list) or len(v) == 0:
            raise ValueError("'day_periods' must be None or a non-empty list of (day, period) pairs.")
        out: List[Tuple[str, int]] = []
        seen: Set[Tuple[str, int]] = set()
        for entry in v:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise ValueError(f"Invalid day_periods entry '{entry}': expected (day, period).")
            d_norm = normalize_day_name(entry[0])
            p_norm = _validate_period_index(entry[1])
            pair = (d_norm, p_norm)
            if pair not in seen:
                seen.add(pair)
                out.append(pair)
        return out

    @model_validator(mode="after")
    def _validate_mode_effect_and_window(self) -> "TimeWindowRule":
        if self.mode == "hard" and self.effect != "block":
            raise ValueError(
                f"Hard time_window_rule requires effect='block', got effect='{self.effect}'."
            )
        if self.mode == "soft" and self.effect not in ("avoid", "prefer"):
            raise ValueError(
                f"Soft time_window_rule requires effect in ('avoid', 'prefer'), got effect='{self.effect}'."
            )
        if not self.days and not self.day_periods:
            raise ValueError("time_window_rule requires a non-empty 'days' list (or 'day_periods').")
        if self.day_periods and not self.days:
            self.days = list(dict.fromkeys(d for d, _ in self.day_periods))
        return self

    def resolve_window_slots(self, periods_per_day: int) -> Set[Tuple[str, int]]:
        """Expands this rule's window specification into concrete (CANONICAL_DAY, period) pairs."""
        slots: Set[Tuple[str, int]] = set()
        if self.day_periods:
            for d, p in self.day_periods:
                if 1 <= p <= periods_per_day:
                    slots.add((d, p))
            return slots

        target_periods = (
            [p for p in self.periods if 1 <= p <= periods_per_day]
            if self.periods is not None
            else list(range(1, periods_per_day + 1))
        )
        for d in self.days:
            for p in target_periods:
                slots.add((d, p))
        return slots


class VenueTagRule(BaseEntityRule):
    """Requires or prefers venues carrying specified semantic tags for a cohort, lecturer, or session."""

    rule_type: Literal["venue_tag_rule"] = "venue_tag_rule"
    target_type: Literal["cohort", "lecturer", "session"]
    tags: List[str]
    match: Literal["all", "any"] = "all"
    applies_to_session_types: Optional[List[str]] = None

    @field_validator("tags", mode="before")
    @classmethod
    def _validate_tags(cls, v: Any) -> List[str]:
        if not isinstance(v, list) or len(v) == 0:
            raise ValueError("'tags' must be a non-empty list of tag strings.")
        seen: List[str] = []
        for item in v:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("Each entry in 'tags' must be a non-empty string.")
            norm = item.strip().lower()
            if norm not in seen:
                seen.append(norm)
        if not seen:
            raise ValueError("'tags' must contain at least one non-empty tag.")
        return seen

    @field_validator("applies_to_session_types", mode="before")
    @classmethod
    def _validate_session_types(cls, v: Any) -> Optional[List[str]]:
        if v is None:
            return None
        if not isinstance(v, list) or len(v) == 0:
            raise ValueError("'applies_to_session_types' must be None or a non-empty list of strings.")
        seen: List[str] = []
        for item in v:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("Each entry in 'applies_to_session_types' must be a non-empty string.")
            norm = item.strip().lower()
            if norm not in seen:
                seen.append(norm)
        return seen


class VenueExclusionRule(BaseEntityRule):
    """Forbids or penalizes specific venue IDs or campus zones for a cohort, lecturer, or session."""

    rule_type: Literal["venue_exclusion_rule"] = "venue_exclusion_rule"
    target_type: Literal["cohort", "lecturer", "session"]
    venue_ids: List[str] = Field(default_factory=list)
    campus_zones: List[str] = Field(default_factory=list)

    @field_validator("venue_ids", mode="before")
    @classmethod
    def _validate_venue_ids(cls, v: Any) -> List[str]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("'venue_ids' must be a list of venue IDs.")
        seen: List[str] = []
        for item in v:
            if isinstance(item, bool) or item is None:
                raise ValueError(f"Invalid venue_id '{item}'.")
            s = str(item).strip()
            if not s:
                raise ValueError("venue_ids entries must be non-empty.")
            if s not in seen:
                seen.append(s)
        return seen

    @field_validator("campus_zones", mode="before")
    @classmethod
    def _validate_campus_zones(cls, v: Any) -> List[str]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("'campus_zones' must be a list of campus zone strings.")
        seen: List[str] = []
        for item in v:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("campus_zones entries must be non-empty strings.")
            norm = item.strip()
            if norm.lower() not in {x.lower() for x in seen}:
                seen.append(norm)
        return seen

    @model_validator(mode="after")
    def _validate_non_empty_exclusions(self) -> "VenueExclusionRule":
        if not self.venue_ids and not self.campus_zones:
            raise ValueError(
                "venue_exclusion_rule requires at least one entry in 'venue_ids' or 'campus_zones'."
            )
        return self


EntityRule = Annotated[
    Union[TimeWindowRule, VenueTagRule, VenueExclusionRule],
    Field(discriminator="rule_type"),
]

ENTITY_RULE_ADAPTER: TypeAdapter[EntityRule] = TypeAdapter(EntityRule)
ENTITY_RULES_LIST_ADAPTER: TypeAdapter[List[EntityRule]] = TypeAdapter(List[EntityRule])


def migrate_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Pure migration shim upgrading legacy pre-Sprint 3 schema configs to schema v2.0.0.
    Does not mutate the input dictionary.
    """
    if not isinstance(config, dict):
        raise ValueError("Config must be a dictionary.")

    migrated = deepcopy(config)
    raw_ver = migrated.get("schema_version")
    if not isinstance(raw_ver, str) or not raw_ver.strip() or raw_ver.strip().startswith("1."):
        migrated["schema_version"] = SCHEMA_VERSION_V2

    if "entity_rules" not in migrated or migrated["entity_rules"] is None:
        migrated["entity_rules"] = []

    return migrated


def parse_entity_rules(
    raw_rules: Sequence[Any],
    schema: Optional[Dict[str, Any]] = None,
) -> List[EntityRule]:
    """
    Validates a sequence of entity rule dicts or Pydantic instances, enforcing unique rule IDs
    and optional schema calendar bounds (periods_per_day).
    Raises ValueError / pydantic.ValidationError on invalid input.
    """
    if not isinstance(raw_rules, (list, tuple)):
        raise ValueError("'entity_rules' must be a list.")

    parsed: List[EntityRule] = []
    seen_ids: Set[str] = set()
    max_periods = (
        int(schema.get("calendar_grid", {}).get("periods_per_day", MAX_SUPPORTED_PERIODS))
        if isinstance(schema, dict)
        else MAX_SUPPORTED_PERIODS
    )

    for idx, item in enumerate(raw_rules):
        rule: EntityRule = (
            item
            if isinstance(item, (TimeWindowRule, VenueTagRule, VenueExclusionRule))
            else ENTITY_RULE_ADAPTER.validate_python(item)
        )
        if rule.id in seen_ids:
            raise ValueError(f"Duplicate entity_rule id '{rule.id}' at index {idx}.")
        seen_ids.add(rule.id)

        if isinstance(rule, TimeWindowRule):
            if rule.periods:
                invalid_p = [p for p in rule.periods if p > max_periods]
                if invalid_p:
                    raise ValueError(
                        f"entity_rule '{rule.id}' references period(s) {invalid_p} exceeding periods_per_day={max_periods}."
                    )
            if rule.day_periods:
                invalid_dp = [(d, p) for d, p in rule.day_periods if p > max_periods]
                if invalid_dp:
                    raise ValueError(
                        f"entity_rule '{rule.id}' references day_periods {invalid_dp} exceeding periods_per_day={max_periods}."
                    )

        parsed.append(rule)

    return parsed


def validate_entity_rules_errors(
    raw_rules: Any,
    schema: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Returns a list of human-readable validation error strings (empty list if valid)."""
    if raw_rules is None:
        return []
    if not isinstance(raw_rules, list):
        return ["'entity_rules' must be a list of rule objects."]
    try:
        parse_entity_rules(raw_rules, schema=schema)
        return []
    except Exception as exc:
        return [f"entity_rules validation error: {exc}"]


def load_schema(filepath: str | Path) -> Dict[str, Any]:
    """Loads a JSON schema file and migrates it cleanly to schema v2."""
    import json

    with open(filepath, "r", encoding="utf-8") as f:
        raw = json.load(f)
    return migrate_config(raw)


def _venue_tags_set(venue: Dict[str, Any]) -> Set[str]:
    raw = venue.get("tags")
    if not raw:
        return set()
    if isinstance(raw, list):
        return {str(t).strip().lower() for t in raw if str(t).strip()}
    return {t.strip().lower() for t in str(raw).replace(",", ";").split(";") if t.strip()}


def _venue_zone_lower(venue: Dict[str, Any]) -> str:
    return str(venue.get("zone", "") or "").strip().lower()


def session_matches_rule(session: Dict[str, Any], rule: EntityRule) -> bool:
    """
    Shared session-matching predicate used by Stage 1 CSP, preflight, and Stage 2 SA:
      - lecturer: matches if target_id matches ANY lecturer in session['lecturers'] (primary or co-lecturer)
      - cohort: matches ANY cohort in session['targetCohorts'] when include_shared_sessions=True,
                or primary cohort (targetCohorts[0]) only when include_shared_sessions=False
      - session: matches exact sessionId
      - venue: does not match a session directly (returns False)
      - VenueTagRule.applies_to_session_types: additionally restricts by sessionType or requiredTag
    """
    target_norm = rule.target_id.strip().lower()
    ttype = rule.target_type

    if ttype == "venue":
        return False
    elif ttype == "session":
        if str(session.get("sessionId", "")).strip().lower() != target_norm:
            return False
    elif ttype == "lecturer":
        lecturers = session.get("lecturers") or []
        if not any(str(l).strip().lower() == target_norm for l in lecturers):
            return False
    elif ttype == "cohort":
        cohorts = session.get("targetCohorts") or []
        if not cohorts:
            return False
        if rule.include_shared_sessions:
            if not any(str(c).strip().lower() == target_norm for c in cohorts):
                return False
        else:
            if str(cohorts[0]).strip().lower() != target_norm:
                return False
    else:
        return False

    if isinstance(rule, VenueTagRule) and rule.applies_to_session_types is not None:
        allowed = set(rule.applies_to_session_types)
        s_type = str(session.get("sessionType", "") or "").strip().lower()
        r_tag = str(session.get("requiredTag", session.get("required_tag", "")) or "").strip().lower()
        if s_type not in allowed and r_tag not in allowed:
            return False

    return True


def venue_matches_target(venue: Dict[str, Any], target_id: str) -> bool:
    """Matches a venue record against a venue target_id (by venueId string or exact room name)."""
    t_norm = target_id.strip().lower()
    if str(venue.get("venueId", "")).strip().lower() == t_norm:
        return True
    if str(venue.get("name", "")).strip().lower() == t_norm:
        return True
    return False


def venue_satisfies_tag_rule(venue: Dict[str, Any], rule: VenueTagRule) -> bool:
    """Returns True iff `venue` satisfies `rule.tags` under `rule.match` ('all' or 'any')."""
    v_tags = _venue_tags_set(venue)
    if rule.match == "all":
        return all(t in v_tags for t in rule.tags)
    return any(t in v_tags for t in rule.tags)


def venue_violates_exclusion_rule(venue: Dict[str, Any], rule: VenueExclusionRule) -> bool:
    """Returns True iff `venue` is excluded by `rule.venue_ids` or `rule.campus_zones`."""
    vid_str = str(venue.get("venueId", "")).strip()
    if rule.venue_ids and vid_str in rule.venue_ids:
        return True
    if rule.campus_zones:
        vz = _venue_zone_lower(venue)
        if vz and vz in {z.lower() for z in rule.campus_zones}:
            return True
    return False


@dataclass(frozen=True)
class CompiledSoftRule:
    """Pre-indexed, O(1)-evaluable representation of an enabled soft entity rule."""

    rule: EntityRule
    rule_id: str
    rule_type: str
    target_type: str
    target_id: str
    weight: float
    effect: Optional[str] = None
    # For time_window_rule: day_idx -> 18-bit local day mask of window periods
    window_day_masks: Optional[Dict[int, int]] = None
    # For venue_tag_rule: set of venueIds that SATISFY the rule
    valid_venue_ids: Optional[FrozenSet[int | str]] = None
    # For venue_exclusion_rule: set of venueIds that VIOLATE the rule
    excluded_venue_ids: Optional[FrozenSet[int | str]] = None

    def evaluate_raw(
        self,
        day_idx: int,
        dur: int,
        vid: int | str,
        day_local_mask: int,
    ) -> Tuple[float, int]:
        """
        Evaluates a single placement in O(1) and returns `(raw_penalty, violation_count)`.
        Scoring units:
          - time_window_rule (avoid): +1.0 per session-period placed inside the avoided window
          - time_window_rule (prefer): +1.0 per session-period placed outside the preferred window
          - venue_tag_rule: +1.0 per session placement whose venue fails the tag condition
          - venue_exclusion_rule: +1.0 per session placement whose venue is excluded
        """
        if self.rule_type == "time_window_rule":
            w_mask = self.window_day_masks.get(day_idx, 0) if self.window_day_masks else 0
            overlap = (day_local_mask & w_mask).bit_count()
            if self.effect == "avoid":
                return (float(overlap), overlap) if overlap > 0 else (0.0, 0)
            else:  # prefer
                outside = dur - overlap
                return (float(outside), outside) if outside > 0 else (0.0, 0)
        elif self.rule_type == "venue_tag_rule":
            if self.valid_venue_ids is not None and vid not in self.valid_venue_ids:
                return 1.0, 1
            return 0.0, 0
        elif self.rule_type == "venue_exclusion_rule":
            if self.excluded_venue_ids is not None and vid in self.excluded_venue_ids:
                return 1.0, 1
            return 0.0, 0
        return 0.0, 0


class EntityRuleIndex:
    """
    Single shared hard- and soft-constraint index compiled from `schema["entity_rules"]`.
    Used by Stage 1 CSP (`domain.py`, `affinity.py`, `solver.py`), Preflight diagnostics,
    Stage 2 SA (`optimizer.py`), and post-solve `verify_solution` so hard-constraint
    semantics can never drift between stages.
    """

    def __init__(
        self,
        rules: List[EntityRule],
        schema: Dict[str, Any],
        sessions: Optional[List[Dict[str, Any]]] = None,
        venues: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.all_rules: List[EntityRule] = list(rules)
        self.enabled_rules: List[EntityRule] = [r for r in rules if r.enabled]
        self.hard_rules: List[EntityRule] = [r for r in self.enabled_rules if r.mode == "hard"]
        self.soft_rules: List[EntityRule] = [r for r in self.enabled_rules if r.mode == "soft"]

        self.has_hard_rules: bool = len(self.hard_rules) > 0
        self.has_soft_rules: bool = len(self.soft_rules) > 0

        grid = schema.get("calendar_grid", {})
        self.active_days: List[str] = list(grid.get("active_days", []))
        self.periods_per_day: int = int(grid.get("periods_per_day", 18))
        self.day_to_idx: Dict[str, int] = {d: i for i, d in enumerate(self.active_days)}

        # Separate hard rules by type for fast evaluation
        self.hard_time_rules: List[TimeWindowRule] = [
            r for r in self.hard_rules if isinstance(r, TimeWindowRule)
        ]
        self.hard_session_time_rules: List[TimeWindowRule] = [
            r for r in self.hard_time_rules if r.target_type != "venue"
        ]
        self.hard_venue_time_rules: List[TimeWindowRule] = [
            r for r in self.hard_time_rules if r.target_type == "venue"
        ]
        self.hard_venue_tag_rules: List[VenueTagRule] = [
            r for r in self.hard_rules if isinstance(r, VenueTagRule)
        ]
        self.hard_venue_exclusion_rules: List[VenueExclusionRule] = [
            r for r in self.hard_rules if isinstance(r, VenueExclusionRule)
        ]

        # Pre-expand time window slots for every hard time rule
        self._hard_time_slots_by_rule_id: Dict[str, Set[Tuple[str, int]]] = {
            r.id: r.resolve_window_slots(self.periods_per_day) for r in self.hard_time_rules
        }
        self._hard_time_mask_by_rule_id: Dict[str, int] = {
            r.id: self._slots_to_global_mask(slots)
            for r, slots in (
                (r, self._hard_time_slots_by_rule_id[r.id]) for r in self.hard_time_rules
            )
        }

        # Venue-indexed hard time blocks
        self.venue_blocked_slots: Dict[int | str, Set[Tuple[str, int]]] = {}
        self.venue_blocked_mask: Dict[int | str, int] = {}
        self.venue_by_id: Dict[int | str, Dict[str, Any]] = {}
        if venues:
            for v in venues:
                vid = v["venueId"]
                self.venue_by_id[vid] = v
                blocked: Set[Tuple[str, int]] = set()
                for r in self.hard_venue_time_rules:
                    if venue_matches_target(v, r.target_id):
                        blocked.update(self._hard_time_slots_by_rule_id[r.id])
                if blocked:
                    self.venue_blocked_slots[vid] = blocked
                    self.venue_blocked_mask[vid] = self._slots_to_global_mask(blocked)

        # Session-indexed hard rules (fast O(1) lookup by sessionId when sessions are supplied)
        self.session_by_id: Dict[str, Dict[str, Any]] = {}
        self.session_blocked_slots: Dict[str, Set[Tuple[str, int]]] = {}
        self.session_blocked_mask: Dict[str, int] = {}
        self.session_hard_tag_rules: Dict[str, List[VenueTagRule]] = {}
        self.session_hard_excl_rules: Dict[str, List[VenueExclusionRule]] = {}
        self.session_hard_time_rules: Dict[str, List[TimeWindowRule]] = {}
        self.session_allowed_venue_ids: Dict[str, FrozenSet[int | str]] = {}

        if sessions:
            for s in sessions:
                sid = s["sessionId"]
                self.session_by_id[sid] = s
                if not self.has_hard_rules:
                    continue

                t_rules = [r for r in self.hard_session_time_rules if session_matches_rule(s, r)]
                if t_rules:
                    self.session_hard_time_rules[sid] = t_rules
                    b_slots: Set[Tuple[str, int]] = set()
                    b_mask = 0
                    for r in t_rules:
                        b_slots.update(self._hard_time_slots_by_rule_id[r.id])
                        b_mask |= self._hard_time_mask_by_rule_id[r.id]
                    self.session_blocked_slots[sid] = b_slots
                    self.session_blocked_mask[sid] = b_mask

                tag_rules = [r for r in self.hard_venue_tag_rules if session_matches_rule(s, r)]
                if tag_rules:
                    self.session_hard_tag_rules[sid] = tag_rules

                excl_rules = [
                    r for r in self.hard_venue_exclusion_rules if session_matches_rule(s, r)
                ]
                if excl_rules:
                    self.session_hard_excl_rules[sid] = excl_rules

                if venues and (tag_rules or excl_rules):
                    allowed_vids = frozenset(
                        v["venueId"]
                        for v in venues
                        if self.is_venue_allowed_for_session(s, v)
                    )
                    self.session_allowed_venue_ids[sid] = allowed_vids

        # Compile soft entity rules for O(1) SA scoring
        self.compiled_soft_rules: List[CompiledSoftRule] = []
        self.session_soft_rules: Dict[str, Tuple[CompiledSoftRule, ...]] = {}
        self.session_soft_venue_rules: Dict[str, Tuple[CompiledSoftRule, ...]] = {}
        self.venue_soft_time_rules: Dict[int | str, Tuple[CompiledSoftRule, ...]] = {}

        if self.has_soft_rules:
            v_soft_map: Dict[int | str, List[CompiledSoftRule]] = {}
            for r in self.soft_rules:
                if isinstance(r, TimeWindowRule):
                    w_slots = r.resolve_window_slots(self.periods_per_day)
                    day_masks: Dict[int, int] = {}
                    for d_str, p in w_slots:
                        d_idx = self.day_to_idx.get(d_str)
                        if d_idx is not None and 1 <= p <= self.periods_per_day:
                            day_masks[d_idx] = day_masks.get(d_idx, 0) | (1 << (p - 1))
                    compiled = CompiledSoftRule(
                        rule=r,
                        rule_id=r.id,
                        rule_type=r.rule_type,
                        target_type=r.target_type,
                        target_id=r.target_id,
                        weight=r.weight,
                        effect=r.effect,
                        window_day_masks=day_masks,
                    )
                    self.compiled_soft_rules.append(compiled)
                    if r.target_type == "venue" and venues:
                        for v in venues:
                            if venue_matches_target(v, r.target_id):
                                v_soft_map.setdefault(v["venueId"], []).append(compiled)
                elif isinstance(r, VenueTagRule):
                    valid_vids = frozenset(
                        v["venueId"]
                        for v in (venues or [])
                        if venue_satisfies_tag_rule(v, r)
                    )
                    compiled = CompiledSoftRule(
                        rule=r,
                        rule_id=r.id,
                        rule_type=r.rule_type,
                        target_type=r.target_type,
                        target_id=r.target_id,
                        weight=r.weight,
                        valid_venue_ids=valid_vids,
                    )
                    self.compiled_soft_rules.append(compiled)
                elif isinstance(r, VenueExclusionRule):
                    excl_vids = frozenset(
                        v["venueId"]
                        for v in (venues or [])
                        if venue_violates_exclusion_rule(v, r)
                    )
                    compiled = CompiledSoftRule(
                        rule=r,
                        rule_id=r.id,
                        rule_type=r.rule_type,
                        target_type=r.target_type,
                        target_id=r.target_id,
                        weight=r.weight,
                        excluded_venue_ids=excl_vids,
                    )
                    self.compiled_soft_rules.append(compiled)

            for vid, rlist in v_soft_map.items():
                self.venue_soft_time_rules[vid] = tuple(rlist)

            if sessions:
                for s in sessions:
                    sid = s["sessionId"]
                    matched: List[CompiledSoftRule] = []
                    matched_venue: List[CompiledSoftRule] = []
                    for c_rule in self.compiled_soft_rules:
                        if c_rule.target_type == "venue":
                            continue
                        if session_matches_rule(s, c_rule.rule):
                            matched.append(c_rule)
                            if c_rule.rule_type in ("venue_tag_rule", "venue_exclusion_rule"):
                                matched_venue.append(c_rule)
                    if matched:
                        self.session_soft_rules[sid] = tuple(matched)
                    if matched_venue:
                        self.session_soft_venue_rules[sid] = tuple(matched_venue)

    @classmethod
    def from_schema(
        cls,
        schema: Dict[str, Any],
        sessions: Optional[List[Dict[str, Any]]] = None,
        venues: Optional[List[Dict[str, Any]]] = None,
    ) -> "EntityRuleIndex":
        raw_rules = schema.get("entity_rules") or []
        parsed = parse_entity_rules(raw_rules, schema=schema) if raw_rules else []
        return cls(rules=parsed, schema=schema, sessions=sessions, venues=venues)

    def _slots_to_global_mask(self, slots: Set[Tuple[str, int]]) -> int:
        mask = 0
        ppd = self.periods_per_day
        for day_str, p in slots:
            d_idx = self.day_to_idx.get(day_str)
            if d_idx is not None and 1 <= p <= ppd:
                mask |= 1 << (d_idx * ppd + (p - 1))
        return mask

    # ------------------------------------------------------------------
    # Shared Hard-Constraint Compatibility Predicates (Stage 1 + Stage 2)
    # ------------------------------------------------------------------

    def is_time_slot_allowed_for_session(
        self,
        session: Dict[str, Any],
        day: str,
        start_period: int,
        duration: Optional[int] = None,
    ) -> bool:
        """Returns True iff no enabled hard time_window_rule blocks `session` during [start_period, start_period+dur)."""
        if not self.hard_session_time_rules:
            return True
        sid = session.get("sessionId")
        dur = int(duration if duration is not None else session.get("durationPeriods", 1))
        if sid and sid in self.session_by_id:
            blocked = self.session_blocked_slots.get(sid)
            if not blocked:
                return True
            return all((day, p) not in blocked for p in range(start_period, start_period + dur))

        for r in self.hard_session_time_rules:
            if session_matches_rule(session, r):
                b_slots = self._hard_time_slots_by_rule_id[r.id]
                if any((day, p) in b_slots for p in range(start_period, start_period + dur)):
                    return False
        return True

    def is_time_mask_allowed_for_sid(self, sid: str, global_time_mask: int) -> bool:
        """O(1) 108-bit mask check for whether `sid` is allowed at `global_time_mask`."""
        b_mask = self.session_blocked_mask.get(sid, 0)
        return (b_mask & global_time_mask) == 0

    def is_venue_time_allowed(
        self,
        venue: Dict[str, Any] | int | str,
        day: str,
        start_period: int,
        duration: int,
    ) -> bool:
        """Returns True iff no enabled hard venue time_window_rule blocks `venue` during [start_period, start_period+dur)."""
        if not self.hard_venue_time_rules:
            return True
        if isinstance(venue, dict):
            vid = venue["venueId"]
            if vid in self.venue_by_id:
                blocked = self.venue_blocked_slots.get(vid)
                if not blocked:
                    return True
                return all((day, p) not in blocked for p in range(start_period, start_period + duration))
            for r in self.hard_venue_time_rules:
                if venue_matches_target(venue, r.target_id):
                    b_slots = self._hard_time_slots_by_rule_id[r.id]
                    if any((day, p) in b_slots for p in range(start_period, start_period + duration)):
                        return False
            return True
        else:
            blocked = self.venue_blocked_slots.get(venue)
            if not blocked:
                return True
            return all((day, p) not in blocked for p in range(start_period, start_period + duration))

    def is_venue_mask_allowed(self, vid: int | str, global_time_mask: int) -> bool:
        """O(1) 108-bit mask check for whether venue `vid` is unblocked during `global_time_mask`."""
        b_mask = self.venue_blocked_mask.get(vid, 0)
        return (b_mask & global_time_mask) == 0

    def is_venue_allowed_for_session(
        self,
        session: Dict[str, Any],
        venue: Dict[str, Any],
    ) -> bool:
        """
        Shared venue compatibility predicate for hard venue_tag_rule and hard venue_exclusion_rule.
        Evaluated BEFORE 3-tier departmental venue affinity so hard rules always override Tier-1 habits.
        """
        if not self.hard_venue_tag_rules and not self.hard_venue_exclusion_rules:
            return True
        sid = session.get("sessionId")
        if sid and sid in self.session_by_id:
            tag_rules = self.session_hard_tag_rules.get(sid)
            if tag_rules:
                for r in tag_rules:
                    if not venue_satisfies_tag_rule(venue, r):
                        return False
            excl_rules = self.session_hard_excl_rules.get(sid)
            if excl_rules:
                for r in excl_rules:
                    if venue_violates_exclusion_rule(venue, r):
                        return False
            return True

        for r in self.hard_venue_tag_rules:
            if session_matches_rule(session, r) and not venue_satisfies_tag_rule(venue, r):
                return False
        for r in self.hard_venue_exclusion_rules:
            if session_matches_rule(session, r) and venue_violates_exclusion_rule(venue, r):
                return False
        return True

    def is_venue_id_allowed_for_sid(self, sid: str, vid: int | str) -> bool:
        """O(1) check for whether `vid` satisfies all hard venue rules for `sid`."""
        allowed = self.session_allowed_venue_ids.get(sid)
        if allowed is None:
            return True
        return vid in allowed

    def is_placement_allowed(
        self,
        session: Dict[str, Any],
        day: str,
        start_period: int,
        venue: Dict[str, Any],
        duration: Optional[int] = None,
    ) -> bool:
        """
        Single unified hard-constraint predicate for a complete placement `(day, start_period, venue)`
        of `session`. Used across Stage 1 domain filtering, Stage 2 moves/swaps, and post-solve audit.
        """
        if not self.has_hard_rules:
            return True
        dur = int(duration if duration is not None else session.get("durationPeriods", 1))
        if not self.is_time_slot_allowed_for_session(session, day, start_period, dur):
            return False
        if not self.is_venue_allowed_for_session(session, venue):
            return False
        if not self.is_venue_time_allowed(venue, day, start_period, dur):
            return False
        return True

    def is_placement_mask_allowed_for_sid(
        self,
        sid: str,
        global_time_mask: int,
        vid: int | str,
    ) -> bool:
        """O(1) bitmask + set-lookup equivalent of `is_placement_allowed` for Stage 2 SA inner loop."""
        if not self.has_hard_rules:
            return True
        if (self.session_blocked_mask.get(sid, 0) & global_time_mask) != 0:
            return False
        if (self.venue_blocked_mask.get(vid, 0) & global_time_mask) != 0:
            return False
        allowed = self.session_allowed_venue_ids.get(sid)
        if allowed is not None and vid not in allowed:
            return False
        return True

    def audit_hard_rule_violations(
        self,
        sessions: List[Dict[str, Any]],
        assignments: Dict[str, Tuple[str, int, int | str]],
        venues: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Independently audits every enabled hard entity rule against `assignments`.
        Returns per-rule violation counts and total violation count.
        """
        v_by_id = {v["venueId"]: v for v in venues}
        per_rule: List[Dict[str, Any]] = []
        total_violations = 0

        for rule in self.hard_rules:
            v_count = 0
            violating_sids: List[str] = []
            if isinstance(rule, TimeWindowRule):
                b_slots = self._hard_time_slots_by_rule_id[rule.id]
                for s in sessions:
                    sid = s["sessionId"]
                    if sid not in assignments:
                        continue
                    day_str, sp, vid = assignments[sid]
                    dur = int(s["durationPeriods"])
                    if rule.target_type == "venue":
                        v_obj = v_by_id.get(vid)
                        if v_obj is None or not venue_matches_target(v_obj, rule.target_id):
                            continue
                    else:
                        if not session_matches_rule(s, rule):
                            continue
                    if any((day_str, p) in b_slots for p in range(sp, sp + dur)):
                        v_count += 1
                        violating_sids.append(sid)
            elif isinstance(rule, VenueTagRule):
                for s in sessions:
                    sid = s["sessionId"]
                    if sid not in assignments or not session_matches_rule(s, rule):
                        continue
                    _, _, vid = assignments[sid]
                    v_obj = v_by_id.get(vid)
                    if v_obj is None or not venue_satisfies_tag_rule(v_obj, rule):
                        v_count += 1
                        violating_sids.append(sid)
            elif isinstance(rule, VenueExclusionRule):
                for s in sessions:
                    sid = s["sessionId"]
                    if sid not in assignments or not session_matches_rule(s, rule):
                        continue
                    _, _, vid = assignments[sid]
                    v_obj = v_by_id.get(vid)
                    if v_obj is not None and venue_violates_exclusion_rule(v_obj, rule):
                        v_count += 1
                        violating_sids.append(sid)

            total_violations += v_count
            per_rule.append(
                {
                    "rule_id": rule.id,
                    "rule_type": rule.rule_type,
                    "target_type": rule.target_type,
                    "target_id": rule.target_id,
                    "violations": v_count,
                    "violating_session_ids": violating_sids[:10],
                }
            )

        return {
            "total_violations": total_violations,
            "per_rule": per_rule,
        }
