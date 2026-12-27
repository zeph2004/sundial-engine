export interface Branding {
  institution_name: string;
  semester_title: string;
  logo_url: string | null;
}

export interface PeriodSlot {
  period: number;
  start: string;
  end: string;
  stream: string;
}

export interface StreamBoundaries {
  full_time_min: number;
  full_time_max: number;
  evening_min: number;
  evening_max: number;
  twilight_periods: number[];
}

export interface GridConfig {
  days: string[];
  periods_per_day: number;
  period_duration_minutes: number;
  periods: PeriodSlot[];
  break_slots: number[];
  stream_boundaries: StreamBoundaries;
}

export interface EntityOption {
  id: string;
  label: string;
}

export interface PublicSession {
  session_id: string;
  module_code: string;
  module_name: string;
  session_type: string;
  day_idx: number;
  day: string;
  start_period: number;
  duration_periods: number;
  venue_id: number | string;
  venue_name: string;
  venue_tier?: string;
  cohorts: string[];
  lecturers: string[];
  is_evening_stream: boolean;
  is_twilight?: boolean;
  is_pinned?: boolean;
  saturday_reason?: string;
}

export interface PublicTimetableResponse {
  branding: Branding;
  grid_config: GridConfig;
  has_timetable: boolean;
  published_rev?: string | null;
  revision_id?: string | null;
  generated_at: string | null;
  entities: {
    cohorts: EntityOption[];
    lecturers: EntityOption[];
    venues: EntityOption[];
  };
  sessions: PublicSession[];
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}

export interface AdminMeResponse {
  authenticated: boolean;
  admin: {
    sub: string;
    role: string;
    iat: number;
    exp: number;
  };
}

export interface SchemaPeriodRow {
  period_number: number;
  start_time: string;
  end_time: string;
}

export interface DayOverrideConfig {
  apply_override?: boolean;
  day_active?: boolean;
  blocked_periods?: number[];
  additional_breaks_after_periods?: number[];
  max_period?: number;
  comment?: string;
  [key: string]: unknown;
}

export interface SchemaCalendarGrid {
  active_days: string[];
  periods_per_day: number;
  period_duration_minutes?: number;
  breaks_after_periods: number[];
  enforce_odd_start_alignment_for_multi_period?: boolean;
  periods?: SchemaPeriodRow[];
  day_overrides?: Record<string, DayOverrideConfig>;
  [key: string]: unknown;
}

export interface SchemaStreamConfig {
  is_evening_stream?: boolean;
  min_period: number;
  max_period: number;
  supported_durations: number[];
  allow_stream_boundary_crossing?: boolean;
  twilight_buffer?: {
    enabled: boolean;
    buffer_min_period: number;
    buffer_max_period: number;
    allow_bridge_into_evening?: boolean;
    soft_penalty_weight?: number;
    comment?: string;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export interface SoftConstraintRuleConfig {
  enabled: boolean;
  weight: number;
  params?: Record<string, unknown>;
}

export interface OptimizerConfig {
  enabled?: boolean;
  max_iterations?: number;
  initial_temperature?: number;
  cooling_rate?: number;
  min_temperature?: number;
  swap_probability?: number;
  guided_proposal_probability?: number;
  random_seed?: number;
  [key: string]: unknown;
}

export interface SessionChunkingRule {
  preferred: number;
  max: number;
}

export interface SessionChunkingConfig {
  min_periods: number;
  by_type: Record<string, SessionChunkingRule>;
  default: SessionChunkingRule;
}

export interface VenueRulesConfig {
  enforce_capacity?: boolean;
  capacity_overflow_tolerance?: number;
  forbid_adjacent_zone_switch?: boolean;
  default_tag_by_session_type?: Record<string, string>;
  compatibility_map: Record<string, unknown>;
  [key: string]: unknown;
}

export interface EntityRuleConfig {
  id: string;
  rule_type: "time_window_rule" | "venue_tag_rule" | "venue_exclusion_rule";
  mode: "hard" | "soft";
  enabled?: boolean;
  target_type: "lecturer" | "cohort" | "venue" | "session";
  target_id: string;
  weight?: number;
  effect?: "block" | "avoid" | "prefer";
  days?: string[];
  periods?: number[] | null;
  tags?: string[];
  match?: "all" | "any";
  applies_to_session_types?: string[] | null;
  venue_ids?: Array<string | number>;
  campus_zones?: string[];
  include_shared_sessions?: boolean;
  reason?: string | null;
  [key: string]: unknown;
}

export interface SchemaConfig {
  schema_version?: string;
  institution?: Record<string, unknown>;
  calendar_grid: SchemaCalendarGrid;
  streams: {
    full_time: SchemaStreamConfig;
    evening: SchemaStreamConfig;
    [key: string]: unknown;
  };
  venue_rules: VenueRulesConfig;
  soft_constraints?: Record<string, SoftConstraintRuleConfig>;
  entity_rules?: EntityRuleConfig[];
  optimizer?: OptimizerConfig;
  session_chunking?: SessionChunkingConfig;
  [key: string]: unknown;
}

export interface SolveKPIs {
  total_sessions: number;
  assigned_sessions: number;
  backtracks: number;
  hard_violations: number;
  tier1_affinity_pct: number;
  tier1a_exact_pct: number;
  saturday_sessions: number;
  saturday_theory_sessions: number;
  saturday_free_cohorts: number;
  total_cohorts: number;
  saturday_free_cohorts_pct: number;
  evening_twilight_sessions: number;
  objective_improvement_pct: number;
}

export interface SoftObjectiveBreakdown {
  totalObjective: number;
  weightedByRule: Record<string, number>;
  rawByRule: Record<string, number>;
  countsByRule: Record<string, number>;
  weightsByRule: Record<string, number>;
  enabledRules: string[];
}

export interface SolveScorecard {
  enabled: boolean;
  iterations?: number;
  runtimeMs?: number;
  initialObjective?: number;
  finalObjective?: number;
  bestObjective?: number;
  improvementPct?: number;
  acceptedMoves?: number;
  improvingMoves?: number;
  uphillMoves?: number;
  rejectedMoves?: number;
  initialBreakdown?: SoftObjectiveBreakdown;
  finalBreakdown?: SoftObjectiveBreakdown;
}

export interface SaturdayExplanation {
  cohort: string;
  stream: string;
  total_periods: number;
  weekday_limit: number;
  overflow_periods: number;
  saturday_sessions: number;
  reason: string;
}

export interface SolveResponse {
  status: string;
  generated_at: string;
  solve_ms: number;
  optimize_ms: number;
  hard_violations: number;
  kpis: SolveKPIs;
  scorecard: SolveScorecard;
  saturday_explanations: SaturdayExplanation[];
  pinned_count: number;
  timetable: PublicSession[];
}

export interface PinEntry {
  session_id: string;
  day: string;
  day_idx: number;
  start_period: number;
  venue_id: number | string;
}

export interface PinsListResponse {
  pinned_count: number;
  pinned_assignments: Record<string, PinEntry>;
}

export interface PinUpsertResponse {
  status: string;
  pin: PinEntry;
}

export interface PinDeleteResponse {
  status: string;
  session_id: string;
}

export interface ClearPinsResponse {
  status: string;
  cleared_count: number;
}

export interface SettingsResponse {
  branding: Branding;
  schema_config: SchemaConfig;
}

export interface BrandingUpdatePayload {
  institution_name?: string;
  semester_title?: string;
}

export interface BrandingUpdateResponse {
  status: string;
  branding: Branding;
}

export interface LogoUploadResponse {
  status: string;
  filename: string;
  branding: Branding;
}

export interface SchemaUpdateResponse {
  status: string;
  schema_config: SchemaConfig;
}

export type OnboardingEntityKey = "venues" | "lecturers" | "sessions" | "cohorts";

export interface OnboardingSourceInfo {
  filename: string | null;
  row_count: number;
  input_rows?: number;
  mode?: string;
  period_duration_minutes?: number;
  updated_at: string | null;
  source: "preloaded_atc" | "custom_upload" | "optional_empty" | string;
  optional?: boolean;
}

export interface OnboardingStatusResponse {
  dataset_mode: string;
  entities: {
    venues?: OnboardingSourceInfo;
    lecturers?: OnboardingSourceInfo;
    sessions?: OnboardingSourceInfo;
    cohorts?: OnboardingSourceInfo;
    affinity?: OnboardingSourceInfo;
    [key: string]: OnboardingSourceInfo | undefined;
  };
}

export interface UploadEntityResponse {
  entity: string;
  mode?: "allocations_hours" | "allocations_periods" | "legacy_sessions" | string;
  input_rows?: number;
  rows_loaded: number;
  period_duration_minutes?: number;
  warnings: string[];
}

export interface PreflightIssue {
  entity: string;
  row: number | null;
  id: string | null;
  code: string;
  message: string;
}

export interface PreflightValidationResponse {
  passed: boolean;
  summary: {
    sessions: number;
    cohorts: number;
    lecturers: number;
    venues: number;
  };
  errors: PreflightIssue[];
  warnings: PreflightIssue[];
}

export interface RevisionRefs {
  working_rev: string | null;
  published_rev: string | null;
  tags: Record<string, string>;
  seq: number;
}

export interface RevisionManifest {
  rev_id: string;
  seq: number;
  parent_rev_id: string | null;
  restored_from: string | null;
  timestamp: string;
  action: string;
  actor: string;
  summary: string;
  engine_version?: string;
  schema_version?: string;
  metrics?: Record<string, unknown>;
  is_working?: boolean;
  is_published?: boolean;
  tags?: string[];
}

export interface RevisionsListResponse {
  refs: RevisionRefs;
  revisions: RevisionManifest[];
}

export interface DeltaNumber {
  before: number | null;
  after: number | null;
  delta: number | null;
}

export interface ScheduleMoveEntry {
  session_id: string;
  before: {
    day: string;
    start_period: number;
    venue_id: number | string;
  };
  after: {
    day: string;
    start_period: number;
    venue_id: number | string;
  };
}

export interface EntityRuleScorecardDelta {
  before_penalty: number;
  after_penalty: number;
  delta_penalty: number;
  before_violations: number;
  after_violations: number;
}

export interface RevisionConfigDiff {
  global_soft_constraints?: Record<
    string,
    {
      before?: { enabled?: boolean; weight?: number } | null;
      after?: { enabled?: boolean; weight?: number } | null;
    }
  >;
  entity_rules_added?: EntityRuleConfig[];
  entity_rules_removed?: EntityRuleConfig[];
  entity_rules_modified?: Array<{
    id: string;
    before: EntityRuleConfig;
    after: EntityRuleConfig;
  }>;
  other_changes?: string[];
}

export interface RevisionPinDiff {
  added?: Record<string, PinEntry>;
  removed?: Record<string, PinEntry>;
  modified?: Record<string, { before: PinEntry; after: PinEntry }>;
}

export interface RevisionDiff {
  from_rev: string | null;
  to_rev: string;
  datasets_changed: string[];
  config_diff: RevisionConfigDiff;
  pin_diff: RevisionPinDiff;
  schedule_diff: {
    moved_count: number;
    added: string[];
    removed: string[];
    moved: ScheduleMoveEntry[];
    truncated?: boolean;
  };
  scorecard_delta: {
    total_penalty?: DeltaNumber;
    saturday_theory?: DeltaNumber;
    saturday_theory_penalty?: DeltaNumber;
    cohort_idle_gaps?: DeltaNumber;
    cohort_idle_gaps_penalty?: DeltaNumber;
    hard_violations?: DeltaNumber;
    entity_rules?: Record<string, EntityRuleScorecardDelta>;
    [key: string]: unknown;
  };
  schema_changed: boolean;
}

export interface CheckpointResponse {
  status: string;
  label: string;
  revision: RevisionManifest;
}

export interface RestoreRevisionResponse {
  status: string;
  revision: RevisionManifest;
}

export interface PublishRevisionResponse {
  status: string;
  revision: RevisionManifest;
  prune_summary?: Record<string, unknown>;
}

export interface ChatGlobalSoftUpdate {
  enabled?: boolean;
  weight?: number;
}

export interface ChatProposedPatch {
  global_soft_updates: Record<string, ChatGlobalSoftUpdate>;
  entity_rules_upsert: EntityRuleConfig[];
  entity_rules_remove: string[];
  pin_hint?: Record<string, unknown> | null;
}

export interface ChatDiffPreview {
  global_soft_constraints: Record<
    string,
    {
      before: { enabled?: boolean; weight?: number };
      after: { enabled?: boolean; weight?: number };
    }
  >;
  entity_rules_added: EntityRuleConfig[];
  entity_rules_modified: Array<{
    id: string;
    before: EntityRuleConfig;
    after: EntityRuleConfig;
  }>;
  entity_rules_removed: EntityRuleConfig[];
  hard_changed: boolean;
}

export interface ChatAmbiguityEntry {
  status: string;
  entity_type?: string;
  query?: string;
  candidates?: Array<{
    canonical_id?: string;
    display_name?: string;
    [key: string]: unknown;
  }>;
  message?: string;
}

export interface ChatMissingTagEntry {
  query?: string;
  suggested_tags?: string[];
  message?: string;
}

export interface ChatPreflightFinding {
  code?: string;
  rule_id?: string;
  message?: string;
  missing_tags?: string[];
  blocked_session_types?: string[];
  sample_session_ids?: string[];
  [key: string]: unknown;
}

export interface ChatInterpretResponse {
  action:
    | "update_soft_constraints"
    | "add_or_update_entity_rule"
    | "remove_entity_rule"
    | "apply_hard_override"
    | "clarify_hard_vs_soft"
    | "pin_session"
    | "explain_scorecard"
    | "reject_unsupported";
  assistant_reply: string;
  proposed_patch: ChatProposedPatch;
  raw_ops_summary: string[];
  diff_preview: ChatDiffPreview;
  needs_clarification: boolean;
  clarification_question: string | null;
  ambiguity_candidates: ChatAmbiguityEntry[];
  missing_tag_metadata?: ChatMissingTagEntry[];
  unsupported_requests: string[];
  preflight_warnings: Array<string | ChatPreflightFinding>;
  warnings?: string[];
  validation_errors: string[];
  can_apply: boolean;
  working_rev: string | null;
  provider_used: string;
}

export interface ChatApplyResponse {
  revision: RevisionManifest;
  schedule_summary: SolveKPIs;
  scorecard: SolveScorecard;
  diff: RevisionDiff;
  debrief: string;
  solver_path: "sa_warm_start" | "full_csp_sa";
  elapsed_ms: number;
  warnings?: string[];
}

export interface ChatUndoResponse {
  restored_revision: RevisionManifest;
  diff: RevisionDiff;
  debrief: string;
}

export type LensType = "cohort" | "lecturer" | "venue";

const TOKEN_KEY = "sundial_admin_token";

export function getStoredToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setStoredToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token);
}

export function logoutAdmin(): void {
  localStorage.removeItem(TOKEN_KEY);
}

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

export function getApiBaseUrl(): string {
  const raw =
    (import.meta as unknown as { env?: Record<string, string | undefined> }).env
      ?.VITE_API_BASE_URL ?? "";
  return String(raw).trim().replace(/\/+$/, "");
}

export function resolveApiUrl(path: string): string {
  if (!path) return path;
  if (/^https?:\/\//i.test(path)) return path;
  const base = getApiBaseUrl();
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return base ? `${base}${normalized}` : normalized;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const token = getStoredToken();
  const headers = new Headers(options.headers || {});

  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (
    options.body &&
    !(options.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(resolveApiUrl(path), {
    ...options,
    headers,
  });

  if (!res.ok) {
    let detail: unknown = null;
    let message = `Request failed (${res.status})`;
    try {
      const data = await res.json();
      detail = data?.detail ?? data;
      if (typeof data?.detail === "string") {
        message = data.detail;
      } else if (
        data?.detail &&
        typeof data.detail === "object" &&
        typeof data.detail.message === "string"
      ) {
        message = data.detail.message;
      } else if (typeof data?.message === "string") {
        message = data.message;
      }
    } catch {
      // ignore JSON parse failure on non-JSON error
    }
    throw new ApiError(res.status, message, detail);
  }

  return (await res.json()) as T;
}

export async function getPublicTimetable(
  rev?: string | null
): Promise<PublicTimetableResponse> {
  const qs = rev ? `?rev=${encodeURIComponent(rev)}` : "";
  return apiFetch<PublicTimetableResponse>(`/api/public/timetable${qs}`);
}

export async function getRevisions(limit = 50): Promise<RevisionsListResponse> {
  return apiFetch<RevisionsListResponse>(`/api/revisions?limit=${limit}`);
}

export async function getRevision(
  revId: string,
  includePayloads = false
): Promise<RevisionManifest & { payloads?: Record<string, unknown> }> {
  const qs = includePayloads ? "?include_payloads=true" : "";
  return apiFetch(`/api/revisions/${encodeURIComponent(revId)}${qs}`);
}

export async function diffRevisions(
  fromRev: string,
  toRev: string
): Promise<RevisionDiff> {
  return apiFetch<RevisionDiff>(
    `/api/revisions/diff?from=${encodeURIComponent(fromRev)}&to=${encodeURIComponent(toRev)}`
  );
}

export async function createCheckpoint(
  label: string,
  revId?: string | null
): Promise<CheckpointResponse> {
  return apiFetch<CheckpointResponse>("/api/revisions/checkpoint", {
    method: "POST",
    body: JSON.stringify({
      label,
      ...(revId ? { rev_id: revId } : {}),
    }),
  });
}

export async function restoreRevision(
  revId: string,
  payload?: {
    expected_working_rev?: string | null;
    note?: string | null;
  }
): Promise<RestoreRevisionResponse> {
  return apiFetch<RestoreRevisionResponse>(
    `/api/revisions/${encodeURIComponent(revId)}/restore`,
    {
      method: "POST",
      body: JSON.stringify({
        ...(payload?.expected_working_rev !== undefined
          ? { expected_working_rev: payload.expected_working_rev }
          : {}),
        ...(payload?.note !== undefined ? { note: payload.note } : {}),
      }),
    }
  );
}

export async function publishRevision(
  revId: string
): Promise<PublishRevisionResponse> {
  return apiFetch<PublishRevisionResponse>(
    `/api/revisions/${encodeURIComponent(revId)}/publish`,
    {
      method: "POST",
      body: JSON.stringify({ allow_violations: false }),
    }
  );
}

export async function chatInterpret(payload: {
  message: string;
  expected_working_rev?: string | null;
}): Promise<ChatInterpretResponse> {
  return apiFetch<ChatInterpretResponse>("/api/chat/interpret", {
    method: "POST",
    body: JSON.stringify({
      message: payload.message,
      ...(payload.expected_working_rev !== undefined
        ? { expected_working_rev: payload.expected_working_rev }
        : {}),
    }),
  });
}

export async function chatApply(payload: {
  proposed_patch: ChatProposedPatch;
  summary?: string | null;
  expected_working_rev?: string | null;
  max_iterations?: number;
}): Promise<ChatApplyResponse> {
  return apiFetch<ChatApplyResponse>("/api/chat/apply", {
    method: "POST",
    body: JSON.stringify({
      proposed_patch: payload.proposed_patch,
      ...(payload.summary !== undefined ? { summary: payload.summary } : {}),
      ...(payload.expected_working_rev !== undefined
        ? { expected_working_rev: payload.expected_working_rev }
        : {}),
      ...(payload.max_iterations !== undefined
        ? { max_iterations: payload.max_iterations }
        : {}),
    }),
  });
}

export async function chatUndo(payload?: {
  target_rev_id?: string | null;
  expected_working_rev?: string | null;
  note?: string | null;
}): Promise<ChatUndoResponse> {
  return apiFetch<ChatUndoResponse>("/api/chat/undo", {
    method: "POST",
    body: JSON.stringify({
      ...(payload?.target_rev_id !== undefined
        ? { target_rev_id: payload.target_rev_id }
        : {}),
      ...(payload?.expected_working_rev !== undefined
        ? { expected_working_rev: payload.expected_working_rev }
        : {}),
      ...(payload?.note !== undefined ? { note: payload.note } : {}),
    }),
  });
}

export async function loginAdmin(
  username: string,
  password: string
): Promise<LoginResponse> {
  const data = await apiFetch<LoginResponse>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
  setStoredToken(data.access_token);
  return data;
}

export async function getAdminMe(): Promise<AdminMeResponse> {
  return apiFetch<AdminMeResponse>("/api/auth/me");
}

/* ==========================================================================
   Settings & Branding Endpoints (Sprint 2 / Sprint 4)
   ========================================================================== */

export async function getSettings(): Promise<SettingsResponse> {
  return apiFetch<SettingsResponse>("/api/settings");
}

export async function updateBranding(
  payload: BrandingUpdatePayload
): Promise<BrandingUpdateResponse> {
  return apiFetch<BrandingUpdateResponse>("/api/settings/branding", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function uploadLogo(file: File): Promise<LogoUploadResponse> {
  const formData = new FormData();
  formData.append("file", file);
  return apiFetch<LogoUploadResponse>("/api/settings/logo", {
    method: "POST",
    body: formData,
  });
}

export async function updateSchema(
  schemaConfig: SchemaConfig,
  expectedWorkingRev?: string | null
): Promise<SchemaUpdateResponse> {
  return apiFetch<SchemaUpdateResponse>("/api/settings/schema", {
    method: "PUT",
    body: JSON.stringify({
      schema_config: schemaConfig,
      ...(expectedWorkingRev !== undefined
        ? { expected_working_rev: expectedWorkingRev }
        : {}),
    }),
  });
}

export async function resetSchema(): Promise<SchemaUpdateResponse> {
  return apiFetch<SchemaUpdateResponse>("/api/settings/schema/reset", {
    method: "POST",
  });
}

/* ==========================================================================
   Data Onboarding & Pre-Flight Endpoints (Sprint 2 / Sprint 4)
   ========================================================================== */

export async function getOnboardingStatus(): Promise<OnboardingStatusResponse> {
  return apiFetch<OnboardingStatusResponse>("/api/onboarding/status");
}

export async function downloadTemplate(
  entity: OnboardingEntityKey
): Promise<void> {
  const token = getStoredToken();
  const headers = new Headers();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const res = await fetch(resolveApiUrl(`/api/onboarding/templates/${entity}`), {
    method: "GET",
    headers,
  });

  if (!res.ok) {
    let message = `Could not download ${entity} template (${res.status})`;
    try {
      const data = await res.json();
      if (typeof data?.detail === "string") {
        message = data.detail;
      }
    } catch {
      // ignore non-JSON body
    }
    throw new ApiError(res.status, message);
  }

  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${entity}_template.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export async function uploadEntityFile(
  entity: OnboardingEntityKey,
  file: File
): Promise<UploadEntityResponse> {
  const formData = new FormData();
  formData.append("file", file);
  return apiFetch<UploadEntityResponse>(`/api/onboarding/upload/${entity}`, {
    method: "POST",
    body: formData,
  });
}

export function getCohortsTemplateUrl(): string {
  return resolveApiUrl("/api/onboarding/templates/cohorts");
}

export async function uploadCohorts(file: File): Promise<UploadEntityResponse> {
  return uploadEntityFile("cohorts", file);
}

export async function clearCohorts(): Promise<{
  status: string;
  entity: string;
  rows_loaded: number;
}> {
  return apiFetch("/api/onboarding/cohorts", {
    method: "DELETE",
  });
}

export async function runPreflightValidation(): Promise<PreflightValidationResponse> {
  return apiFetch<PreflightValidationResponse>("/api/onboarding/validate", {
    method: "POST",
  });
}

/* ==========================================================================
   Solver & Session Pinning Endpoints (Sprint 5)
   ========================================================================== */

export async function runSolve(payload?: {
  schema_override?: SchemaConfig | null;
  use_pins?: boolean;
  run_optimizer?: boolean;
  max_iterations?: number;
  expected_working_rev?: string | null;
}): Promise<SolveResponse> {
  return apiFetch<SolveResponse>("/api/solve", {
    method: "POST",
    body: JSON.stringify({
      schema_override: payload?.schema_override ?? null,
      use_pins: payload?.use_pins ?? true,
      run_optimizer: payload?.run_optimizer ?? true,
      ...(payload?.max_iterations !== undefined
        ? { max_iterations: payload.max_iterations }
        : {}),
      ...(payload?.expected_working_rev !== undefined
        ? { expected_working_rev: payload.expected_working_rev }
        : {}),
    }),
  });
}

export async function getPins(): Promise<PinsListResponse> {
  return apiFetch<PinsListResponse>("/api/pins");
}

export async function pinSession(
  sessionId: string,
  payload: {
    day_idx: number;
    start_period: number;
    venue_id: string | number;
    expected_working_rev?: string | null;
  }
): Promise<PinUpsertResponse> {
  return apiFetch<PinUpsertResponse>(
    `/api/pins/${encodeURIComponent(sessionId)}`,
    {
      method: "PUT",
      body: JSON.stringify({
        day: payload.day_idx,
        start_period: payload.start_period,
        venue_id: payload.venue_id,
        ...(payload.expected_working_rev !== undefined
          ? { expected_working_rev: payload.expected_working_rev }
          : {}),
      }),
    }
  );
}

export async function unpinSession(
  sessionId: string,
  expectedWorkingRev?: string | null
): Promise<PinDeleteResponse> {
  const qs = expectedWorkingRev
    ? `?expected_working_rev=${encodeURIComponent(expectedWorkingRev)}`
    : "";
  return apiFetch<PinDeleteResponse>(
    `/api/pins/${encodeURIComponent(sessionId)}${qs}`,
    {
      method: "DELETE",
    }
  );
}

export async function clearAllPins(
  expectedWorkingRev?: string | null
): Promise<ClearPinsResponse> {
  const qs = expectedWorkingRev
    ? `?expected_working_rev=${encodeURIComponent(expectedWorkingRev)}`
    : "";
  return apiFetch<ClearPinsResponse>(`/api/pins${qs}`, {
    method: "DELETE",
  });
}

/* ==========================================================================
   Noticeboard PDF Export Endpoints (Sprint 6)
   ========================================================================== */

export function getPublicPdfUrl(
  lens: LensType,
  entityId: string,
  rev?: string | null
): string {
  const base = `/api/public/export/pdf?lens=${encodeURIComponent(lens)}&id=${encodeURIComponent(entityId)}`;
  return resolveApiUrl(rev ? `${base}&rev=${encodeURIComponent(rev)}` : base);
}

export async function downloadSinglePdf(
  lens: LensType,
  entityId: string,
  rev?: string | null
): Promise<void> {
  const token = getStoredToken();
  const headers = new Headers();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const res = await fetch(getPublicPdfUrl(lens, entityId, rev), {
    method: "GET",
    headers,
  });

  if (!res.ok) {
    let message = `Could not export A4 PDF (${res.status})`;
    try {
      const data = await res.json();
      if (typeof data?.detail === "string") {
        message = data.detail;
      }
    } catch {
      // ignore non-JSON body
    }
    throw new ApiError(res.status, message);
  }

  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${entityId}_timetable.pdf`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export async function previewRevisionPdf(
  revId: string,
  opts?: { lens?: LensType; entityId?: string }
): Promise<void> {
  const token = getStoredToken();
  const headers = new Headers();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const useSingle = Boolean(opts?.lens && opts?.entityId);
  const url = useSingle
    ? getPublicPdfUrl(opts!.lens!, opts!.entityId!, revId)
    : resolveApiUrl(
        `/api/export/master-pdf?lens=${encodeURIComponent(opts?.lens || "cohort")}&rev=${encodeURIComponent(revId)}`
      );

  const res = await fetch(url, {
    method: "GET",
    headers,
  });

  if (!res.ok) {
    let message = `Could not preview PDF for ${revId} (${res.status})`;
    try {
      const data = await res.json();
      if (typeof data?.detail === "string") {
        message = data.detail;
      } else if (typeof data?.detail?.message === "string") {
        message = data.detail.message;
      }
    } catch {
      // ignore non-JSON body
    }
    throw new ApiError(res.status, message);
  }

  const blob = await res.blob();
  const blobUrl = URL.createObjectURL(blob);
  const opened = window.open(blobUrl, "_blank", "noopener,noreferrer");
  if (!opened) {
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = useSingle
      ? `${opts!.entityId}_${revId}.pdf`
      : `timetable_${revId}.pdf`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 60_000);
}

export async function downloadMasterPdf(
  lens: LensType,
  rev?: string | null
): Promise<void> {
  const token = getStoredToken();
  const headers = new Headers();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const revQs = rev ? `&rev=${encodeURIComponent(rev)}` : "";
  const res = await fetch(
    resolveApiUrl(`/api/export/master-pdf?lens=${encodeURIComponent(lens)}${revQs}`),
    {
      method: "GET",
      headers,
    }
  );

  if (!res.ok) {
    let message = `Could not generate master ${lens} PDF (${res.status})`;
    try {
      const data = await res.json();
      if (typeof data?.detail === "string") {
        message = data.detail;
      }
    } catch {
      // ignore non-JSON body
    }
    throw new ApiError(res.status, message);
  }

  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `master_${lens}_timetables.pdf`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
