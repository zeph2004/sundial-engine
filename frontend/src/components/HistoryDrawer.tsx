import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  FileDown,
  GitCompareArrows,
  History,
  Loader2,
  RefreshCw,
  RotateCcw,
  Tag,
  UploadCloud,
  X,
} from "lucide-react";
import {
  ApiError,
  createCheckpoint,
  diffRevisions,
  getRevisions,
  previewRevisionPdf,
  publishRevision,
  restoreRevision,
  type LensType,
  type RevisionDiff,
  type RevisionManifest,
  type RevisionRefs,
} from "../api/client";
import { DiffPanel } from "./DiffPanel";

export interface HistoryDrawerProps {
  open: boolean;
  onClose: () => void;
  workingRev: string | null;
  publishedRev: string | null;
  previewContext?: { lens: LensType; entityId: string } | null;
  onRevisionsChanged: (opts?: {
    workingRev?: string | null;
    publishedRev?: string | null;
  }) => Promise<void> | void;
  onConflict: (message: string) => void;
}

type DrawerView = "timeline" | "diff";

const ACTION_LABELS: Record<string, string> = {
  init: "Init",
  upload_csv: "CSV Upload",
  update_settings: "Settings",
  pin_change: "Pin Change",
  solve: "Solve",
  chat_apply: "Chat Apply",
  restore: "Restore",
  checkpoint: "Checkpoint",
};

function formatRelativeTime(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  const diffSec = Math.round((Date.now() - dt.getTime()) / 1000);
  if (diffSec < 60) return "just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return dt.toLocaleString(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function getMetricNum(
  metrics: Record<string, unknown> | undefined,
  key: string
): number | null {
  if (!metrics) return null;
  const val = metrics[key];
  if (typeof val === "number" && !Number.isNaN(val)) return val;
  return null;
}

export const HistoryDrawer: React.FC<HistoryDrawerProps> = ({
  open,
  onClose,
  workingRev,
  publishedRev,
  previewContext,
  onRevisionsChanged,
  onConflict,
}) => {
  const [view, setView] = useState<DrawerView>("timeline");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState<{
    kind: "clear" | "clash";
    text: string;
  } | null>(null);

  const [refs, setRefs] = useState<RevisionRefs | null>(null);
  const [revisions, setRevisions] = useState<RevisionManifest[]>([]);

  // Arbitrary two-revision compare selectors
  const [compareFrom, setCompareFrom] = useState<string>("");
  const [compareTo, setCompareTo] = useState<string>("");
  const [diffResult, setDiffResult] = useState<RevisionDiff | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState<string | null>(null);

  // Per-row inline controls
  const [taggingRevId, setTaggingRevId] = useState<string | null>(null);
  const [tagInput, setTagInput] = useState("");
  const [tagBusy, setTagBusy] = useState(false);

  const [confirmRestoreRevId, setConfirmRestoreRevId] = useState<string | null>(
    null
  );
  const [restoreBusy, setRestoreBusy] = useState(false);
  const [publishBusyRevId, setPublishBusyRevId] = useState<string | null>(null);
  const [previewBusyRevId, setPreviewBusyRevId] = useState<string | null>(null);

  const effectiveWorking = refs?.working_rev ?? workingRev;
  const effectivePublished = refs?.published_rev ?? publishedRev;

  const fetchHistory = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await getRevisions(50);
      setRefs(data.refs);
      setRevisions(data.revisions || []);
      if (data.revisions && data.revisions.length >= 2) {
        setCompareTo((prev) => prev || data.refs.working_rev || data.revisions[0].rev_id);
        setCompareFrom(
          (prev) =>
            prev ||
            (data.refs.published_rev &&
            data.refs.published_rev !== data.refs.working_rev
              ? data.refs.published_rev
              : data.revisions[1].rev_id)
        );
      }
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Could not load revision history."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setActionMessage(null);
    setConfirmRestoreRevId(null);
    setTaggingRevId(null);
    void fetchHistory();
  }, [open, fetchHistory]);

  // Close cleanly on Escape
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const workingManifest = useMemo(
    () => revisions.find((r) => r.rev_id === effectiveWorking) ?? null,
    [revisions, effectiveWorking]
  );

  const canQuickPublish = useMemo(() => {
    if (!effectiveWorking || effectiveWorking === effectivePublished) return false;
    if (!workingManifest) return false;
    const hv = getMetricNum(workingManifest.metrics, "hard_violations");
    if (hv !== null && hv > 0) return false;
    const assigned = getMetricNum(workingManifest.metrics, "assigned_sessions");
    if (assigned !== null && assigned <= 0) return false;
    return true;
  }, [effectiveWorking, effectivePublished, workingManifest]);

  const handleRunDiff = async (fromRev: string, toRev: string) => {
    if (!fromRev || !toRev) return;
    setCompareFrom(fromRev);
    setCompareTo(toRev);
    setView("diff");
    setDiffLoading(true);
    setDiffError(null);
    try {
      const res = await diffRevisions(fromRev, toRev);
      setDiffResult(res);
    } catch (err) {
      setDiffError(
        err instanceof Error ? err.message : "Could not compute revision diff."
      );
    } finally {
      setDiffLoading(false);
    }
  };

  const handleSubmitTag = async (revId: string) => {
    const clean = tagInput.trim();
    if (!clean || tagBusy) return;
    setTagBusy(true);
    setActionMessage(null);
    try {
      await createCheckpoint(clean, revId);
      setTaggingRevId(null);
      setTagInput("");
      setActionMessage({
        kind: "clear",
        text: `Tagged ${revId} as "${clean}".`,
      });
      await fetchHistory();
      await onRevisionsChanged();
    } catch (err) {
      setActionMessage({
        kind: "clash",
        text: err instanceof Error ? err.message : "Could not save checkpoint tag.",
      });
    } finally {
      setTagBusy(false);
    }
  };

  const handleConfirmRestore = async (targetRevId: string) => {
    if (restoreBusy) return;
    setRestoreBusy(true);
    setActionMessage(null);
    try {
      const res = await restoreRevision(targetRevId, {
        expected_working_rev: effectiveWorking,
      });
      setConfirmRestoreRevId(null);
      setActionMessage({
        kind: "clear",
        text: `Created ${res.revision.rev_id} restored from ${targetRevId}.`,
      });
      await fetchHistory();
      await onRevisionsChanged({ workingRev: res.revision.rev_id });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setConfirmRestoreRevId(null);
        onConflict(
          "Another tab or session updated the draft revision. Reload to sync before restoring."
        );
      } else {
        setActionMessage({
          kind: "clash",
          text:
            err instanceof Error
              ? err.message
              : `Could not restore ${targetRevId}.`,
        });
      }
    } finally {
      setRestoreBusy(false);
    }
  };

  const handlePublish = async (revId: string) => {
    if (publishBusyRevId) return;
    setPublishBusyRevId(revId);
    setActionMessage(null);
    try {
      await publishRevision(revId);
      setActionMessage({
        kind: "clear",
        text: `Published ${revId} to the public timetable view.`,
      });
      await fetchHistory();
      await onRevisionsChanged({ publishedRev: revId });
    } catch (err) {
      setActionMessage({
        kind: "clash",
        text:
          err instanceof Error ? err.message : `Could not publish ${revId}.`,
      });
    } finally {
      setPublishBusyRevId(null);
    }
  };

  const handlePreviewPdf = async (revId: string) => {
    if (previewBusyRevId) return;
    setPreviewBusyRevId(revId);
    setActionMessage(null);
    try {
      await previewRevisionPdf(revId, previewContext || undefined);
    } catch (err) {
      setActionMessage({
        kind: "clash",
        text:
          err instanceof Error
            ? err.message
            : `Could not preview PDF for ${revId}.`,
      });
    } finally {
      setPreviewBusyRevId(null);
    }
  };

  if (!open) return null;

  return (
    <div
      className="history-backdrop"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <aside
        className="history-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="Revision History and Diff"
      >
        <div className="history-drawer-head">
          <div className="history-head-title-row">
            <div className="history-title-group">
              <History size={17} />
              <div>
                <h3>Revision History &amp; Diff</h3>
                <p>
                  Append-only snapshots, checkpoints, and public publishing.
                </p>
              </div>
            </div>
            <div className="history-head-actions">
              <button
                type="button"
                className="icon-btn"
                title="Refresh history"
                aria-label="Refresh revision history"
                disabled={loading}
                onClick={() => void fetchHistory()}
              >
                <RefreshCw size={14} className={loading ? "spin-icon" : ""} />
              </button>
              <button
                type="button"
                className="icon-btn"
                title="Close history drawer"
                aria-label="Close revision history drawer"
                onClick={onClose}
              >
                <X size={15} />
              </button>
            </div>
          </div>

          {/* Quick Publish strip + Timeline/Diff mode switcher */}
          <div className="history-controls-row">
            <div className="history-tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={view === "timeline"}
                className={`history-tab ${view === "timeline" ? "is-active" : ""}`}
                onClick={() => setView("timeline")}
              >
                Timeline ({revisions.length})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={view === "diff"}
                className={`history-tab ${view === "diff" ? "is-active" : ""}`}
                onClick={() => setView("diff")}
              >
                <GitCompareArrows size={13} />
                <span>Diff</span>
              </button>
            </div>

            {canQuickPublish && effectiveWorking && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={publishBusyRevId !== null}
                onClick={() => void handlePublish(effectiveWorking)}
              >
                {publishBusyRevId === effectiveWorking ? (
                  <Loader2 size={13} className="spin-icon" />
                ) : (
                  <UploadCloud size={13} />
                )}
                <span>Publish {effectiveWorking}</span>
              </button>
            )}
          </div>

          {/* Arbitrary two-revision compare bar */}
          {revisions.length >= 2 && (
            <div className="history-compare-bar">
              <select
                className="history-select mono-num"
                aria-label="Compare from revision"
                value={compareFrom}
                onChange={(e) => setCompareFrom(e.target.value)}
              >
                {revisions.map((r) => (
                  <option key={`from-${r.rev_id}`} value={r.rev_id}>
                    {r.rev_id}
                    {r.rev_id === effectivePublished ? " (Published)" : ""}
                  </option>
                ))}
              </select>
              <span className="history-compare-arrow">→</span>
              <select
                className="history-select mono-num"
                aria-label="Compare to revision"
                value={compareTo}
                onChange={(e) => setCompareTo(e.target.value)}
              >
                {revisions.map((r) => (
                  <option key={`to-${r.rev_id}`} value={r.rev_id}>
                    {r.rev_id}
                    {r.rev_id === effectiveWorking ? " (Working)" : ""}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={!compareFrom || !compareTo || compareFrom === compareTo}
                onClick={() => void handleRunDiff(compareFrom, compareTo)}
              >
                Compare
              </button>
            </div>
          )}
        </div>

        <div className="history-drawer-body">
          {actionMessage && (
            <div
              className={`inline-alert ${
                actionMessage.kind === "clear"
                  ? "history-alert-clear"
                  : "alert-clash"
              }`}
              role="status"
            >
              {actionMessage.kind === "clear" ? (
                <CheckCircle2 size={14} />
              ) : (
                <AlertCircle size={14} />
              )}
              <span>{actionMessage.text}</span>
            </div>
          )}

          {view === "diff" ? (
            <DiffPanel
              diff={diffResult}
              loading={diffLoading}
              error={diffError}
              onBack={() => setView("timeline")}
            />
          ) : loading && revisions.length === 0 ? (
            <div className="diff-empty-panel">
              <Loader2 size={18} className="spin-icon" />
              <span>Loading revision timeline...</span>
            </div>
          ) : error ? (
            <div className="inline-alert alert-clash" role="alert">
              <AlertCircle size={15} />
              <span>{error}</span>
            </div>
          ) : revisions.length === 0 ? (
            <div className="diff-empty-panel">
              <span>No revisions recorded for this term yet.</span>
            </div>
          ) : (
            <ol className="history-timeline">
              {revisions.map((rev) => {
                const isWorking = rev.rev_id === effectiveWorking;
                const isPublished = rev.rev_id === effectivePublished;
                const hv = getMetricNum(rev.metrics, "hard_violations");
                const totalPen = getMetricNum(rev.metrics, "total_penalty");
                const satTh = getMetricNum(rev.metrics, "saturday_theory");
                const idleGaps = getMetricNum(rev.metrics, "cohort_idle_gaps");
                const assigned = getMetricNum(rev.metrics, "assigned_sessions");
                const hasViolations = hv !== null && hv > 0;
                const hasNoSchedule = assigned !== null && assigned <= 0;
                const publishBlocked = hasViolations || hasNoSchedule;

                return (
                  <li
                    key={rev.rev_id}
                    className={`history-row ${isWorking ? "is-working" : ""}`}
                  >
                    <div className="history-rail-col" aria-hidden="true">
                      <span
                        className={`history-rail-dot ${
                          isWorking
                            ? "dot-working"
                            : isPublished
                              ? "dot-published"
                              : ""
                        }`}
                      />
                      <span className="history-rail-line" />
                    </div>

                    <div className="history-card">
                      <div className="history-card-top">
                        <div className="history-id-wrap">
                          <span className="history-rev-id mono-num">
                            {rev.rev_id}
                          </span>
                          <span className="history-action-pill">
                            {ACTION_LABELS[rev.action] || rev.action}
                          </span>
                          {isWorking && (
                            <span className="history-working-badge">
                              WORKING
                            </span>
                          )}
                          {isPublished && (
                            <span className="history-published-badge">
                              PUBLISHED
                            </span>
                          )}
                        </div>
                        <span
                          className="history-timestamp"
                          title={rev.timestamp}
                        >
                          {rev.actor} · {formatRelativeTime(rev.timestamp)}
                        </span>
                      </div>

                      <p className="history-summary">{rev.summary}</p>

                      {rev.action === "restore" && rev.restored_from && (
                        <div className="history-restored-note mono-num">
                          Restored from {rev.restored_from}
                        </div>
                      )}

                      {rev.tags && rev.tags.length > 0 && (
                        <div className="history-tags-row">
                          {rev.tags.map((t) => (
                            <span key={t} className="history-tag-chip">
                              <Tag size={10} />
                              <span>{t}</span>
                            </span>
                          ))}
                        </div>
                      )}

                      <div className="history-metrics-row mono-num">
                        {hv !== null && (
                          <span
                            className={`history-metric-chip ${
                              hasViolations
                                ? "metric-chip-clash"
                                : "metric-chip-clear"
                            }`}
                          >
                            {hv} clash{hv === 1 ? "" : "es"}
                          </span>
                        )}
                        {totalPen !== null && (
                          <span className="history-metric-chip">
                            penalty {totalPen.toFixed(1)}
                          </span>
                        )}
                        {satTh !== null && (
                          <span className="history-metric-chip">
                            Sat theory {satTh}
                          </span>
                        )}
                        {idleGaps !== null && (
                          <span className="history-metric-chip">
                            gaps {idleGaps}
                          </span>
                        )}
                      </div>

                      {/* Inline Tag Form */}
                      {taggingRevId === rev.rev_id && (
                        <form
                          className="history-inline-form"
                          onSubmit={(e) => {
                            e.preventDefault();
                            void handleSubmitTag(rev.rev_id);
                          }}
                        >
                          <input
                            type="text"
                            className="field-input history-tag-input"
                            placeholder="Checkpoint label (e.g. exam-ready)"
                            value={tagInput}
                            maxLength={80}
                            autoFocus
                            onChange={(e) => setTagInput(e.target.value)}
                          />
                          <button
                            type="submit"
                            className="btn btn-primary btn-sm"
                            disabled={!tagInput.trim() || tagBusy}
                          >
                            {tagBusy ? "Saving..." : "Save"}
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={() => {
                              setTaggingRevId(null);
                              setTagInput("");
                            }}
                          >
                            Cancel
                          </button>
                        </form>
                      )}

                      {/* Inline Restore Confirmation */}
                      {confirmRestoreRevId === rev.rev_id && (
                        <div className="history-restore-confirm">
                          <p>
                            Creates a new revision from{" "}
                            <strong className="mono-num">{rev.rev_id}</strong>;
                            newer history stays intact and reversible.
                          </p>
                          <div className="history-confirm-actions">
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              disabled={restoreBusy}
                              onClick={() => void handleConfirmRestore(rev.rev_id)}
                            >
                              {restoreBusy ? "Restoring..." : "Confirm Restore"}
                            </button>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              disabled={restoreBusy}
                              onClick={() => setConfirmRestoreRevId(null)}
                            >
                              Cancel
                            </button>
                          </div>
                        </div>
                      )}

                      {/* Per-row actions */}
                      <div className="history-row-actions">
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          disabled={
                            !effectivePublished ||
                            rev.rev_id === effectivePublished
                          }
                          title={
                            effectivePublished
                              ? `Compare ${effectivePublished} → ${rev.rev_id}`
                              : "No published revision yet"
                          }
                          onClick={() => {
                            if (effectivePublished) {
                              void handleRunDiff(effectivePublished, rev.rev_id);
                            }
                          }}
                        >
                          <GitCompareArrows size={12} />
                          <span>Diff vs Published</span>
                        </button>

                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={() => {
                            setConfirmRestoreRevId(null);
                            setTaggingRevId(
                              taggingRevId === rev.rev_id ? null : rev.rev_id
                            );
                            setTagInput("");
                          }}
                        >
                          <Tag size={12} />
                          <span>Tag</span>
                        </button>

                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          disabled={previewBusyRevId !== null || hasNoSchedule}
                          title={
                            hasNoSchedule
                              ? "Revision has no solved schedule to preview"
                              : `Open authenticated A4 PDF preview for ${rev.rev_id}`
                          }
                          onClick={() => void handlePreviewPdf(rev.rev_id)}
                        >
                          {previewBusyRevId === rev.rev_id ? (
                            <Loader2 size={12} className="spin-icon" />
                          ) : (
                            <FileDown size={12} />
                          )}
                          <span>Preview PDF</span>
                        </button>

                        {!isWorking && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => {
                              setTaggingRevId(null);
                              setConfirmRestoreRevId(
                                confirmRestoreRevId === rev.rev_id
                                  ? null
                                  : rev.rev_id
                              );
                            }}
                          >
                            <RotateCcw size={12} />
                            <span>Restore</span>
                          </button>
                        )}

                        {!isPublished && (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            disabled={
                              publishBlocked || publishBusyRevId !== null
                            }
                            title={
                              hasViolations
                                ? `Cannot publish: ${hv} hard violation(s) remain`
                                : hasNoSchedule
                                  ? "Cannot publish: no solved schedule"
                                  : `Publish ${rev.rev_id} to public timetable`
                            }
                            onClick={() => void handlePublish(rev.rev_id)}
                          >
                            {publishBusyRevId === rev.rev_id ? (
                              <Loader2 size={12} className="spin-icon" />
                            ) : (
                              <UploadCloud size={12} />
                            )}
                            <span>Publish</span>
                          </button>
                        )}
                      </div>
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
        </div>
      </aside>
    </div>
  );
};
