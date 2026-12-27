<div align="center">

```text
                                   \          |          /                                   
                                    \     .─█████─.     /                                    
                              `.     \ .─'  ░░░░░  `─. /     .'                              
                                `─.  ██  ░░░░░░░░░░░  ██  .─'                                
                                  .─'  ░░░░░░ ▲ ░░░░░░  `─.                                  
                                 ╱   ░░░░░░░░ ║ ░░░░░░░░   ╲                                 
                      ─────────███ ░░░░░░░░░░ ║ ░░░░░░░░░░ ███─────────                      
                  ════════════╡  S U N D I A L - E N G I N E  ╞════════════                  
                      ─────────███ ░░░░░░░░░░ ║ ░░░░░░░░░░ ███─────────                      
                                 ╲   ░░░░░░░░ ║ ░░░░░░░░   ╱                                 
                                  `─.  ░░░░░░ ▼ ░░░░░░  `─.                                  
                                .─'  ██  ░░░░░░░░░░░  ██  .─'                                
                              .'     / `─.  ░░░░░  .─' \     `.                              
                                    /     `─█████─'     \                                    
                                   /          |          \                                   
                [ First-Principles CSP & Optimization Timetabling Engine ]                 
```

</div>

# Sundial Engine (v5.0)

**Sundial Engine** is an institution-agnostic **University Course Timetabling CSP & Optimization Engine** built on a pure-Python stdlib solver (`src/csp/`), declarative JSON rules (`schema_version: 2.0.0`), an append-only content-addressed revision store, an optional provider-agnostic neuro-symbolic chat assistant (**Groq** primary with Zero Data Retention / **Gemini** fallback), a **React / Vite** Registrar Studio, clean minimal **A4 Landscape PDF** exports, and production **Docker + Vercel** deployment configs.

Every institutional rule—calendar grid, breaks, Full-Time/Evening streams, venue tags and zones, departmental affinity pools, global soft-constraint weights, parameterized entity rules, and Simulated Annealing parameters—lives declaratively in `configs/institution_schema.json`.

---

## Key Features

- **2-Stage Solving Pipeline (`src/csp/` — 100% pure Python stdlib):**
  1. **Phase 3 — Exact CSP Solver (`solver.py`):** Encodes the `6 days × 18 periods` (`108`-slot) weekly grid into a Python integer bitmask for $O(1)$ overlap checks. Uses weekday-aware MRV + conflict-graph degree + block-duration ordering, semantic venue tag matching (`tags` / `required_tag`), 3-tier departmental venue affinity, a hard no-back-to-back same-module venue-hopping invariant, optional cross-campus travel lock (`forbid_adjacent_zone_switch`), a strict 2-condition Saturday fallback (Mon–Fri default), and reversible eager forward checking (`undo_log`, zero `deepcopy`).
  2. **Phase 4 — Pluggable Soft-Constraint Optimiser (`optimizer.py`):** Declarative JSON-configured `@register_soft_constraint` registry with 9 built-in rules (including `prefer_home_zone` and `spread_module_across_days`) plus custom runtime rules, optimised via hard-constraint-preserving **Simulated Annealing** (`40,000` iterations) with $O(1)$ incremental $\Delta E$ scoring.
- **Parameterized Entity Rules, Preflight Diagnostics & Entity Resolver (`src/csp/rules.py`, `src/csp/entity_resolver.py`):**
  - **Three Generic Unary Primitives (`entity_rules` in Schema v2):** `time_window_rule` (`block` / `avoid` / `prefer` over days and optional periods), `venue_tag_rule` (`match: "all" | "any"` with optional `applies_to_session_types`), and `venue_exclusion_rule` (blocked `venue_ids` or `campus_zones`) supporting `hard` and `soft` modes.
  - **Unified Stage 1 + Stage 2 Enforcement:** Shared compatibility predicate across CSP domain filtering and SA moves/swaps, matching co-lecturers (any lecturer on a session) and shared/combined sessions (`include_shared_sessions`). Hard entity rules override historical Tier-1 room affinity and protect targets even when Saturday fallback activates.
  - **Upgraded Preflight Checks & $O(1)$ SA Delta Scoring:** Pre-solve diagnostics catch missing venue metadata (`missing_tag_metadata`, e.g., `ground_floor`), empty tag intersections, partial-coverage breakdowns by session type, and post-block slot deficits. Soft entity rules pre-index once per SA run for $O(1)$ $\Delta E$ scoring and report per-rule breakdowns in the SA scorecard. Legacy configs upgrade automatically via `migrate_config()`.
  - **Local Stdlib `EntityResolver`:** Resolves messy user queries for lecturers, cohorts, venues, sessions, and accessibility tags via normalized/fuzzy stdlib matching—returning deterministic `resolved`, `ambiguous` (ranked candidates), `not_found`, or `missing_tag_metadata` results without external NLP packages.
- **In-App Timetable Version Control (`src/csp/revisions.py`):**
  - Append-only, content-addressed revision store scoped per academic term (`data/revisions/<term_id>/`), deduplicating CSV datasets and canonical JSON snapshots (`config`, `pins`, `schedule`, `scorecard`) by SHA-256.
  - Atomic writes (`temp` + `fsync` + `os.replace`) guarded by thread lock + POSIX `fcntl.flock`, separating mutable draft **`working_rev`** from public **`published_rev`**.
  - Supports named checkpoint tags (plus automatic `pre-upload-<UTC>` snapshots before CSV uploads), append-only reversible `restore`, domain-semantic `diff` (datasets, global/entity rules, pins, schedule moves capped at 200, and scorecard deltas), draft pruning with orphan-blob GC, and optimistic concurrency via `expected_working_rev` (`HTTP 409 Conflict`).
- **Neuro-Symbolic Natural-Language Assistant (`src/api/llm_client.py`, `src/api/chat_compiler.py`):**
  - Thin provider-agnostic adapter (**Groq** OpenAI-compatible primary, ZDR recommended; **Gemini** `google-genai` fallback) with lazy SDK imports—zero local ML weights or heavy agent frameworks.
  - Enforces a flat, strict JSON schema (`ConfigDict(extra="forbid")`), weight clamping (`0..100`), English/Swahili code-switching, and privacy-minimal prompts (schema + compact dataset counts only—no personal rosters sent to the model).
  - Read-only `/api/chat/interpret` previews patches, resolves entities locally, and flags ambiguities, unsupported requests, or preflight warnings. Confirmed `/api/chat/apply` runs fast **SA warm-start** (`sa_warm_start`, zero CSP backtracks) for soft-only edits or **full CSP + SA** (`full_csp_sa`) for hard edits, commits a `chat_apply` revision, returns a grounded deterministic debrief, and pairs with one-click append-only `/api/chat/undo`.
- **Semantic Venue Tags, Multi-Campus Zones & Optional Seat Capacity (`venue_rules`):**
  - **Tags:** Every venue carries semantic `tags` (e.g., `lecture`, `computer-lab`, `science-lab`, `workshop`, `studio`, `field`) and every session resolves a `required_tag` (explicit or mapped via `default_tag_by_session_type`), guaranteeing zero illegal room placements across any institution.
  - **Multi-Campus / College Zones:** Venues carry an optional `zone` and cohorts carry an optional `home_zone`. Enable `prefer_home_zone` to keep cohorts inside their home college and `forbid_adjacent_zone_switch` to prevent impossible back-to-back cross-campus transitions.
  - **Optional Seat Capacity:** Toggle `enforce_capacity` in Institution Settings with configurable `capacity_overflow_tolerance` (0–50%) when `cohorts.csv` provides `student_count` and `venues.csv` provides `capacity`. Institutions without headcount data leave capacity enforcement off with zero friction.
- **Course Allocations (`hours_per_week`) & Config-Driven Auto-Chunker (`src/api/chunker.py`):** Registrars can upload weekly course hours (`hours_per_week`), `weekly_periods`, or legacy pre-split `duration_periods`. Sundial automatically converts hours using the institution's period duration and splits them into balanced teaching blocks using `schema_config.session_chunking` (configurable per session type in Institution Settings, with optional per-row `split_override` such as `3+3` and non-blocking rounding notices).
- **Theory-Only & Multi-Campus Institution Support:** Pre-flight validation and solving cleanly handle Theory-only colleges, technical institutes, and multi-college universities.
- **Registrar Solver Studio (`/studio`) & Public Lookup Isolation (`/`):**
  - **Interactive Session Pinning:** Click any timetable block to lock/unlock it in its exact `(day, start_period, venue_id)` slot across both Phase 3 and Phase 4, with instant 108-bit clash validation and one-click *Clear all pins*.
  - **Docked Soft-Constraint Drawer (`Sliders | Chat`):** Tune global priorities on the **Sliders** tab (with live pending-value highlights) or describe changes in natural language on the **Chat** tab—complete with pending-patch preview cards, collapsed read-only patch inspection, clickable clarification/ambiguity chips, inline Before → After scorecard deltas, **Apply & Optimize**, and **Undo**.
  - **Revision History, Semantic Diff & `409` Sync:** Header revision status indicator (`PUBLISHED` / `DRAFT` / `UNPUBLISHED`) opens the slide-over **History & Diff** drawer with a vertical timeline rail, `Diff vs Published` and arbitrary two-revision comparison, named checkpoint tagging, authenticated Blob `Preview PDF`, append-only `Restore`, violation-gated `Publish`, and a studio-wide `409 Conflict` reload-and-sync banner.
  - **Scorecard & Saturday Transparency Modal:** Displays Before (Phase 3) vs. After (Phase 4) penalty breakdowns and Condition 1/2 explanations for every cohort with Saturday sessions.
  - **Public Lookup Isolation (`/`):** Strictly serves `published_rev` only (never exposing draft edits or unauthenticated `?rev=` overrides), with a clean empty state before the first publish.
- **Brand System (`v2.1`) & Swappable Logo Contract:**
  - Light `#FFFFFF` top navigation bar over a `#F6F7F9` mist workspace, Meridian Yellow (`#FFD400`) focal accents paired strictly with `#0F172A` ink (never yellow text on white), scoped semantic accents (Emerald, Crimson, Ochre, Cobalt, Teal, Violet), rounded `6–16px` geometry, and `IBM Plex Sans` / `IBM Plex Mono` typography. See [`BRAND_GUIDELINES.md`](BRAND_GUIDELINES.md).
  - All web, favicon, and PDF logos live behind fixed asset paths in [`frontend/public/brand/`](frontend/public/brand/README.md) (`mark-light.svg`, `mark-dark.svg`, `mark-print.svg`, `favicon.svg`) and `<BrandMark />`—replacing the brand mark is a pure file overwrite with zero code edits.
- **Clean Minimal Noticeboard A4 Landscape PDF Exports (`src/api/pdf_export.py`):**
  - Calm, print-ready B&W-safe noticeboard layout free of diagonal hatching, dashed grid borders, and heavy solid boxes: thin `#CBD5E1` interior gridlines, soft tonal session tints with `1.5pt` left accent bars, `>= 8pt` readable fonts, max 3-line scannable cells (`Code · Type / Venue / Lecturer`), dedicated shaded **TEA** and **LUNCH** break columns, a synchronized `LEC` / `LAB` / `TUT` / `PIN` legend strip, and `Page X of Y` footers.
  - Supports unauthenticated **Public Single PDF** (`published_rev`), authenticated draft/revision `?rev=` preview, and protected **Master Bulk PDF** (*All Cohorts*, *All Lecturers*, or *All Venues*).

---

## Verified Benchmarks (ATC Dataset)

Evaluated on the **Arusha Technical College (ATC)** master timetable (`75` venues, `175` lecturers, `121` active cohorts, `18` periods/day) with baseline `entity_rules: []`. See **[`docs/BENCHMARKS.md`](docs/BENCHMARKS.md)** for the full breakdown including Phase 3 vs. Phase 4 comparisons and API/PDF latency.

| Metric | Mode A: Clean Primary (`1,233` sessions) | Mode B: Full Master (`1,299` sessions) | Raw ATC Ground Truth (`1,299` sessions) |
| :--- | :---: | :---: | :---: |
| **Phase 3 CSP Solve Time** | `1,005.6 ms` | `1,053.4 ms` | Human-authored |
| **Phase 4 SA Optimization (`40,000` iter)** | `780.0 ms` (`1.79 s` total) | `620.2 ms` (`1.67 s` total) | — |
| **Backtracks** | **`0`** | **`0`** | — |
| **Hard Constraint Violations** | **`0`** (`0` Lec / `0` Coh / `0` Ven) | **`0`** (`0` Lec / `0` Coh / `0` Ven) | `224` (`71` Lec / `71` Coh / `77` Ven / `5` Unary) |
| **Illegal Room-Tag Placements** | **`0`** (`100%` tag compliance) | **`0`** (`100%` tag compliance) | — |
| **Soft-Objective Reduction (SA)** | **`-51.7%`** (`49,727.5` $\to$ `24,007.5`) | **`-39.8%`** (`71,840.0` $\to$ `43,221.2`) | — |
| **100% Saturday-Free Cohorts (Phase 3 / Phase 4)** | **`111 / 121` (`91.7%`)** / `108 / 121` (`89.3%`) | **`104 / 121` (`86.0%`)** / `101 / 121` (`83.5%`) | `86 / 121` (`71.1%`) |
| **Saturday Theory Sessions (Phase 4)** | **`1`** *(down from 17)* | **`9`** *(down from 23)* | `17` |
| **Tier-1 Departmental Venue Affinity** | **`99.9%`** *(Tier 1A exact: `82.2%`)* | **`99.0%`** *(Tier 1A exact: `78.5%`)* | `100.0%` |
| **Noticeboard PDF Export (`v1.0` baseline)** | `33.0 ms` (single) / `2.24 s` (121-page master) | — | — |

> *Note: Solve metrics above reflect the baseline configuration (`entity_rules: []`). Noticeboard PDF export timings reflect the original `v1.0` benchmark in `docs/BENCHMARKS.md` and were not re-benchmarked after the clean minimal PDF redesign.*

---

## Repository Structure

```text
sundial-engine/
├── .env.example                     # Backend environment variable template (auth, CORS, storage, LLM)
├── BRAND_GUIDELINES.md              # Sundial v2.1 design system, color contrast, radii & PDF print spec
├── DEPLOYMENT.md                    # Production deployment guide (Docker backend + Vercel frontend)
├── Dockerfile                       # Slim python:3.12-slim non-root container (--workers 1, /data volume)
├── .dockerignore                    # Container build exclusions (excludes .env, data/raw, runtime state)
├── requirements.txt                 # Lean cross-platform Python runtime dependencies
├── verify_prod.py                   # Pure-stdlib live deployment smoke-test CLI (--api-url, --web-url)
├── configs/
│   ├── institution_schema.json      # Schema v2.0.0: grid, streams, venue rules, soft constraints, entity_rules & SA config
│   └── atc_venue_affinity.json      # 3-tier departmental venue affinity & hard lab sub-pools
├── data/
│   ├── raw/atc/                     # Raw ATC benchmark JSON datasets (dev first-boot preload only; excluded from Docker)
│   └── processed/                   # Runtime app_state.json (gitignored) & view data bundle
├── docs/
│   ├── BENCHMARKS.md                # Full Mode A / Mode B & API/PDF benchmark report
│   └── EDA_FINDINGS.md              # Initial dataset exploratory analysis notes
├── src/
│   ├── csp/                         # 100% pure Python 3 stdlib engine (zero external solver deps)
│   │   ├── domain.py                # Declarative domain builder & pre-flight checks (tags, capacity, slot deficits)
│   │   ├── constraints.py           # Conflict graph builder & ground-truth clash auditor
│   │   ├── affinity.py              # 3-tier venue affinity resolver & specialized lab lock
│   │   ├── rules.py                 # Schema v2 entity rule models, migrate_config() & shared compatibility predicate
│   │   ├── entity_resolver.py       # Pure-Python fuzzy resolver for lecturers, cohorts, venues, sessions & tags
│   │   ├── revisions.py             # Content-addressed append-only revision store (SHA-256, flock, diff, GC)
│   │   ├── solver.py                # Phase 3 108-bit backtracking CSP solver with pinning & hard entity rules
│   │   └── optimizer.py             # Phase 4 pluggable soft-constraint engine & O(1) delta SA optimizer
│   ├── api/                         # Self-hosted FastAPI backend
│   │   ├── main.py                  # App factory, production security guards, env CORS, /health & auth/pin routes
│   │   ├── auth.py                  # Stateless HMAC-SHA256 single-admin bearer auth (24h expiry)
│   │   ├── state.py                 # Thread-safe workspace manager & revision store bridge (DATA_DIR / REVISIONS_DIR)
│   │   ├── chunker.py               # hours_per_week -> balanced session auto-chunker
│   │   ├── pdf_export.py            # ReportLab clean minimal A4 Landscape PDF renderer (BRAND_ASSETS_DIR)
│   │   ├── llm_client.py            # Provider-agnostic Groq / Gemini translator with strict flat Pydantic schema
│   │   ├── chat_compiler.py         # Prompt builder, entity resolution, patch validator & deterministic debriefs
│   │   ├── routes_chat.py           # /api/chat/{interpret,apply,undo} routes (SA warm-start & full CSP+SA)
│   │   ├── routes_revisions.py      # /api/revisions* history, diff, checkpoint, restore & publish routes
│   │   ├── routes_settings.py       # Branding, logo upload & schema configuration routes
│   │   ├── routes_onboarding.py     # Independent CSV/JSON upload, templates, auto-tagging & validation routes
│   │   ├── routes_solve.py          # Phase 3 + Phase 4 solve endpoint & Saturday explanations
│   │   ├── routes_export.py         # Public published_rev single PDF, authenticated ?rev= preview & Master Bulk PDF
│   │   └── routes_public.py         # Public unauthenticated timetable consumer pinned to published_rev
│   └── viz/                         # Standalone static HTML timetable exporter & viewer
├── frontend/                        # React 19 + TypeScript + Vite web application
│   ├── .env.example                 # Frontend env template (VITE_API_BASE_URL)
│   ├── vercel.json                  # Vercel SPA rewrites, security headers & /assets / /brand cache rules
│   ├── vite.config.ts               # Dev proxy (/api -> http://localhost:8000)
│   ├── public/brand/                # Swappable logo assets (mark-light, mark-dark, mark-print, favicon + README.md)
│   └── src/
│       ├── api/client.ts            # Typed fetch wrapper with VITE_API_BASE_URL, Bearer auth, 409 handling & Blob PDFs
│       ├── styles/tokens.css        # Sundial v2.1 CSS custom properties (palette, radii, typography, focus rings)
│       ├── components/              # BrandMark, CardioidBackdrop, TimetableGrid, SearchableSelect, ConstraintDrawer,
│       │                            # ConstraintChat, HistoryDrawer, DiffPanel, SolveDetailsModal
│       └── pages/                   # PublicLookup (/), AdminLogin (/login), StudioShell (/studio),
│                                    # SolverStudio, DataOnboarding, InstitutionSettings
├── scripts/
│   ├── verify_sprint2.py            # Live HTTP API & solve smoke tests
│   ├── verify_sprint3.py            # Entity rules, preflight diagnostics, SA delta parity & EntityResolver tests
│   ├── verify_sprint4.py            # RevisionStore, chat compiler, auth guards & warm-start E2E tests
│   ├── verify_sprint5.py            # v2.1 WCAG contrast, palette/radii sweep, logo swap & PDF checks
│   ├── verify_sprint6.py            # Full Studio lifecycle, History/Diff UI & public isolation verification
│   └── verify_sprint7.py            # Production secret guard, CORS, /health, empty volume & dual frontend builds
└── tests/
    ├── test_chunker.py              # Course allocation auto-chunker & Theory-only API tests
    ├── test_optimizer.py            # Phase 4 soft-constraint & SA unit tests
    ├── test_pdf_export.py           # Public single PDF & protected Master Bulk PDF tests
    ├── test_pinning_and_api.py      # Session pinning, auth, state & API unit tests
    ├── test_solver_invariants.py    # Mode A/B 0-backtrack, delta parity & pinning invariant tests
    ├── test_tags_zones_capacity.py  # Semantic venue tags, multi-campus zones & optional capacity tests
    └── test_venue_affinity_csv.py   # Uploaded CSV lab affinity routing tests
```

---

## API Reference (`src/api/`)

Interactive OpenAPI / Swagger UI documentation is available in development at **`http://localhost:8000/docs`** (ReDoc at `http://localhost:8000/redoc`; disabled by default when `APP_ENV=production` unless `ENABLE_API_DOCS=true`).

### Health, Public Consumer & PDF Exports

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/health`, `/api/health` | Public | Lightweight `200`/`503` health check returning `status`, `engine_version`, `schema_version`, `storage_writable`, `llm_provider`, `llm_configured`, `brand_assets_present`, plus dataset/session/pin counts. |
| `GET` | `/api/public/timetable` | Public* | Serves `published_rev` only (branding, grid config, sorted `entities`, scheduled `sessions`, or clean empty state if unpublished). Optional `?rev=<rev_id>` preview requires Admin Bearer (`401` otherwise). |
| `GET` | `/api/public/logo` | Public | Serves the uploaded institution logo image (`404` if none uploaded). |
| `GET` | `/api/public/export/pdf` | Public* | Downloads a single-page A4 Landscape noticeboard PDF (`?lens=cohort\|lecturer\|venue&id=<id>`) from `published_rev`. Optional `?rev=<rev_id>` preview requires Admin Bearer (`401` otherwise). |
| `GET` | `/api/export/master-pdf` | Admin Bearer | Downloads a multi-page A4 Landscape Master PDF for all entities (`?lens=cohort\|lecturer\|venue`, optional `?rev=<rev_id>`). |

### Authentication & Workspace State

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/auth/login` | Public | Verifies single-admin credentials and returns a 24-hour HMAC-SHA256 bearer token. |
| `GET` | `/api/auth/me` | Admin Bearer | Validates the bearer token and returns the authenticated admin claims. |
| `GET` | `/api/state` | Public | Returns compact workspace summary metadata. |
| `GET` | `/api/state/full` | Admin Bearer | Returns the full persisted working workspace state. |

### Revision Control & Publishing

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/revisions` | Admin Bearer | Returns `refs` (`working_rev`, `published_rev`, `tags`) and revision history (`?limit=50`). |
| `GET` | `/api/revisions/diff` | Admin Bearer | Semantic diff between two revisions (`?from=<rev_a>&to=<rev_b>`): datasets, rules, pins, schedule moves (capped at 200), and scorecard deltas. |
| `GET` | `/api/revisions/{rev_id}` | Admin Bearer | Returns a single revision manifest (optional `?include_payloads=true`). |
| `POST` | `/api/revisions/checkpoint` | Admin Bearer | Tags a revision (`{ label, rev_id? }`, defaulting to `working_rev`) to protect it from draft pruning. |
| `POST` | `/api/revisions/{rev_id}/restore` | Admin Bearer | Append-only rollback creating a new HEAD from `rev_id` (`{ expected_working_rev?, note? }`; returns `409` on stale revision). |
| `POST` | `/api/revisions/{rev_id}/publish` | Admin Bearer | Advances `published_rev` and prunes old unstarred drafts (`keep_recent=40`). Returns `422` if `hard_violations > 0` unless `allow_violations: true`. |

### Natural-Language Constraint Chat

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/chat/interpret` | Admin Bearer | Read-only translation of `{ message, expected_working_rev? }` into a validated pending patch, entity resolutions, clarifications, and preflight warnings (zero workspace mutation; `409` on stale revision). |
| `POST` | `/api/chat/apply` | Admin Bearer | Re-validates `{ proposed_patch, summary?, expected_working_rev?, max_iterations? }`, runs `sa_warm_start` (soft-only edits) or `full_csp_sa` (hard edits), commits a `chat_apply` revision, and returns diff + deterministic debrief (`409` on conflict, `422` on preflight/UNSAT). |
| `POST` | `/api/chat/undo` | Admin Bearer | Append-only restore to `{ target_rev_id? }` (defaults to current `working_rev`'s parent; supports `expected_working_rev` / `409`). |

### Institution Settings & Branding

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/settings` | Admin Bearer | Returns `branding` and `schema_config` from active workspace state. |
| `PUT` | `/api/settings/branding` | Admin Bearer | Updates `institution_name` and `semester_title` and persists state. *(Compat alias: `PUT /api/branding`.)* |
| `POST` | `/api/settings/logo` | Admin Bearer | Uploads a PNG/JPG/SVG/WEBP logo (max 2 MB) to `data/uploads/logo.<ext>` and sets `logo_url`. |
| `PUT` | `/api/settings/schema` | Admin Bearer | Validates and persists `schema_config` (`400` on invalid schema, optional `expected_working_rev` -> `409`, commits `update_settings` revision). |
| `POST` | `/api/settings/schema/reset` | Admin Bearer | Resets `schema_config` back to `configs/institution_schema.json`. |

### Data Onboarding & Pre-Flight Validation

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/onboarding/status` | Admin Bearer | Returns filename, row count (`row_count` + `input_rows` if expanded), timestamp, and source per entity (`venues`, `lecturers`, `cohorts`, `sessions`). |
| `GET` | `/api/onboarding/templates/{entity}` | Admin Bearer | Downloads a CSV template (`venues` with `tags`/`zone`, `lecturers`, optional `cohorts` with `student_count`/`home_zone`, or `sessions` with `hours_per_week` & `required_tag`). |
| `POST` | `/api/onboarding/upload/{entity}` | Admin Bearer | Uploads a `.csv` or `.json` file (`venues`, `lecturers`, `cohorts`, `sessions`), auto-tags the prior `working_rev` as `pre-upload-<UTC>`, and commits an `upload_csv` revision. |
| `DELETE` | `/api/onboarding/cohorts` | Admin Bearer | Clears optional cohort metadata (`student_count` / `home_zone`) without affecting venues, lecturers, or sessions. |
| `POST` | `/api/onboarding/validate` | Admin Bearer | Runs pigeonhole pre-flight, semantic tag coverage, entity-rule diagnostics, optional seat capacity, and referential integrity checks. |

### Solver & Session Pinning

| Method | Endpoint | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/solve` | Admin Bearer | Validates data, runs Phase 3 CSP + Phase 4 SA (honoring active pins), commits a `solve` revision (supports `expected_working_rev` -> `409`), and returns KPIs, scorecard, and Saturday explanations. |
| `GET` | `/api/pins` | Public | Lists all currently pinned sessions and their locked `(day, start_period, venue_id)` slots. |
| `PUT` | `/api/pins/{session_id}` | Admin Bearer | Validates (unary + pairwise 108-bit clash check), pins `session_id` to `(day, start_period, venue_id)`, and commits a `pin_change` revision (supports `expected_working_rev` -> `409`). *(Also accepts `POST /api/pins` with `session_id` in the body.)* |
| `DELETE` | `/api/pins/{session_id}` | Admin Bearer | Removes the pin for a specific `session_id` (optional `?expected_working_rev=` -> `409`). |
| `DELETE` | `/api/pins` | Admin Bearer | Clears all active session pins (optional `?expected_working_rev=` -> `409`). |

---

## How to Run Locally

### 1. Prerequisites
- **Python 3.12+** (`Dockerfile` targets `python:3.12-slim`; tested locally on Python `3.14.3` in `.venv`)
- **Node.js 18+** and `npm` (tested locally on Node `v22.23.2`)

### 2. Backend Setup & Start (FastAPI)

```bash
# Activate virtual environment and install dependencies
source .venv/bin/activate
pip install -r requirements.txt

# Copy environment template and adjust values locally
cp .env.example .env

# Start FastAPI backend on http://localhost:8000 (Swagger docs at /docs)
uvicorn src.api.main:app --reload --port 8000
```

**Environment Variables (`.env` / `.env.example`):**
- **Required for production / auth:** `APP_ENV` (`development` default), `SUNDIAL_ADMIN_USER`, `SUNDIAL_ADMIN_PASS`, `SUNDIAL_SECRET_KEY` (must be non-default and `>= 16` chars in production), `CORS_ORIGINS`, optional `CORS_ORIGIN_REGEX`, `DATA_DIR`, `REVISIONS_DIR`, `DEFAULT_TERM_ID`, `BRAND_ASSETS_DIR`, `ENABLE_API_DOCS`.
- **Optional AI Chat Assistant:** `LLM_PROVIDER` (`groq` default or `gemini`), `GROQ_API_KEY`, `GROQ_MODEL` (`openai/gpt-oss-20b`), `GEMINI_API_KEY`, `GEMINI_MODEL` (`gemini-3.5-flash-lite`), `LLM_TIMEOUT_SECONDS` (`8.0`), `USE_LLM_DEBRIEF` (`false`).
  - Sundial runs completely without AI keys—all scheduling, revision control, PDF exports, and **Sliders** work offline; only `/api/chat/interpret` uses an LLM key.
  - When using real institutional constraint prompts on Groq, enable **Zero Data Retention (ZDR)** in your Groq organization settings.

In development (`APP_ENV=development`), first boot automatically preloads the ATC Clean Primary Dataset (Mode A, `1,233` sessions) and initializes `rev_0001` in `data/revisions/default/`. In production (`APP_ENV=production`) or when `data/raw/` is absent, the backend boots cleanly into an empty unpublished workspace ready for onboarding uploads.

### 3. Frontend Setup & Start (React + Vite)

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

`VITE_API_BASE_URL` (documented in `frontend/.env.example`) is optional locally—when unset, Vite on **`http://localhost:5173`** proxies `/api/*` requests directly to `http://localhost:8000`:
- Public Timetable Front Door & PDF Download: `http://localhost:5173/`
- Registrar Login: `http://localhost:5173/login`
- Protected Registrar Studio: `http://localhost:5173/studio`

### 4. Swapping the Logo

To replace the Sundial brand mark across the web header, login screen, favicon, and ReportLab PDFs without touching code, overwrite the fixed SVG assets in [`frontend/public/brand/`](frontend/public/brand/README.md) (`mark-light.svg`, `mark-dark.svg`, `mark-print.svg`, `favicon.svg`, or an optional `mark-print.png` for complex print artwork). See [`frontend/public/brand/README.md`](frontend/public/brand/README.md) for `viewBox` and export specifications.

### 5. Standalone Engine, Tests & Verification Scripts

```bash
# Run standalone pure-Python CSP + SA benchmark (Mode A & Mode B)
python3 src/csp/solver.py

# Run the unit test suite (30 tests across solver, chunker, tags/zones/capacity, optimizer, API & PDFs)
python3 -m unittest discover -s tests -v

# Run sprint verification suites (Sprints 3–7 run locally without needing a live server; Sprint 2 targets localhost:8000)
python3 scripts/verify_sprint3.py
python3 scripts/verify_sprint4.py
python3 scripts/verify_sprint5.py
python3 scripts/verify_sprint6.py
python3 scripts/verify_sprint7.py

# Type-check and build production frontend bundle
cd frontend && npx tsc --noEmit && npm run build
```

---

## Deployment

Sundial is ready for split static + container hosting: deploy **`frontend/`** to **Vercel** (configured via [`frontend/vercel.json`](frontend/vercel.json) and `VITE_API_BASE_URL`) and the FastAPI backend via the root **[`Dockerfile`](Dockerfile)** (`python:3.12-slim`, non-root `appuser`, single worker `--workers 1`, persistent volume mounted at `/data` for `DATA_DIR` / `REVISIONS_DIR`, and `BRAND_ASSETS_DIR=/app/brand`). After deploying, validate the live stack with `python3 verify_prod.py --api-url <backend-url> --web-url <frontend-url>`.

See **[`DEPLOYMENT.md`](DEPLOYMENT.md)** for full environment checklists, volume permission notes, CORS setup, production logo updates, and backup/rollback procedures.
