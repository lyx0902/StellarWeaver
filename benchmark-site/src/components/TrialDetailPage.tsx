import { useEffect, useMemo, useState } from "react";
import {
  Check,
  CheckCircle2,
  Copy,
  Download,
  FileCode2,
  Image as ImageIcon,
  Maximize2,
  Minimize2,
  PanelRightClose,
  PanelRightOpen,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import type { BenchmarkIndex, RunSummary, TrialDetail } from "../types";
import {
  copyToClipboard,
  downloadJson,
  formatBytes,
  formatDateTime,
  formatDurationMs,
  formatDurationSeconds,
  formatInt,
  formatPercent,
  formatTokens,
  formatUsd,
  shortId,
} from "../format";
import { TrajectoryView } from "./TrajectoryView";
import { CriticPanel } from "./CriticPanel";

export type TrialTab =
  | "trajectory"
  | "critic"
  | "verifier"
  | "logs"
  | "artifacts"
  | "agent"
  | "configuration";

interface TrialDetailPageProps {
  data: BenchmarkIndex;
  run: RunSummary;
  trial: TrialDetail;
  activeTab: TrialTab;
  onNavigate: (hash: string) => void;
}

function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-xs"
      onClick={async () => {
        if (await copyToClipboard(text)) {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        }
      }}
    >
      {copied ? <Check size={12} /> : <Copy size={12} />}
      {copied ? "Copied" : label}
    </button>
  );
}

export function TrialDetailPage({
  data,
  run,
  trial,
  activeTab,
  onNavigate,
}: TrialDetailPageProps) {
  const [showSidebar, setShowSidebar] = useState(true);
  const [fullWidth, setFullWidth] = useState(false);

  // Verifier local state
  const [verifierView, setVerifierView] = useState<"summary" | "files">("summary");
  const [verifierStream, setVerifierStream] = useState<"stdout" | "stderr">("stdout");
  const [ctrfFilter, setCtrfFilter] = useState<"all" | "failed" | "passed">("all");
  const [selectedVerifierFile, setSelectedVerifierFile] = useState<string>("");

  // Artifacts local state
  const [artifactsView, setArtifactsView] = useState<"files" | "summary">("files");
  const [selectedArtifact, setSelectedArtifact] = useState<string>("");
  const [wrapLines, setWrapLines] = useState(true);

  // Agent files local state
  const [agentSubView, setAgentSubView] = useState<"manifest" | "report">("report");

  // Config sub view
  const [configSubView, setConfigSubView] = useState<"config" | "lock">("config");

  useEffect(() => {
    setSelectedVerifierFile(trial.verifier.files[0]?.name || "");
    setSelectedArtifact(trial.artifacts.files[0]?.path || "");
    setCtrfFilter("all");
  }, [trial.run_id, trial.task_name]);

  const siblingRuns = useMemo(() => {
    return data.runs
      .map((r) => ({
        run: r,
        trialSummary: r.trials.find((t) => t.task_name === trial.task_name),
      }))
      .filter((x) => Boolean(x.trialSummary));
  }, [data.runs, trial.task_name]);

  const ctrfTests = useMemo(() => {
    const tests = trial.verifier.ctrf?.tests || [];
    if (ctrfFilter === "failed") return tests.filter((t) => t.status !== "passed");
    if (ctrfFilter === "passed") return tests.filter((t) => t.status === "passed");
    return tests;
  }, [trial.verifier.ctrf, ctrfFilter]);

  const activeVerifierFile =
    trial.verifier.files.find((f) => f.name === selectedVerifierFile) || trial.verifier.files[0];

  const activeArtifactFile =
    trial.artifacts.files.find((f) => f.path === selectedArtifact) || trial.artifacts.files[0];

  const tabs: Array<{ id: TrialTab; label: string; count?: string | number; show?: boolean }> = [
    { id: "trajectory", label: "Trajectory", count: trial.trajectory.total_steps, show: true },
    {
      id: "critic",
      label: "Critic Review",
      count: trial.critic ? `R${trial.critic.rounds.length}` : undefined,
      show: Boolean(trial.critic),
    },
    {
      id: "verifier",
      label: "Verifier",
      count: trial.verifier.ctrf
        ? `${trial.verifier.ctrf.summary.passed}/${trial.verifier.ctrf.summary.tests}`
        : undefined,
      show: true,
    },
    { id: "logs", label: "Logs", show: true },
    { id: "artifacts", label: "Artifacts", count: trial.artifacts.total_files, show: true },
    { id: "agent", label: "Agent", show: true },
    { id: "configuration", label: "Configuration", show: true },
  ];

  const visibleTabs = tabs.filter((t) => t.show);
  const effectiveTab: TrialTab = visibleTabs.some((t) => t.id === activeTab) ? activeTab : "trajectory";

  function switchTab(next: TrialTab) {
    onNavigate(`#/runs/${run.run_id}/trials/${trial.task_name}/${next}`);
  }

  return (
    <main className={`page-shell ${fullWidth ? "full-width" : ""}`}>
      {/* Breadcrumb (Harbor Hub style) */}
      <div className="breadcrumb">
        <a
          href={`#/runs/${run.run_id}`}
          onClick={(e) => {
            e.preventDefault();
            onNavigate(`#/runs/${run.run_id}`);
          }}
        >
          Explore
        </a>
        <span className="breadcrumb-sep">/</span>
        <span>stellarweaver</span>
        <span className="breadcrumb-sep">/</span>
        <a
          href={`#/runs/${run.run_id}`}
          onClick={(e) => {
            e.preventDefault();
            onNavigate(`#/runs/${run.run_id}`);
          }}
        >
          {run.run_id}
        </a>
        <span className="breadcrumb-sep">/</span>
        <span style={{ color: "var(--text)", fontWeight: 500 }} className="mono">
          {trial.task_name}
        </span>
      </div>

      {/* Trial Banner Header */}
      <div className="page-header">
        <div>
          <div className="page-title-row">
            <h1 className="page-title mono">{trial.trial_name}</h1>
            <span className={`badge ${trial.passed ? "badge-pass" : "badge-fail"}`}>
              {trial.passed ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
              reward {trial.reward.toFixed(1)}
            </span>
            {trial.critic && (
              <span className="badge badge-info">
                <ShieldCheck size={12} />
                Critic {trial.critic.rounds.map((r) => `R${r.round}:${r.status}`).join(" · ")}
              </span>
            )}
          </div>
          <p className="page-subtitle">
            {trial.dataset} · {trial.agent_label} · {trial.model_label}
          </p>
        </div>

        <div className="header-actions">
          {siblingRuns.length > 1 && (
            <select
              className="run-pill-select"
              aria-label="Switch run for this task"
              value={run.run_id}
              onChange={(e) => onNavigate(`#/runs/${e.target.value}/trials/${trial.task_name}/${effectiveTab}`)}
            >
              {siblingRuns.map(({ run: sr, trialSummary }) => (
                <option key={sr.run_id} value={sr.run_id}>
                  {sr.short_label} · {trialSummary?.passed ? "PASS (1.0)" : "FAIL (0.0)"}
                </option>
              ))}
            </select>
          )}

          <button type="button" className="btn" onClick={() => setFullWidth((v) => !v)}>
            {fullWidth ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
            {fullWidth ? "Normal width" : "Use full width"}
          </button>

          <button type="button" className="btn" onClick={() => setShowSidebar((v) => !v)}>
            {showSidebar ? <PanelRightClose size={14} /> : <PanelRightOpen size={14} />}
            {showSidebar ? "Hide details" : "Show details"}
          </button>
        </div>
      </div>

      {/* Trial Tabs */}
      <div className="tab-bar" role="tablist" aria-label="Trial">
        {visibleTabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={effectiveTab === t.id}
            className={`tab-btn ${effectiveTab === t.id ? "active" : ""}`}
            onClick={() => switchTab(t.id)}
          >
            {t.label}
            {t.count !== undefined && <span className="tab-count">{t.count}</span>}
          </button>
        ))}
      </div>

      <div className={`layout-with-sidebar ${showSidebar ? "" : "sidebar-hidden"}`}>
        <section style={{ minWidth: 0 }}>
          {/* TAB 1: TRAJECTORY */}
          {effectiveTab === "trajectory" && (
            <TrajectoryView
              trajectory={trial.trajectory}
              agentLabel="StellarWeaver"
            />
          )}

          {/* TAB 2: CRITIC REVIEW (V2 exclusive) */}
          {effectiveTab === "critic" && trial.critic && <CriticPanel critic={trial.critic} />}

          {/* TAB 3: VERIFIER */}
          {effectiveTab === "verifier" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              <div className="toolbar" style={{ marginBottom: 0 }}>
                <div className="segmented">
                  <button
                    type="button"
                    className={verifierView === "summary" ? "active" : ""}
                    onClick={() => setVerifierView("summary")}
                  >
                    Summary
                  </button>
                  <button
                    type="button"
                    className={verifierView === "files" ? "active" : ""}
                    onClick={() => setVerifierView("files")}
                  >
                    Files ({trial.verifier.files.length})
                  </button>
                </div>
              </div>

              {verifierView === "summary" ? (
                <>
                  {/* Rewards & Reward Details */}
                  <div className="card">
                    <div className="card-header">
                      <h2 className="card-title">Rewards</h2>
                    </div>
                    <div className="card-body">
                      <div style={{ display: "flex", gap: 16, flexWrap: "wrap", alignItems: "center" }}>
                        {Object.entries(trial.verifier.rewards || {}).map(([k, v]) => (
                          <div key={k} style={{ display: "flex", alignItems: "center", gap: 8 }}>
                            <span className="mono" style={{ color: "var(--text-muted)" }}>{k}</span>
                            <span className={`badge ${v >= 1 ? "badge-pass" : "badge-fail"} mono`}>
                              {Number(v).toFixed(1)}
                            </span>
                          </div>
                        ))}
                      </div>
                      {trial.verifier.reward_details != null && (
                        <details style={{ marginTop: 12 }}>
                          <summary style={{ cursor: "pointer", fontSize: 12.5, color: "var(--text-muted)" }}>
                            Reward details · from reward-details.json
                          </summary>
                          <pre className="code-viewer wrap" style={{ marginTop: 8, border: "1px solid var(--border)", borderRadius: 6 }}>
                            {JSON.stringify(trial.verifier.reward_details, null, 2)}
                          </pre>
                        </details>
                      )}
                    </div>
                  </div>

                  {/* CTRF Tests */}
                  {trial.verifier.ctrf && (
                    <div className="card">
                      <div className="card-header">
                        <h2 className="card-title">
                          Tests · from ctrf.json
                          <span className="badge badge-pass">{trial.verifier.ctrf.summary.passed} passed</span>
                          {trial.verifier.ctrf.summary.failed > 0 && (
                            <span className="badge badge-fail">{trial.verifier.ctrf.summary.failed} failed</span>
                          )}
                          <span className="mono" style={{ fontSize: 11.5, color: "var(--text-muted)", fontWeight: 400 }}>
                            {formatDurationMs(trial.verifier.ctrf.summary.duration_ms)}
                          </span>
                        </h2>
                        <div className="segmented">
                          <button
                            type="button"
                            className={ctrfFilter === "all" ? "active" : ""}
                            onClick={() => setCtrfFilter("all")}
                          >
                            All ({trial.verifier.ctrf.tests.length})
                          </button>
                          <button
                            type="button"
                            className={ctrfFilter === "failed" ? "active" : ""}
                            onClick={() => setCtrfFilter("failed")}
                          >
                            Failed ({trial.verifier.ctrf.summary.failed})
                          </button>
                          <button
                            type="button"
                            className={ctrfFilter === "passed" ? "active" : ""}
                            onClick={() => setCtrfFilter("passed")}
                          >
                            Passed ({trial.verifier.ctrf.summary.passed})
                          </button>
                        </div>
                      </div>
                      <div className="table-wrap">
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>Test Case</th>
                              <th>Status</th>
                              <th className="num-col">Duration</th>
                            </tr>
                          </thead>
                          <tbody>
                            {ctrfTests.map((tc, idx) => (
                              <tr key={`${tc.name}-${idx}`}>
                                <td>
                                  <div className="mono" style={{ fontSize: 12.5, fontWeight: 500 }}>{tc.name}</div>
                                  {(tc.message || tc.trace) && (
                                    <pre
                                      className="code-viewer wrap"
                                      style={{
                                        marginTop: 6,
                                        background: "var(--red-bg)",
                                        border: "1px solid var(--red-border)",
                                        borderRadius: 6,
                                        fontSize: 11.5,
                                      }}
                                    >
                                      {tc.message || tc.trace}
                                    </pre>
                                  )}
                                </td>
                                <td>
                                  <span className={`badge ${tc.status === "passed" ? "badge-pass" : "badge-fail"}`}>
                                    {tc.status}
                                  </span>
                                </td>
                                <td className="num-col mono">{formatDurationMs(tc.duration)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}

                  {/* Output stdout / stderr */}
                  <div className="card">
                    <div className="card-header">
                      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                        <h2 className="card-title">Output</h2>
                        <div className="segmented">
                          <button
                            type="button"
                            className={verifierStream === "stdout" ? "active" : ""}
                            onClick={() => setVerifierStream("stdout")}
                          >
                            stdout
                          </button>
                          <button
                            type="button"
                            className={verifierStream === "stderr" ? "active" : ""}
                            onClick={() => setVerifierStream("stderr")}
                          >
                            stderr
                          </button>
                        </div>
                      </div>
                      <CopyButton
                        text={verifierStream === "stdout" ? trial.verifier.stdout : trial.verifier.stderr}
                      />
                    </div>
                    {(verifierStream === "stdout" ? trial.verifier.stdout : trial.verifier.stderr) ? (
                      <pre className="code-viewer wrap" style={{ maxHeight: 540, overflow: "auto" }}>
                        {verifierStream === "stdout" ? trial.verifier.stdout : trial.verifier.stderr}
                      </pre>
                    ) : (
                      <div className="empty-state">
                        No {verifierStream} output captured (results recorded in structured JSON / CTRF).
                      </div>
                    )}
                  </div>
                </>
              ) : (
                <div className="split-pane">
                  <div className="file-tree-pane">
                    <div className="file-tree-head">
                      <span>Verifier files</span>
                      <span className="mono">{trial.verifier.files.length}</span>
                    </div>
                    {trial.verifier.files.map((vf) => (
                      <button
                        key={vf.name}
                        type="button"
                        className={`file-item ${activeVerifierFile?.name === vf.name ? "active" : ""}`}
                        onClick={() => setSelectedVerifierFile(vf.name)}
                      >
                        <span className="mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {vf.name}
                        </span>
                        <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)", flexShrink: 0 }}>
                          {formatBytes(vf.size_bytes)}
                        </span>
                      </button>
                    ))}
                  </div>
                  <div className="file-viewer-pane">
                    {activeVerifierFile ? (
                      <>
                        <div className="file-viewer-head">
                          <span className="mono" style={{ fontWeight: 600, fontSize: 12.5 }}>
                            {activeVerifierFile.name}
                          </span>
                          <div style={{ display: "flex", gap: 8 }}>
                            {activeVerifierFile.content != null && <CopyButton text={activeVerifierFile.content} />}
                          </div>
                        </div>
                        <div className="file-viewer-body">
                          {activeVerifierFile.data_uri ? (
                            <div style={{ padding: 16, textAlign: "center" }}>
                              <img
                                src={activeVerifierFile.data_uri}
                                alt={activeVerifierFile.name}
                                style={{ maxWidth: "100%", borderRadius: 6, border: "1px solid var(--border)" }}
                              />
                            </div>
                          ) : activeVerifierFile.content != null ? (
                            <pre className="code-viewer wrap">{activeVerifierFile.content || "(empty file)"}</pre>
                          ) : (
                            <div className="empty-state">Binary file ({formatBytes(activeVerifierFile.size_bytes)})</div>
                          )}
                        </div>
                      </>
                    ) : (
                      <div className="empty-state">No verifier files available.</div>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* TAB 4: LOGS */}
          {effectiveTab === "logs" && (
            <div className="card">
              <div className="card-header">
                <h2 className="card-title mono">
                  trial.log
                  <span className="badge badge-neutral">{formatBytes(trial.logs.original_bytes)}</span>
                  {trial.logs.truncated && <span className="badge badge-warn">head + tail preview</span>}
                </h2>
                <div style={{ display: "flex", gap: 8 }}>
                  <button type="button" className="btn btn-xs" onClick={() => setWrapLines((v) => !v)}>
                    {wrapLines ? "Disable wrap" : "Wrap long lines"}
                  </button>
                  <CopyButton text={trial.logs.trial_log} />
                </div>
              </div>
              {trial.logs.trial_log ? (
                <pre className={`code-viewer ${wrapLines ? "wrap" : ""}`} style={{ maxHeight: 720, overflow: "auto" }}>
                  {trial.logs.trial_log}
                </pre>
              ) : (
                <div className="empty-state">No trial.log captured.</div>
              )}
            </div>
          )}

          {/* TAB 5: ARTIFACTS */}
          {effectiveTab === "artifacts" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="toolbar" style={{ marginBottom: 0 }}>
                <div className="segmented">
                  <button
                    type="button"
                    className={artifactsView === "files" ? "active" : ""}
                    onClick={() => setArtifactsView("files")}
                  >
                    Files ({trial.artifacts.total_files})
                  </button>
                  <button
                    type="button"
                    className={artifactsView === "summary" ? "active" : ""}
                    onClick={() => setArtifactsView("summary")}
                  >
                    Summary
                  </button>
                </div>
                <span className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  Total: {formatBytes(trial.artifacts.total_bytes)}
                </span>
              </div>

              {trial.artifacts.files.length === 0 ? (
                <div className="card">
                  <div className="empty-state">No artifacts exported for this trial.</div>
                </div>
              ) : artifactsView === "files" ? (
                <div className="split-pane">
                  <div className="file-tree-pane">
                    <div className="file-tree-head">
                      <span>Artifacts</span>
                      <span className="mono">{trial.artifacts.total_files}</span>
                    </div>
                    {trial.artifacts.files.map((af) => (
                      <button
                        key={af.path}
                        type="button"
                        className={`file-item ${activeArtifactFile?.path === af.path ? "active" : ""}`}
                        onClick={() => setSelectedArtifact(af.path)}
                        title={af.path}
                      >
                        <span
                          className="mono"
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 6,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {af.data_uri ? <ImageIcon size={12} /> : <FileCode2 size={12} />}
                          {af.path}
                        </span>
                        <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)", flexShrink: 0 }}>
                          {formatBytes(af.size_bytes)}
                        </span>
                      </button>
                    ))}
                  </div>
                  <div className="file-viewer-pane">
                    {activeArtifactFile && (
                      <>
                        <div className="file-viewer-head">
                          <span className="mono" style={{ fontWeight: 600, fontSize: 12.5 }}>
                            {activeArtifactFile.path}
                          </span>
                          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                            <span className="mono" style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                              {formatBytes(activeArtifactFile.size_bytes)}
                            </span>
                            {activeArtifactFile.content != null && (
                              <>
                                <button type="button" className="btn btn-xs" onClick={() => setWrapLines((v) => !v)}>
                                  {wrapLines ? "No wrap" : "Wrap long lines"}
                                </button>
                                <CopyButton text={activeArtifactFile.content} />
                              </>
                            )}
                          </div>
                        </div>
                        <div className="file-viewer-body">
                          {activeArtifactFile.data_uri ? (
                            <div style={{ padding: 16, textAlign: "center" }}>
                              <img
                                src={activeArtifactFile.data_uri}
                                alt={activeArtifactFile.path}
                                style={{ maxWidth: "100%", borderRadius: 6, border: "1px solid var(--border)" }}
                              />
                            </div>
                          ) : activeArtifactFile.content != null ? (
                            <pre className={`code-viewer ${wrapLines ? "wrap" : ""}`}>
                              {activeArtifactFile.content || "(empty file)"}
                            </pre>
                          ) : (
                            <div className="empty-state">
                              Binary artifact ({activeArtifactFile.ext || "binary"}, {formatBytes(activeArtifactFile.size_bytes)}) — inline preview omitted in static bundle.
                            </div>
                          )}
                        </div>
                      </>
                    )}
                  </div>
                </div>
              ) : (
                <div className="card">
                  <div className="card-header">
                    <h2 className="card-title">
                      {trial.artifacts.total_files} artifacts archived ({formatBytes(trial.artifacts.total_bytes)})
                    </h2>
                  </div>
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Saved Path</th>
                          <th>Type</th>
                          <th className="num-col">Size</th>
                          <th>Preview</th>
                        </tr>
                      </thead>
                      <tbody>
                        {trial.artifacts.files.map((af) => (
                          <tr
                            key={af.path}
                            className="clickable-row"
                            onClick={() => {
                              setSelectedArtifact(af.path);
                              setArtifactsView("files");
                            }}
                          >
                            <td className="mono" style={{ fontWeight: 500 }}>{af.path}</td>
                            <td className="mono">{af.ext || (af.is_binary ? "binary" : "text")}</td>
                            <td className="num-col mono">{formatBytes(af.size_bytes)}</td>
                            <td>
                              {af.data_uri ? (
                                <span className="badge badge-info">Image</span>
                              ) : af.content != null ? (
                                <span className="badge badge-pass">Text{af.truncated ? " (truncated)" : ""}</span>
                              ) : (
                                <span className="badge badge-neutral">Binary</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* TAB 6: AGENT */}
          {effectiveTab === "agent" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="toolbar" style={{ marginBottom: 0 }}>
                <div className="segmented">
                  <button
                    type="button"
                    className={agentSubView === "report" ? "active" : ""}
                    onClick={() => setAgentSubView("report")}
                  >
                    trial-report.json (summary)
                  </button>
                  <button
                    type="button"
                    className={agentSubView === "manifest" ? "active" : ""}
                    onClick={() => setAgentSubView("manifest")}
                  >
                    manifest.json
                  </button>
                </div>

                <div style={{ display: "flex", gap: 8 }}>
                  <CopyButton
                    text={JSON.stringify(
                      agentSubView === "report" ? trial.agent_files.trial_report : trial.agent_files.manifest,
                      null,
                      2
                    )}
                  />
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() => downloadJson(`${trial.trial_name}-trajectory.json`, trial.trajectory)}
                  >
                    <Download size={12} />
                    Download trajectory.json
                  </button>
                </div>
              </div>

              <div className="card">
                <pre className="code-viewer wrap" style={{ maxHeight: 700, overflow: "auto" }}>
                  {JSON.stringify(
                    agentSubView === "report" ? trial.agent_files.trial_report : trial.agent_files.manifest,
                    null,
                    2
                  )}
                </pre>
              </div>
            </div>
          )}

          {/* TAB 7: CONFIGURATION */}
          {effectiveTab === "configuration" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="toolbar" style={{ marginBottom: 0 }}>
                <div className="segmented">
                  <button
                    type="button"
                    className={configSubView === "config" ? "active" : ""}
                    onClick={() => setConfigSubView("config")}
                  >
                    config.json
                  </button>
                  <button
                    type="button"
                    className={configSubView === "lock" ? "active" : ""}
                    onClick={() => setConfigSubView("lock")}
                  >
                    lock.json
                  </button>
                </div>

                <div style={{ display: "flex", gap: 8 }}>
                  <CopyButton
                    text={JSON.stringify(
                      configSubView === "config" ? trial.config.config_json : trial.config.lock_json,
                      null,
                      2
                    )}
                  />
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() =>
                      downloadJson(
                        `${trial.trial_name}-${configSubView}.json`,
                        configSubView === "config" ? trial.config.config_json : trial.config.lock_json
                      )
                    }
                  >
                    <Download size={12} />
                    Download {configSubView}.json
                  </button>
                </div>
              </div>

              <div className="card">
                <pre className="code-viewer wrap" style={{ maxHeight: 700, overflow: "auto" }}>
                  {JSON.stringify(
                    configSubView === "config" ? trial.config.config_json : trial.config.lock_json,
                    null,
                    2
                  )}
                </pre>
              </div>
            </div>
          )}
        </section>

        {/* RIGHT COLLAPSIBLE SIDEBAR (Harbor Hub 1:1 structure) */}
        {showSidebar && (
          <aside className="sidebar" aria-label="Trial details">
            <div className="sidebar-section">
              <h3 className="sidebar-heading">Outcome</h3>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-label">Reward</span>
                  <span className={`badge ${trial.passed ? "badge-pass" : "badge-fail"} mono`}>
                    {trial.reward.toFixed(1)}
                  </span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Status</span>
                  <span className="kv-value">{trial.status === "error" ? "Error" : "Completed"}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">CTRF Tests</span>
                  <span className="kv-value mono">
                    {trial.verifier.ctrf
                      ? `${trial.verifier.ctrf.summary.passed}/${trial.verifier.ctrf.summary.tests}`
                      : "—"}
                  </span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Error</span>
                  <span className="kv-value">{trial.exception ? "Exception" : "None"}</span>
                </div>
              </div>
            </div>

            <div className="sidebar-section">
              <h3 className="sidebar-heading">Details</h3>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-label">Task</span>
                  <span className="kv-value mono" style={{ fontSize: 11.5 }}>{trial.task_name}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Dataset</span>
                  <span className="kv-value mono" style={{ fontSize: 11.5 }}>{trial.dataset}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Agent</span>
                  <span className="kv-value">{trial.agent_label}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Model</span>
                  <span className="kv-value">{trial.model_label}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Started</span>
                  <span className="kv-value">{formatDateTime(trial.started_at)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Trial ID</span>
                  <span className="kv-value mono" title={trial.trial_id}>{shortId(trial.trial_id)}</span>
                </div>
              </div>
            </div>

            <div className="sidebar-section">
              <h3 className="sidebar-heading">Timing</h3>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-label">Environment setup</span>
                  <span className="kv-value mono">{formatDurationSeconds(trial.timing.environment_setup_s)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Agent setup</span>
                  <span className="kv-value mono">{formatDurationSeconds(trial.timing.agent_setup_s)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Agent run</span>
                  <span className="kv-value mono">{formatDurationSeconds(trial.timing.agent_execution_s)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Verifier</span>
                  <span className="kv-value mono">{formatDurationSeconds(trial.timing.verifier_s)}</span>
                </div>
                <div className="kv-row" style={{ paddingTop: 4, borderTop: "1px solid var(--border)" }}>
                  <span className="kv-label" style={{ fontWeight: 600, color: "var(--text)" }}>Total</span>
                  <span className="kv-value mono" style={{ fontWeight: 650 }}>
                    {formatDurationSeconds(trial.timing.total_s)}
                  </span>
                </div>
              </div>
            </div>

            <div className="sidebar-section">
              <h3 className="sidebar-heading">Tokens</h3>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-label">Input</span>
                  <span className="kv-value mono">{formatTokens(trial.metrics.input_tokens)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Cache reads</span>
                  <span className="kv-value mono">
                    {formatTokens(trial.metrics.cached_input_tokens)} ({formatPercent(trial.metrics.cache_hit_ratio, 1)})
                  </span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Output</span>
                  <span className="kv-value mono">{formatTokens(trial.metrics.output_tokens)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Reasoning</span>
                  <span className="kv-value mono">{formatTokens(trial.metrics.reasoning_tokens)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Cost</span>
                  <span className="kv-value mono">{formatUsd(trial.metrics.cost_usd, 4)}</span>
                </div>
              </div>
            </div>

            <div className="sidebar-section">
              <h3 className="sidebar-heading">Harness</h3>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-label">Model calls</span>
                  <span className="kv-value mono">
                    {formatInt(trial.metrics.completed_model_calls)}
                    {trial.metrics.failed_model_calls > 0 ? ` (+${trial.metrics.failed_model_calls} fail)` : ""}
                  </span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Tool calls</span>
                  <span className="kv-value mono">{formatInt(trial.metrics.tool_calls)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Compactions</span>
                  <span className="kv-value mono">{trial.metrics.compactions}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Prefix drift</span>
                  <span className="kv-value mono">{trial.metrics.prefix_divergences}</span>
                </div>
                {trial.metrics.code_sha && (
                  <div className="kv-row">
                    <span className="kv-label">Code SHA</span>
                    <span className="kv-value mono">{shortId(trial.metrics.code_sha, 7)}</span>
                  </div>
                )}
              </div>
            </div>

            <div className="sidebar-section">
              <button
                type="button"
                className="btn"
                style={{ width: "100%" }}
                onClick={() => downloadJson(`${trial.trial_name}.json`, trial)}
              >
                <Download size={13} />
                Download trial JSON
              </button>
            </div>
          </aside>
        )}
      </div>
    </main>
  );
}
