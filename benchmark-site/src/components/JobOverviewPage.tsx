import { useMemo, useState } from "react";
import {
  ArrowUpDown,
  Check,
  CheckCircle2,
  Copy,
  Download,
  GitCompareArrows,
  PanelRightClose,
  PanelRightOpen,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import type { BenchmarkIndex, RunSummary, TrialSummary } from "../types";
import {
  copyToClipboard,
  downloadJson,
  formatDateTime,
  formatDurationSeconds,
  formatInt,
  formatPercent,
  formatTokens,
  formatUsd,
  shortId,
} from "../format";

interface JobOverviewPageProps {
  data: BenchmarkIndex;
  run: RunSummary;
  onNavigate: (hash: string) => void;
}

type SortKey = "task_name" | "reward" | "duration_s" | "cost_usd" | "input_tokens" | "tool_calls";

export function JobOverviewPage({ data, run, onNavigate }: JobOverviewPageProps) {
  const [tab, setTab] = useState<"overview" | "trials" | "configuration">("overview");
  const [showSidebar, setShowSidebar] = useState(true);
  const [statusFilter, setStatusFilter] = useState<"all" | "passed" | "failed">("all");
  const [search, setSearch] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("task_name");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  const [copiedCfg, setCopiedCfg] = useState(false);

  const filteredTrials = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = run.trials.filter((t) => {
      if (statusFilter === "passed" && !t.passed) return false;
      if (statusFilter === "failed" && t.passed) return false;
      if (q && !t.task_name.toLowerCase().includes(q) && !t.trial_name.toLowerCase().includes(q)) return false;
      return true;
    });
    return [...list].sort((a, b) => {
      let cmp = 0;
      if (sortKey === "task_name") cmp = a.task_name.localeCompare(b.task_name);
      else cmp = ((a[sortKey] as number) || 0) - ((b[sortKey] as number) || 0);
      return sortDir === "asc" ? cmp : -cmp;
    });
  }, [run.trials, statusFilter, search, sortKey, sortDir]);

  function toggleSort(key: SortKey) {
    if (sortKey === key) setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setSortKey(key);
      setSortDir(key === "task_name" ? "asc" : "desc");
    }
  }

  function renderCriticPill(t: TrialSummary) {
    if (!t.critic) return <span style={{ color: "var(--text-faint)" }}>—</span>;
    const parts: string[] = [];
    if (t.critic.r1_status) parts.push(`R1:${t.critic.r1_status}`);
    if (t.critic.r2_status) parts.push(`R2:${t.critic.r2_status}`);
    const cls = t.critic.blocking_count > 0 ? "badge-warn" : "badge-info";
    return (
      <span className={`badge ${cls}`} title={`${t.critic.blocking_count} blocking, ${t.critic.warning_count} warning`}>
        {parts.join(" · ")}
        {t.critic.blocking_count > 0 ? ` (${t.critic.blocking_count}B)` : ""}
      </span>
    );
  }

  const s = run.summary;
  const passPct = s.total_trials ? (s.passed / s.total_trials) * 100 : 0;

  return (
    <main className="page-shell">
      <div className="breadcrumb">
        <span>Explore</span>
        <span className="breadcrumb-sep">/</span>
        <span>stellarweaver</span>
        <span className="breadcrumb-sep">/</span>
        <span>jobs</span>
        <span className="breadcrumb-sep">/</span>
        <span style={{ color: "var(--text)", fontWeight: 500 }}>{run.run_id}</span>
      </div>

      <div className="page-header">
        <div>
          <div className="page-title-row">
            <h1 className="page-title">{run.title}</h1>
            <span className="badge badge-pass">Completed</span>
            <span className="badge badge-neutral mono">{run.version_tag}</span>
          </div>
          <p className="page-subtitle">{run.description}</p>
        </div>

        <div className="header-actions">
          <button type="button" className="btn" onClick={() => onNavigate("#/compare")}>
            <GitCompareArrows size={14} />
            Compare V1 vs V2
          </button>
          <button type="button" className="btn" onClick={() => setShowSidebar((v) => !v)}>
            {showSidebar ? <PanelRightClose size={14} /> : <PanelRightOpen size={14} />}
            {showSidebar ? "Hide details" : "Show details"}
          </button>
        </div>
      </div>

      <div className="tab-bar" role="tablist">
        <button
          type="button"
          className={`tab-btn ${tab === "overview" ? "active" : ""}`}
          onClick={() => setTab("overview")}
        >
          Overview
        </button>
        <button
          type="button"
          className={`tab-btn ${tab === "trials" ? "active" : ""}`}
          onClick={() => setTab("trials")}
        >
          Trials <span className="tab-count">{s.total_trials}</span>
        </button>
        <button
          type="button"
          className={`tab-btn ${tab === "configuration" ? "active" : ""}`}
          onClick={() => setTab("configuration")}
        >
          Configuration
        </button>
      </div>

      <div className={`layout-with-sidebar ${showSidebar ? "" : "sidebar-hidden"}`}>
        <section style={{ minWidth: 0 }}>
          {tab === "overview" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
              {/* Completion bar card */}
              <div className="card">
                <div className="card-body">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8, flexWrap: "wrap", gap: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 12, fontSize: 13 }}>
                      <strong className="tabular">{s.total_trials} completed</strong>
                      <span style={{ color: "var(--green)" }} className="tabular">{s.passed} passed</span>
                      <span style={{ color: "var(--red)" }} className="tabular">{s.failed} failed</span>
                      <span style={{ color: "var(--text-muted)" }} className="tabular">{s.exceptions} errors</span>
                    </div>
                    <span className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      {run.dataset} · {run.subset}
                    </span>
                  </div>
                  <div className="progress-bar">
                    <div className="progress-seg-pass" style={{ width: `${passPct}%` }} />
                    <div className="progress-seg-fail" style={{ width: `${100 - passPct}%` }} />
                  </div>
                </div>
              </div>

              {/* 4 KPI cards (Harbor Hub Overview) */}
              <div className="stats-grid" style={{ marginBottom: 0 }}>
                <div className="stat-card">
                  <div className="stat-label">Mean reward</div>
                  <div className="stat-value">{formatPercent(s.mean_reward, 2)}</div>
                  <div className="stat-sub">
                    {s.passed} / {s.total_trials} tasks passed
                  </div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Tokens & cache hit</div>
                  <div className="stat-value">{formatTokens(s.input_tokens + s.output_tokens)}</div>
                  <div className="stat-sub">
                    {formatPercent(s.cache_hit_ratio, 2)} cached · {formatTokens(s.output_tokens)} out
                  </div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Inference cost</div>
                  <div className="stat-value">{formatUsd(s.cost_usd, 2)}</div>
                  <div className="stat-sub">
                    +{formatUsd(s.failed_cost_usd, 2)} failed calls
                  </div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Calls & stability</div>
                  <div className="stat-value">{formatInt(s.tool_calls)} tools</div>
                  <div className="stat-sub">
                    {formatInt(s.completed_model_calls)} calls · {s.prefix_divergences} prefix drift
                  </div>
                </div>
              </div>

              {/* 5-stage ledger (V2 Critic runs) */}
              {run.stages && run.stages.length > 0 && (
                <div className="card">
                  <div className="card-header">
                    <h2 className="card-title">
                      <ShieldCheck size={15} />
                      Five-Stage Cost & Wall-Time Ledger (Parent + Independent Critic)
                    </h2>
                    <span className="badge badge-info">
                      {s.critic_r1_count} R1 · {s.critic_r2_count} R2 · {s.critic_blocking_total}B / {s.critic_warning_total}W
                    </span>
                  </div>
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Stage</th>
                          <th className="num-col">Model Calls (Fail)</th>
                          <th className="num-col">Tool Calls</th>
                          <th className="num-col">Input Tokens</th>
                          <th className="num-col">Cache Hit</th>
                          <th className="num-col">Output</th>
                          <th className="num-col">Cost</th>
                          <th className="num-col">Wall Time</th>
                        </tr>
                      </thead>
                      <tbody>
                        {run.stages.map((st) => (
                          <tr key={st.key}>
                            <td style={{ fontWeight: 550 }}>{st.label}</td>
                            <td className="num-col mono">
                              {formatInt(st.completed_model_calls)}
                              {st.failed_model_calls > 0 ? ` (${st.failed_model_calls})` : ""}
                            </td>
                            <td className="num-col mono">{formatInt(st.tool_calls)}</td>
                            <td className="num-col mono">{formatTokens(st.input_tokens)}</td>
                            <td className="num-col mono">{formatPercent(st.cache_hit_ratio, 2)}</td>
                            <td className="num-col mono">{formatTokens(st.output_tokens)}</td>
                            <td className="num-col mono">{formatUsd(st.cost_usd, 4)}</td>
                            <td className="num-col mono">{formatDurationSeconds(st.wall_seconds)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* Quick Trials preview table */}
              <div className="card">
                <div className="card-header">
                  <h2 className="card-title">Trials ({s.total_trials})</h2>
                  <button type="button" className="btn btn-xs" onClick={() => setTab("trials")}>
                    Filter & sort all
                  </button>
                </div>
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Trial</th>
                        <th>Reward</th>
                        <th className="num-col">CTRF</th>
                        {run.version_tag === "V2" && <th>Critic</th>}
                        <th className="num-col">Steps</th>
                        <th className="num-col">Duration</th>
                        <th className="num-col">Cost</th>
                      </tr>
                    </thead>
                    <tbody>
                      {run.trials.map((t) => (
                        <tr
                          key={t.task_name}
                          className="clickable-row"
                          onClick={() => onNavigate(`#/runs/${run.run_id}/trials/${t.task_name}/trajectory`)}
                        >
                          <td>
                            <div style={{ fontWeight: 600 }} className="mono">{t.task_name}</div>
                            <div style={{ fontSize: 11.5, color: "var(--text-muted)" }} className="mono">
                              {t.trial_name}
                            </div>
                          </td>
                          <td>
                            <span className={`badge ${t.passed ? "badge-pass" : "badge-fail"}`}>
                              {t.passed ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
                              {t.reward.toFixed(1)}
                            </span>
                          </td>
                          <td className="num-col mono">
                            {t.ctrf_passed != null && t.ctrf_total != null ? `${t.ctrf_passed}/${t.ctrf_total}` : "—"}
                          </td>
                          {run.version_tag === "V2" && <td>{renderCriticPill(t)}</td>}
                          <td className="num-col mono">{t.steps}</td>
                          <td className="num-col mono">{formatDurationSeconds(t.duration_s)}</td>
                          <td className="num-col mono">{formatUsd(t.cost_usd, 3)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {tab === "trials" && (
            <div>
              <div className="toolbar">
                <div className="segmented">
                  <button
                    type="button"
                    className={statusFilter === "all" ? "active" : ""}
                    onClick={() => setStatusFilter("all")}
                  >
                    All {s.total_trials}
                  </button>
                  <button
                    type="button"
                    className={statusFilter === "passed" ? "active" : ""}
                    onClick={() => setStatusFilter("passed")}
                  >
                    Passed {s.passed}
                  </button>
                  <button
                    type="button"
                    className={statusFilter === "failed" ? "active" : ""}
                    onClick={() => setStatusFilter("failed")}
                  >
                    Failed {s.failed}
                  </button>
                </div>

                <input
                  type="search"
                  className="search-input"
                  placeholder="Filter tasks by name..."
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>

              <div className="card">
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th className="sortable" onClick={() => toggleSort("task_name")}>
                          Trial <ArrowUpDown size={11} />
                        </th>
                        <th className="sortable" onClick={() => toggleSort("reward")}>
                          Reward <ArrowUpDown size={11} />
                        </th>
                        <th className="num-col">CTRF</th>
                        {run.version_tag === "V2" && <th>Critic</th>}
                        <th className="num-col sortable" onClick={() => toggleSort("tool_calls")}>
                          Tools <ArrowUpDown size={11} />
                        </th>
                        <th className="num-col sortable" onClick={() => toggleSort("input_tokens")}>
                          Input (Cache) <ArrowUpDown size={11} />
                        </th>
                        <th className="num-col sortable" onClick={() => toggleSort("duration_s")}>
                          Duration <ArrowUpDown size={11} />
                        </th>
                        <th className="num-col sortable" onClick={() => toggleSort("cost_usd")}>
                          Cost <ArrowUpDown size={11} />
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredTrials.map((t) => (
                        <tr
                          key={t.task_name}
                          className="clickable-row"
                          onClick={() => onNavigate(`#/runs/${run.run_id}/trials/${t.task_name}/trajectory`)}
                        >
                          <td>
                            <div style={{ fontWeight: 600 }} className="mono">{t.task_name}</div>
                            <div style={{ fontSize: 11.5, color: "var(--text-muted)" }} className="mono">
                              {t.trial_name}
                            </div>
                          </td>
                          <td>
                            <span className={`badge ${t.passed ? "badge-pass" : "badge-fail"}`}>
                              {t.reward.toFixed(1)}
                            </span>
                          </td>
                          <td className="num-col mono">
                            {t.ctrf_passed != null && t.ctrf_total != null ? `${t.ctrf_passed}/${t.ctrf_total}` : "—"}
                          </td>
                          {run.version_tag === "V2" && <td>{renderCriticPill(t)}</td>}
                          <td className="num-col mono">{formatInt(t.tool_calls)}</td>
                          <td className="num-col mono">
                            {formatTokens(t.input_tokens)}{" "}
                            <span style={{ color: "var(--text-muted)", fontSize: 11.5 }}>
                              ({formatPercent(t.cache_hit_ratio, 1)})
                            </span>
                          </td>
                          <td className="num-col mono">{formatDurationSeconds(t.duration_s)}</td>
                          <td className="num-col mono">{formatUsd(t.cost_usd, 3)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {tab === "configuration" && (
            <div className="card">
              <div className="card-header">
                <h2 className="card-title mono">job/config.json</h2>
                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={async () => {
                      if (await copyToClipboard(JSON.stringify(run.job_config, null, 2))) {
                        setCopiedCfg(true);
                        setTimeout(() => setCopiedCfg(false), 1500);
                      }
                    }}
                  >
                    {copiedCfg ? <Check size={12} /> : <Copy size={12} />}
                    {copiedCfg ? "Copied" : "Copy"}
                  </button>
                  <button
                    type="button"
                    className="btn btn-xs"
                    onClick={() => downloadJson(`${run.run_id}-config.json`, run.job_config)}
                  >
                    <Download size={12} />
                    Download
                  </button>
                </div>
              </div>
              <pre className="code-viewer wrap" style={{ maxHeight: 680, overflow: "auto" }}>
                {JSON.stringify(run.job_config, null, 2)}
              </pre>
            </div>
          )}
        </section>

        {showSidebar && (
          <aside className="sidebar" aria-label="Job details">
            <div className="sidebar-section">
              <h3 className="sidebar-heading">Details</h3>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-label">Status</span>
                  <span className="badge badge-pass">Completed</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Dataset</span>
                  <span className="kv-value mono" style={{ fontSize: 11.5 }}>{run.dataset}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Agent</span>
                  <span className="kv-value">{run.agent_label}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Model</span>
                  <span className="kv-value">{run.model_label}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Trials</span>
                  <span className="kv-value mono">{s.total_trials} ({s.exceptions} errors)</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Mean reward</span>
                  <span className="kv-value mono">{formatPercent(s.mean_reward, 2)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Started</span>
                  <span className="kv-value">{formatDateTime(run.started_at)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Ran for</span>
                  <span className="kv-value mono">{formatDurationSeconds(run.job_duration_s)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Job ID</span>
                  <span className="kv-value mono" title={run.job_id || ""}>{shortId(run.job_id)}</span>
                </div>
              </div>
            </div>

            <div className="sidebar-section">
              <h3 className="sidebar-heading">Tokens & Cost</h3>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-label">Input</span>
                  <span className="kv-value mono">{formatTokens(s.input_tokens)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Cache reads</span>
                  <span className="kv-value mono">
                    {formatTokens(s.cached_input_tokens)} ({formatPercent(s.cache_hit_ratio, 2)})
                  </span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Output</span>
                  <span className="kv-value mono">{formatTokens(s.output_tokens)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Reasoning</span>
                  <span className="kv-value mono">{formatTokens(s.reasoning_tokens)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Inference cost</span>
                  <span className="kv-value mono">{formatUsd(s.cost_usd, 4)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Failed call cost</span>
                  <span className="kv-value mono">{formatUsd(s.failed_cost_usd, 4)}</span>
                </div>
              </div>
            </div>

            <div className="sidebar-section">
              <h3 className="sidebar-heading">Harness Telemetry</h3>
              <div className="kv-list">
                <div className="kv-row">
                  <span className="kv-label">Model calls</span>
                  <span className="kv-value mono">
                    {formatInt(s.completed_model_calls)} ok / {formatInt(s.failed_model_calls)} fail
                  </span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Tool calls</span>
                  <span className="kv-value mono">{formatInt(s.tool_calls)}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Compactions</span>
                  <span className="kv-value mono">{s.compactions}</span>
                </div>
                <div className="kv-row">
                  <span className="kv-label">Prefix drift</span>
                  <span className={`badge ${s.prefix_divergences === 0 ? "badge-pass" : "badge-warn"}`}>
                    {formatInt(s.prefix_divergences)}
                  </span>
                </div>
              </div>
            </div>

            <div className="sidebar-section">
              <h3 className="sidebar-heading">External Reference</h3>
              <div style={{ fontSize: 12, color: "var(--text-muted)", lineHeight: 1.55 }}>
                <strong style={{ color: "var(--text)" }}>CC 1214 (5×/task):</strong>{" "}
                {data.baselines.leaderboard_cc_1214_overall.fast19_passed}/
                {data.baselines.leaderboard_cc_1214_overall.fast19_total} (
                {formatPercent(data.baselines.leaderboard_cc_1214_overall.fast19_rate, 2)}) on Fast19;{" "}
                {data.baselines.leaderboard_cc_1214_overall.overall_score} across all{" "}
                {data.baselines.leaderboard_cc_1214_overall.overall_tasks} TB4.1 tasks
                {data.baselines.leaderboard_cc_1214_overall.official_self_reported
                  ? ` (DeepSeek self-reported ${data.baselines.leaderboard_cc_1214_overall.official_self_reported}, no public per-task breakdown)`
                  : ""}.
              </div>
            </div>
          </aside>
        )}
      </div>
    </main>
  );
}
