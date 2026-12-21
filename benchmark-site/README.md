# StellarWeaver · Terminal-Bench 4.1 Evaluation Hub

Static Harbor-Hub-style web archive displaying the full execution details of StellarWeaver's two complete Terminal-Bench 4.1 `fast19` evaluation runs:

- **V2 (`fast19-v2-1214`)**: `13/19 (68.42%)` · DeepSeek V4.1 Flash 1214 · Fullpower + Always-Report Independent Critic (Evidence v2)
- **V1 (`fast19-1017`)**: `5/19 (26.32%)` · DeepSeek V4.1 Flash 1017 · `terminal-minimal` baseline

## Features

- **Job Overview & Trials Explorer**: Harbor Hub-inspired overview KPIs, 5-stage cost & wall-time ledger (Parent + R1/R2 Critic), sortable/filterable trials table, and collapsible right metadata sidebar.
- **V1 vs V2 Cross-Run Matrix**: Task-by-task delta against V1 (`1017`), V2 (`1214`), and external Harbor Hub references (`Claude Code 1214`, `Ante 0.3.5`, `Claude Code 1017`).
- **Full Trial Detail (7 Tabs)**:
  - **Trajectory**: Proportional step-duration bar, per-step token/cache/`reasoning_tokens` telemetry, harness milestones (`context.compacted`, `critic.*`, prefix drift), copyable bash commands & expandable outputs.
  - **Critic Review** (V2): R1 & R2 verdicts, blocking/warning findings with matched Bash evidence receipts, parent agent dispositions, requirement coverage matrix, and collapsible full independent Critic trajectories.
  - **Verifier**: Rewards, `reward-details.json`, CTRF test case table with pass/fail filters, `stdout`/`stderr`, and file browser (including PNG plots).
  - **Logs**, **Artifacts** (split-pane code/image explorer + summary table), **Agent** (`manifest.json`, `trial-report.json`, trajectory JSON download), and **Configuration** (`config.json` / `lock.json`).

## Local Development

```bash
# 1. Re-export static JSON from local .validation/ runs (optional; already exported in public/data/)
python benchmark-site/scripts/export_runs.py

# 2. Install dependencies & preview
cd benchmark-site
npm install
npm run dev
```

## Build & GitHub Pages Deployment

```bash
cd benchmark-site
npm run build
```

Push to `master` (or trigger the **Deploy TB4.1 Benchmark Site to GitHub Pages** workflow manually). In GitHub repository settings, set **Settings → Pages → Source** to **GitHub Actions**.
