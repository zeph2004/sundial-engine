from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
except ImportError:
    pass

from src.api import llm_client
from src.api.auth import (
    TOKEN_EXPIRY_SECONDS,
    create_access_token,
    require_admin,
    verify_admin_credentials,
)
from src.api.pdf_export import resolve_brand_assets_dir
from src.api.routes_chat import router as chat_router
from src.api.routes_export import router as export_router
from src.api.routes_onboarding import router as onboarding_router
from src.api.routes_public import router as public_router
from src.api.routes_revisions import router as revisions_router
from src.api.routes_settings import router as settings_router
from src.api.routes_solve import router as solve_router
from src.api.state import AppStateManager
from src.csp.revisions import RevisionConflictError

ENGINE_VERSION = "5.0.0"

_WEAK_SECRET_DEFAULTS = {
    "",
    "dev-secret",
    "changeme",
    "change-me",
    "change-me-in-production",
    "replace-with-long-random-secret-key",
    "sundial-dev-secret-key-change-in-production",
    "secret",
    "admin",
    "password",
}

_WEAK_PASSWORDS = {
    "",
    "admin",
    "password",
    "changeme",
    "change-me",
    "change-me-in-production",
    "sundial-admin",
    "123456",
    "12345678",
}

_DEFAULT_DEV_CORS_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
]


def get_app_env() -> str:
    return os.getenv("APP_ENV", "development").strip().lower() or "development"


def validate_production_security() -> None:
    """
    Fails fast on startup when APP_ENV=production if HMAC signing secret or
    admin credentials are missing, too short, or still set to dev defaults.
    Never logs or includes secret values in error messages.
    """
    if get_app_env() != "production":
        return

    errors: List[str] = []
    raw_secret = os.getenv("SUNDIAL_SECRET_KEY", "").strip()
    if not raw_secret or raw_secret.lower() in _WEAK_SECRET_DEFAULTS or len(raw_secret) < 16:
        errors.append(
            "SUNDIAL_SECRET_KEY must be set to a strong non-default secret (>= 16 characters) in production."
        )

    raw_user = os.getenv("SUNDIAL_ADMIN_USER", "").strip()
    if not raw_user:
        errors.append("SUNDIAL_ADMIN_USER must be explicitly configured in production.")

    raw_pass = os.getenv("SUNDIAL_ADMIN_PASS", "").strip()
    if not raw_pass or raw_pass.lower() in _WEAK_PASSWORDS or len(raw_pass) < 8:
        errors.append(
            "SUNDIAL_ADMIN_PASS must be set to a strong non-default password (>= 8 characters) in production."
        )

    if errors:
        raise RuntimeError("Production security check failed: " + " ".join(errors))


def build_cors_config() -> Dict[str, Any]:
    """
    Builds env-driven CORS middleware config:
      - Parses comma-separated CORS_ORIGINS and strips trailing slashes
      - Reads optional CORS_ORIGIN_REGEX for preview deployments
      - Exposes Content-Disposition for cross-origin Blob PDF downloads
      - Disallows wildcard '*' combined with allow_credentials=True in production
    """
    is_prod = get_app_env() == "production"
    raw_origins = os.getenv("CORS_ORIGINS", "").strip()
    if raw_origins:
        origins = [
            o.strip().rstrip("/")
            for o in raw_origins.split(",")
            if o.strip()
        ]
    else:
        origins = [] if is_prod else list(_DEFAULT_DEV_CORS_ORIGINS)

    origin_regex = os.getenv("CORS_ORIGIN_REGEX", "").strip() or None
    allow_creds = os.getenv("CORS_ALLOW_CREDENTIALS", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    if is_prod and "*" in origins and allow_creds:
        raise RuntimeError(
            "CORS configuration invalid in production: wildcard '*' cannot be combined with allow_credentials=True."
        )
    if is_prod and "*" in origins:
        allow_creds = False

    return {
        "allow_origins": origins,
        "allow_origin_regex": origin_regex,
        "allow_credentials": allow_creds,
        "allow_methods": ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        "allow_headers": ["Authorization", "Content-Type"],
        "expose_headers": ["Content-Disposition"],
    }


def _check_storage_writable(target_dir: Path) -> bool:
    """Checks persistent storage writability without creating any revision entries."""
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        fd, probe_path = tempfile.mkstemp(prefix=".health_", dir=str(target_dir))
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
        os.unlink(probe_path)
        return True
    except Exception:
        return False


def _is_llm_configured(provider: str) -> bool:
    if provider == "groq":
        return bool(os.getenv("GROQ_API_KEY", "").strip())
    if provider == "gemini":
        return bool(os.getenv("GEMINI_API_KEY", "").strip())
    return False


def _are_brand_assets_present() -> bool:
    brand_dir = resolve_brand_assets_dir()
    return (brand_dir / "mark-print.svg").is_file() or (brand_dir / "mark-print.png").is_file()


def _build_health_response(manager: AppStateManager) -> JSONResponse:
    storage_writable = _check_storage_writable(manager.revisions.term_dir)
    provider = llm_client.get_active_provider()
    llm_configured = _is_llm_configured(provider)
    brand_assets_present = _are_brand_assets_present()
    schema_version = str((manager.state.get("schema") or {}).get("schema_version", "2.0.0"))

    is_ok = storage_writable
    payload: Dict[str, Any] = {
        "status": "ok" if is_ok else "degraded",
        "engine_version": ENGINE_VERSION,
        "schema_version": schema_version,
        "storage_writable": storage_writable,
        "llm_provider": provider,
        "llm_configured": llm_configured,
        "brand_assets_present": brand_assets_present,
        # Backward-compatible summary fields
        "dataset_mode": manager.state.get("dataset_mode", "1233_clean"),
        "sessions": len(manager.state.get("sessions", [])),
        "pinned": len(manager.state.get("pinned_assignments", {})),
    }
    return JSONResponse(
        content=payload,
        status_code=status.HTTP_200_OK if is_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
    )


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = TOKEN_EXPIRY_SECONDS


class BrandingUpdateRequest(BaseModel):
    institution_name: Optional[str] = None
    semester_title: Optional[str] = None
    logo_url: Optional[str] = None


class PinSlotRequest(BaseModel):
    day: int | str = Field(..., description="Day index (0..5) or day name ('MONDAY'..'SATURDAY')")
    start_period: int = Field(..., ge=1, le=18)
    venue_id: int | str
    expected_working_rev: Optional[str] = None


class PinSessionRequest(PinSlotRequest):
    session_id: str


def create_app(state_manager: Optional[AppStateManager] = None) -> FastAPI:
    validate_production_security()
    cors_cfg = build_cors_config()

    default_docs = "false" if get_app_env() == "production" else "true"
    enable_docs = os.getenv("ENABLE_API_DOCS", default_docs).strip().lower() in {
        "1",
        "true",
        "yes",
    }

    app = FastAPI(
        title="Sundial Engine — Academic Timetabling CSP & SA Optimizer API",
        version=ENGINE_VERSION,
        description="Single-institution academic timetable solver with onboarding, settings, session pinning, revision control, and simulated annealing optimization.",
        docs_url="/docs" if enable_docs else None,
        redoc_url="/redoc" if enable_docs else None,
        openapi_url="/openapi.json" if enable_docs else None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_cfg["allow_origins"],
        allow_origin_regex=cors_cfg["allow_origin_regex"],
        allow_credentials=cors_cfg["allow_credentials"],
        allow_methods=cors_cfg["allow_methods"],
        allow_headers=cors_cfg["allow_headers"],
        expose_headers=cors_cfg["expose_headers"],
    )

    manager = state_manager or AppStateManager()
    app.state.manager = manager

    # Mount modular routers
    app.include_router(settings_router)
    app.include_router(onboarding_router)
    app.include_router(solve_router)
    app.include_router(public_router)
    app.include_router(export_router)
    app.include_router(revisions_router)
    app.include_router(chat_router)

    @app.get("/health", tags=["System"])
    def root_health_check() -> JSONResponse:
        return _build_health_response(manager)

    @app.get("/api/health", tags=["System"])
    def health_check() -> JSONResponse:
        return _build_health_response(manager)

    @app.post("/api/auth/login", response_model=TokenResponse, tags=["Authentication"])
    def login(req: LoginRequest) -> TokenResponse:
        if not verify_admin_credentials(req.username, req.password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid admin username or password.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        token = create_access_token(username=req.username)
        return TokenResponse(access_token=token)

    @app.get("/api/auth/me", tags=["Authentication"])
    def auth_me(claims: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
        return {"authenticated": True, "admin": claims}

    @app.get("/api/state", tags=["Workspace State"])
    def get_state_summary() -> Dict[str, Any]:
        return manager.get_summary()

    @app.get("/api/state/full", tags=["Workspace State"])
    def get_full_state(_admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
        return manager.state

    @app.put("/api/branding", tags=["Settings & Branding"])
    def update_branding_compat(
        req: BrandingUpdateRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
    ) -> Dict[str, Any]:
        updates = {k: v for k, v in req.model_dump().items() if v is not None or k == "logo_url"}
        return manager.update_branding(updates)

    @app.get("/api/pins", tags=["Session Pinning"])
    def list_pins() -> Dict[str, Any]:
        return {
            "pinned_count": len(manager.state.get("pinned_assignments", {})),
            "pinned_assignments": manager.state.get("pinned_assignments", {}),
        }

    @app.put("/api/pins/{session_id}", tags=["Session Pinning"])
    def upsert_pin_session(
        session_id: str,
        req: PinSlotRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
    ) -> Dict[str, Any]:
        try:
            pin_entry = manager.set_pin(
                session_id=session_id,
                day=req.day,
                start_period=req.start_period,
                venue_id=req.venue_id,
                actor=str(_admin.get("sub", "admin")),
                expected_working_rev=req.expected_working_rev,
            )
            return {"status": "pinned", "pin": pin_entry}
        except RevisionConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "revision_conflict",
                    "message": str(exc),
                    "expected_working_rev": exc.expected_working_rev,
                    "actual_working_rev": exc.actual_working_rev,
                },
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    @app.post("/api/pins", tags=["Session Pinning"])
    def pin_session(
        req: PinSessionRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
    ) -> Dict[str, Any]:
        try:
            pin_entry = manager.set_pin(
                session_id=req.session_id,
                day=req.day,
                start_period=req.start_period,
                venue_id=req.venue_id,
                actor=str(_admin.get("sub", "admin")),
                expected_working_rev=req.expected_working_rev,
            )
            return {"status": "pinned", "pin": pin_entry}
        except RevisionConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "revision_conflict",
                    "message": str(exc),
                    "expected_working_rev": exc.expected_working_rev,
                    "actual_working_rev": exc.actual_working_rev,
                },
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    @app.delete("/api/pins/{session_id}", tags=["Session Pinning"])
    def unpin_session(
        session_id: str,
        expected_working_rev: Optional[str] = None,
        _admin: Dict[str, Any] = Depends(require_admin),
    ) -> Dict[str, Any]:
        try:
            removed = manager.remove_pin(
                session_id,
                actor=str(_admin.get("sub", "admin")),
                expected_working_rev=expected_working_rev,
            )
        except RevisionConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "revision_conflict",
                    "message": str(exc),
                    "expected_working_rev": exc.expected_working_rev,
                    "actual_working_rev": exc.actual_working_rev,
                },
            ) from exc
        return {"status": "unpinned" if removed else "not_found", "session_id": session_id}

    @app.delete("/api/pins", tags=["Session Pinning"])
    def clear_all_pins(
        expected_working_rev: Optional[str] = None,
        _admin: Dict[str, Any] = Depends(require_admin),
    ) -> Dict[str, Any]:
        try:
            cleared = manager.clear_pins(
                actor=str(_admin.get("sub", "admin")),
                expected_working_rev=expected_working_rev,
            )
        except RevisionConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "revision_conflict",
                    "message": str(exc),
                    "expected_working_rev": exc.expected_working_rev,
                    "actual_working_rev": exc.actual_working_rev,
                },
            ) from exc
        return {"status": "cleared", "cleared_count": cleared}

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("src.api.main:app", host="127.0.0.1", port=8000, reload=True)
