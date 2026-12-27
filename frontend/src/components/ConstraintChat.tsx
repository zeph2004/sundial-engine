import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  FileDown,
  Loader2,
  RefreshCw,
  Send,
  SlidersHorizontal,
  Sparkles,
  Undo2,
  X,
} from "lucide-react";
import {
  ApiError,
  chatApply,
  chatInterpret,
  chatUndo,
  type ChatApplyResponse,
  type ChatInterpretResponse,
  type ChatPreflightFinding,
  type ChatProposedPatch,
  type ChatUndoResponse,
  type DeltaNumber,
} from "../api/client";
import { formatRuleTitle } from "./ConstraintDrawer";

const QUICK_PROMPTS = [
  "Reduce Saturday theory classes",
  "Tighten idle gaps between lectures",
  "Avoid scheduling a lecturer on Friday afternoons",
];

interface ChatTurn {
  id: string;
  role: "user" | "assistant";
  text: string;
  sourcePrompt?: string;
  interpret?: ChatInterpretResponse;
  applied?: ChatApplyResponse;
  undone?: ChatUndoResponse;
  discarded?: boolean;
  error?: {
    status: number;
    message: string;
    retryPrompt?: string;
    isConflict?: boolean;
    details?: string[];
  };
}

export interface ConstraintChatProps {
  workingRev: string | null;
  syncGeneration?: number;
  disabled?: boolean;
  onPendingPatchChange: (patch: ChatProposedPatch | null) => void;
  onChatApplied: (res: ChatApplyResponse) => Promise<void> | void;
  onChatUndone: (res: ChatUndoResponse) => Promise<void> | void;
  onSyncRequired: () => Promise<void> | void;
  onRevisionConflict?: (message?: string) => void;
  onSwitchToSliders: () => void;
  onExportCurrentPdf?: () => Promise<void> | void;
}

function formatPreflightItem(item: string | ChatPreflightFinding): string {
  if (typeof item === "string") return item;
  const parts: string[] = [];
  if (item.message) {
    parts.push(item.message);
  } else if (item.code) {
    parts.push(item.code);
  }
  if (item.missing_tags && item.missing_tags.length > 0) {
    parts.push(`Missing tags: ${item.missing_tags.join(", ")}`);
  }
  if (item.blocked_session_types && item.blocked_session_types.length > 0) {
    parts.push(`Blocked types: ${item.blocked_session_types.join(", ")}`);
  }
  if (item.sample_session_ids && item.sample_session_ids.length > 0) {
    parts.push(`Sample sessions: ${item.sample_session_ids.slice(0, 4).join(", ")}`);
  }
  return parts.join(" · ") || "Preflight diagnostic warning";
}

function extractPreflightDetails(detail: unknown): string[] {
  if (!detail || typeof detail !== "object") return [];
  const obj = detail as Record<string, unknown>;
  const out: string[] = [];
  const pf = obj.preflight as Record<string, unknown> | undefined;
  if (pf && typeof pf === "object") {
    const er = pf.entity_rules_check as Record<string, unknown> | undefined;
    if (er && typeof er === "object") {
      for (const f of (er.findings as Array<string | ChatPreflightFinding>) || []) {
        out.push(formatPreflightItem(f));
      }
      for (const w of (er.warnings as Array<string | ChatPreflightFinding>) || []) {
        out.push(formatPreflightItem(w));
      }
    }
    if (Array.isArray(pf.errors)) {
      for (const e of pf.errors) {
        if (typeof e === "string") out.push(e);
        else if (e && typeof e === "object" && "message" in e) {
          out.push(String((e as Record<string, unknown>).message));
        }
      }
    }
  }
  if (Array.isArray(obj.errors)) {
    for (const e of obj.errors) {
      out.push(typeof e === "string" ? e : JSON.stringify(e));
    }
  }
  return out;
}

function formatPatchLines(interpret: ChatInterpretResponse): string[] {
  const lines: string[] = [];
  const dp = interpret.diff_preview;

  if (dp?.global_soft_constraints) {
    for (const [ruleId, change] of Object.entries(dp.global_soft_constraints)) {
      const title = formatRuleTitle(ruleId);
      const beforeW = change.before?.weight;
      const afterW = change.after?.weight;
      const beforeEn = change.before?.enabled;
      const afterEn = change.after?.enabled;
      const bits: string[] = [];
      if (afterEn !== undefined && afterEn !== beforeEn) {
        bits.push(afterEn ? "enable" : "disable");
      }
      if (afterW !== undefined && afterW !== beforeW) {
        bits.push(`weight ${beforeW ?? "—"} → ${afterW}`);
      } else if (bits.length === 0 && afterW !== undefined) {
        bits.push(`weight ${afterW}`);
      }
      lines.push(`${title}: ${bits.join(", ")}`);
    }
  }

  for (const rule of dp?.entity_rules_added || []) {
    const modeLabel = rule.mode === "hard" ? "Hard" : "Soft";
    lines.push(
      `Add ${modeLabel} ${rule.rule_type.replace(/_/g, " ")} for ${rule.target_type} "${rule.target_id}"`
    );
  }

  for (const mod of dp?.entity_rules_modified || []) {
    const rule = mod.after;
    const modeLabel = rule.mode === "hard" ? "Hard" : "Soft";
    lines.push(
      `Update ${modeLabel} ${rule.rule_type.replace(/_/g, " ")} "${mod.id}" for ${rule.target_type} "${rule.target_id}"`
    );
  }

  for (const rule of dp?.entity_rules_removed || []) {
    lines.push(`Remove rule "${rule.id}" (${rule.target_type} "${rule.target_id}")`);
  }

  if (lines.length === 0 && interpret.raw_ops_summary?.length) {
    return interpret.raw_ops_summary;
  }
  return lines;
}

function renderDeltaMetric(
  label: string,
  metric?: DeltaNumber,
  lowerIsBetter = true
) {
  if (!metric || metric.after === null || metric.after === undefined) {
    return null;
  }
  const delta = metric.delta;
  const deltaClass =
    delta === null || delta === undefined || delta === 0
      ? ""
      : lowerIsBetter
        ? delta < 0
          ? "chat-delta-good"
          : "chat-delta-bad"
        : delta > 0
          ? "chat-delta-good"
          : "chat-delta-bad";

  const beforeStr =
    metric.before !== null && metric.before !== undefined
      ? Number.isInteger(metric.before)
        ? String(metric.before)
        : metric.before.toFixed(1)
      : "—";
  const afterStr = Number.isInteger(metric.after)
    ? String(metric.after)
    : metric.after.toFixed(1);
  const deltaStr =
    delta !== null && delta !== undefined
      ? ` (${delta > 0 ? "+" : ""}${Number.isInteger(delta) ? delta : delta.toFixed(1)})`
      : "";

  return (
    <div className="chat-sc-metric" key={label}>
      <span className="chat-sc-label">{label}</span>
      <span className={`chat-sc-val ${deltaClass}`}>
        {beforeStr} → {afterStr}
        {deltaStr}
      </span>
    </div>
  );
}

export const ConstraintChat: React.FC<ConstraintChatProps> = ({
  workingRev,
  syncGeneration = 0,
  disabled = false,
  onPendingPatchChange,
  onChatApplied,
  onChatUndone,
  onSyncRequired,
  onRevisionConflict,
  onSwitchToSliders,
  onExportCurrentPdf,
}) => {
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [draft, setDraft] = useState("");
  const [interpreting, setInterpreting] = useState(false);
  const [applyingTurnId, setApplyingTurnId] = useState<string | null>(null);
  const [undoing, setUndoing] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [exportingPdf, setExportingPdf] = useState(false);

  const threadEndRef = useRef<HTMLDivElement | null>(null);
  const lastSyncRef = useRef(syncGeneration);

  useEffect(() => {
    threadEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns, interpreting]);

  // Automatically expire any pending patch computed against an older working_rev
  useEffect(() => {
    const syncChanged = lastSyncRef.current !== syncGeneration;
    lastSyncRef.current = syncGeneration;
    if (!workingRev && !syncChanged) return;
    setTurns((prev) => {
      let changed = false;
      const next = prev.map((t) => {
        if (
          t.role === "assistant" &&
          t.interpret &&
          t.interpret.can_apply &&
          !t.applied &&
          !t.discarded &&
          t.interpret.working_rev &&
          workingRev &&
          t.interpret.working_rev !== workingRev
        ) {
          changed = true;
          return { ...t, discarded: true };
        }
        return t;
      });
      return changed ? next : prev;
    });
  }, [workingRev, syncGeneration]);

  // Keep parent drawer's pending-slider highlights synced to the newest active pending patch
  useEffect(() => {
    const activePending = [...turns]
      .reverse()
      .find(
        (t) =>
          t.role === "assistant" &&
          t.interpret &&
          t.interpret.can_apply &&
          !t.applied &&
          !t.discarded
      );
    onPendingPatchChange(activePending?.interpret?.proposed_patch ?? null);
  }, [turns, onPendingPatchChange]);

  const sendInterpret = async (rawMessage: string) => {
    const text = rawMessage.trim();
    if (!text || interpreting || applyingTurnId !== null || disabled) return;

    const userTurn: ChatTurn = {
      id: `u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: "user",
      text,
    };
    setTurns((prev) => [...prev, userTurn]);
    setDraft("");
    setInterpreting(true);

    try {
      const res = await chatInterpret({
        message: text,
        expected_working_rev: workingRev,
      });
      const assistantTurn: ChatTurn = {
        id: `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        role: "assistant",
        text: res.assistant_reply || "Interpreted constraint request.",
        sourcePrompt: text,
        interpret: res,
      };
      setTurns((prev) => [...prev, assistantTurn]);
    } catch (err) {
      const status = err instanceof ApiError ? err.status : 0;
      const isConflict = status === 409;
      if (isConflict) {
        onRevisionConflict?.();
      }
      const message = isConflict
        ? "Another tab or action updated the draft—reload to sync before continuing."
        : err instanceof Error
          ? err.message
          : "Could not reach the scheduling assistant.";
      const errTurn: ChatTurn = {
        id: `e-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        role: "assistant",
        text: "",
        error: {
          status,
          message,
          retryPrompt: text,
          isConflict,
        },
      };
      setTurns((prev) => [...prev, errTurn]);
    } finally {
      setInterpreting(false);
    }
  };

  const handleApplyPatch = async (turn: ChatTurn) => {
    if (!turn.interpret || !turn.interpret.can_apply || applyingTurnId) return;
    setApplyingTurnId(turn.id);
    try {
      const res = await chatApply({
        proposed_patch: turn.interpret.proposed_patch,
        summary: turn.sourcePrompt || turn.interpret.raw_ops_summary?.[0] || "Chat constraint update",
        expected_working_rev: workingRev,
      });
      setTurns((prev) =>
        prev.map((t) => (t.id === turn.id ? { ...t, applied: res } : t))
      );
      await onChatApplied(res);
    } catch (err) {
      const status = err instanceof ApiError ? err.status : 0;
      const isConflict = status === 409;
      if (isConflict) {
        onRevisionConflict?.();
      }
      const details =
        err instanceof ApiError ? extractPreflightDetails(err.detail) : [];
      const message = isConflict
        ? "Another tab or action updated the draft—reload to sync before applying."
        : status === 422
          ? err instanceof Error
            ? err.message
            : "Hard constraint patch failed preflight checks; no revision committed."
          : err instanceof Error
            ? err.message
            : "Could not apply patch.";

      const errTurn: ChatTurn = {
        id: `ae-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        role: "assistant",
        text: "",
        error: {
          status,
          message,
          isConflict,
          details,
        },
      };
      setTurns((prev) => [...prev, errTurn]);
    } finally {
      setApplyingTurnId(null);
    }
  };

  const handleDiscardPatch = (turnId: string) => {
    setTurns((prev) =>
      prev.map((t) => (t.id === turnId ? { ...t, discarded: true } : t))
    );
  };

  const handleUndo = async () => {
    if (undoing || interpreting || applyingTurnId !== null || disabled) return;
    setUndoing(true);
    try {
      const res = await chatUndo({
        expected_working_rev: workingRev,
        note: "Undo from Soft Constraints Chat",
      });
      const undoTurn: ChatTurn = {
        id: `undo-${Date.now()}`,
        role: "assistant",
        text: `Restored draft to ${res.restored_revision.rev_id} (${res.restored_revision.summary || "previous revision"}).`,
        undone: res,
      };
      setTurns((prev) => [...prev, undoTurn]);
      await onChatUndone(res);
    } catch (err) {
      const status = err instanceof ApiError ? err.status : 0;
      const isConflict = status === 409;
      if (isConflict) {
        onRevisionConflict?.();
      }
      const errTurn: ChatTurn = {
        id: `ue-${Date.now()}`,
        role: "assistant",
        text: "",
        error: {
          status,
          message: isConflict
            ? "Another tab or action updated the draft—reload to sync before undoing."
            : err instanceof Error
              ? err.message
              : "No earlier revision available to undo.",
          isConflict,
        },
      };
      setTurns((prev) => [...prev, errTurn]);
    } finally {
      setUndoing(false);
    }
  };

  const handleSync = async () => {
    setSyncing(true);
    try {
      await onSyncRequired();
    } finally {
      setSyncing(false);
    }
  };

  const handleExportPdf = async () => {
    if (!onExportCurrentPdf || exportingPdf) return;
    setExportingPdf(true);
    try {
      await onExportCurrentPdf();
    } finally {
      setExportingPdf(false);
    }
  };

  const handleComposerKeyDown = (
    e: React.KeyboardEvent<HTMLTextAreaElement>
  ) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void sendInterpret(draft);
    }
  };

  const busy = interpreting || applyingTurnId !== null || undoing || disabled;

  return (
    <div className="chat-panel" aria-label="Soft constraints natural-language chat">
      <div className="chat-topbar">
        <span className="chat-rev-badge">
          Draft: <strong>{workingRev || "unsaved"}</strong>
        </span>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          disabled={busy || !workingRev}
          onClick={handleUndo}
          title="Append-only undo to the previous revision"
        >
          {undoing ? (
            <Loader2 size={13} className="spin-icon" />
          ) : (
            <Undo2 size={13} />
          )}
          <span>Undo last change</span>
        </button>
      </div>

      <div className="chat-thread" role="log" aria-live="polite">
        {turns.length === 0 && (
          <div className="chat-empty-state">
            <div className="chat-empty-title">
              <Sparkles size={15} />
              <span>Natural-Language Constraint Assistant</span>
            </div>
            <p className="chat-empty-sub">
              Describe weight priorities, time-window preferences, room rules,
              or ask to explain the current scorecard. Changes preview first and
              never auto-apply.
            </p>
            <div className="chat-quick-prompts">
              {QUICK_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  className="chat-quick-chip"
                  disabled={busy}
                  onClick={() => void sendInterpret(prompt)}
                >
                  {prompt}
                </button>
              ))}
            </div>
          </div>
        )}

        {turns.map((turn) => {
          if (turn.role === "user") {
            return (
              <div key={turn.id} className="chat-msg chat-msg-user">
                <div className="chat-bubble chat-bubble-user">{turn.text}</div>
              </div>
            );
          }

          const interp = turn.interpret;
          const patchLines = interp ? formatPatchLines(interp) : [];
          const hasPatchItems = patchLines.length > 0;
          const isPending = Boolean(
            interp && interp.can_apply && !turn.applied && !turn.discarded
          );
          const isApplyingThis = applyingTurnId === turn.id;

          return (
            <div key={turn.id} className="chat-msg chat-msg-assistant">
              <div className="chat-bubble chat-bubble-assistant">
                <div className="chat-assistant-head">
                  <span className="chat-assistant-chip">
                    <Sparkles size={11} />
                    <span>Assistant</span>
                  </span>
                  {interp?.provider_used && (
                    <span className="chat-provider-tag">
                      {interp.provider_used}
                    </span>
                  )}
                </div>

                {turn.text && <p className="chat-reply-text">{turn.text}</p>}

                {/* API / Offline / 409 / 422 Error Banner */}
                {turn.error && (
                  <div
                    className={`chat-banner ${
                      turn.error.isConflict || turn.error.status === 422
                        ? "chat-banner-clash"
                        : "chat-banner-caution"
                    }`}
                    role="alert"
                  >
                    <div className="chat-banner-head">
                      <AlertCircle size={14} />
                      <span>
                        {turn.error.isConflict
                          ? "Draft out of sync (409)"
                          : turn.error.status === 422
                            ? "Preflight check blocked patch"
                            : "Assistant unavailable"}
                      </span>
                    </div>
                    <div>{turn.error.message}</div>
                    {turn.error.details && turn.error.details.length > 0 && (
                      <ul>
                        {turn.error.details.map((d, idx) => (
                          <li key={idx}>{d}</li>
                        ))}
                      </ul>
                    )}
                    <div className="chat-banner-actions">
                      {turn.error.isConflict ? (
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          disabled={syncing}
                          onClick={handleSync}
                        >
                          <RefreshCw size={12} />
                          <span>{syncing ? "Syncing..." : "Reload & Sync"}</span>
                        </button>
                      ) : (
                        <>
                          {turn.error.retryPrompt && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              disabled={busy}
                              onClick={() =>
                                void sendInterpret(turn.error!.retryPrompt!)
                              }
                            >
                              <RefreshCw size={12} />
                              <span>Retry</span>
                            </button>
                          )}
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={onSwitchToSliders}
                          >
                            <SlidersHorizontal size={12} />
                            <span>Switch to Sliders</span>
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                )}

                {/* Clarification & Ambiguity Chips */}
                {interp?.needs_clarification && !turn.applied && !turn.discarded && (
                  <div className="chat-clarify-box">
                    {interp.clarification_question && (
                      <p className="chat-clarify-q">
                        {interp.clarification_question}
                      </p>
                    )}

                    {interp.action === "clarify_hard_vs_soft" && (
                      <div className="chat-choice-row">
                        <button
                          type="button"
                          className="chat-choice-chip"
                          disabled={busy}
                          onClick={() =>
                            void sendInterpret(
                              `${turn.sourcePrompt || ""} — make this a hard rule (strict block)`
                            )
                          }
                        >
                          Hard rule (strict block)
                        </button>
                        <button
                          type="button"
                          className="chat-choice-chip"
                          disabled={busy}
                          onClick={() =>
                            void sendInterpret(
                              `${turn.sourcePrompt || ""} — make this a soft preference (avoid)`
                            )
                          }
                        >
                          Soft preference (avoid)
                        </button>
                      </div>
                    )}

                    {interp.ambiguity_candidates?.map((amb, aIdx) => (
                      <div key={aIdx} className="chat-choice-row">
                        {(amb.candidates || []).slice(0, 8).map((cand, cIdx) => {
                          const label =
                            cand.display_name || cand.canonical_id || "Option";
                          const targetVal =
                            cand.canonical_id || cand.display_name || label;
                          return (
                            <button
                              key={`${aIdx}-${cIdx}`}
                              type="button"
                              className="chat-choice-chip"
                              disabled={busy}
                              onClick={() =>
                                void sendInterpret(
                                  `${turn.sourcePrompt || ""} (for ${amb.entity_type || "target"}: ${targetVal})`
                                )
                              }
                            >
                              {label}
                            </button>
                          );
                        })}
                      </div>
                    ))}
                  </div>
                )}

                {/* Missing Tag Metadata Banner */}
                {interp?.missing_tag_metadata &&
                  interp.missing_tag_metadata.length > 0 && (
                    <div className="chat-banner chat-banner-caution">
                      <div className="chat-banner-head">
                        <AlertTriangle size={14} />
                        <span>Missing venue tag metadata</span>
                      </div>
                      <ul>
                        {interp.missing_tag_metadata.map((item, idx) => (
                          <li key={idx}>
                            {item.message ||
                              `No loaded venues match "${item.query || "tag"}".`}
                            {item.suggested_tags &&
                              item.suggested_tags.length > 0 && (
                                <>
                                  {" "}
                                  Suggested tag(s):{" "}
                                  <code className="mono-num">
                                    {item.suggested_tags.join(", ")}
                                  </code>
                                </>
                              )}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                {/* Unsupported Requests Banner */}
                {interp?.unsupported_requests &&
                  interp.unsupported_requests.length > 0 && (
                    <div className="chat-banner chat-banner-caution">
                      <div className="chat-banner-head">
                        <AlertTriangle size={14} />
                        <span>Unsupported request</span>
                      </div>
                      <ul>
                        {interp.unsupported_requests.map((u, idx) => (
                          <li key={idx}>{u}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                {/* Preflight Warnings & Validation Errors */}
                {interp?.preflight_warnings &&
                  interp.preflight_warnings.length > 0 && (
                    <div className="chat-banner chat-banner-caution">
                      <div className="chat-banner-head">
                        <AlertTriangle size={14} />
                        <span>Preflight diagnostics</span>
                      </div>
                      <ul>
                        {interp.preflight_warnings.map((w, idx) => (
                          <li key={idx}>{formatPreflightItem(w)}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                {interp?.warnings && interp.warnings.length > 0 && (
                  <div className="chat-banner chat-banner-caution">
                    <div className="chat-banner-head">
                      <AlertTriangle size={14} />
                      <span>Adjustments</span>
                    </div>
                    <ul>
                      {interp.warnings.map((w, idx) => (
                        <li key={idx}>{w}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {interp?.validation_errors &&
                  interp.validation_errors.length > 0 && (
                    <div className="chat-banner chat-banner-clash">
                      <div className="chat-banner-head">
                        <AlertCircle size={14} />
                        <span>Validation errors</span>
                      </div>
                      <ul>
                        {interp.validation_errors.map((ve, idx) => (
                          <li key={idx}>{ve}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                {/* Pending Patch Preview Card */}
                {interp && hasPatchItems && !turn.applied && !turn.discarded && (
                  <div className="chat-patch-card">
                    <div className="chat-patch-head">
                      <span className="chat-pending-pill">PENDING</span>
                      <span className="chat-patch-mode">
                        {interp.diff_preview?.hard_changed
                          ? "Full CSP + SA"
                          : "SA Warm-Start"}
                      </span>
                    </div>

                    <ul className="chat-patch-list">
                      {patchLines.map((line, idx) => (
                        <li key={idx}>{line}</li>
                      ))}
                    </ul>

                    <details className="chat-raw-details">
                      <summary>Inspect raw patch</summary>
                      <pre className="chat-raw-pre">
                        {JSON.stringify(interp.proposed_patch, null, 2)}
                      </pre>
                    </details>

                    <div className="chat-patch-actions">
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={!isPending || busy}
                        onClick={() => void handleApplyPatch(turn)}
                      >
                        {isApplyingThis ? (
                          <>
                            <Loader2 size={13} className="spin-icon" />
                            <span>Optimizing...</span>
                          </>
                        ) : (
                          <>
                            <Check size={13} />
                            <span>Apply &amp; Optimize</span>
                          </>
                        )}
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        disabled={isApplyingThis}
                        onClick={() => handleDiscardPatch(turn.id)}
                      >
                        <X size={13} />
                        <span>Discard</span>
                      </button>
                    </div>
                  </div>
                )}

                {turn.discarded && (
                  <span className="chat-provider-tag">Patch discarded.</span>
                )}

                {/* Applied Before -> After Scorecard Card */}
                {turn.applied && (
                  <div className="chat-scorecard-card">
                    <div className="chat-sc-head">
                      <span className="chat-solver-pill">
                        {turn.applied.solver_path === "sa_warm_start"
                          ? "SA Warm-Start"
                          : "Full CSP + SA"}
                      </span>
                      <span className="chat-sc-meta">
                        {turn.applied.revision.rev_id} ·{" "}
                        {Math.round(turn.applied.elapsed_ms)}ms ·{" "}
                        {turn.applied.diff.schedule_diff?.moved_count ?? 0}{" "}
                        moved
                      </span>
                    </div>

                    <div className="chat-sc-grid">
                      {renderDeltaMetric(
                        "Total penalty",
                        turn.applied.diff.scorecard_delta?.total_penalty,
                        true
                      )}
                      {renderDeltaMetric(
                        "Saturday theory",
                        turn.applied.diff.scorecard_delta?.saturday_theory,
                        true
                      )}
                      {renderDeltaMetric(
                        "Idle gaps",
                        turn.applied.diff.scorecard_delta?.cohort_idle_gaps,
                        true
                      )}
                      {renderDeltaMetric(
                        "Hard violations",
                        turn.applied.diff.scorecard_delta?.hard_violations,
                        true
                      )}
                    </div>

                    <p className="chat-reply-text">{turn.applied.debrief}</p>

                    <div className="chat-sc-footer">
                      {onExportCurrentPdf && (
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          disabled={exportingPdf}
                          onClick={handleExportPdf}
                        >
                          {exportingPdf ? (
                            <Loader2 size={13} className="spin-icon" />
                          ) : (
                            <FileDown size={13} />
                          )}
                          <span>Export A4 PDF</span>
                        </button>
                      )}
                    </div>
                  </div>
                )}

                {/* Undo Debrief Summary */}
                {turn.undone && (
                  <div className="chat-scorecard-card">
                    <div className="chat-sc-head">
                      <span className="chat-solver-pill">Restored</span>
                      <span className="chat-sc-meta">
                        {turn.undone.restored_revision.rev_id} ·{" "}
                        {turn.undone.diff.schedule_diff?.moved_count ?? 0} moved
                      </span>
                    </div>
                    <p className="chat-reply-text">{turn.undone.debrief}</p>
                  </div>
                )}
              </div>
            </div>
          );
        })}

        {interpreting && (
          <div className="chat-msg chat-msg-assistant">
            <div className="chat-loading-bubble">
              <Loader2 size={14} className="spin-icon" />
              <span>Translating constraints...</span>
            </div>
          </div>
        )}

        <div ref={threadEndRef} />
      </div>

      <form
        className="chat-composer"
        onSubmit={(e) => {
          e.preventDefault();
          void sendInterpret(draft);
        }}
      >
        <textarea
          className="chat-input"
          rows={2}
          value={draft}
          disabled={busy}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={handleComposerKeyDown}
          placeholder="Ask to adjust weights, add a rule, or explain the scorecard..."
          aria-label="Constraint chat message"
        />
        <button
          type="submit"
          className="chat-send-btn"
          disabled={busy || !draft.trim()}
          aria-label="Send constraint request"
          title="Send (Enter)"
        >
          <Send size={15} />
        </button>
      </form>
    </div>
  );
};
