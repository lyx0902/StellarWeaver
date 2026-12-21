import { ExternalLink, GitCompareArrows, Layers } from "lucide-react";
import type { BenchmarkIndex } from "../types";

interface TopNavProps {
  data: BenchmarkIndex;
  activeView: "job" | "trial" | "compare";
  activeRunId: string;
  onNavigate: (hash: string) => void;
}

export function TopNav({ data, activeView, activeRunId, onNavigate }: TopNavProps) {
  return (
    <header className="topnav">
      <a
        href={`#/runs/${activeRunId}`}
        className="topnav-brand"
        onClick={(e) => {
          e.preventDefault();
          onNavigate(`#/runs/${activeRunId}`);
        }}
      >
        <span className="brand-mark">SW</span>
        <span>StellarWeaver Hub</span>
        <span className="brand-badge">TB 4.1</span>
      </a>

      <nav className="topnav-links" aria-label="Primary">
        <button
          type="button"
          className={`topnav-link ${activeView === "job" || activeView === "trial" ? "active" : ""}`}
          onClick={() => onNavigate(`#/runs/${activeRunId}`)}
        >
          <Layers size={14} />
          Jobs
        </button>
        <button
          type="button"
          className={`topnav-link ${activeView === "compare" ? "active" : ""}`}
          onClick={() => onNavigate("#/compare")}
        >
          <GitCompareArrows size={14} />
          V1 vs V2 Compare
        </button>
      </nav>

      <div className="topnav-spacer" />

      <div className="topnav-right">
        <select
          className="run-pill-select"
          aria-label="Select benchmark run"
          value={activeRunId}
          onChange={(e) => onNavigate(`#/runs/${e.target.value}`)}
        >
          {data.runs.map((run) => (
            <option key={run.run_id} value={run.run_id}>
              {run.short_label} ({run.summary.passed}/{run.summary.total_trials})
            </option>
          ))}
        </select>

        <a
          href={data.project.repo_url}
          target="_blank"
          rel="noreferrer"
          className="btn"
        >
          GitHub
          <ExternalLink size={12} />
        </a>
      </div>
    </header>
  );
}
