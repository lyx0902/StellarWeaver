export interface ExternalBaselineTask {
  cc_1214: [number, number];
  ante_1017: boolean;
  cc_1017: [number, number];
}

export interface ExternalBaselines {
  source_note: string;
  leaderboard_cc_1214_overall: {
    label: string;
    overall_score: string;
    official_self_reported?: string;
    overall_tasks: number;
    attempts_per_task: number;
    fast19_passed: number;
    fast19_total: number;
    fast19_rate: number;
  };
  per_task: Record<string, ExternalBaselineTask>;
}

export interface CriticTrialBadge {
  rounds: number;
  r1_status: string | null;
  r2_status: string | null;
  blocking_count: number;
  warning_count: number;
  dispositions_count: number;
}

export interface TrialSummary {
  task_name: string;
  trial_name: string;
  trial_id: string;
  started_at: string | null;
  finished_at: string | null;
  status: "completed" | "error";
  reward: number;
  passed: boolean;
  ctrf_passed: number | null;
  ctrf_total: number | null;
  duration_s: number | null;
  agent_wall_s: number;
  steps: number;
  input_tokens: number;
  cached_input_tokens: number;
  cache_hit_ratio: number;
  output_tokens: number;
  reasoning_tokens: number;
  cost_usd: number;
  failed_cost_usd: number;
  completed_model_calls: number;
  failed_model_calls: number;
  tool_calls: number;
  compactions: number;
  prefix_divergences: number;
  artifacts_count: number;
  critic: CriticTrialBadge | null;
  data_path: string;
}

export interface StageLedger {
  key: string;
  label: string;
  completed_model_calls: number;
  failed_model_calls: number;
  tool_calls: number;
  input_tokens: number;
  cached_input_tokens: number;
  cache_hit_ratio: number;
  output_tokens: number;
  cost_usd: number;
  wall_seconds: number;
}

export interface RunSummary {
  run_id: string;
  job_id: string | null;
  title: string;
  short_label: string;
  version_tag: string;
  description: string;
  dataset: string;
  subset: string;
  agent_label: string;
  model_label: string;
  model_id: string;
  config_relpath: string;
  started_at: string | null;
  finished_at: string | null;
  job_duration_s: number | null;
  summary: {
    total_trials: number;
    passed: number;
    failed: number;
    exceptions: number;
    mean_reward: number;
    input_tokens: number;
    cached_input_tokens: number;
    cache_hit_ratio: number;
    output_tokens: number;
    reasoning_tokens: number;
    cost_usd: number;
    failed_cost_usd: number;
    completed_model_calls: number;
    failed_model_calls: number;
    tool_calls: number;
    compactions: number;
    prefix_divergences: number;
    agent_wall_seconds: number;
    critic_r1_count: number;
    critic_r2_count: number;
    critic_blocking_total: number;
    critic_warning_total: number;
  };
  stages: StageLedger[] | null;
  job_config: Record<string, unknown>;
  lock_summary: { task_count: number };
  trials: TrialSummary[];
}

export interface BenchmarkIndex {
  schema_version: number;
  generated_at: string;
  project: {
    name: string;
    subtitle: string;
    repo_url: string;
  };
  baselines: ExternalBaselines;
  runs: RunSummary[];
}

export interface TrajectoryMarker {
  type: string;
  label: string;
  detail: string;
  timestamp: string | null;
}

export interface ToolCallItem {
  call_id: string;
  tool_name: string;
  arguments: Record<string, unknown> | null;
  command: string | null;
  status: string | null;
  exit_code: number | null;
  timed_out: boolean;
  duration_ms: number | null;
  stdout: string;
  stderr: string;
  stdout_truncated: boolean;
  stderr_truncated: boolean;
  stdout_total_bytes: number;
}

export interface TrajectoryStep {
  index: number;
  kind: "user" | "agent";
  request_index?: number | null;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number;
  content?: string;
  model?: string | null;
  reasoning_effort?: string | null;
  stop_reason?: string | null;
  input_tokens?: number | null;
  cached_input_tokens?: number | null;
  output_tokens?: number | null;
  reasoning_tokens?: number | null;
  assistant_text?: string;
  tool_calls?: ToolCallItem[];
  markers?: TrajectoryMarker[];
}

export interface TrajectoryData {
  system_prompt_chars: number;
  user_prompt: string;
  total_steps: number;
  total_duration_ms: number;
  total_reasoning_tokens: number;
  steps: TrajectoryStep[];
}

export interface MatchedEvidence {
  alias?: string;
  call_id?: string;
  evidence_kind?: string;
  excerpt?: string;
  exit_code?: number | null;
  operation_id?: string;
}

export interface CriticFinding {
  id: string;
  internal_finding_id?: string;
  severity: string;
  title?: string;
  location?: string | null;
  expected?: string | null;
  observed?: string | null;
  minimal_fix_direction?: string | null;
  evidence_kind?: string | null;
  matched_evidences: MatchedEvidence[];
  shown_to_parent: boolean;
}

export interface RequirementCoverageItem {
  requirement_id?: string;
  requirement?: string;
  importance?: string;
  kind?: string;
  evidence_mode?: string;
  status?: string;
  verification_strength?: string;
  evidence_aliases?: string[];
  reason?: string;
  coverage_limit?: string;
}

export interface CriticRound {
  round: number;
  report_id: string | null;
  critic_id: string | null;
  status: string | null;
  verdict_source: string | null;
  handoff_allowed: boolean | null;
  handoff_blocked_reason: string | null;
  handoff_chars: number | null;
  candidate_scope_status: string | null;
  candidate_manifest_complete: boolean | null;
  provenance_status: string | null;
  omitted_blocking: number;
  omitted_warning: number;
  verdict: {
    status?: string;
    summary?: string;
    inconclusive_reason?: string | null;
    stop_reason?: string | null;
  };
  coverage_summary: Record<string, unknown>;
  requirement_coverage: RequirementCoverageItem[];
  findings: CriticFinding[];
  risks: Array<Record<string, unknown>>;
  usage: Record<string, unknown>;
  trust: Record<string, unknown>;
  submission_metrics: Record<string, unknown>;
  trajectory: TrajectoryData | null;
}

export interface ParentDisposition {
  round: number;
  report_id?: string;
  internal_finding_id?: string;
  reviewer_finding_id?: string;
  severity?: string;
  decision?: string;
  evidence_summary?: string;
  shown_to_parent?: boolean;
  verification_status?: string;
  parent_receipt_id?: string | null;
  parent_receipt_exit_code?: number | null;
  parent_receipt_strength?: string | null;
  limitation?: string | null;
}

export interface CriticData {
  protocol_version: string | null;
  reconciliation_ok: boolean | null;
  wall_seconds_reconciliation_ok: boolean | null;
  dispute_followup_count: number;
  options: Record<string, unknown>;
  candidate_lifecycle: Record<string, unknown>;
  delivery: Record<string, unknown>;
  ledgers: Record<string, unknown>;
  parent_dispositions: ParentDisposition[];
  rounds: CriticRound[];
}

export interface CtrfTest {
  name: string;
  status: string;
  duration: number;
  message: string;
  trace: string;
}

export interface VerifierFile {
  name: string;
  size_bytes: number;
  ext: string;
  is_binary: boolean;
  truncated: boolean;
  content: string | null;
  data_uri: string | null;
}

export interface ArtifactFile {
  path: string;
  size_bytes: number;
  ext: string;
  is_binary: boolean;
  truncated: boolean;
  content: string | null;
  data_uri: string | null;
}

export interface TrialDetail {
  run_id: string;
  run_title: string;
  task_name: string;
  trial_name: string;
  trial_id: string;
  dataset: string;
  agent_label: string;
  model_label: string;
  started_at: string | null;
  finished_at: string | null;
  status: "completed" | "error";
  reward: number;
  passed: boolean;
  exception: unknown;
  timing: {
    environment_setup_s: number | null;
    agent_setup_s: number | null;
    agent_execution_s: number | null;
    verifier_s: number | null;
    total_s: number | null;
  };
  metrics: {
    input_tokens: number;
    cached_input_tokens: number;
    cache_hit_ratio: number;
    output_tokens: number;
    reasoning_tokens: number;
    cost_usd: number;
    failed_cost_usd: number;
    completed_model_calls: number;
    failed_model_calls: number;
    tool_calls: number;
    compactions: number;
    prefix_divergences: number;
    repetition_retries: number;
    wall_seconds: number;
    response_models: string[];
    system_fingerprints: string[];
    config_sha256: string | null;
    code_sha: string | null;
    profile: string | null;
    harbor_version: string | null;
  };
  trajectory: TrajectoryData;
  critic: CriticData | null;
  verifier: {
    rewards: Record<string, number>;
    reward_details: unknown;
    ctrf: {
      tool: string | null;
      summary: {
        tests: number;
        passed: number;
        failed: number;
        pending: number;
        skipped: number;
        other: number;
        duration_ms: number;
      };
      tests: CtrfTest[];
    } | null;
    stdout: string;
    stdout_truncated: boolean;
    stderr: string;
    stderr_truncated: boolean;
    files: VerifierFile[];
  };
  logs: {
    trial_log: string;
    truncated: boolean;
    original_bytes: number;
  };
  artifacts: {
    total_files: number;
    total_bytes: number;
    files: ArtifactFile[];
  };
  agent_files: {
    manifest: Record<string, unknown>;
    trial_report: Record<string, unknown>;
  };
  config: {
    config_json: Record<string, unknown>;
    lock_json: Record<string, unknown>;
  };
}
