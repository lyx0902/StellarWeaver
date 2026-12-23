export type Workspace = {
  id: string; label: string; kind?: 'chat' | 'project'; path?: string | null
  alias?: string | null; default_label?: string
}
export type ThinkingOption = {
  id: string
  label: string
}
export type ModelOption = {
  id: string
  provider: string
  model: string
  label: string
  available: boolean
  thinking_options: ThinkingOption[]
  default_thinking: string | null
}
export type Workspaces = {
  provider: string; repair_enabled: boolean; isolated?: boolean;
  default_model?: string; models?: ModelOption[]
  context_window_tokens: number; workspaces: Workspace[]
  can_submit?: boolean; account?: { name: string; role: 'admin' | 'member' | 'viewer' } | null
  manage_workspaces?: boolean
  experiment_available?: boolean
  deployment_model?: string; deployment_efforts?: Record<string,string | null>
  project_preferences?: Record<string, import('./settings').Preferences>
  settings_enabled?: boolean
  preferences?: import("./settings").Preferences
}
export type AuthOptions = { oidc: boolean; bearer: boolean; password?: boolean }
export type Thread = {
  run_id: string; session_id: string; workspace_id: string; title: string; status: string
  needs_approval: boolean; is_review: boolean; archived?: boolean; can_delete?: boolean
}
export type Mode = 'read-only' | 'repair' | 'auto'
export type Continuation = 'history' | 'fresh' | 'reset'
export type OutputStream = 'stdout' | 'stderr'
export type Approval = {
  id: string; expires_at: string; tool: string; path?: string; diff?: string
  argv?: string[]; cwd?: string; timeout_seconds?: number
  before_sha256?: string; after_sha256?: string
  base_commit?: string; patch_sha256?: string; paths?: string[]
  query?: string
  offer_test_scope?: boolean
  security?: { level: string; capabilities: string[]; reason_codes: string[] }
}
export type ApprovalDecision = 'approve' | 'approve-session' | 'deny'
export type Delivery = {
  run_id: string; verification: string; scope: string
  baseline_comparable: boolean; changed_paths: string[]
  verification_summary?: {
    state: string
    live_state: string
    has_unresolved_failure: boolean
    unresolved_failure_count?: number
    has_unconfirmed_operation: boolean
    safe_to_continue: boolean
  }
  proof?: {
    state: string; reason: string; snapshot_sha256: string | null; patch_sha256?: string
    required_checks: number; covered_checks: number
  }
  patches: { operation_id: string; path: string; diff: string; files?: { path: string; action: string }[] }[]
  review?: { base: string; files: { path: string; header: string; hunks: { id: string; diff: string }[] }[] }
  review_error?: string
  checks: {
    operation_id: string; state: string; observed: string; exit_code: number | null
    tool?: string; diagnostic?: { action: string; target: string; framework: string } | null
    argv: string[] | null; cwd: string; stdout: string; stderr: string; input_sha256?: string | null
  }[]
}
export type PatchPreflight = {
  status: 'ready' | 'base_changed' | 'conflict' | 'local_changes'
  branch: string | null; target_head: string; source_base: string; patch_sha256: string
  paths: string[]; conflict_paths: string[]; local_changes: string[]; changed_since_base: string[] | null
  verified_selection: boolean; handoff_ready: boolean
}
export type ReviewFeedback = { path: string; hunk?: string; text: string }
export type SkillSelection = { id: string; name: string; source: string; sha256: string }
export type UndoTarget = { operation_id: string; path: string; paths?: string[]; tool_name: string }
export type RecoveryClassification =
  'not_entered_execution' | 'matches_precondition' | 'matches_expected_result' | 'conflict' | 'unknown'
type RecoveryOperation = {
  operation_id: string; tool_name: string; path?: string | null; argv?: string[]
  recovery_classification?: RecoveryClassification
}
export type RunInput = {
  id: string; run_id: string; kind: 'steer' | 'follow_up'; content: string; version: number
  state: 'pending' | 'injected' | 'requested' | 'scheduled' | 'paused' | 'expired'
  next_run_id?: string | null; reason?: string | null
}
export type WriteIssue = {
  reason:string; phase:string; operation_id?:string; write_state:string; at?:number; path?:string; manifest?:boolean
  files?:{path:string;state:string;expected?:string|null;after?:string|null;actual?:string|null}[]
}
export type Writeback = { historical?: boolean; prior_receipts?:{recovery_id:string;status:string}[]; recovery_id?: string; checkpoint?:boolean; detail?:WriteIssue; source_rounds?:number; actions?:Record<string,string>; cumulative?:boolean; reason?:string; status: string; policy?: string; paths?: string[]; conflicts?: string[]; verified?: boolean }
export type AnswerSelection = {
  schema_version?: number
  source?: string
  mode?: string
  reason?: string
  trigger_source?: string | null
  primary_seq?: number | null
  original_primary_seq?: number | null
  reminded_seq?: number | null
  followup_seq?: number | null
}
export type SystemSupplement = {
  kind: string
  source?: string
  content: string
  prominent?: boolean
  promoted_to_primary?: boolean
  seq?: number | null
}
export type Run = {
  write_issues?:WriteIssue[]
  can_deliver_history?: boolean
  direct_edit?: boolean
  writeback?: Writeback | null
  inputs?: RunInput[]; updates?: string[]; inputs_closed?: boolean
  run_id: string; session_id: string; status: string; prompt: string; provider?: string
  model?: string | null; reasoning_effort?: string | null
  thread_title?: string | null
  context_window_tokens?: number | null
  mode?: Mode; cancel_requested?: boolean; pending_approval?: Approval | null; through_seq?: number
  job_state?: 'queued' | 'running' | 'done' | null
  has_report?: boolean
  can_continue?: boolean
  can_fork?: boolean
  fork_from_run_id?: string | null
  workspace_id?: string
  isolated?: boolean
  is_review?: boolean
  is_undo?: boolean
  skills?: SkillSelection[]
  final_text?: string | null
  answer_selection?: AnswerSelection | null
  system_supplements?: SystemSupplement[]
  created_at?: string
  requires_acknowledgement?: boolean
  unconfirmed_operations?: RecoveryOperation[]
  outcome?: {
    run_status?: string; verification_status?: string; error_code?: string
    local_report?: string; budget_reason?: string
    failure_phase?: string; unfinished_tools?: number; recorded_results?: number
    recovery?: { operations: RecoveryOperation[]; cancelled_approvals: number; requires_attention: boolean }
    answer_selection?: AnswerSelection | null
    system_supplements?: SystemSupplement[]
  } | null
}
export type PlanStep = {
  step: string
  status: 'pending' | 'in_progress' | 'completed'
}
export type TaskPlan = {
  revision: number
  explanation?: string | null
  steps: PlanStep[]
  completed: number
  in_progress?: number
  total: number
}
export type LiveDiffFile = {
  path: string
  status: 'added' | 'modified' | 'deleted'
  read_status?: 'ok' | 'empty' | 'binary' | 'too_large' | 'non_regular' | 'unreadable' | 'missing' | 'incomplete'
  additions: number | null
  deletions: number | null
  diff: string
  truncated?: boolean
}
export type LiveVerificationState =
  | 'not_run'
  | 'partial'
  | 'passed'
  | 'failed'
  | 'timed_out'
  | 'cancelled'
  | 'stale'
  | 'unconfirmed'
export type LiveDiffStatus = 'complete' | 'partial' | 'unavailable'
export type LiveDiff = {
  revision: number
  base?: string | null
  edits: number
  verification_state: LiveVerificationState
  diff_status?: LiveDiffStatus
  diff_reason?: string | null
  stale_snapshot?: boolean
  total_files: number
  total_additions: number
  total_deletions: number
  truncated?: boolean
  stats_partial?: boolean
  files: LiveDiffFile[]
}
export type RunEvent = {
  timestamp?: string
  seq: number; session_id: string; run_id: string; type: string; schema_version: number
  payload: Partial<Approval> & {
    content?: string; title?: string; status?: string; tool_name?: string; code?: string
    operation_id?: string; exploration_id?: string; exploration_phase?: string; event?: string
    goal?: string; paths?: string[]
    completion_status?: 'completed' | 'partial' | 'cancelled'; stop_reason?: string
    staged_patch?: string
    archive_streams?: OutputStream[]
    skill_name?: string; skill_source?: string
    files?: number | LiveDiffFile[]; checks?: number; skills?: number
    revision?: number; explanation?: string | null; steps?: PlanStep[]
    completed?: number; in_progress?: number; total?: number
    base?: string | null; edits?: number
    verification_state?: LiveDiff['verification_state']
    diff_status?: LiveDiffStatus; diff_reason?: string | null
    total_files?: number; total_additions?: number; total_deletions?: number
    truncated?: boolean; stats_partial?: boolean
    strategy?: string; before_tokens_estimated?: number; after_tokens_estimated?: number; input_budget?: number
    exit_code?: number; status_code?: number
    request_index?: number; retry_index?: number; next_retry_index?: number
    delay_seconds?: number; run_retries?: number; run_retry_limit?: number; after_request_index?: number
    input_tokens?: number; context_window_tokens?: number; input_estimated?: boolean; estimated?: boolean
    has_tools?: boolean
    purpose?: string
    mode?: string
    divergence_kind?: string
    sources?: { url: string; title?: string }[]
  }
}

async function parseErrorMessage(response: Response, fallback: string): Promise<string> {
  const ct = response.headers.get('content-type') ?? ''
  if (ct.includes('application/json')) {
    try {
      const data = await response.json() as { detail?: unknown }
      if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail
    } catch {
      // Fall through to text fallback.
    }
  } else {
    try {
      const text = (await response.text()).trim()
      if (text && !text.startsWith('<')) return text.slice(0, 300)
    } catch {
      // Ignore body read failures.
    }
  }
  return fallback
}

export async function downloadRun(token: string, id: string, format: 'json' | 'html' | 'markdown') {
  const headers = new Headers()
  if (token) headers.set('Authorization', 'Bearer ' + token)
  const response = await fetch('/api/v1/runs/' + id + '/export?format=' + format, { headers })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '导出失败：' + response.status))
  }
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = 'stellarweaver-' + id + '.' + (format === 'markdown' ? 'md' : format)
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}

export async function api<T>(token: string, resource: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers)
  headers.set('X-StellarWeaver-Request', '1')
  if (token) headers.set('Authorization', 'Bearer ' + token)
  if (options?.body) headers.set('Content-Type', 'application/json')
  const response = await fetch('/api/v1/' + resource, { ...options, headers })
  if (response.status === 204) return undefined as T
  if (!response.ok) {
    throw new ApiError(response.status, await parseErrorMessage(response, '请求失败：' + response.status))
  }
  const ct = response.headers.get('content-type') ?? ''
  if (!ct.includes('application/json')) {
    throw new ApiError(response.status, '服务端返回了非 JSON 响应：' + response.status)
  }
  return await response.json() as T
}

export async function receive(
  token: string, runId: string, after: number, signal: AbortSignal,
  onEvent: (event: RunEvent) => void,
) {
  const headers = new Headers({ Accept: 'text/event-stream' })
  if (token) headers.set('Authorization', 'Bearer ' + token)
  const response = await fetch('/api/v1/runs/' + runId + '/events?after=' + after, { signal, headers })
  if (!response.ok || !response.body) throw new Error('无法订阅事件：' + response.status)
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  try {
    while (true) {
      const result = await reader.read()
      if (result.done) break
      buffer += result.value
      while (true) {
        const gap = /\r?\n\r?\n/.exec(buffer)
        if (!gap) break
        const frame = buffer.slice(0, gap.index)
        buffer = buffer.slice(gap.index + gap[0].length)
        const lines = frame.split(/\r?\n/)
        const data = lines.filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).trimStart()).join('\n')
        if (data) {
          let parsed: unknown
          try {
            parsed = JSON.parse(data)
          } catch {
            continue
          }
          const event = parsed as RunEvent
          if (event && event.run_id === runId && event.schema_version === 1 && Number.isSafeInteger(event.seq)) {
            onEvent(event)
          }
        }
      }
    }
  } finally {
    await reader.cancel()
  }
}
