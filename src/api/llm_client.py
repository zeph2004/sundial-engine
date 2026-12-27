from __future__ import annotations

import json
import os
from copy import deepcopy
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, ValidationError

DEFAULT_LLM_PROVIDER = "groq"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_LLM_TIMEOUT_SECONDS = 8.0


class LLMTranslatorError(Exception):
    """Typed error raised on LLM configuration, timeout, rate-limit, upstream, or parse failures."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        http_status: int = 502,
    ) -> None:
        self.code = code
        self.message = message
        self.retryable = retryable
        self.http_status = http_status
        super().__init__(message)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }


class PinHint(BaseModel):
    """Flat, strict-schema-safe hint describing a user's requested session pin."""

    model_config = ConfigDict(extra="forbid")

    session_query: Optional[str] = None
    day: Optional[str] = None
    period: Optional[int] = None
    venue_query: Optional[str] = None


class PatchOp(BaseModel):
    """Single declarative constraint patch operation emitted by the LLM translator."""

    model_config = ConfigDict(extra="forbid")

    op_kind: Literal["global_soft", "entity_rule_upsert", "entity_rule_remove"]
    rule_id: Optional[str] = None
    rule_type: Optional[Literal["time_window_rule", "venue_tag_rule", "venue_exclusion_rule"]] = None
    mode: Optional[Literal["hard", "soft"]] = None
    effect: Optional[Literal["block", "avoid", "prefer"]] = None
    target_type: Optional[Literal["global", "lecturer", "cohort", "venue", "session"]] = None
    target_query: Optional[str] = None
    days: Optional[List[str]] = None
    periods: Optional[List[int]] = None
    tags: Optional[List[str]] = None
    match: Optional[Literal["all", "any"]] = None
    applies_to_session_types: Optional[List[str]] = None
    venue_queries: Optional[List[str]] = None
    campus_zone_queries: Optional[List[str]] = None
    include_shared_sessions: Optional[bool] = None
    enabled: Optional[bool] = None
    weight: Optional[float] = None
    reason: Optional[str] = None


class PatchOutput(BaseModel):
    """Top-level structured JSON response emitted by the external LLM translator."""

    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "update_soft_constraints",
        "add_or_update_entity_rule",
        "remove_entity_rule",
        "apply_hard_override",
        "clarify_hard_vs_soft",
        "pin_session",
        "explain_scorecard",
        "reject_unsupported",
    ]
    patch_ops: List[PatchOp]
    pin_hint: Optional[PinHint] = None
    unsupported_requests: List[str]
    clarification_question: Optional[str] = None
    assistant_reply: str


def _enforce_strict_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """
    Recursively transforms a Pydantic JSON schema so every object node (including nested
    objects inside `$defs`) sets `additionalProperties: False` and lists every property key
    in `required`, satisfying strict JSON Schema mode across providers.
    """
    strict = deepcopy(schema)

    def _visit(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _visit(item)
            return
        if not isinstance(node, dict):
            return

        # Strict mode disallows keyword siblings alongside $ref (e.g., default)
        if "$ref" in node:
            for forbidden_sibling in ("default", "description", "title"):
                node.pop(forbidden_sibling, None)

        if node.get("type") == "object" or "properties" in node:
            props = node.get("properties")
            if isinstance(props, dict):
                node["additionalProperties"] = False
                node["required"] = list(props.keys())
                for prop_schema in props.values():
                    _visit(prop_schema)

        for key in ("$defs", "definitions"):
            defs = node.get(key)
            if isinstance(defs, dict):
                for def_schema in defs.values():
                    _visit(def_schema)

        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), dict):
                _visit(node[key])

        for key in ("anyOf", "oneOf", "allOf"):
            if isinstance(node.get(key), list):
                _visit(node[key])

    _visit(strict)
    return strict


def get_active_provider() -> str:
    return os.getenv("LLM_PROVIDER", DEFAULT_LLM_PROVIDER).strip().lower() or DEFAULT_LLM_PROVIDER


def _get_timeout_seconds() -> float:
    raw = os.getenv("LLM_TIMEOUT_SECONDS", str(DEFAULT_LLM_TIMEOUT_SECONDS)).strip()
    try:
        val = float(raw)
        return val if val > 0 else DEFAULT_LLM_TIMEOUT_SECONDS
    except ValueError:
        return DEFAULT_LLM_TIMEOUT_SECONDS


def _classify_provider_exception(exc: Exception, provider: str) -> LLMTranslatorError:
    if isinstance(exc, LLMTranslatorError):
        return exc

    cls_name = type(exc).__name__.lower()
    msg = str(exc)
    msg_lower = msg.lower()
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)

    if isinstance(exc, TimeoutError) or "timeout" in cls_name or "timed out" in msg_lower:
        return LLMTranslatorError(
            "llm_timeout",
            f"LLM request to '{provider}' timed out.",
            retryable=True,
            http_status=504,
        )

    if status_code == 429 or "ratelimit" in cls_name or "429" in msg_lower or "rate limit" in msg_lower or "quota" in msg_lower:
        return LLMTranslatorError(
            "llm_rate_limited",
            f"LLM provider '{provider}' rate-limited the request (429). Please retry shortly.",
            retryable=True,
            http_status=503,
        )

    if status_code in (401, 403) or "authentication" in cls_name or "api key" in msg_lower:
        return LLMTranslatorError(
            "llm_auth_error",
            f"Authentication failed for LLM provider '{provider}'. Check configured API credentials.",
            retryable=False,
            http_status=503,
        )

    return LLMTranslatorError(
        "llm_upstream_error",
        f"LLM provider '{provider}' request failed: {msg}",
        retryable=True,
        http_status=502,
    )


def _translate_via_groq(system_prompt: str, user_message: str, timeout_s: float) -> PatchOutput:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise LLMTranslatorError(
            "missing_api_key",
            "GROQ_API_KEY is not configured.",
            retryable=False,
            http_status=503,
        )

    try:
        from openai import OpenAI  # Lazy import so single-provider & mocked tests work cleanly
    except ImportError as exc:
        raise LLMTranslatorError(
            "provider_sdk_missing",
            "The 'openai' package is required for LLM_PROVIDER=groq.",
            retryable=False,
            http_status=503,
        ) from exc

    model = os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL).strip() or DEFAULT_GROQ_MODEL
    strict_schema = _enforce_strict_schema(PatchOutput.model_json_schema())

    try:
        client = OpenAI(
            api_key=api_key,
            base_url="https://api.groq.com/openai/v1",
            timeout=timeout_s,
            max_retries=1,
        )
        completion = client.chat.completions.create(
            model=model,
            temperature=0,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "constraint_patch",
                    "strict": True,
                    "schema": strict_schema,
                },
            },
        )
        content = (completion.choices[0].message.content or "").strip()
    except Exception as exc:
        raise _classify_provider_exception(exc, "groq") from exc

    try:
        raw_obj = json.loads(content)
        return PatchOutput.model_validate(raw_obj)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise LLMTranslatorError(
            "llm_invalid_output",
            f"Groq returned output that did not conform to PatchOutput schema: {exc}",
            retryable=True,
            http_status=502,
        ) from exc


def _translate_via_gemini(system_prompt: str, user_message: str, timeout_s: float) -> PatchOutput:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise LLMTranslatorError(
            "missing_api_key",
            "GEMINI_API_KEY is not configured.",
            retryable=False,
            http_status=503,
        )

    try:
        from google import genai  # Lazy import — never deprecated google-generativeai
        from google.genai import types
    except ImportError as exc:
        raise LLMTranslatorError(
            "provider_sdk_missing",
            "The 'google-genai' package is required for LLM_PROVIDER=gemini.",
            retryable=False,
            http_status=503,
        ) from exc

    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    try:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=int(timeout_s * 1000)),
        )
        response = client.models.generate_content(
            model=model,
            contents=user_message,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.0,
                response_mime_type="application/json",
                response_schema=PatchOutput,
            ),
        )
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, PatchOutput):
            return parsed
        content = (getattr(response, "text", None) or "").strip()
    except Exception as exc:
        raise _classify_provider_exception(exc, "gemini") from exc

    try:
        raw_obj = json.loads(content)
        return PatchOutput.model_validate(raw_obj)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise LLMTranslatorError(
            "llm_invalid_output",
            f"Gemini returned output that did not conform to PatchOutput schema: {exc}",
            retryable=True,
            http_status=502,
        ) from exc


def translate_constraint(system_prompt: str, user_message: str) -> PatchOutput:
    """
    Translates a natural-language registrar request into a structured `PatchOutput`
    using the configured provider (`LLM_PROVIDER=groq|gemini`, default `groq`).
    """
    provider = get_active_provider()
    timeout_s = _get_timeout_seconds()

    if provider == "groq":
        return _translate_via_groq(system_prompt, user_message, timeout_s)
    if provider == "gemini":
        return _translate_via_gemini(system_prompt, user_message, timeout_s)

    raise LLMTranslatorError(
        "unsupported_provider",
        f"Unsupported LLM_PROVIDER '{provider}'. Expected 'groq' or 'gemini'.",
        retryable=False,
        http_status=503,
    )


def generate_debrief(prompt: str) -> str:
    """
    Optional natural-language debrief formatter gated behind `USE_LLM_DEBRIEF=true`.
    Returns a plain-text summary; raises `LLMTranslatorError` on any error.
    """
    provider = get_active_provider()
    timeout_s = _get_timeout_seconds()

    if provider == "groq":
        api_key = os.getenv("GROQ_API_KEY", "").strip()
        if not api_key:
            raise LLMTranslatorError("missing_api_key", "GROQ_API_KEY is not configured.", http_status=503)
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise LLMTranslatorError("provider_sdk_missing", "The 'openai' package is not installed.", http_status=503) from exc
        model = os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL).strip() or DEFAULT_GROQ_MODEL
        try:
            client = OpenAI(
                api_key=api_key,
                base_url="https://api.groq.com/openai/v1",
                timeout=timeout_s,
                max_retries=1,
            )
            completion = client.chat.completions.create(
                model=model,
                temperature=0,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Summarize the timetable change JSON concisely in 2-3 sentences using only "
                            "the exact numbers provided. Do not invent metrics."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            )
            return (completion.choices[0].message.content or "").strip()
        except Exception as exc:
            raise _classify_provider_exception(exc, "groq") from exc

    if provider == "gemini":
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise LLMTranslatorError("missing_api_key", "GEMINI_API_KEY is not configured.", http_status=503)
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise LLMTranslatorError("provider_sdk_missing", "The 'google-genai' package is not installed.", http_status=503) from exc
        model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
        try:
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=int(timeout_s * 1000)),
            )
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=(
                        "Summarize the timetable change JSON concisely in 2-3 sentences using only "
                        "the exact numbers provided. Do not invent metrics."
                    ),
                    temperature=0.0,
                ),
            )
            return (getattr(response, "text", None) or "").strip()
        except Exception as exc:
            raise _classify_provider_exception(exc, "gemini") from exc

    raise LLMTranslatorError(
        "unsupported_provider",
        f"Unsupported LLM_PROVIDER '{provider}'. Expected 'groq' or 'gemini'.",
        http_status=503,
    )
