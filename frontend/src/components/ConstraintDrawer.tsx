import React, { useState } from "react";
import {
  AlertCircle,
  ChevronRight,
  MessageSquare,
  RotateCcw,
  SlidersHorizontal,
} from "lucide-react";
import {
  resetSchema,
  type ChatApplyResponse,
  type ChatProposedPatch,
  type ChatUndoResponse,
  type SchemaConfig,
  type SoftConstraintRuleConfig,
} from "../api/client";
import { ConstraintChat } from "./ConstraintChat";

export interface ConstraintMeta {
  title: string;
  description: string;
}

export const SOFT_CONSTRAINT_META: Record<string, ConstraintMeta> = {
  minimize_saturday_theory: {
    title: "Keep theory off Saturday",
    description:
      "Prioritises placing lectures and tutorials on Monday–Friday.",
  },
  keep_theory_off_saturday: {
    title: "Keep theory off Saturday",
    description:
      "Prioritises placing lectures and tutorials on Monday–Friday.",
  },
  minimize_saturday_overflow: {
    title: "Minimise Saturday overflow",
    description:
      "Keeps Saturday free unless weekly cohort or venue load forces overflow.",
  },
  prefer_shared_practicals_on_saturday: {
    title: "Prefer shared practicals on Saturday",
    description:
      "When Saturday is required, moves shared multi-cohort practicals first.",
  },
  minimize_evening_twilight: {
    title: "Avoid twilight periods",
    description:
      "Prefers P13–P18 over the P11–P12 twilight buffer for evening sessions.",
  },
  avoid_twilight_periods: {
    title: "Avoid twilight periods",
    description:
      "Prefers P13–P18 over the P11–P12 twilight buffer for evening sessions.",
  },
  minimize_cohort_idle_gaps: {
    title: "Minimise cohort idle gaps",
    description:
      "Reduces empty periods between classes for student cohorts on weekdays.",
  },
  balance_weekly_workload: {
    title: "Balance weekly workload",
    description:
      "Spreads teaching load evenly across Monday–Friday for cohorts and lecturers.",
  },
  prefer_exact_module_venue: {
    title: "Prefer exact & department venues",
    description:
      "Keeps specialised labs and modules in their primary department rooms.",
  },
  spread_module_across_days: {
    title: "Spread module across days",
    description:
      "Penalises scheduling multiple sessions of the same module on the same day.",
  },
  prefer_home_zone: {
    title: "Prefer Home Campus / Zone",
    description:
      "Prefer venues located in the cohort's home campus or college zone.",
  },
};

export function formatRuleTitle(key: string): string {
  if (SOFT_CONSTRAINT_META[key]) return SOFT_CONSTRAINT_META[key].title;
  return key
    .split("_")
    .filter(Boolean)
    .map((w, i) => (i === 0 ? w.charAt(0).toUpperCase() + w.slice(1) : w))
    .join(" ");
}

function formatParamLabel(key: string): string {
  return key
    .split("_")
    .filter(Boolean)
    .map((w, i) => (i === 0 ? w.charAt(0).toUpperCase() + w.slice(1) : w))
    .join(" ");
}

// 10-tier weight scale mapped cleanly onto default soft-constraint weights (5..150)
const TIER_WEIGHTS = [5, 10, 20, 30, 50, 65, 80, 100, 125, 150];

function weightToTier(weight: number): number {
  let bestIdx = 0;
  let bestDiff = Math.abs(TIER_WEIGHTS[0] - weight);
  for (let i = 1; i < TIER_WEIGHTS.length; i++) {
    const diff = Math.abs(TIER_WEIGHTS[i] - weight);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  }
  return bestIdx + 1;
}

function tierToWeight(tier: number): number {
  const clamped = Math.min(10, Math.max(1, Math.round(tier)));
  return TIER_WEIGHTS[clamped - 1];
}

type DrawerTab = "sliders" | "chat";

export interface ConstraintDrawerProps {
  schema: SchemaConfig | null;
  workingRev: string | null;
  syncGeneration?: number;
  onSchemaChange: (nextSchema: SchemaConfig) => void;
  onChatApplied: (res: ChatApplyResponse) => Promise<void> | void;
  onChatUndone: (res: ChatUndoResponse) => Promise<void> | void;
  onSyncRequired: () => Promise<void> | void;
  onRevisionConflict?: (message?: string) => void;
  onExportCurrentPdf?: () => Promise<void> | void;
  onCollapse?: () => void;
  disabled?: boolean;
}

export const ConstraintDrawer: React.FC<ConstraintDrawerProps> = ({
  schema,
  workingRev,
  syncGeneration = 0,
  onSchemaChange,
  onChatApplied,
  onChatUndone,
  onSyncRequired,
  onRevisionConflict,
  onExportCurrentPdf,
  onCollapse,
  disabled = false,
}) => {
  const [activeTab, setActiveTab] = useState<DrawerTab>("sliders");
  const [pendingPatch, setPendingPatch] = useState<ChatProposedPatch | null>(
    null
  );

  const [confirmReset, setConfirmReset] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<string | null>(null);

  const updateRule = (
    ruleKey: string,
    patch: Partial<SoftConstraintRuleConfig>
  ) => {
    if (!schema) return;
    const current = schema.soft_constraints || {};
    const existing = current[ruleKey] || { enabled: true, weight: 20 };
    onSchemaChange({
      ...schema,
      soft_constraints: {
        ...current,
        [ruleKey]: {
          ...existing,
          ...patch,
        },
      },
    });
  };

  const updateRuleParam = (
    ruleKey: string,
    paramKey: string,
    value: number | boolean
  ) => {
    if (!schema) return;
    const current = schema.soft_constraints || {};
    const existing = current[ruleKey] || { enabled: true, weight: 20 };
    onSchemaChange({
      ...schema,
      soft_constraints: {
        ...current,
        [ruleKey]: {
          ...existing,
          params: {
            ...(existing.params || {}),
            [paramKey]: value,
          },
        },
      },
    });
  };

  const handleConfirmReset = async () => {
    setResetting(true);
    setResetError(null);
    try {
      const res = await resetSchema();
      onSchemaChange(res.schema_config);
      setConfirmReset(false);
      await onSyncRequired();
    } catch (err) {
      setResetError(
        err instanceof Error ? err.message : "Could not reset default rules."
      );
    } finally {
      setResetting(false);
    }
  };

  const rules = schema?.soft_constraints || {};
  const ruleKeys = Object.keys(rules);
  const pendingGlobal = pendingPatch?.global_soft_updates || {};
  const hasPendingGlobal = Object.keys(pendingGlobal).length > 0;

  return (
    <aside className="constraint-drawer" aria-label="Soft constraint rules">
      <div className="drawer-head">
        <div className="drawer-head-row">
          <div className="drawer-head-text">
            <h3>Preferences &amp; weights</h3>
            <p>
              {activeTab === "chat"
                ? "Describe scheduling rules in plain language."
                : "Adjust priorities before generating."}
            </p>
          </div>
          <div className="drawer-head-actions">
            {onCollapse && (
              <button
                type="button"
                className="icon-btn"
                title="Collapse panel"
                aria-label="Collapse Preferences & weights panel"
                onClick={onCollapse}
              >
                <ChevronRight size={15} />
              </button>
            )}
          </div>
        </div>

        <div className="drawer-mode-tabs" role="tablist" aria-label="Constraint mode">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "sliders"}
            className={`drawer-mode-tab ${
              activeTab === "sliders" ? "is-active" : ""
            }`}
            onClick={() => setActiveTab("sliders")}
          >
            <SlidersHorizontal size={14} />
            <span>Sliders</span>
            {hasPendingGlobal && (
              <span
                className="drawer-pending-dot"
                title="Pending chat changes affect sliders"
              />
            )}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "chat"}
            className={`drawer-mode-tab ${
              activeTab === "chat" ? "is-active" : ""
            }`}
            onClick={() => setActiveTab("chat")}
          >
            <MessageSquare size={14} />
            <span>Chat</span>
            <span className="drawer-chat-badge">AI</span>
          </button>
        </div>
      </div>

      {/* Keep Chat mounted while switching tabs so conversation history & pending patch persist */}
      <div
        style={{
          display: activeTab === "chat" ? "flex" : "none",
          flex: 1,
          minHeight: 0,
          flexDirection: "column",
        }}
      >
        <ConstraintChat
          workingRev={workingRev}
          syncGeneration={syncGeneration}
          disabled={disabled}
          onPendingPatchChange={setPendingPatch}
          onChatApplied={onChatApplied}
          onChatUndone={onChatUndone}
          onSyncRequired={onSyncRequired}
          onRevisionConflict={onRevisionConflict}
          onSwitchToSliders={() => setActiveTab("sliders")}
          onExportCurrentPdf={onExportCurrentPdf}
        />
      </div>

      {activeTab === "sliders" && (
        <>
          <div className="drawer-scroll-body">
            {!schema ? (
              <div className="drawer-empty">Loading rules...</div>
            ) : (
              <div className="drawer-rules-list">
                {ruleKeys.map((key) => {
                  const cfg = rules[key];
                  const meta = SOFT_CONSTRAINT_META[key];
                  const tier = weightToTier(cfg.weight ?? 0);
                  const pendingUpdate = pendingGlobal[key];
                  const editableParams = Object.entries(
                    cfg.params || {}
                  ).filter(
                    ([, val]) =>
                      typeof val === "number" || typeof val === "boolean"
                  );

                  return (
                    <div
                      key={key}
                      className={`rule-item ${cfg.enabled ? "" : "is-disabled"} ${
                        pendingUpdate ? "is-pending" : ""
                      }`}
                    >
                      <div className="rule-item-top">
                        <label className="rule-toggle-label">
                          <input
                            type="checkbox"
                            checked={Boolean(cfg.enabled)}
                            disabled={disabled}
                            onChange={(e) =>
                              updateRule(key, { enabled: e.target.checked })
                            }
                          />
                          <span className="rule-title">
                            {meta?.title || formatRuleTitle(key)}
                          </span>
                        </label>
                        <span
                          className="rule-tier-pill mono-num"
                          title={`Underlying numeric weight: ${cfg.weight}`}
                        >
                          T{tier}/10 · w={cfg.weight}
                        </span>
                      </div>

                      {pendingUpdate && (
                        <span className="rule-pending-chip">
                          Pending:
                          {pendingUpdate.weight !== undefined
                            ? ` w=${cfg.weight} → ${pendingUpdate.weight}`
                            : ""}
                          {pendingUpdate.enabled !== undefined &&
                          pendingUpdate.enabled !== cfg.enabled
                            ? pendingUpdate.enabled
                              ? " (enable)"
                              : " (disable)"
                            : ""}
                        </span>
                      )}

                      {meta?.description && (
                        <p className="rule-desc">{meta.description}</p>
                      )}

                      {cfg.enabled && (
                        <div className="rule-slider-row">
                          <input
                            type="range"
                            min={1}
                            max={10}
                            step={1}
                            value={tier}
                            disabled={disabled}
                            aria-label={`${formatRuleTitle(key)} priority tier`}
                            onChange={(e) =>
                              updateRule(key, {
                                weight: tierToWeight(Number(e.target.value)),
                              })
                            }
                            className="tier-slider"
                          />
                          <div className="tier-scale-labels mono-num">
                            <span>1 (Low)</span>
                            <span>10 (Strict)</span>
                          </div>
                        </div>
                      )}

                      {cfg.enabled && editableParams.length > 0 && (
                        <div className="rule-params-grid">
                          {editableParams.map(([pKey, pVal]) =>
                            typeof pVal === "boolean" ? (
                              <label
                                key={pKey}
                                className="inline-check rule-param-row"
                              >
                                <input
                                  type="checkbox"
                                  checked={pVal}
                                  disabled={disabled}
                                  onChange={(e) =>
                                    updateRuleParam(key, pKey, e.target.checked)
                                  }
                                />
                                <span>{formatParamLabel(pKey)}</span>
                              </label>
                            ) : (
                              <label key={pKey} className="rule-param-field">
                                <span>{formatParamLabel(pKey)}</span>
                                <input
                                  type="number"
                                  step="any"
                                  className="table-input mono-num rule-param-input"
                                  value={pVal as number}
                                  disabled={disabled}
                                  onChange={(e) => {
                                    const num = Number(e.target.value);
                                    if (!Number.isNaN(num)) {
                                      updateRuleParam(key, pKey, num);
                                    }
                                  }}
                                />
                              </label>
                            )
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {resetError && (
              <div
                className="inline-alert alert-clash"
                role="alert"
                style={{ marginTop: 12, marginBottom: 0 }}
              >
                <AlertCircle size={14} />
                <span>{resetError}</span>
              </div>
            )}
          </div>

          <div className="drawer-footer">
            {!confirmReset ? (
              <button
                type="button"
                className="btn btn-ghost btn-full"
                disabled={disabled || resetting}
                onClick={() => setConfirmReset(true)}
              >
                <RotateCcw size={14} />
                <span>Reset to defaults</span>
              </button>
            ) : (
              <div className="drawer-reset-confirm">
                <span>Restore default weights?</span>
                <div className="drawer-reset-btns">
                  <button
                    type="button"
                    className="btn btn-danger btn-sm"
                    disabled={resetting}
                    onClick={handleConfirmReset}
                  >
                    {resetting ? "Resetting..." : "Confirm"}
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={resetting}
                    onClick={() => setConfirmReset(false)}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </aside>
  );
};
