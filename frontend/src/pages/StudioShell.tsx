import React, { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  AlertCircle,
  Calendar,
  Database,
  ExternalLink,
  LogOut,
  RefreshCw,
  Settings,
} from "lucide-react";
import {
  getAdminMe,
  getPublicTimetable,
  getRevisions,
  logoutAdmin,
  resolveApiUrl,
  type Branding,
  type LensType,
  type PublicSession,
  type PublicTimetableResponse,
} from "../api/client";
import { BrandMark } from "../components/BrandMark";
import { HistoryDrawer } from "../components/HistoryDrawer";
import { DataOnboarding } from "./DataOnboarding";
import { InstitutionSettings } from "./InstitutionSettings";
import { SolverStudio } from "./SolverStudio";

type StudioTab = "timetable" | "onboarding" | "settings";

export const StudioShell: React.FC = () => {
  const navigate = useNavigate();
  const [authChecked, setAuthChecked] = useState(false);
  const [adminUser, setAdminUser] = useState<string>("admin");
  const [activeTab, setActiveTab] = useState<StudioTab>("timetable");

  const [timetable, setTimetable] = useState<PublicTimetableResponse | null>(
    null
  );
  const [workingRev, setWorkingRev] = useState<string | null>(null);
  const [publishedRev, setPublishedRev] = useState<string | null>(null);
  const [syncGeneration, setSyncGeneration] = useState(0);
  const [conflictMessage, setConflictMessage] = useState<string | null>(null);
  const [syncingConflict, setSyncingConflict] = useState(false);

  const [historyOpen, setHistoryOpen] = useState(false);
  const [previewContext, setPreviewContext] = useState<{
    lens: LensType;
    entityId: string;
  } | null>(null);

  const [branding, setBranding] = useState<Branding | null>(null);
  const [logoCacheKey, setLogoCacheKey] = useState<number>(() => Date.now());
  const [logoBroken, setLogoBroken] = useState(false);

  const refreshTimetable = useCallback(async (revOverride?: string | null) => {
    try {
      const revData = await getRevisions(1);
      const nextWorking =
        revOverride !== undefined ? revOverride : revData.refs.working_rev;
      const nextPublished = revData.refs.published_rev;
      setWorkingRev(nextWorking);
      setPublishedRev(nextPublished);
      setConflictMessage(null);

      const tt = await getPublicTimetable(nextWorking || undefined);
      setTimetable(tt);
      setBranding(tt.branding);
      setSyncGeneration((g) => g + 1);
    } catch {
      // Fallback: try fetching published timetable without blocking UI
      try {
        const tt = await getPublicTimetable(revOverride || undefined);
        setTimetable(tt);
        setBranding(tt.branding);
      } catch {
        // Keep existing timetable view on transient error
      }
    }
  }, []);

  useEffect(() => {
    let active = true;
    getAdminMe()
      .then(async (res) => {
        if (!active) return;
        setAdminUser(res.admin.sub);
        setAuthChecked(true);
        let latestWorking: string | null = null;
        let latestPublished: string | null = null;
        try {
          const revData = await getRevisions(1);
          latestWorking = revData.refs.working_rev;
          latestPublished = revData.refs.published_rev;
        } catch {
          // Non-fatal fallback
        }
        if (!active) return;
        setWorkingRev(latestWorking);
        setPublishedRev(latestPublished);
        const tt = await getPublicTimetable(latestWorking || undefined);
        if (!active) return;
        setTimetable(tt);
        setBranding(tt.branding);
      })
      .catch(() => {
        if (!active) return;
        logoutAdmin();
        navigate("/login", { replace: true });
      });

    return () => {
      active = false;
    };
  }, [navigate]);

  const handleBrandingUpdated = (
    nextBranding: Branding,
    nextLogoCacheKey: number
  ) => {
    setBranding(nextBranding);
    setLogoCacheKey(nextLogoCacheKey);
    setLogoBroken(false);
    setTimetable((prev) =>
      prev ? { ...prev, branding: nextBranding } : prev
    );
  };

  const handleTimetableUpdated = (nextSessions: PublicSession[]) => {
    setTimetable((prev) =>
      prev ? { ...prev, sessions: nextSessions, has_timetable: true } : prev
    );
    void refreshTimetable();
  };

  const handleRevisionConflict = useCallback((message?: string) => {
    setConflictMessage(
      message ||
        "Another tab or session updated the draft revision. Reload to sync your workspace before applying changes."
    );
  }, []);

  const handleReloadAfterConflict = async () => {
    setSyncingConflict(true);
    try {
      await refreshTimetable();
    } finally {
      setSyncingConflict(false);
    }
  };

  const handleLogout = () => {
    logoutAdmin();
    navigate("/login", { replace: true });
  };

  if (!authChecked) {
    return (
      <div className="page-shell">
        <div className="status-panel">Verifying registrar session...</div>
      </div>
    );
  }

  const isSolverView = activeTab === "timetable";

  return (
    <div className={`studio-shell ${isSolverView ? "is-solver-view" : ""}`}>
      <header className="studio-header">
        <div
          className={`studio-header-inner ${
            isSolverView ? "is-full-bleed" : ""
          }`}
        >
          <div className="studio-brand">
            <BrandMark variant="light" size={24} />
            <span className="studio-wordmark">sundial</span>
            <span className="studio-divider">/</span>
            {branding?.logo_url && !logoBroken && (
              <img
                src={`${resolveApiUrl(branding.logo_url)}?v=${logoCacheKey}`}
                alt=""
                className="studio-inst-logo"
                onError={() => setLogoBroken(true)}
              />
            )}
            <span className="studio-inst">
              {branding?.institution_name || "Registrar Studio"}
            </span>
          </div>

          <nav className="studio-nav" aria-label="Studio sections">
            <button
              type="button"
              className={`studio-nav-tab ${
                activeTab === "timetable" ? "is-active" : ""
              }`}
              onClick={() => setActiveTab("timetable")}
            >
              <Calendar size={15} />
              <span>Timetable &amp; Solver</span>
            </button>
            <button
              type="button"
              className={`studio-nav-tab ${
                activeTab === "onboarding" ? "is-active" : ""
              }`}
              onClick={() => setActiveTab("onboarding")}
            >
              <Database size={15} />
              <span>Data Onboarding</span>
            </button>
            <button
              type="button"
              className={`studio-nav-tab ${
                activeTab === "settings" ? "is-active" : ""
              }`}
              onClick={() => setActiveTab("settings")}
            >
              <Settings size={15} />
              <span>Institution Settings</span>
            </button>
          </nav>

          <div className="studio-actions">
            <span className="studio-user-pill">{adminUser}</span>
            <Link to="/" className="btn btn-ghost">
              <ExternalLink size={14} />
              <span>Public View</span>
            </Link>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={handleLogout}
            >
              <LogOut size={14} />
              <span>Logout</span>
            </button>
          </div>
        </div>
      </header>

      {/* Unified Studio-Wide 409 Conflict Banner */}
      {conflictMessage && (
        <div className="studio-conflict-bar" role="alert">
          <div className="studio-conflict-inner">
            <div className="studio-conflict-text">
              <AlertCircle size={16} />
              <span>{conflictMessage}</span>
            </div>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={syncingConflict}
              onClick={() => void handleReloadAfterConflict()}
            >
              <RefreshCw
                size={13}
                className={syncingConflict ? "spin-icon" : ""}
              />
              <span>{syncingConflict ? "Syncing..." : "Reload & Sync"}</span>
            </button>
          </div>
        </div>
      )}

      <main className={isSolverView ? "studio-main-solver" : "studio-main"}>
        {activeTab === "timetable" && timetable && (
          <SolverStudio
            timetable={timetable}
            workingRev={workingRev}
            publishedRev={publishedRev}
            syncGeneration={syncGeneration}
            onTimetableUpdated={handleTimetableUpdated}
            onRefreshWorkspace={refreshTimetable}
            onRevisionConflict={handleRevisionConflict}
            onOpenHistory={() => setHistoryOpen(true)}
            onPreviewContextChange={setPreviewContext}
            onOpenOnboarding={() => setActiveTab("onboarding")}
          />
        )}

        {activeTab === "onboarding" && (
          <DataOnboarding
            onProceedToSolver={() => {
              void refreshTimetable();
              setActiveTab("timetable");
            }}
            onDataChanged={() => void refreshTimetable()}
          />
        )}

        {activeTab === "settings" && (
          <InstitutionSettings
            initialPeriods={timetable?.grid_config.periods}
            logoCacheKey={logoCacheKey}
            workingRev={workingRev}
            syncGeneration={syncGeneration}
            onBrandingUpdated={handleBrandingUpdated}
            onSchemaUpdated={() => void refreshTimetable()}
            onRevisionConflict={handleRevisionConflict}
          />
        )}
      </main>

      <HistoryDrawer
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        workingRev={workingRev}
        publishedRev={publishedRev}
        previewContext={previewContext}
        onRevisionsChanged={async (opts) => {
          await refreshTimetable(opts?.workingRev);
        }}
        onConflict={(msg) => handleRevisionConflict(msg)}
      />
    </div>
  );
};
