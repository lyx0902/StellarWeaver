import { CheckCircle2, Minus, TrendingUp, XCircle } from "lucide-react";
import type { BenchmarkIndex, TrialSummary } from "../types";
import { formatDurationSeconds, formatPercent, formatUsd } from "../format";

interface ComparePageProps {
  data: BenchmarkIndex;
  onNavigate: (hash: string) => void;
}

export function ComparePage({ data, onNavigate }: ComparePageProps) {
  const v2 = data.runs.find((r) => r.version_tag === "V2") || data.runs[0];
  const v1 = data.runs.find((r) => r.version_tag === "V1") || data.runs[1];

  const v1ByTask = new Map<string, TrialSummary>((v1?.trials || []).map((t) => [t.task_name, t]));
  const v2ByTask = new Map<string, TrialSummary>((v2?.trials || []).map((t) => [t.task_name, t]));
  const tasks = Array.from(new Set([...v2ByTask.keys(), ...v1ByTask.keys()])).sort();

  const newlyPassed = tasks.filter((k) => !v1ByTask.get(k)?.passed && v2ByTask.get(k)?.passed).length;
  const regressions = tasks.filter((k) => v1ByTask.get(k)?.passed && !v2ByTask.get(k)?.passed).length;
  const cc1214 = data.baselines.leaderboard_cc_1214_overall;

  return (
    <main className="page-shell">
      <div className="breadcrumb">
        <a
          href={`#/runs/${v2.run_id}`}
          onClick={(e) => {
            e.preventDefault();
            onNavigate(`#/runs/${v2.run_id}`);
          }}
        >
          Jobs
        </a>
        <span className="breadcrumb-sep">/</span>
        <span style={{ color: "var(--text)", fontWeight: 500 }}>V1 vs V2 Comparison</span>
      </div>

      <div className="page-header">
        <div>
          <div className="page-title-row">
            <h1 className="page-title">Fast19 Cross-Run Comparison (V1 1017 vs V2 1214)</h1>
            <span className="badge badge-pass">
              <TrendingUp size={12} /> +{newlyPassed} newly solved · {regressions} regressions
            </span>
          </div>
          <p className="page-subtitle">
            Side-by-side comparison across all 19 fixed Terminal-Bench 4.1 tasks, including external Harbor Hub
            reference scores (Claude Code 1214, Ante 0.3.5, Claude Code 1017). Click any V1 or V2 badge to inspect that
            trial's full trajectory.
          </p>
        </div>
      </div>

      <div className="stats-grid">
        <div className="stat-card">
          <div className="stat-label">StellarWeaver V1 (1017)</div>
          <div className="stat-value">
            {v1.summary.passed}/{v1.summary.total_trials} ({formatPercent(v1.summary.mean_reward, 1)})
          </div>
          <div className="stat-sub">
            {formatUsd(v1.summary.cost_usd, 2)} · {formatPercent(v1.summary.cache_hit_ratio, 2)} cache ·{" "}
            {v1.summary.prefix_divergences} drift
          </div>
        </div>

        <div className="stat-card">
          <div className="stat-label">StellarWeaver V2 (1214 + Critic)</div>
          <div className="stat-value" style={{ color: "var(--green)" }}>
            {v2.summary.passed}/{v2.summary.total_trials} ({formatPercent(v2.summary.mean_reward, 1)})
          </div>
          <div className="stat-sub">
            {formatUsd(v2.summary.cost_usd, 2)} · {formatPercent(v2.summary.cache_hit_ratio, 2)} cache ·{" "}
            {v2.summary.prefix_divergences} drift
          </div>
        </div>

        <div className="stat-card">
          <div className="stat-label">Claude Code 1214 (Ref · 5×/task)</div>
          <div className="stat-value">
            {cc1214.fast19_passed}/{cc1214.fast19_total} ({formatPercent(cc1214.fast19_rate, 1)})
          </div>
          <div className="stat-sub">
            TB4.1 66-task: {cc1214.overall_score} (Harbor)
            {cc1214.official_self_reported
              ? ` · ${cc1214.official_self_reported} (DeepSeek self-reported, no per-task breakdown)`
              : ""}
          </div>
        </div>

        <div className="stat-card">
          <div className="stat-label">Delta (V1 → V2)</div>
          <div className="stat-value" style={{ color: "var(--blue)" }}>
            +{formatPercent(v2.summary.mean_reward - v1.summary.mean_reward, 1)}
          </div>
          <div className="stat-sub">
            +{newlyPassed} solved · {regressions} regressed · −{v1.summary.prefix_divergences} prefix drift
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Task-by-Task Matrix (19 Fixed Tasks)</h2>
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Click V1 or V2 cell to open full trial details
          </span>
        </div>
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Task</th>
                <th>V1 (1017)</th>
                <th>V2 (1214 + Critic)</th>
                <th>Delta</th>
                <th className="num-col">V2 CTRF</th>
                <th className="num-col">CC 1214 (5×)</th>
                <th className="num-col">Ante 1017</th>
                <th className="num-col">CC 1017 (5×)</th>
                <th className="num-col">V2 Cost / Time</th>
              </tr>
            </thead>
            <tbody>
              {tasks.map((task, i) => {
                const t1 = v1ByTask.get(task);
                const t2 = v2ByTask.get(task);
                const ref = data.baselines.per_task[task];
                const improved = !t1?.passed && Boolean(t2?.passed);
                const regressed = Boolean(t1?.passed) && !t2?.passed;
                return (
                  <tr key={task}>
                    <td className="mono" style={{ color: "var(--text-muted)" }}>{i + 1}</td>
                    <td className="mono" style={{ fontWeight: 600 }}>
                      <a
                        href={`#/runs/${v2.run_id}/trials/${task}/trajectory`}
                        onClick={(e) => {
                          e.preventDefault();
                          onNavigate(`#/runs/${v2.run_id}/trials/${task}/trajectory`);
                        }}
                      >
                        {task}
                      </a>
                    </td>
                    <td>
                      {t1 ? (
                        <button
                          type="button"
                          className={`badge ${t1.passed ? "badge-pass" : "badge-fail"}`}
                          style={{ cursor: "pointer" }}
                          onClick={() => onNavigate(`#/runs/${v1.run_id}/trials/${task}/trajectory`)}
                        >
                          {t1.passed ? <CheckCircle2 size={11} /> : <XCircle size={11} />}
                          {t1.passed ? "PASS" : "FAIL"}
                          {t1.ctrf_passed != null && t1.ctrf_total != null ? ` (${t1.ctrf_passed}/${t1.ctrf_total})` : ""}
                        </button>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td>
                      {t2 ? (
                        <button
                          type="button"
                          className={`badge ${t2.passed ? "badge-pass" : "badge-fail"}`}
                          style={{ cursor: "pointer" }}
                          onClick={() => onNavigate(`#/runs/${v2.run_id}/trials/${task}/trajectory`)}
                        >
                          {t2.passed ? <CheckCircle2 size={11} /> : <XCircle size={11} />}
                          {t2.passed ? "PASS" : "FAIL"}
                        </button>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td>
                      {improved ? (
                        <span className="badge badge-pass">Improved</span>
                      ) : regressed ? (
                        <span className="badge badge-fail">Regressed</span>
                      ) : (
                        <span style={{ color: "var(--text-faint)", display: "inline-flex", alignItems: "center" }}>
                          <Minus size={13} />
                        </span>
                      )}
                    </td>
                    <td className="num-col mono">
                      {t2?.ctrf_passed != null && t2?.ctrf_total != null ? `${t2.ctrf_passed}/${t2.ctrf_total}` : "—"}
                    </td>
                    <td className="num-col mono">
                      {ref ? `${ref.cc_1214[0]}/${ref.cc_1214[1]}` : "—"}
                    </td>
                    <td className="num-col mono">
                      {ref ? (ref.ante_1017 ? "PASS" : "FAIL") : "—"}
                    </td>
                    <td className="num-col mono">
                      {ref ? `${ref.cc_1017[0]}/${ref.cc_1017[1]}` : "—"}
                    </td>
                    <td className="num-col mono" style={{ fontSize: 12 }}>
                      {t2 ? `${formatUsd(t2.cost_usd, 3)} · ${formatDurationSeconds(t2.agent_wall_s)}` : "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <p style={{ marginTop: 12, fontSize: 12, color: "var(--text-muted)" }}>
        {data.baselines.source_note}
      </p>
    </main>
  );
}
