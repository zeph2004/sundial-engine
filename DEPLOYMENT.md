# Sundial Engine — Production Deployment Guide

Sundial runs as two cleanly separated, zero-bloat services:

1. **Frontend (Vercel):** Static React + TypeScript + Vite SPA built from `frontend/`, with SPA rewrites, security headers, and `/brand/*` short-TTL caching in `frontend/vercel.json`.
2. **Backend (Single-Node Container Host — Render, Railway, Fly.io, etc.):** Slim `python:3.12-slim` Docker container running FastAPI + pure-Python CSP/SA solver + ReportLab PDF generator + content-addressed revision store on a mounted persistent volume at `/data`.

---

## 1. Architecture Overview

```text
Browser / Student / Registrar
        │
        ├──► Vercel SPA (https://<your-app>.vercel.app)
        │      • Static /assets/* (immutable cache)
        │      • Swappable /brand/* SVGs (5 min revalidation)
        │
        └──► Container Host (https://<your-api>.example.com)
               • uvicorn src.api.main:app --workers 1
               • /app/brand  (copied from frontend/public/brand at build time)
               • /data       (persistent disk: /data/revisions, /data/uploads, /data/processed)
```

> **Single-node rule:** Keep **1 container instance** and **`--workers 1`**. The content-addressed revision store (`src/csp/revisions.py`) uses `threading.Lock` + POSIX `fcntl.flock` on `/data/revisions/<term_id>/.lock`, which is designed for a single node with an attached volume and keeps RAM usage lean.

---

## 2. Backend Deployment (Docker + Persistent Volume)

The root [`Dockerfile`](Dockerfile) is designed for remote Git-connected Docker builds (no local Docker build required):

1. Connect your Git repository on your container host (e.g., Render Web Service, Railway Service, or Fly.io App) and select **Docker** using the root `Dockerfile`.
2. **Attach a persistent volume** mounted at **`/data`** (minimum ~1 GB is ample for deduplicated CSV/JSON blobs and revision manifests).
3. **Volume permissions for non-root `appuser`:** The image runs as non-root `appuser` (UID `1000` on `python:3.12-slim`). Most cloud volume mounts are writable by the container user automatically; if your host mounts `/data` owned by `root:root` with `0755`, either set the platform's volume ownership/UID to `1000` or run a one-time init command (`chown -R appuser:appuser /data`). Confirm writability immediately via `GET /health` (`"storage_writable": true`).
4. **Health check path:** Point your host's HTTP health check to **`/health`** (returns `200` with `status: "ok"` when `/data` is writable, or `503` with `status: "degraded"` if unwritable).
5. **Check current provider tier limits before provisioning:** Verify RAM headroom (512 MB+ recommended for large datasets + ReportLab), persistent-disk availability on your chosen plan, and whether idle instances sleep after inactivity.

---

## 3. Environment Variable Checklist

Never place API keys, HMAC signing secrets, or admin passwords in `VITE_*` frontend variables.

### Backend Secret Vault (Container Host)

| Variable | Required in Prod | Example / Notes |
| :--- | :---: | :--- |
| `APP_ENV` | Yes | `production` (enables fail-fast secret & CORS guards and clean empty-volume boot) |
| `SUNDIAL_SECRET_KEY` | Yes | Random hex/base64 secret, **>= 16 chars** (e.g. `openssl rand -hex 32`) |
| `SUNDIAL_ADMIN_USER` | Yes | Registrar login username |
| `SUNDIAL_ADMIN_PASS` | Yes | Strong non-default password (**>= 8 chars**) |
| `CORS_ORIGINS` | Yes | Exact Vercel origin, no trailing slash (e.g. `https://<your-app>.vercel.app`) |
| `CORS_ORIGIN_REGEX` | Optional | Optional regex for Vercel preview URLs (leave blank unless needed) |
| `DATA_DIR` | Default `/data` | Persistent volume mount root |
| `REVISIONS_DIR` | Default `/data/revisions` | Revision store directory inside `/data` |
| `DEFAULT_TERM_ID` | Default `default` | Active academic term namespace |
| `BRAND_ASSETS_DIR` | Default `/app/brand` | Swappable PDF mark folder baked into container |
| `ENABLE_API_DOCS` | Default `false` | Set `true` only if you want `/docs` & `/openapi.json` exposed in production |
| `LLM_PROVIDER` | Default `groq` | `groq` or `gemini` |
| `GROQ_API_KEY` | If `groq` | Groq API key (optional — if omitted, Sliders & Solver still work cleanly) |
| `GROQ_MODEL` | Optional | Default `openai/gpt-oss-20b` |
| `GEMINI_API_KEY` | If `gemini` | Google Gemini API key |
| `GEMINI_MODEL` | Optional | Default `gemini-3.5-flash-lite` |
| `LLM_TIMEOUT_SECONDS` | Optional | Default `8.0` |
| `USE_LLM_DEBRIEF` | Optional | Default `false` (deterministic scorecard debriefs require zero extra API calls) |

### Frontend Environment (Vercel)

| Variable | Value |
| :--- | :--- |
| `VITE_API_BASE_URL` | `https://<your-backend-host>` (no trailing slash) |

---

## 4. Vercel Frontend Setup

1. Import the Git repository in Vercel.
2. Set **Root Directory** to `frontend`.
3. Confirm build settings:
   - **Framework Preset:** Vite
   - **Build Command:** `npm run build`
   - **Output Directory:** `dist`
4. Add `VITE_API_BASE_URL` pointing to your deployed backend URL and deploy.
5. Copy the live Vercel URL (`https://<your-app>.vercel.app`) into your backend's `CORS_ORIGINS` environment variable and redeploy the backend.

---

## 5. Swapping the Brand Logo in Production

All web and PDF marks load from `frontend/public/brand/`:

1. Overwrite `mark-light.svg`, `mark-dark.svg`, `mark-print.svg`, and `favicon.svg` (and optionally drop in `mark-print.png` for complex artwork in ReportLab PDFs).
2. Commit and push to `main`.
3. Both **Vercel** (serving `/brand/*` with a 5-minute cache) and the **Backend Docker build** (`COPY frontend/public/brand ./brand`) pick up the new assets automatically with zero code edits.

---

## 6. Pre-Demo Warmup & Live Verification

On hosts with idle sleep, wake the backend 1–2 minutes before a live demo:

```bash
curl -s https://<your-backend>/health
```

Run the pure-stdlib smoke suite from any machine with Python 3:

```bash
# Public + CORS + brand + auth-guard checks
python3 verify_prod.py \
  --api-url https://<your-backend> \
  --web-url https://<your-app>.vercel.app

# Full authenticated check (revisions + PDF + optional single read-only chat interpret)
SUNDIAL_ADMIN_PASSWORD="<your-pass>" python3 verify_prod.py \
  --api-url https://<your-backend> \
  --web-url https://<your-app>.vercel.app \
  --live-chat
```

After your first onboarding upload and publish, trigger a container restart/redeploy and verify `/api/revisions` and active pins persist cleanly from `/data`.

---

## 7. Backup & Rollback

- **Data backup:** Snapshot or archive `/data/revisions/` and `/data/uploads/` on a regular schedule (content-addressed blobs are immutable and deduplicated).
- **In-app timetable rollback:** Open **History** in the Registrar Studio and click **Restore** on any prior revision (append-only, reversible).
- **Frontend/Backend deployment rollback:** Promote the previous known-good deployment in Vercel or your container host dashboard.
- **Git merge rollback:** Every sprint is merged with `--no-ff`, so any release can be reverted cleanly in one command:
  ```bash
  git revert -m 1 <merge-commit-sha>
  ```
