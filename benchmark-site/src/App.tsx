import { useCallback, useEffect, useRef, useState } from "react";
import type { BenchmarkIndex, TrialDetail } from "./types";
import { TopNav } from "./components/TopNav";
import { JobOverviewPage } from "./components/JobOverviewPage";
import { ComparePage } from "./components/ComparePage";
import { TrialDetailPage, type TrialTab } from "./components/TrialDetailPage";
import { ErrorBoundary } from "./ErrorBoundary";

const VALID_TABS: ReadonlySet<TrialTab> = new Set([
  "trajectory",
  "critic",
  "verifier",
  "logs",
  "artifacts",
  "agent",
  "configuration",
]);
const MAX_TRIAL_CACHE = 12;

type Route =
  | { view: "compare" }
  | { view: "job"; runId: string }
  | { view: "trial"; runId: string; taskName: string; tab: TrialTab };

function parseHash(hash: string, defaultRunId: string): Route {
  const clean = hash.replace(/^#\/?/, "").replace(/\/+$/, "");
  if (!clean) return { view: "job", runId: defaultRunId };
  const parts = clean.split("/");
  if (parts[0] === "compare") return { view: "compare" };
  if (parts[0] === "runs" && parts[1]) {
    const runId = decodeURIComponent(parts[1]);
    if (parts[2] === "trials" && parts[3]) {
      const taskName = decodeURIComponent(parts[3]);
      const rawTab = parts[4] || "trajectory";
      const tab: TrialTab = VALID_TABS.has(rawTab as TrialTab) ? (rawTab as TrialTab) : "trajectory";
      return { view: "trial", runId, taskName, tab };
    }
    return { view: "job", runId };
  }
  return { view: "job", runId: defaultRunId };
}

export function App() {
  const [indexData, setIndexData] = useState<BenchmarkIndex | null>(null);
  const [indexError, setIndexError] = useState<string | null>(null);
  const [hash, setHash] = useState<string>(() => window.location.hash || "");

  const [trialDetail, setTrialDetail] = useState<TrialDetail | null>(null);
  const [trialLoading, setTrialLoading] = useState(false);
  const [trialError, setTrialError] = useState<string | null>(null);
  const trialCache = useRef<Map<string, TrialDetail>>(new Map());

  useEffect(() => {
    fetch("./data/index.json")
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json() as Promise<BenchmarkIndex>;
      })
      .then((d) => setIndexData(d))
      .catch((err) => setIndexError(String(err)));
  }, []);

  useEffect(() => {
    const onHashChange = () => setHash(window.location.hash || "");
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  const navigate = useCallback((nextHash: string) => {
    if (window.location.hash !== nextHash) {
      window.location.hash = nextHash;
    } else {
      setHash(nextHash);
    }
    window.scrollTo({ top: 0, behavior: "instant" as ScrollBehavior });
  }, []);

  const defaultRunId = indexData?.runs[0]?.run_id || "fast19-v2-1214";
  const route = parseHash(hash, defaultRunId);

  useEffect(() => {
    if (!indexData || route.view !== "trial") {
      setTrialLoading(false);
      setTrialError(null);
      return;
    }
    const cacheKey = `${route.runId}/${route.taskName}`;
    const cached = trialCache.current.get(cacheKey);
    if (cached) {
      setTrialDetail(cached);
      setTrialLoading(false);
      setTrialError(null);
      return;
    }
    const controller = new AbortController();
    setTrialLoading(true);
    setTrialError(null);
    fetch(
      `./data/trials/${encodeURIComponent(route.runId)}/${encodeURIComponent(route.taskName)}.json`,
      { signal: controller.signal }
    )
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status} loading trial data`);
        return res.json() as Promise<TrialDetail>;
      })
      .then((detail) => {
        if (controller.signal.aborted) return;
        const cache = trialCache.current;
        if (cache.size >= MAX_TRIAL_CACHE) {
          const oldestKey = cache.keys().next().value;
          if (oldestKey !== undefined) cache.delete(oldestKey);
        }
        cache.set(cacheKey, detail);
        setTrialDetail(detail);
        setTrialLoading(false);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setTrialError(String(err));
        setTrialLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [indexData, route.view, route.view === "trial" ? route.runId : "", route.view === "trial" ? route.taskName : ""]);

  if (indexError) {
    return (
      <div className="page-shell">
        <div className="card">
          <div className="empty-state">
            Failed to load benchmark index (<code>./data/index.json</code>): {indexError}
          </div>
        </div>
      </div>
    );
  }

  if (!indexData) {
    return (
      <div className="page-shell">
        <div className="card">
          <div className="empty-state">Loading StellarWeaver TB4.1 benchmark archive…</div>
        </div>
      </div>
    );
  }

  const activeRunId =
    route.view === "job" || route.view === "trial" ? route.runId : defaultRunId;
  const activeRun =
    indexData.runs.find((r) => r.run_id === activeRunId) || indexData.runs[0];

  return (
    <ErrorBoundary>
      <TopNav
        data={indexData}
        activeView={route.view}
        activeRunId={activeRun.run_id}
        onNavigate={navigate}
      />

      {route.view === "compare" && <ComparePage data={indexData} onNavigate={navigate} />}

      {route.view === "job" && (
        <JobOverviewPage data={indexData} run={activeRun} onNavigate={navigate} />
      )}

      {route.view === "trial" && (
        <>
          {trialLoading && (
            <main className="page-shell">
              <div className="card">
                <div className="empty-state">
                  Loading trial <code className="mono">{route.taskName}</code> ({route.runId})…
                </div>
              </div>
            </main>
          )}
          {!trialLoading && trialError && (
            <main className="page-shell">
              <div className="card">
                <div className="empty-state">Failed to load trial: {trialError}</div>
              </div>
            </main>
          )}
          {!trialLoading && !trialError && trialDetail && (
            <TrialDetailPage
              data={indexData}
              run={activeRun}
              trial={trialDetail}
              activeTab={route.tab}
              onNavigate={navigate}
            />
          )}
        </>
      )}
    </ErrorBoundary>
  );
}
