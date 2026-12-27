import React from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Database,
  Loader2,
  Pin,
  SlidersHorizontal,
} from "lucide-react";
import type { DeltaNumber, RevisionDiff } from "../api/client";
import { formatRuleTitle } from "./ConstraintDrawer";

export interface DiffPanelProps {
  diff: RevisionDiff | null;
  loading: boolean;
  error: string | null;
  onBack?: () => void;
}

const SHORT_DAY: Record<string, string> = {
  MONDAY: "Mon",
  TUESDAY: "Tue",
  WEDNESDAY: "Wed",
  THURSDAY: "Thu",
  FRIDAY: "Fri",
  SATURDAY: "Sat",
  SUNDAY: "Sun",
};

function fmtNum(val: number | null | undefined): string {
  if (val === null || val === undefined) return "—";
  return Number.isInteger(val) ? String(val) : val.toFixed(1);
}

function fmtDelta(delta: number | null | undefined): string {
  if (delta === null || delta === undefined) return "";
  const sign = delta > 0 ? "+" : "";
  return `${sign}${Number.isInteger(delta) ? delta : delta.toFixed(1)}`;
}

function deltaToneClass(delta: number | null | undefined): string {
  if (delta === null || delta === undefined || delta === 0) {
    return "diff-delta-neutral";
  }
  return delta < 0 ? "diff-delta-good" : "diff-delta-bad";
}

function formatSlot(slot: {
  day: string;
  start_period: number;
  venue_id: number | string;
}): string {
  const dayLbl = SHORT_DAY[slot.day] || slot.day;
  return `${dayLbl} · P${slot.start_period} · V${slot.venue_id}`;
}

export const DiffPanel: React.FC<DiffPanelProps> = ({
  diff,
  loading,
  error,
  onBack,
}) => {
  if (loading) {
    return (
      <div className="diff-empty-panel">
        <Loader2 size={18} className="spin-icon" />
        <span>Computing semantic revision diff...</span>
      </div>
    );
  }

  if (error) {
    return (
      <div className="diff-panel">
        {onBack && (
          <button
            type="button"
            className="btn btn-ghost btn-sm diff-back-btn"
            onClick={onBack}
          >
            <ArrowLeft size={13} />
            <span>Back to Timeline</span>
          </button>
        )}
        <div className="inline-alert alert-clash" role="alert">
          <AlertCircle size={15} />
          <span>{error}</span>
        </div>
      </div>
    );
  }

  if (!diff) {
    return (
      <div className="diff-empty-panel">
        <span>Select two revisions to compare their changes.</span>
      </div>
    );
  }

  const sc = diff.scorecard_delta || {};
  const metricCards: Array<{ key: string; label: string; data?: DeltaNumber }> = [
    { key: "total_penalty", label: "Total Penalty", data: sc.total_penalty },
    { key: "hard_violations", label: "Hard Violations", data: sc.hard_violations },
    { key: "saturday_theory", label: "Saturday Theory", data: sc.saturday_theory },
    { key: "cohort_idle_gaps", label: "Cohort Idle Gaps", data: sc.cohort_idle_gaps },
  ].filter((m) => m.data !== undefined);

  const entityRuleScoreDeltas = sc.entity_rules
    ? Object.entries(sc.entity_rules)
    : [];

  const cfg = diff.config_diff || {};
  const globalSoftEntries = Object.entries(cfg.global_soft_constraints || {});
  const addedRules = cfg.entity_rules_added || [];
  const removedRules = cfg.entity_rules_removed || [];
  const modifiedRules = cfg.entity_rules_modified || [];
  const otherCfgChanges = cfg.other_changes || [];
  const hasConfigChanges =
    globalSoftEntries.length > 0 ||
    addedRules.length > 0 ||
    removedRules.length > 0 ||
    modifiedRules.length > 0 ||
    otherCfgChanges.length > 0;

  const pins = diff.pin_diff || {};
  const pinsAdded = Object.keys(pins.added || {});
  const pinsRemoved = Object.keys(pins.removed || {});
  const pinsModified = Object.keys(pins.modified || {});
  const hasPinChanges =
    pinsAdded.length > 0 || pinsRemoved.length > 0 || pinsModified.length > 0;

  const sched = diff.schedule_diff || {
    moved_count: 0,
    added: [],
    removed: [],
    moved: [],
    truncated: false,
  };
  const hasScheduleChanges =
    sched.moved_count > 0 || sched.added.length > 0 || sched.removed.length > 0;

  const datasetsChanged = diff.datasets_changed || [];
  const isCompletelyEmpty =
    datasetsChanged.length === 0 &&
    !diff.schema_changed &&
    !hasConfigChanges &&
    !hasPinChanges &&
    !hasScheduleChanges &&
    metricCards.every((m) => !m.data?.delta) &&
    entityRuleScoreDeltas.every(([, v]) => v.delta_penalty === 0);

  return (
    <div className="diff-panel" aria-label="Revision diff view">
      <div className="diff-header-card">
        <div className="diff-header-top">
          {onBack && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={onBack}
            >
              <ArrowLeft size={13} />
              <span>Timeline</span>
            </button>
          )}
          <div className="diff-rev-pair mono-num">
            <span>{diff.from_rev || "none"}</span>
            <ArrowRight size={13} />
            <strong>{diff.to_rev}</strong>
          </div>
        </div>

        {(diff.schema_changed || datasetsChanged.length > 0) && (
          <div className="diff-badges-row">
            {diff.schema_changed && (
              <span className="diff-badge diff-badge-caution">
                Schema / Config changed
              </span>
            )}
            {datasetsChanged.map((role) => (
              <span key={role} className="diff-badge diff-badge-cobalt">
                <Database size={11} />
                <span>Dataset: {role}</span>
              </span>
            ))}
          </div>
        )}
      </div>

      {isCompletelyEmpty ? (
        <div className="diff-empty-panel">
          <span>No functional differences between these revisions.</span>
        </div>
      ) : (
        <>
          {/* Scorecard Delta Cards */}
          {(metricCards.length > 0 || entityRuleScoreDeltas.length > 0) && (
            <section className="diff-section">
              <h4 className="diff-section-title">Scorecard Deltas</h4>
              {metricCards.length > 0 && (
                <div className="diff-metric-grid">
                  {metricCards.map((m) => (
                    <div key={m.key} className="diff-metric-card">
                      <span className="diff-metric-label">{m.label}</span>
                      <div className="diff-metric-values mono-num">
                        <span>
                          {fmtNum(m.data?.before)} → {fmtNum(m.data?.after)}
                        </span>
                        {m.data?.delta !== null && m.data?.delta !== undefined && (
                          <span
                            className={`diff-delta-pill ${deltaToneClass(
                              m.data.delta
                            )}`}
                          >
                            {fmtDelta(m.data.delta)}
                          </span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {entityRuleScoreDeltas.length > 0 && (
                <div className="diff-er-deltas">
                  {entityRuleScoreDeltas.map(([rid, val]) => (
                    <div key={rid} className="diff-er-delta-row mono-num">
                      <span className="diff-er-id">{rid}</span>
                      <span className={deltaToneClass(val.delta_penalty)}>
                        {fmtNum(val.before_penalty)} → {fmtNum(val.after_penalty)} (
                        {fmtDelta(val.delta_penalty)})
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </section>
          )}

          {/* Rule & Config Changes */}
          {hasConfigChanges && (
            <section className="diff-section">
              <h4 className="diff-section-title">
                <SlidersHorizontal size={13} />
                <span>Rule &amp; Config Changes</span>
              </h4>
              <div className="diff-rules-stack">
                {globalSoftEntries.map(([ruleId, change]) => (
                  <div key={ruleId} className="diff-rule-row diff-rule-modified">
                    <div className="diff-rule-name">
                      {formatRuleTitle(ruleId)}
                    </div>
                    <div className="diff-rule-detail mono-num">
                      enabled: {String(change.before?.enabled ?? "—")} →{" "}
                      {String(change.after?.enabled ?? "—")} · weight:{" "}
                      {fmtNum(change.before?.weight)} →{" "}
                      {fmtNum(change.after?.weight)}
                    </div>
                  </div>
                ))}

                {addedRules.map((r) => (
                  <div key={`add-${r.id}`} className="diff-rule-row diff-rule-added">
                    <div className="diff-rule-name">
                      + {r.id}{" "}
                      <span className="diff-rule-tag">
                        {r.mode} · {r.rule_type}
                      </span>
                    </div>
                    <div className="diff-rule-detail">
                      Target: {r.target_type} “{r.target_id}”
                      {r.mode === "soft" && r.weight !== undefined
                        ? ` · weight=${r.weight}`
                        : ""}
                    </div>
                  </div>
                ))}

                {modifiedRules.map((m) => (
                  <div
                    key={`mod-${m.id}`}
                    className="diff-rule-row diff-rule-modified"
                  >
                    <div className="diff-rule-name">
                      ~ {m.id}{" "}
                      <span className="diff-rule-tag">
                        {m.after.mode} · {m.after.rule_type}
                      </span>
                    </div>
                    <div className="diff-rule-detail">
                      Target: {m.after.target_type} “{m.after.target_id}”
                      {m.before.weight !== m.after.weight
                        ? ` · weight ${m.before.weight ?? "—"} → ${m.after.weight ?? "—"}`
                        : ""}
                    </div>
                  </div>
                ))}

                {removedRules.map((r) => (
                  <div
                    key={`rem-${r.id}`}
                    className="diff-rule-row diff-rule-removed"
                  >
                    <div className="diff-rule-name">
                      − {r.id}{" "}
                      <span className="diff-rule-tag">
                        {r.mode} · {r.rule_type}
                      </span>
                    </div>
                    <div className="diff-rule-detail">
                      Target: {r.target_type} “{r.target_id}”
                    </div>
                  </div>
                ))}

                {otherCfgChanges.length > 0 && (
                  <div className="diff-rule-row diff-rule-modified">
                    <div className="diff-rule-name">Other schema sections</div>
                    <div className="diff-rule-detail mono-num">
                      {otherCfgChanges.join(", ")}
                    </div>
                  </div>
                )}
              </div>
            </section>
          )}

          {/* Pin Changes */}
          {hasPinChanges && (
            <section className="diff-section">
              <h4 className="diff-section-title">
                <Pin size={13} />
                <span>Pin Changes</span>
              </h4>
              <div className="diff-pins-wrap">
                {pinsAdded.map((sid) => (
                  <span key={`pa-${sid}`} className="diff-pin-chip diff-pin-added">
                    + {sid}
                  </span>
                ))}
                {pinsModified.map((sid) => (
                  <span key={`pm-${sid}`} className="diff-pin-chip">
                    ~ {sid}
                  </span>
                ))}
                {pinsRemoved.map((sid) => (
                  <span key={`pr-${sid}`} className="diff-pin-chip diff-pin-removed">
                    − {sid}
                  </span>
                ))}
              </div>
            </section>
          )}

          {/* Schedule Moves */}
          <section className="diff-section">
            <div className="diff-section-head">
              <h4 className="diff-section-title">Schedule Moves</h4>
              <div className="diff-move-badges mono-num">
                <span className="diff-badge diff-badge-neutral">
                  {sched.moved_count} moved
                </span>
                {sched.added.length > 0 && (
                  <span className="diff-badge diff-badge-clear">
                    +{sched.added.length} added
                  </span>
                )}
                {sched.removed.length > 0 && (
                  <span className="diff-badge diff-badge-clash">
                    −{sched.removed.length} removed
                  </span>
                )}
              </div>
            </div>

            {sched.moved.length > 0 ? (
              <>
                <div className="diff-moves-table-wrap">
                  <table className="diff-moves-table">
                    <thead>
                      <tr>
                        <th>Session</th>
                        <th>From</th>
                        <th>To</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sched.moved.map((m) => (
                        <tr key={m.session_id}>
                          <td className="mono-num diff-move-sid">
                            {m.session_id}
                          </td>
                          <td className="mono-num">{formatSlot(m.before)}</td>
                          <td className="mono-num">{formatSlot(m.after)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {(sched.truncated || sched.moved_count > sched.moved.length) && (
                  <p className="diff-truncation-note">
                    Showing first {sched.moved.length} of {sched.moved_count}{" "}
                    moved sessions.
                  </p>
                )}
              </>
            ) : (
              <p className="diff-muted-note">
                No session slot or venue moves between these revisions.
              </p>
            )}
          </section>
        </>
      )}
    </div>
  );
};
