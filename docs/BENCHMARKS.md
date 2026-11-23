# Sundial Engine — Benchmark Report

**Dataset:** Arusha Technical College (ATC) Master Timetable Benchmark (Semantic Tags + Zones)
**Engine Architecture:** Pure-Python CSP Backtracking Solver (Phase 3) + O(1) Delta Simulated Annealing Optimiser (Phase 4)
**Measurement Date:** 23 November 2026

---

## 1. Dataset Overview

Sundial operates on a declarative weekly grid (`configs/institution_schema.json`) encoded into a 108-bit integer bitmask per resource (6 days × 18 periods).

| Property | Mode A (Clean Primary) | Mode B (Full Master) |
| :--- | ---: | ---: |
| **Sessions (`\|X\|`)** | 1,233 | 1,299 |
| **Cohorts** | 121 | 121 |
| **Lecturers** | 175 | 175 |
| **Venues** | 75 | 75 |
| **Grid dimensions** | 6 days × 18 periods (108 slots) | 6 days × 18 periods (108 slots) |
| **Full-Time stream** | P1–P12 (07:30–16:55, 45 min/period) | P1–P12 (07:30–16:55, 45 min/period) |
| **Evening stream + twilight** | P13–P18 (twilight buffer P11–P12) | P13–P18 (twilight buffer P11–P12) |
| **Break boundaries** | Tea after P4, Lunch after P6 | Tea after P4, Lunch after P6 |

---

## 2. Solver & Optimiser Comparison

Every number below was freshly measured against the current `src/csp/` engine with `configs/institution_schema.json` and `configs/atc_venue_affinity.json`.

### Mode A — ATC Clean Primary Dataset (`1,233` sessions)

| Metric | Ground Truth (Hand-Built) | Phase 3 (CSP) | Phase 4 (CSP + SA) |
| :--- | ---: | ---: | ---: |
| **Runtime** | Manual (weeks) | **1,005.6 ms** | **1,785.7 ms** *(1,005.6 ms CSP + 780.0 ms SA)* |
| **Backtracks** | — | **0** | **0** |
| **Hard-constraint violations** | 5 *(unary)* | **0** | **0** |
| **Illegal room-tag placements** | — | **0** *(100% tag compliance)* | **0** *(100% tag compliance)* |
| **Soft-objective penalty** | — | 49,727.5 | **24,007.5** (**-51.7%**) |
| **Saturday-free cohorts** | 86 / 121 (71.1%) | **111 / 121 (91.7%)** | **108 / 121 (89.3%)** |
| **Saturday total sessions** | 35 | **17** | **19** |
| **Saturday Theory sessions** | 16 | 17 | **1** |
| **Evening twilight sessions** | 34 | **22** | **24** |
| **Tier-1 venue affinity** | 100.0% | **100.0%** | **99.9%** *(Tier 1A exact: 82.2%)* |

### Mode B — ATC Full Master Dataset (`1,299` sessions)

| Metric | Ground Truth (Hand-Built) | Phase 3 (CSP) | Phase 4 (CSP + SA) |
| :--- | ---: | ---: | ---: |
| **Runtime** | Manual (weeks) | **1,053.4 ms** | **1,673.6 ms** *(1,053.4 ms CSP + 620.2 ms SA)* |
| **Backtracks** | — | **0** | **0** |
| **Hard-constraint violations** | **224** *(71 lec, 71 coh, 77 ven, 5 unary)* | **0** | **0** |
| **Illegal room-tag placements** | — | **0** *(100% tag compliance)* | **0** *(100% tag compliance)* |
| **Soft-objective penalty** | — | 71,840.0 | **43,221.2** (**-39.8%**) |
| **Saturday-free cohorts** | 86 / 121 (71.1%) | **104 / 121 (86.0%)** | **101 / 121 (83.5%)** |
| **Saturday total sessions** | 40 | **39** | 41 |
| **Saturday Theory sessions** | 17 | 23 | **9** |
| **Evening twilight sessions** | 35 | **24** | 26 |
| **Tier-1 venue affinity** | 100.0% | **99.8%** | **99.0%** *(Tier 1A exact: 78.5%)* |

---

## 3. API & Noticeboard PDF Export Performance

Measured on the live FastAPI backend (`src/api/`) with ReportLab A4 Landscape rendering (`src/api/pdf_export.py`):

| Operation | Scope | Measured Latency | Payload Size |
| :--- | :--- | ---: | ---: |
| `POST /api/solve` | ATC Mode A (`1,233` sessions, Phase 3 + Phase 4 + verification + persistence) | **~1.58 s** | JSON response |
| `GET /api/public/export/pdf` | Single cohort A4 Landscape noticeboard PDF (`L7-2CS`) | **33.0 ms** | 3.8 KB (1 page) |
| `GET /api/export/master-pdf?lens=cohort` | Master Cohorts noticeboard PDF (all 121 cohorts) | **2,236.0 ms** | 324.0 KB (121 pages) |

---

## 4. Verified Invariants

All invariants are enforced continuously by the automated test suite (`python3 -m unittest discover -s tests -v`):

1. **Zero backtracks & zero hard clashes** on both ATC Mode A (`1,233` sessions) and Mode B (`1,299` sessions).
2. **Zero illegal room-tag placements** (`lecture`, `computer-lab`, `lab`, `workshop`, `studio`, `field`) and zero back-to-back same-module venue hopping.
3. **Exact O(1) delta scoring parity** between incremental Simulated Annealing updates and full soft-objective re-evaluation (including `prefer_home_zone` and `spread_module_across_days`).
4. **Hard session pinning** preserved identically across both Phase 3 CSP placement and Phase 4 Simulated Annealing optimisation.
5. **Pure Python standard library core** — `src/csp/` has zero third-party dependencies.
