#!/usr/bin/env python3
"""
Sprint 7 Verification Suite — Containerization, Production Hardening & Hosting Prep.

Checks:
  1. Production secret validation (missing/weak HMAC secret, weak admin credentials,
     no secret echoing in error messages, strong production secrets pass).
  2. Env-driven CORS parsing (trailing-slash normalization, wildcard + credentials
     rejection in production, preflight OPTIONS + Content-Disposition expose header).
  3. Lightweight /health & /api/health contract (status, engine_version, schema_version,
     storage_writable, llm_provider, llm_configured, brand_assets_present, zero secret leaks).
  4. Fresh empty persistent volume boot in APP_ENV=production (200 /health, clean
     unpublished public timetable + 404 public PDF, 401 auth guards on protected routes).
  5. Static container & hosting config checks (Dockerfile, .dockerignore,
     frontend/vercel.json, .env.example, frontend/.env.example, DEPLOYMENT.md,
     verify_prod.py syntax & --help, zero leaked secrets/institution strings).
  6. Optional local Docker build (runs only if `docker info` succeeds; otherwise skips cleanly).
  7. Dual frontend TypeScript + Vite build (with VITE_API_BASE_URL unset and set to
     an explicit HTTPS URL with trailing slash).

Zero real API keys, zero network calls, zero edits to real benchmark CSVs.
"""

from __future__ import annotations

import contextlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, Iterator, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from src.api.main import build_cors_config, create_app, validate_production_security


@contextlib.contextmanager
def temp_env(overrides: Dict[str, Optional[str]]) -> Iterator[None]:
    """Temporarily overrides os.environ keys (None removes a key) and restores on exit."""
    saved: Dict[str, Optional[str]] = {k: os.environ.get(k) for k in overrides}
    try:
        for key, value in overrides.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, prev in saved.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev


def check_1_production_secret_guard() -> None:
    sentinel_secret = "dev-secret"
    sentinel_pass = "changeme"

    # Weak HMAC secret in production must fail fast without leaking the secret value
    with temp_env(
        {
            "APP_ENV": "production",
            "SUNDIAL_SECRET_KEY": sentinel_secret,
            "SUNDIAL_ADMIN_USER": "registrar",
            "SUNDIAL_ADMIN_PASS": "StrongPass!2026#Prod",
        }
    ):
        try:
            validate_production_security()
            raise AssertionError("Expected RuntimeError for weak SUNDIAL_SECRET_KEY in production")
        except RuntimeError as exc:
            msg = str(exc)
            assert "SUNDIAL_SECRET_KEY" in msg, f"Unexpected error: {msg}"
            assert sentinel_secret not in msg, "Error message leaked secret value"

    # Short secret (< 16 chars) must fail fast without echoing it
    short_sentinel = "short-key-123"
    with temp_env(
        {
            "APP_ENV": "production",
            "SUNDIAL_SECRET_KEY": short_sentinel,
            "SUNDIAL_ADMIN_USER": "registrar",
            "SUNDIAL_ADMIN_PASS": "StrongPass!2026#Prod",
        }
    ):
        try:
            validate_production_security()
            raise AssertionError("Expected RuntimeError for short SUNDIAL_SECRET_KEY in production")
        except RuntimeError as exc:
            msg = str(exc)
            assert short_sentinel not in msg, "Error message leaked short secret"

    # Weak admin password & empty admin user must fail fast without echoing password
    with temp_env(
        {
            "APP_ENV": "production",
            "SUNDIAL_SECRET_KEY": "a" * 32,
            "SUNDIAL_ADMIN_USER": "",
            "SUNDIAL_ADMIN_PASS": sentinel_pass,
        }
    ):
        try:
            validate_production_security()
            raise AssertionError("Expected RuntimeError for weak/missing admin creds in production")
        except RuntimeError as exc:
            msg = str(exc)
            assert "SUNDIAL_ADMIN_USER" in msg and "SUNDIAL_ADMIN_PASS" in msg, msg
            assert sentinel_pass not in msg, "Error message leaked password"

    # Strong production credentials pass cleanly
    with temp_env(
        {
            "APP_ENV": "production",
            "SUNDIAL_SECRET_KEY": "prod-signing-key-with-sufficient-entropy-64chars-abcdef0123456789",
            "SUNDIAL_ADMIN_USER": "registrar",
            "SUNDIAL_ADMIN_PASS": "StrongPass!2026#Prod",
        }
    ):
        validate_production_security()

    print("[PASS] 1. Production secret guard enforces strong secrets with zero secret echoing")


def check_2_cors_config_and_preflight() -> None:
    # Trailing slash normalization
    with temp_env(
        {
            "APP_ENV": "production",
            "CORS_ORIGINS": "https://app.example.com/, https://preview.example.com///",
            "CORS_ORIGIN_REGEX": r"^https://app-[a-z0-9-]+\.vercel\.app$",
            "CORS_ALLOW_CREDENTIALS": "false",
        }
    ):
        cfg = build_cors_config()
        assert cfg["allow_origins"] == [
            "https://app.example.com",
            "https://preview.example.com",
        ], f"Unexpected origins: {cfg['allow_origins']}"
        assert "Content-Disposition" in cfg["expose_headers"]
        assert "Authorization" in cfg["allow_headers"]
        assert cfg["allow_credentials"] is False

    # Wildcard + allow_credentials=True must be rejected in production
    with temp_env(
        {
            "APP_ENV": "production",
            "CORS_ORIGINS": "*",
            "CORS_ALLOW_CREDENTIALS": "true",
        }
    ):
        try:
            build_cors_config()
            raise AssertionError("Expected RuntimeError for wildcard + credentials in production")
        except RuntimeError as exc:
            assert "wildcard" in str(exc).lower()

    # Preflight OPTIONS & GET expose-headers via TestClient
    with tempfile.TemporaryDirectory(prefix="sundial_s7_cors_") as tmp:
        tmp_path = Path(tmp)
        with temp_env(
            {
                "APP_ENV": "production",
                "SUNDIAL_SECRET_KEY": "prod-signing-key-with-sufficient-entropy-64chars-abcdef0123456789",
                "SUNDIAL_ADMIN_USER": "registrar",
                "SUNDIAL_ADMIN_PASS": "StrongPass!2026#Prod",
                "CORS_ORIGINS": "https://app.example.com/",
                "CORS_ORIGIN_REGEX": None,
                "CORS_ALLOW_CREDENTIALS": "false",
                "DATA_DIR": str(tmp_path / "data"),
                "REVISIONS_DIR": str(tmp_path / "data" / "revisions"),
                "BRAND_ASSETS_DIR": str(ROOT / "frontend" / "public" / "brand"),
                "ENABLE_API_DOCS": "false",
            }
        ):
            app = create_app()
            client = TestClient(app)

            opt = client.options(
                "/api/chat/interpret",
                headers={
                    "Origin": "https://app.example.com",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Authorization, Content-Type",
                },
            )
            assert opt.status_code in (200, 204), f"Preflight failed: {opt.status_code} {opt.text}"
            assert opt.headers.get("access-control-allow-origin") == "https://app.example.com"

            resp = client.get("/health", headers={"Origin": "https://app.example.com"})
            assert resp.status_code == 200
            expose = resp.headers.get("access-control-expose-headers", "")
            assert "Content-Disposition" in expose, f"Missing Content-Disposition in {expose!r}"

            # Docs disabled when ENABLE_API_DOCS=false
            assert client.get("/docs").status_code == 404

    print("[PASS] 2. CORS env parsing, trailing-slash strip, wildcard guard, and preflight verified")


def check_3_health_contract() -> None:
    dummy_key = "dummy-groq-secret-never-echo-987654321"
    with tempfile.TemporaryDirectory(prefix="sundial_s7_health_") as tmp:
        tmp_path = Path(tmp)
        with temp_env(
            {
                "APP_ENV": "production",
                "SUNDIAL_SECRET_KEY": "prod-signing-key-with-sufficient-entropy-64chars-abcdef0123456789",
                "SUNDIAL_ADMIN_USER": "registrar",
                "SUNDIAL_ADMIN_PASS": "StrongPass!2026#Prod",
                "DATA_DIR": str(tmp_path / "data"),
                "REVISIONS_DIR": str(tmp_path / "data" / "revisions"),
                "BRAND_ASSETS_DIR": str(ROOT / "frontend" / "public" / "brand"),
                "LLM_PROVIDER": "groq",
                "GROQ_API_KEY": dummy_key,
                "GEMINI_API_KEY": "",
            }
        ):
            app = create_app()
            client = TestClient(app)
            for path in ("/health", "/api/health"):
                res = client.get(path)
                assert res.status_code == 200, f"{path} returned {res.status_code}: {res.text}"
                assert dummy_key not in res.text, f"{path} leaked API key!"
                assert "dummy-groq-secret" not in res.text, f"{path} leaked API key prefix!"
                body = res.json()
                assert body["status"] == "ok", body
                assert body["storage_writable"] is True, body
                assert body["brand_assets_present"] is True, body
                assert body["llm_provider"] == "groq", body
                assert body["llm_configured"] is True, body
                assert body.get("engine_version"), body
                assert body.get("schema_version"), body

        # When matching provider key is empty, llm_configured must be False
        with temp_env(
            {
                "APP_ENV": "production",
                "SUNDIAL_SECRET_KEY": "prod-signing-key-with-sufficient-entropy-64chars-abcdef0123456789",
                "SUNDIAL_ADMIN_USER": "registrar",
                "SUNDIAL_ADMIN_PASS": "StrongPass!2026#Prod",
                "DATA_DIR": str(tmp_path / "data"),
                "REVISIONS_DIR": str(tmp_path / "data" / "revisions"),
                "BRAND_ASSETS_DIR": str(ROOT / "frontend" / "public" / "brand"),
                "LLM_PROVIDER": "groq",
                "GROQ_API_KEY": "",
            }
        ):
            app2 = create_app()
            res2 = TestClient(app2).get("/health")
            assert res2.status_code == 200
            assert res2.json()["llm_configured"] is False

    print("[PASS] 3. /health and /api/health contract verified with zero secret leakage")


def check_4_fresh_empty_volume_boot() -> None:
    with tempfile.TemporaryDirectory(prefix="sundial_s7_emptyvol_") as tmp:
        tmp_path = Path(tmp)
        data_dir = tmp_path / "fresh_data"
        rev_dir = data_dir / "revisions"
        assert not data_dir.exists()

        with temp_env(
            {
                "APP_ENV": "production",
                "SUNDIAL_SECRET_KEY": "prod-signing-key-with-sufficient-entropy-64chars-abcdef0123456789",
                "SUNDIAL_ADMIN_USER": "registrar",
                "SUNDIAL_ADMIN_PASS": "StrongPass!2026#Prod",
                "DATA_DIR": str(data_dir),
                "REVISIONS_DIR": str(rev_dir),
                "BRAND_ASSETS_DIR": str(ROOT / "frontend" / "public" / "brand"),
            }
        ):
            app = create_app()
            client = TestClient(app)

            # Directories auto-created
            assert data_dir.is_dir()
            assert rev_dir.is_dir()

            # Health is OK
            h = client.get("/health")
            assert h.status_code == 200 and h.json()["status"] == "ok"

            # Public timetable returns clean unpublished state (no 500)
            pub = client.get("/api/public/timetable")
            assert pub.status_code == 200, f"Public timetable failed: {pub.status_code} {pub.text}"
            pub_json = pub.json()
            assert pub_json.get("has_timetable") is False, pub_json
            assert pub_json.get("published_rev") is None, pub_json

            # Unauthenticated ?rev= override rejected
            rev_override = client.get("/api/public/timetable?rev=rev_0001")
            assert rev_override.status_code in (401, 403), f"Expected 401/403, got {rev_override.status_code}"

            # Public PDF returns clean 404 when nothing is published (no 500)
            pdf = client.get("/api/public/export/pdf?lens=cohort&id=SAMPLE_COHORT")
            assert pdf.status_code == 404, f"Expected 404 on unpublished PDF, got {pdf.status_code}"

            # Protected endpoints return 401 without bearer token
            assert client.get("/api/revisions").status_code == 401
            assert client.get("/api/revisions/diff?from=rev_0001&to=rev_0002").status_code == 401
            assert client.post("/api/chat/interpret", json={"message": "Reduce Saturday theory"}).status_code == 401

    print("[PASS] 4. Fresh empty persistent volume boots cleanly with strict public isolation & auth guards")


def check_5_static_container_and_hosting_configs() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim" in dockerfile, "Dockerfile missing python:3.12-slim base"
    assert "BRAND_ASSETS_DIR=/app/brand" in dockerfile, "Dockerfile missing BRAND_ASSETS_DIR=/app/brand"
    assert "DATA_DIR=/data" in dockerfile, "Dockerfile missing DATA_DIR=/data"
    assert "REVISIONS_DIR=/data/revisions" in dockerfile, "Dockerfile missing REVISIONS_DIR=/data/revisions"
    assert "APP_ENV=production" in dockerfile, "Dockerfile missing APP_ENV=production"
    assert "COPY frontend/public/brand ./brand" in dockerfile, "Dockerfile missing brand assets copy"
    assert "USER appuser" in dockerfile, "Dockerfile must run as non-root appuser"
    assert "--workers 1" in dockerfile, "Dockerfile must use --workers 1 for single-node flock"
    assert "${PORT:-8000}" in dockerfile, "Dockerfile must honor dynamic ${PORT:-8000}"
    assert "HEALTHCHECK" in dockerfile and "urllib.request" in dockerfile, "Dockerfile missing stdlib HEALTHCHECK"
    assert "src.api.main:app" in dockerfile, "Dockerfile missing uvicorn src.api.main:app target"

    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    for required_ignore in (
        ".git",
        ".env",
        "node_modules",
        "data/raw",
        "data/revisions",
        "data/uploads",
        "data/runtime_state.json",
        "frontend/dist",
    ):
        assert required_ignore in dockerignore, f".dockerignore missing {required_ignore!r}"
    # Ensure frontend/public/brand is NOT ignored wholesale
    ignore_lines = [ln.strip() for ln in dockerignore.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert "frontend" not in ignore_lines and "frontend/" not in ignore_lines, (
        ".dockerignore must not exclude frontend/ wholesale (needs frontend/public/brand)"
    )

    # Vercel config
    vercel_path = ROOT / "frontend" / "vercel.json"
    vercel_cfg = json.loads(vercel_path.read_text(encoding="utf-8"))
    rewrites = vercel_cfg.get("rewrites", [])
    assert any(r.get("destination") == "/index.html" for r in rewrites), "vercel.json missing SPA /index.html rewrite"
    headers = vercel_cfg.get("headers", [])
    header_sources = {h.get("source") for h in headers}
    assert any("brand" in (s or "") for s in header_sources), "vercel.json missing /brand cache headers"
    all_header_keys = {
        hdr.get("key")
        for block in headers
        for hdr in block.get("headers", [])
    }
    for sec_hdr in ("X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options"):
        assert sec_hdr in all_header_keys, f"vercel.json missing security header {sec_hdr}"

    # .env.example files
    root_env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for var in (
        "APP_ENV",
        "DATA_DIR",
        "REVISIONS_DIR",
        "CORS_ORIGINS",
        "CORS_ORIGIN_REGEX",
        "BRAND_ASSETS_DIR",
        "PORT",
        "ENABLE_API_DOCS",
        "LLM_PROVIDER",
        "GROQ_API_KEY",
        "GEMINI_API_KEY",
    ):
        assert f"{var}=" in root_env_example, f".env.example missing {var}"

    fe_env_example = (ROOT / "frontend" / ".env.example").read_text(encoding="utf-8")
    assert "VITE_API_BASE_URL=" in fe_env_example, "frontend/.env.example missing VITE_API_BASE_URL"

    # DEPLOYMENT.md
    deployment_md = (ROOT / "DEPLOYMENT.md").read_text(encoding="utf-8")
    for needle in ("verify_prod.py", "BRAND_ASSETS_DIR", "--workers 1", "VITE_API_BASE_URL", "/data"):
        assert needle in deployment_md, f"DEPLOYMENT.md missing {needle!r}"

    # Ensure zero real API key patterns or hardcoded real institution strings in Sprint 7 files
    secret_pattern = re.compile(r"(gsk_[A-Za-z0-9]{15,}|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9]{20,})")
    sprint7_files = [
        ROOT / "Dockerfile",
        ROOT / ".dockerignore",
        ROOT / "DEPLOYMENT.md",
        ROOT / "verify_prod.py",
        ROOT / ".env.example",
        ROOT / "frontend" / ".env.example",
        ROOT / "frontend" / "vercel.json",
    ]
    for path in sprint7_files:
        text = path.read_text(encoding="utf-8")
        assert not secret_pattern.search(text), f"Possible real secret detected in {path}"

    # verify_prod.py compiles and --help works cleanly
    py_compile.compile(str(ROOT / "verify_prod.py"), doraise=True)
    help_proc = subprocess.run(
        [sys.executable, str(ROOT / "verify_prod.py"), "--help"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert help_proc.returncode == 0, f"verify_prod.py --help failed: {help_proc.stderr}"
    assert "--api-url" in help_proc.stdout and "--web-url" in help_proc.stdout

    # requirements.txt has no macOS-only appnope
    reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "appnope" not in reqs.lower(), "requirements.txt still contains macOS-only appnope"

    print("[PASS] 5. Dockerfile, .dockerignore, vercel.json, .env.example, DEPLOYMENT.md, and verify_prod.py validated")


def check_6_optional_docker_build() -> None:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        print("[SKIP] 6. Docker build skipped (docker CLI not installed locally)")
        return
    info = subprocess.run([docker_bin, "info"], capture_output=True, text=True, timeout=10)
    if info.returncode != 0:
        print("[SKIP] 6. Docker build skipped (Docker daemon unavailable locally)")
        return
    build = subprocess.run(
        [docker_bin, "build", "--no-cache", "-t", "sundial-engine:sprint7-test", "."],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert build.returncode == 0, f"Docker build failed:\n{build.stdout}\n{build.stderr}"
    print("[PASS] 6. Local Docker build succeeded")


def check_7_dual_frontend_builds() -> None:
    fe_dir = ROOT / "frontend"

    # Build A: VITE_API_BASE_URL unset (default local proxy / relative /api)
    env_unset = dict(os.environ)
    env_unset.pop("VITE_API_BASE_URL", None)
    p1 = subprocess.run(
        ["npx", "tsc", "--noEmit"],
        cwd=str(fe_dir),
        env=env_unset,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert p1.returncode == 0, f"tsc failed (unset):\n{p1.stdout}\n{p1.stderr}"

    b1 = subprocess.run(
        ["npm", "run", "build"],
        cwd=str(fe_dir),
        env=env_unset,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert b1.returncode == 0, f"vite build failed (unset):\n{b1.stdout}\n{b1.stderr}"

    # Build B: VITE_API_BASE_URL set to an explicit HTTPS URL with trailing slash
    dummy_api_url = "https://api.sundial-example.test/"
    env_set = dict(os.environ)
    env_set["VITE_API_BASE_URL"] = dummy_api_url
    b2 = subprocess.run(
        ["npm", "run", "build"],
        cwd=str(fe_dir),
        env=env_set,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert b2.returncode == 0, f"vite build failed (VITE_API_BASE_URL set):\n{b2.stdout}\n{b2.stderr}"

    # Confirm bundle actually embedded the env var URL cleanly
    js_assets = list((fe_dir / "dist" / "assets").glob("*.js"))
    assert js_assets, "No built JS assets found in frontend/dist/assets"
    combined_js = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in js_assets)
    assert "https://api.sundial-example.test" in combined_js, (
        "Built bundle did not embed VITE_API_BASE_URL"
    )

    # Rebuild cleanly with VITE_API_BASE_URL unset so local dist/ stays clean
    b3 = subprocess.run(
        ["npm", "run", "build"],
        cwd=str(fe_dir),
        env=env_unset,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert b3.returncode == 0, f"clean rebuild failed:\n{b3.stdout}\n{b3.stderr}"

    print("[PASS] 7. Dual frontend builds verified (VITE_API_BASE_URL unset and explicit HTTPS URL)")


def main() -> int:
    print("============================================================")
    print("  Sundial Engine — Sprint 7 Verification Suite")
    print("============================================================")
    check_1_production_secret_guard()
    check_2_cors_config_and_preflight()
    check_3_health_contract()
    check_4_fresh_empty_volume_boot()
    check_5_static_container_and_hosting_configs()
    check_6_optional_docker_build()
    check_7_dual_frontend_builds()
    print("============================================================")
    print("  ALL SPRINT 7 CHECKS PASSED")
    print("============================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
