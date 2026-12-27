#!/usr/bin/env python3
"""
Sundial Engine — Production Live Smoke-Test CLI (Pure Python Stdlib)

Usage:
  python3 verify_prod.py --api-url https://<backend> --web-url https://<frontend> [--live-chat]

Optional authenticated checks (read from environment only — never pass secrets on CLI):
  SUNDIAL_ADMIN_TOKEN      Bearer token for /api/revisions, PDF, and optional --live-chat checks
  SUNDIAL_ADMIN_PASSWORD   Admin password used with SUNDIAL_ADMIN_USER (default 'admin') to login
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


def _http(
    url: str,
    *,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: float = 15.0,
    insecure: bool = False,
) -> Tuple[int, Dict[str, str], bytes]:
    req_headers = {"User-Agent": "sundial-verify-prod/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    ctx = ssl._create_unverified_context() if insecure else ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return exc.code, hdrs, exc.read()


def _resolve_admin_token(api_base: str, timeout: float, insecure: bool) -> Optional[str]:
    direct = os.getenv("SUNDIAL_ADMIN_TOKEN", "").strip()
    if direct:
        return direct
    password = os.getenv("SUNDIAL_ADMIN_PASSWORD", "").strip()
    if not password:
        return None
    username = os.getenv("SUNDIAL_ADMIN_USER", "admin").strip() or "admin"
    payload = json.dumps({"username": username, "password": password}).encode("utf-8")
    code, _, raw = _http(
        f"{api_base}/api/auth/login",
        method="POST",
        headers={"Content-Type": "application/json"},
        body=payload,
        timeout=timeout,
        insecure=insecure,
    )
    if code != 200:
        return None
    try:
        return str(json.loads(raw.decode("utf-8")).get("access_token") or "") or None
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run read-only live production smoke checks against Sundial backend + frontend."
    )
    parser.add_argument(
        "--api-url",
        required=True,
        help="Deployed backend base URL (e.g. https://sundial-api.example.com)",
    )
    parser.add_argument(
        "--web-url",
        required=True,
        help="Deployed frontend base URL (e.g. https://sundial.vercel.app)",
    )
    parser.add_argument(
        "--live-chat",
        action="store_true",
        help="Send one read-only POST /api/chat/interpret prompt (requires admin token/password env var).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Per-request HTTP timeout in seconds (default: 15.0).",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS certificate verification (only for local self-signed proxies).",
    )
    args = parser.parse_args()

    api_base = args.api_url.strip().rstrip("/")
    web_base = args.web_url.strip().rstrip("/")
    timeout = float(args.timeout)
    insecure = bool(args.insecure)

    results: List[Tuple[str, str, str]] = []  # (status, check_name, detail)

    def record(status_tag: str, name: str, detail: str) -> None:
        results.append((status_tag, name, detail))

    # 1. GET /health
    try:
        code, _, raw = _http(f"{api_base}/health", timeout=timeout, insecure=insecure)
        if code == 200:
            data = json.loads(raw.decode("utf-8"))
            ok_health = (
                data.get("status") == "ok"
                and data.get("storage_writable") is True
                and data.get("brand_assets_present") is True
            )
            detail = (
                f"status={data.get('status')}, engine={data.get('engine_version')}, "
                f"storage_writable={data.get('storage_writable')}, "
                f"brand_assets={data.get('brand_assets_present')}, "
                f"llm={data.get('llm_provider')} (configured={data.get('llm_configured')})"
            )
            record("PASS" if ok_health else "FAIL", "Backend /health", detail)
            if ok_health and data.get("llm_configured") is False:
                record(
                    "WARN",
                    "LLM API key",
                    f"llm_configured=False for provider '{data.get('llm_provider')}'; Chat tab will stay offline.",
                )
        else:
            record("FAIL", "Backend /health", f"HTTP {code}")
    except Exception as exc:
        record("FAIL", "Backend /health", f"Request error: {exc}")

    # 2. Unauthenticated Auth Guards -> 401
    auth_checks = [
        ("GET", "/api/revisions", None),
        ("GET", "/api/revisions/diff?from=rev_0001&to=rev_0002", None),
        ("POST", "/api/chat/interpret", json.dumps({"message": "test"}).encode("utf-8")),
    ]
    auth_failures: List[str] = []
    for method, path, body in auth_checks:
        try:
            hdrs = {"Content-Type": "application/json"} if body is not None else None
            code, _, _ = _http(
                f"{api_base}{path}",
                method=method,
                headers=hdrs,
                body=body,
                timeout=timeout,
                insecure=insecure,
            )
            if code != 401:
                auth_failures.append(f"{method} {path} -> HTTP {code} (expected 401)")
        except Exception as exc:
            auth_failures.append(f"{method} {path} -> {exc}")
    if not auth_failures:
        record("PASS", "Auth guards (401)", "All 3 protected revision/chat routes rejected unauthenticated access")
    else:
        record("FAIL", "Auth guards (401)", "; ".join(auth_failures))

    # 3. Public Timetable Isolation
    try:
        pub_code, _, pub_raw = _http(f"{api_base}/api/public/timetable", timeout=timeout, insecure=insecure)
        rev_code, _, _ = _http(
            f"{api_base}/api/public/timetable?rev=rev_0001",
            timeout=timeout,
            insecure=insecure,
        )
        pub_ok = pub_code in (200, 404)
        rev_blocked = rev_code in (401, 403)
        if pub_ok and rev_blocked:
            pub_summary = f"public={pub_code}"
            if pub_code == 200:
                pj = json.loads(pub_raw.decode("utf-8"))
                pub_summary += f" (has_timetable={pj.get('has_timetable')}, rev={pj.get('revision_id')})"
            record("PASS", "Public isolation", f"{pub_summary}; unauth ?rev= blocked ({rev_code})")
        else:
            record(
                "FAIL",
                "Public isolation",
                f"public={pub_code} (expected 200/404), unauth ?rev={rev_code} (expected 401/403)",
            )
    except Exception as exc:
        record("FAIL", "Public isolation", f"Request error: {exc}")

    # 4. CORS Preflight + Content-Disposition Exposure
    try:
        pre_code, pre_hdrs, _ = _http(
            f"{api_base}/api/chat/interpret",
            method="OPTIONS",
            headers={
                "Origin": web_base,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type",
            },
            timeout=timeout,
            insecure=insecure,
        )
        acao = pre_hdrs.get("access-control-allow-origin", "")
        _, get_hdrs, _ = _http(
            f"{api_base}/health",
            method="GET",
            headers={"Origin": web_base},
            timeout=timeout,
            insecure=insecure,
        )
        expose = get_hdrs.get("access-control-expose-headers", "")
        origin_ok = acao == web_base or acao == "*"
        expose_ok = "content-disposition" in expose.lower() if expose else True
        if pre_code in (200, 204) and origin_ok and expose_ok:
            record(
                "PASS",
                "CORS preflight",
                f"OPTIONS={pre_code}, Allow-Origin={acao!r}, Expose-Headers={expose or '(none)'}",
            )
        else:
            record(
                "FAIL",
                "CORS preflight",
                f"OPTIONS={pre_code}, Allow-Origin={acao!r} (expected {web_base!r}), Expose-Headers={expose!r}",
            )
    except Exception as exc:
        record("FAIL", "CORS preflight", f"Request error: {exc}")

    # 5. Frontend SPA & Brand SVG Assets
    try:
        w_code, _, w_raw = _http(web_base, timeout=timeout, insecure=insecure)
        fav_code, _, fav_raw = _http(f"{web_base}/brand/favicon.svg", timeout=timeout, insecure=insecure)
        mk_code, _, mk_raw = _http(f"{web_base}/brand/mark-light.svg", timeout=timeout, insecure=insecure)
        w_ok = w_code == 200 and b"<html" in w_raw.lower()
        fav_ok = fav_code == 200 and b"<svg" in fav_raw.lower()
        mk_ok = mk_code == 200 and b"<svg" in mk_raw.lower()
        if w_ok and fav_ok and mk_ok:
            record("PASS", "Frontend & /brand/*", "SPA HTML=200, favicon.svg=200, mark-light.svg=200")
        else:
            record(
                "FAIL",
                "Frontend & /brand/*",
                f"SPA={w_code}, favicon.svg={fav_code}, mark-light.svg={mk_code}",
            )
    except Exception as exc:
        record("FAIL", "Frontend & /brand/*", f"Request error: {exc}")

    # 6. Optional Authenticated Checks (Revisions, PDF Export, --live-chat)
    token = _resolve_admin_token(api_base, timeout, insecure)
    if not token:
        if os.getenv("SUNDIAL_ADMIN_PASSWORD") or os.getenv("SUNDIAL_ADMIN_TOKEN"):
            record("FAIL", "Admin authentication", "Credentials env var was set, but login/token failed")
        else:
            record(
                "SKIP",
                "Authenticated checks",
                "Set SUNDIAL_ADMIN_TOKEN or SUNDIAL_ADMIN_PASSWORD env var to test revisions/PDF/chat",
            )
    else:
        auth_hdrs = {"Authorization": f"Bearer {token}"}
        try:
            r_code, _, r_raw = _http(
                f"{api_base}/api/revisions?limit=10",
                headers=auth_hdrs,
                timeout=timeout,
                insecure=insecure,
            )
            if r_code == 200:
                rdata = json.loads(r_raw.decode("utf-8"))
                refs = rdata.get("refs") or {}
                revs = rdata.get("revisions") or []
                record(
                    "PASS",
                    "Auth /api/revisions",
                    f"working={refs.get('working_rev')}, published={refs.get('published_rev')}, count={len(revs)}",
                )
                target_rev = refs.get("published_rev") or refs.get("working_rev")
                has_schedule = any(
                    r.get("rev_id") == target_rev
                    and int((r.get("metrics") or {}).get("assigned_sessions") or 0) > 0
                    for r in revs
                )
                if target_rev and has_schedule:
                    p_code, p_hdrs, p_raw = _http(
                        f"{api_base}/api/export/master-pdf?lens=cohort&rev={target_rev}",
                        headers=auth_hdrs,
                        timeout=max(timeout, 30.0),
                        insecure=insecure,
                    )
                    if p_code == 200 and p_raw.startswith(b"%PDF-"):
                        record(
                            "PASS",
                            "Auth PDF export",
                            f"rev={target_rev}, {len(p_raw)} bytes, Content-Disposition={p_hdrs.get('content-disposition', 'n/a')}",
                        )
                    else:
                        record("FAIL", "Auth PDF export", f"HTTP {p_code}, header={p_raw[:8]!r}")
                else:
                    record("SKIP", "Auth PDF export", "No solved schedule revision present yet")
            else:
                record("FAIL", "Auth /api/revisions", f"HTTP {r_code}")
        except Exception as exc:
            record("FAIL", "Auth /api/revisions", f"Request error: {exc}")

        if args.live_chat:
            try:
                c_body = json.dumps({"message": "Reduce Saturday theory classes"}).encode("utf-8")
                c_code, _, c_raw = _http(
                    f"{api_base}/api/chat/interpret",
                    method="POST",
                    headers={**auth_hdrs, "Content-Type": "application/json"},
                    body=c_body,
                    timeout=max(timeout, 20.0),
                    insecure=insecure,
                )
                if c_code == 200:
                    cdata = json.loads(c_raw.decode("utf-8"))
                    ok_chat = (
                        isinstance(cdata.get("action"), str)
                        and isinstance(cdata.get("proposed_patch"), dict)
                        and isinstance(cdata.get("assistant_reply"), str)
                    )
                    record(
                        "PASS" if ok_chat else "FAIL",
                        "Live /api/chat/interpret",
                        f"provider={cdata.get('provider_used')}, action={cdata.get('action')}, can_apply={cdata.get('can_apply')}",
                    )
                else:
                    record("FAIL", "Live /api/chat/interpret", f"HTTP {c_code}")
            except Exception as exc:
                record("FAIL", "Live /api/chat/interpret", f"Request error: {exc}")

    # Crisp summary table (zero secrets echoed)
    print("\nSundial Production Verification Summary")
    print("=" * 78)
    print(f"{'STATUS':<8} | {'CHECK':<26} | DETAILS")
    print("-" * 78)
    failed = 0
    for st, name, detail in results:
        if st == "FAIL":
            failed += 1
        print(f"{st:<8} | {name:<26} | {detail}")
    print("=" * 78)
    return 1 if failed > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
