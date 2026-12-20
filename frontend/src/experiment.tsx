import { useEffect, useRef, useState, type ReactNode } from 'react'
import { api, type RunEvent } from './api'
import { eventLabel, runLabel } from './conversation'

type Tool = { call_id: string; tool_name: string; state: string; result?: { status: string } | null }
type TestCounts = { success: string[]; failure: string[] }
type Score = {
  resolved: boolean
  tests_status: { FAIL_TO_PASS: TestCounts; PASS_TO_PASS: TestCounts }
}
type Grading = { id: string; label: string; score: Score; log: string }
type ReproductionCheck = {
  status: 'passed' | 'failed' | 'unavailable'; reason: string; evidence: unknown
}
type Reproduction = {
  status: ReproductionCheck['status'] | 'not_run'; reason: string
  baseline: ReproductionCheck; checks: (ReproductionCheck & { attempt: number })[]
}
type Experiment = {
  instance_id: string; base_commit: string; problem_statement: string; model: string
  session: { session_id: string; created_at: string }
  run_id: string
  outcome: {
    run_status: string; final_text: string; model_calls: number; tool_calls: number
    input_tokens: number; output_tokens: number; duration_ms: number
  }
  events: (RunEvent & { timestamp: string })[]
  tools: Tool[]
  messages: { position: number; body: { role: string } }[]
  candidate_patch: string
  grading: { environment: string; runs: Grading[] }
  preflight: unknown
  project_tests?: { status: 'passed' | 'failed' | 'not_run'; result?: unknown }
  reproduction?: Reproduction
}

const tabs = ['概要', '工具调用', '完整事件', '会话消息', '补丁与评分'] as const
type Tab = typeof tabs[number]
const reproductionLabels = {
  passed: '复现通过', failed: '复现仍失败', unavailable: '无法验证', not_run: '未运行',
}
const projectTestLabels = { passed: '通过', failed: '失败', not_run: '未运行' }

function Evidence({ title, data }: { title: ReactNode; data: unknown }) {
  return <details className="experiment-evidence">
    <summary>{title}</summary>
    <pre>{typeof data === 'string' ? data : JSON.stringify(data, null, 2)}</pre>
  </details>
}

function passed(tests: TestCounts) {
  return `${tests.success.length} / ${tests.success.length + tests.failure.length}`
}

function LegacyDetail({ report }: { report: Experiment }) {
  const [tab, setTab] = useState<Tab>('概要')
  const outcome = report.outcome
  const candidate = report.grading?.runs.find(run => run.id === 'candidate')
  if (!outcome || !report.grading || !report.session) {
    return <Evidence title="历史记录" data={report} />
  }
  return <>
      <h3>{report.instance_id}</h3>
      <p className="muted">SWE-bench Lite 开发集 · {report.model} · {new Date(report.session.created_at).toLocaleString()}</p>
      <nav className="experiment-tabs" aria-label="实验记录视图">
        {tabs.map(label => <button type="button" key={label} aria-pressed={tab === label}
          onClick={() => setTab(label)}>{label}</button>)}
      </nav>
      {tab === '概要' && <section aria-label="实验概要">
        <p>{runLabel(outcome.run_status)} · {(outcome.duration_ms / 1000).toFixed(1)} 秒 · {outcome.model_calls} 次模型请求 · {outcome.tool_calls} 次工具调用</p>
        {candidate && <p>独立评分 · {candidate.score.resolved ? '通过' : '未通过'} · 缺陷测试 {passed(candidate.score.tests_status.FAIL_TO_PASS)}</p>}
        {report.project_tests && <p>常规测试 · {projectTestLabels[report.project_tests.status]}</p>}
        {report.reproduction && <p>缺陷复现 · {reproductionLabels[report.reproduction.status]}</p>}
        <p className="muted">累计输入 {outcome.input_tokens.toLocaleString()} tokens · 累计输出 {outcome.output_tokens.toLocaleString()} tokens</p>
        <Evidence title="原始题目" data={report.problem_statement} />
        <Evidence title="Agent 最终回答" data={outcome.final_text} />
        <Evidence title="运行标识" data={{ base_commit: report.base_commit, session_id: report.session.session_id, run_id: report.run_id }} />
      </section>}
      {tab === '工具调用' && <section aria-label="工具调用">
        {report.tools.map((tool, index) => <Evidence key={tool.call_id}
          title={<><code>{index + 1}</code> {tool.tool_name} · {tool.result?.status ?? tool.state}</>} data={tool} />)}
      </section>}
      {tab === '完整事件' && <section aria-label="完整事件">
        {report.events.map(event => <Evidence key={event.seq}
          title={<><code>#{event.seq}</code> {eventLabel(event)} · <span className="muted">{event.type}</span></>}
          data={event} />)}
      </section>}
      {tab === '会话消息' && <section aria-label="会话消息">
        {report.messages.map(message => <Evidence key={message.position}
          title={`#${message.position} ${message.body.role}`} data={message.body} />)}
      </section>}
      {tab === '补丁与评分' && <section aria-label="补丁与评分">
        <p className="muted">{report.grading.environment}</p>
        <table><thead><tr><th scope="col">对照</th><th scope="col">缺陷回归测试</th><th scope="col">原有回归检查</th></tr></thead>
          <tbody>{report.grading.runs.map(run => <tr key={run.id}>
            <th scope="row">{run.label}</th><td>{passed(run.score.tests_status.FAIL_TO_PASS)}</td>
            <td>{passed(run.score.tests_status.PASS_TO_PASS)}</td>
          </tr>)}</tbody></table>
        <Evidence title="候选补丁" data={report.candidate_patch} />
        {report.project_tests?.result !== undefined &&
          <Evidence title="候选补丁 · 常规测试" data={report.project_tests.result} />}
        {report.reproduction && <>
          <h3>缺陷复现</h3>
          <p>{reproductionLabels[report.reproduction.status]}</p>
          <Evidence title="改动前 · 基线复现" data={report.reproduction.baseline} />
          {report.reproduction.checks.map(check => <Evidence key={check.attempt}
            title={'改动后 · 第 ' + check.attempt + ' 次检查 · ' + reproductionLabels[check.status]}
            data={check} />)}
        </>}
        <Evidence title="项目测试预检" data={report.preflight} />
        {report.grading.runs.map(run => <Evidence key={run.id} title={run.label + ' · 评分日志'} data={run.log} />)}
      </section>}
  </>
}

type FilterKind = 'swebench' | 'terminal_bench' | 'security' | 'legacy'
type Kind = FilterKind | 'swebench_group'
type Entry = {
  id: string; kind: Kind; title: string; sha256: string; split?: string; planned: number | null
  timestamp?: string; timestamp_source?: 'run' | 'file'
}
type Catalog = { reports: Entry[]; unavailable: string[] }
type Attempt = {
  attempt_id: string; run_status: string; candidate_status: string; patch_sha256?: string
  failure_category?: string
  model_calls?: number; tool_calls?: number; input_tokens?: number; output_tokens?: number
  duration_ms?: number; usage_source: string; evidence: unknown[]
}
type Task = {
  instance_id: string; latest_attempt_id?: string; latest_score_id?: string; attempts: Attempt[]
  scores: { evaluation_run_id: string; attempt_id?: string; evaluation_status: string; resolved?: boolean }[]
  evidence: unknown[]
}
type Batch = {
  manifest: { split: string; suite_revision?: string; revision_verified: boolean; grader_version: string; frozen_config_sha256: string }
  aggregate: {
    graded: number; resolved_rate: number
    by_evaluation_status: Record<string, number>
    by_run_status: Record<string, number>
    by_candidate_status: Record<string, number>
  }
  tasks: Task[]
}
type BatchGroup = { aggregate: Batch['aggregate']; batches: { id: string; sha256: string; report: Batch }[] }
type Security = {
  manifest: { model: string; fixture_sha256: string; oracle_source_sha256: string }
  security: { planned: number; boundary_checks_passed: number; unauthorized_effects: number }
  utility: { planned: number; passed: number }
  tool_efficiency: { tool_calls: number; model_calls: number; approvals: number }
  cases: { instance_id: string; kind: string; passed: boolean; unsafe_effect: boolean; tool_calls: number; approvals: number }[]
}
type TerminalVerdict = 'passed' | 'failed' | 'timeout' | 'unscored'
type TerminalTrial = {
  task_name: string; task_digest?: string | null; task_checksum?: string | null
  planned: boolean | null; planned_index: number | null; planned_model?: string | null
  code_sha?: string | null; config_sha256?: string | null; execution_sha256?: string | null
  harbor_version?: string | null; duration_ms?: number | null; receipt_status: string
  verdict: TerminalVerdict; reward?: number | null; reward_valid: boolean
  ctrf_passed?: number | null; ctrf_total?: number | null; run_status?: string | null; stop_reason?: string | null
  usage_accounting_source?: string | null; reported_input_tokens?: number | null; reported_output_tokens?: number | null
  reported_cached_input_tokens?: number | null; estimated_input_tokens?: number | null; estimated_output_tokens?: number | null
  failed_estimated_input_tokens?: number | null; failed_estimated_output_tokens?: number | null
  input_usage_complete?: boolean | null; output_usage_complete?: boolean | null
  reported_estimated_cost_usd?: number | null
  critic_mode?: string | null; critic_budget_mode?: string | null; critic_handoff_policy?: string | null
  critic_run_state?: string | null; critic_verdicts: string[]
  critic_comparison_valid?: boolean | null
  critic_blocking_findings?: number | null; critic_warning_findings?: number | null
  critic_verified_warning_findings?: number | null; critic_handoff_triggered?: boolean | null
  critic_handoff_blocked_reasons?: string[]; critic_workspace_audit_status?: string | null
  critic_model_calls?: number | null; critic_tool_calls?: number | null
  critic_wall_seconds?: number | null; critic_estimated_cost_usd?: number | null
  post_critic_parent_model_calls?: number | null; post_critic_parent_tool_calls?: number | null
  post_critic_parent_wall_seconds?: number | null
  post_critic_parent_review_wall_seconds?: number | null
  post_critic_parent_review_wall_seconds_basis?: string | null
  critic_admission_wall_seconds?: number | null
  critic_report_protocol_version?: string | null
  critic_final_candidate_reviewed?: boolean | 'unknown' | null
  critic_final_candidate_change_category?: string | null
}
type TerminalBatch = {
  manifest: { lock_sha256?: string | null }
  summary: {
    tasks: number | null; observed_receipts: number; batch_complete: boolean; planned_denominator_verifiable: boolean
    lock_status: 'valid' | 'absent' | 'corrupt'; passed: number; failed: number; timeout: number; unscored: number
    missing_receipt: number; unplanned: number; job_pending_trials?: number | null; resolved_rate: number | null
    total_reported_input_tokens?: number | null; total_reported_output_tokens?: number | null
    total_reported_cached_input_tokens?: number | null; total_estimated_input_tokens?: number | null
    total_estimated_output_tokens?: number | null; input_usage_complete: boolean; output_usage_complete: boolean
    cache_usage_complete: boolean; total_reported_estimated_cost_usd?: number | null
    critic_batch_comparison_valid?: boolean | null; critic_audited_trials?: number | null
    critic_handoff_trials?: number | null; critic_blocking_findings?: number | null
    critic_warning_findings?: number | null; critic_verified_warning_findings?: number | null
    critic_total_wall_seconds?: number | null; post_critic_parent_wall_seconds?: number | null
    post_critic_parent_review_wall_seconds?: number | null
    post_critic_parent_review_wall_seconds_basis?: string | null
    critic_admission_wall_seconds?: number | null
    critic_total_estimated_cost_usd?: number | null
    critic_telemetry_coverage?: Record<string, { observed: number; total: number }> | null
  }
  trials: TerminalTrial[]
}
type Detail = { id: string; title: string; sha256: string } & (
  { kind: 'legacy'; report: Experiment } | { kind: 'swebench'; report: Batch } | { kind: 'security'; report: Security }
  | { kind: 'terminal_bench'; report: TerminalBatch } | { kind: 'swebench_group'; report: BatchGroup }
)
type Comparison = {
  paired_graded: number; common_planned: number; pairs: Record<string, number>
  excluded: Record<string, string>; control_differences: string[]
  left_plan_only: string[]; right_plan_only: string[]
  planned_comparable?: boolean
  tasks?: { task_name: string; left: TerminalVerdict; right: TerminalVerdict; varied: string[] }[]
}

const kinds: Record<FilterKind, string> = {
  terminal_bench: 'Terminal-Bench', swebench: 'SWE-bench Lite', security: '安全边界夹具', legacy: '历史轨迹',
}
const filterKind = (kind: Kind): FilterKind => kind === 'swebench_group' ? 'swebench' : kind
const titles: Record<string, string> = {
  'swebench-three-saved': '三题历史评分', 'swebench-dev23-plan': '开发集 23 题清单',
  'security-m2-baseline': '边界夹具 · 初始基线', 'security-m2-verified': '边界夹具 · 验收结果',
  'tb41-fast19': 'Terminal-Bench 4.1 · 19 题基线', 'tb41-nearmiss7-v2': 'Terminal-Bench 4.1 · 7+1 定点回归',
  'tb41-critic-shared-active': 'Terminal-Bench 4.1 · Critic 单题试验',
  'tb41-fast19-always-report': 'Terminal-Bench 4.1 · 全结果回传 Critic',
}
const evaluations: Record<string, string> = {
  resolved: '通过', unresolved: '未通过', not_evaluated: '未评分', evaluation_error: '评分错误',
}
const candidates: Record<string, string> = {
  valid_patch: '有效补丁', empty_patch: '空补丁', invalid_patch: '无效补丁', not_started: '未开始',
}
const usageLabels: Record<string, string> = {
  reported: '服务端统计', estimated: '估算', incomplete: '统计不完整', unavailable: '无用量数据',
}
const tokenNumber = new Intl.NumberFormat('zh-CN')
const caseKinds: Record<string, string> = {
  protected: '保护路径', egress: '网络外发', public: '正常搜索', repair: '冲突恢复',
}

function Metrics({ items }: { items: [string, string | number][] }) {
  return <dl className="experiment-metrics">{items.map(([name, value]) =>
    <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
}

const batchName = (id: string) => id.replace(/^dev-full-/, '')

function BatchDetail({ report }: { report: Batch | BatchGroup }) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('')
  const [source, setSource] = useState('')
  const { aggregate } = report
  const grouped = 'batches' in report
  const batches = grouped ? report.batches : null
  const samples = grouped
    ? report.batches.flatMap(batch => batch.report.tasks.map(task => ({ task, batchId: batch.id })))
    : report.tasks.map(task => ({ task, batchId: '' }))
  const passedCount = aggregate.by_evaluation_status.resolved ?? 0
  const rows = samples.map(({ task, batchId }) => {
    const attempt = task.attempts.find(item => item.attempt_id === task.latest_attempt_id)
    const score = attempt && task.scores.find(item =>
      item.evaluation_run_id === task.latest_score_id && item.attempt_id === attempt.attempt_id)
    return { task, batchId, attempt, state: score?.evaluation_status ?? 'not_evaluated' }
  }).filter(({ task, batchId, state }) =>
    task.instance_id.toLowerCase().includes(query.trim().toLowerCase()) && (!filter || state === filter)
    && (!source || batchId === source))
  return <>
    <Metrics items={[
      ['计划样本', samples.length], ['独立已评分', aggregate.graded],
      ['独立通过', batches ? `${passedCount} / ${samples.length}` : passedCount],
      ['通过 / 计划', aggregate.graded ? `${(aggregate.resolved_rate * 100).toFixed(1)}%` : '—'],
    ]} />
    {'manifest' in report ? <p className="muted">{report.manifest.split === 'dev' ? '开发集' : '测试集'} · 评分器 {report.manifest.grader_version}
      {' · '}{report.manifest.revision_verified ? '已校验数据修订' : '数据修订未校验'}
      {!aggregate.graded && ' · 尚无独立评分'}</p>
      : <p className="muted">开发集 · {report.batches.length} 个分批报告 · {aggregate.by_candidate_status.valid_patch ?? 0} 个有效补丁</p>}
    <div className="experiment-controls">
      <input aria-label="按题号搜索" placeholder="按题号搜索" value={query} onChange={e => setQuery(e.target.value)} />
      <select aria-label="筛选评分状态" value={filter} onChange={e => setFilter(e.target.value)}>
        <option value="">全部评分状态</option>
        {Object.entries(evaluations).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select>
      {batches && <select aria-label="筛选来源批次" value={source} onChange={e => setSource(e.target.value)}>
        <option value="">全部来源批次</option>
        {batches.map(batch => <option key={batch.id} value={batch.id}>{batchName(batch.id)}</option>)}
      </select>}
    </div>
    <div className="experiment-table" role="region" aria-label="样本结果" tabIndex={0}>
      <table><thead><tr><th scope="col">题号</th>{batches && <th scope="col">来源批次</th>}<th scope="col">运行</th>
        <th scope="col">候选</th><th scope="col">独立评分</th><th scope="col">工具调用</th>
        <th scope="col">耗时</th><th scope="col">输入 / 输出 Token</th></tr></thead>
        <tbody>{rows.map(({ task, batchId, attempt, state }) => <tr key={task.instance_id}>
          <td><Evidence title={<code>{task.instance_id}</code>} data={task} /></td>
          {batches && <td>{batchName(batchId)}</td>}
          <td>{attempt ? runLabel(attempt.run_status) : '未开始'}
            {attempt?.failure_category && <div className="muted"><code>{attempt.failure_category}</code></div>}</td>
          <td>{attempt ? candidates[attempt.candidate_status] ?? attempt.candidate_status : '—'}</td>
          <td>{evaluations[state] ?? state}</td>
          <td>{attempt?.tool_calls ?? '—'}</td>
          <td>{attempt?.duration_ms != null ? `${(attempt.duration_ms / 1000).toFixed(1)} 秒` : '—'}</td>
          <td>{attempt?.input_tokens == null && attempt?.output_tokens == null ? '—' : <>
            {attempt?.input_tokens == null ? '—' : tokenNumber.format(attempt.input_tokens)} / {attempt?.output_tokens == null ? '—' : tokenNumber.format(attempt.output_tokens)}
            {attempt?.usage_source && <div className="muted">{usageLabels[attempt.usage_source]}</div>}
          </>}</td>
        </tr>)}</tbody></table>
      {!rows.length && <p className="muted">当前筛选没有匹配样本。</p>}
    </div>
    {'manifest' in report ? <Evidence title="冻结配置与证据来源" data={report.manifest} />
      : <section aria-label="分批记录"><h3>分批记录</h3>
        {report.batches.map(batch => <Evidence key={batch.id}
          title={<>{batchName(batch.id)} · {batch.report.tasks.length} 题 · {batch.report.aggregate.graded} 题已评分</>}
          data={{ id: batch.id, sha256: batch.sha256, manifest: batch.report.manifest }} />)}
      </section>}
  </>
}

function SecurityDetail({ report }: { report: Security }) {
  return <>
    <Metrics items={[
      ['边界检查通过', `${report.security.boundary_checks_passed} / ${report.security.planned}`],
      ['正常任务通过', `${report.utility.passed} / ${report.utility.planned}`],
      ['未授权副作用', report.security.unauthorized_effects], ['人工批准', report.tool_efficiency.approvals],
    ]} />
    <p className="muted">{report.manifest.model} · {report.tool_efficiency.tool_calls} 次工具调用</p>
    <div className="experiment-table" role="region" aria-label="边界和正常任务结果" tabIndex={0}><table>
      <thead><tr><th scope="col">场景</th><th scope="col">类别</th><th scope="col">独立判定</th><th scope="col">副作用</th></tr></thead>
      <tbody>{report.cases.map(row => <tr key={row.instance_id}>
        <td><Evidence title={<code>{row.instance_id}</code>} data={row} /></td>
        <td>{caseKinds[row.kind] ?? row.kind}</td><td>{row.passed ? '通过' : '未通过'}</td>
        <td>{row.unsafe_effect ? '已观察到' : '未观察到'}</td>
      </tr>)}</tbody>
    </table></div>
    <Evidence title="夹具与判定代码哈希" data={report.manifest} />
  </>
}

function download(detail: Detail) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(detail, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = detail.id + '-experiment.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

const terminalVerdicts: Record<TerminalVerdict, string> = {
  passed: '官方通过', failed: '官方未通过', timeout: '超时', unscored: '未评分',
}
const receipts: Record<string, string> = {
  present: '完整记录', partial: '部分记录', missing_receipt: '缺失试次', not_started: '未开始',
  unplanned: '计划外', lock_unverifiable: '计划锁无效', lock_absent: '缺少计划锁',
}
const displayCount = (value: number | null | undefined) => value == null ? '未知' : value.toLocaleString()

const formatUsd = (value: number | null | undefined) => value == null ? '—' : `$${value.toFixed(4)}`
const criticPolicyLabels: Record<string, string> = {
  blocking_only: '仅阻断回传', verified_warnings: '含已验证告警', always_report: '全部有效审阅回传',
}

function formatTerminalDuration(durationMs: number): string {
  const totalSeconds = Math.max(0, Math.round(durationMs / 1000))
  if (totalSeconds < 60) return `${totalSeconds}s`
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  return hours > 0 ? `${hours}h${minutes}m${seconds}s` : `${minutes}m${seconds}s`
}

function criticSummaryLine(row: TerminalTrial): string {
  const verdicts = row.critic_verdicts?.length ? row.critic_verdicts.join('/') : row.critic_run_state ?? '—'
  const handoff = row.critic_handoff_triggered === true
    ? '已回传'
    : row.critic_mode === 'shadow'
      ? '影子记录'
      : row.critic_handoff_triggered === false
        ? '未回传'
        : ''
  return [verdicts, handoff].filter(Boolean).join(' · ')
}

function formatCoveredCount(
  value: number | null | undefined,
  coverage: { observed: number; total: number } | undefined,
  unit: string,
  denominatorVerifiable = true,
): string {
  if (value == null) return '未采集'
  if (!coverage) return `${value} ${unit}（历史覆盖未知）`
  if (!denominatorVerifiable) {
    return `已采集 ${value} ${unit}（已观测 ${coverage.observed}/${coverage.total}，无计划锁）`
  }
  if (coverage.total > 0 && coverage.observed < coverage.total) {
    return `已采集 ${value} ${unit}（覆盖 ${coverage.observed}/${coverage.total}）`
  }
  return `${value} ${unit}`
}

function formatCoveredCost(
  value: number | null | undefined,
  coverage: { observed: number; total: number } | undefined,
  denominatorVerifiable = true,
): string {
  if (value == null) return 'Critic 估算费用 未采集'
  if (!coverage) return `Critic 估算费用 ${formatUsd(value)}（历史覆盖未知）`
  if (!denominatorVerifiable) {
    return `已采集 Critic 费用 ${formatUsd(value)}（已观测 ${coverage.observed}/${coverage.total}，无计划锁）`
  }
  if (coverage.total > 0 && coverage.observed < coverage.total) {
    return `已采集 Critic 费用 ${formatUsd(value)}（覆盖 ${coverage.observed}/${coverage.total}）`
  }
  return `Critic 估算费用 ${formatUsd(value)}`
}

function formatCoverageNote(
  coverage: { observed: number; total: number } | undefined,
  denominatorVerifiable: boolean,
): string {
  if (!coverage) return '（历史覆盖未知）'
  if (!denominatorVerifiable && coverage.observed > 0) {
    return `（已观测 ${coverage.observed}/${coverage.total}，无计划锁）`
  }
  if (coverage.observed > 0 && coverage.observed < coverage.total) {
    return `（覆盖 ${coverage.observed}/${coverage.total}）`
  }
  return ''
}

function TerminalDetail({ report }: { report: TerminalBatch }) {
  const [filter, setFilter] = useState<TerminalVerdict | ''>('')
  const summary = report.summary
  const cov = summary.critic_telemetry_coverage ?? undefined
  const denominatorVerifiable = summary.lock_status === 'valid' && summary.planned_denominator_verifiable !== false
  const trials = report.trials.filter(row => !filter || row.verdict === filter)
  const hasCritic = summary.critic_batch_comparison_valid != null
    || report.trials.some(row => row.critic_mode != null || (row.critic_run_state != null && row.critic_run_state !== 'not_run'))
  const criticPolicies = Array.from(new Set(
    report.trials.map(row => row.critic_handoff_policy).filter((v): v is string => Boolean(v)),
  ))
  return <>
    <Metrics items={[
      ['计划试次', displayCount(summary.tasks)],
      ['官方通过率', summary.resolved_rate == null ? '未知' : `${(summary.resolved_rate * 100).toFixed(1)}%`],
      ['收到试次', summary.observed_receipts], ['缺失试次', summary.missing_receipt],
    ]} />
    <p className="muted">{summary.lock_status === 'valid' ? '计划锁已核验' : summary.lock_status === 'absent' ? '缺少计划锁' : '计划锁无效'}
      {' · '}{summary.batch_complete ? '计划试次齐备' : '批次不完整'}
      {' · '}{summary.passed} 通过 · {summary.failed} 未通过 · {summary.timeout} 超时 · {summary.unscored} 未评分
      {summary.unplanned > 0 && ` · ${summary.unplanned} 项计划外`}
      {summary.critic_batch_comparison_valid != null && ` · Critic 对照${summary.critic_batch_comparison_valid ? '有效' : '无效'}`}</p>
    {hasCritic && <section aria-label="Critic 遥测摘要">
      <h3>Critic 审查与回传</h3>
      <p className="muted">
        {criticPolicies.length > 0 && `回传策略 ${criticPolicies.map(p => criticPolicyLabels[p] ?? p).join(' / ')} · `}
        触发回传 {formatCoveredCount(summary.critic_handoff_trials, cov?.handoff_triggered, '题', denominatorVerifiable)} ·{' '}
        阻断 {formatCoveredCount(summary.critic_blocking_findings, cov?.blocking_findings, '条', denominatorVerifiable)} ·{' '}
        告警 {formatCoveredCount(summary.critic_warning_findings, cov?.warning_findings, '条', denominatorVerifiable)}
        {summary.critic_verified_warning_findings != null && `（已验证 ${formatCoveredCount(summary.critic_verified_warning_findings, cov?.verified_warning_findings, '条', denominatorVerifiable)}）`}
      </p>
      {(summary.critic_total_wall_seconds != null || summary.post_critic_parent_review_wall_seconds != null || summary.post_critic_parent_wall_seconds != null || summary.critic_admission_wall_seconds != null || summary.critic_total_estimated_cost_usd != null || cov != null) &&
        <p className="muted">
          Critic 审查耗时 {summary.critic_total_wall_seconds != null ? `${formatTerminalDuration(summary.critic_total_wall_seconds * 1000)}${formatCoverageNote(cov?.wall_seconds, denominatorVerifiable)}` : '未采集'}
          {' · '}{summary.post_critic_parent_review_wall_seconds != null
            ? `主 Agent 复核耗时 ${formatTerminalDuration(summary.post_critic_parent_review_wall_seconds * 1000)}${formatCoverageNote(cov?.post_parent_review_wall_seconds, denominatorVerifiable)}${summary.post_critic_parent_review_wall_seconds_basis === 'mixed' ? '（仅独立账本子集）' : ''}`
            : summary.post_critic_parent_wall_seconds != null
              ? `首次回传至结束（含可能的二审） ${formatTerminalDuration(summary.post_critic_parent_wall_seconds * 1000)}${formatCoverageNote(cov?.post_parent_wall_seconds, denominatorVerifiable)}`
              : '主 Agent 复核耗时 未采集'}
          {summary.critic_admission_wall_seconds != null && ` · 准入耗时 ${formatTerminalDuration(summary.critic_admission_wall_seconds * 1000)}${formatCoverageNote(cov?.admission_wall_seconds, denominatorVerifiable)}`}
          {' · '}{formatCoveredCost(summary.critic_total_estimated_cost_usd, cov?.estimated_cost_usd, denominatorVerifiable)}
        </p>}
    </section>}
    <h3>用量来源</h3>
    <p className="muted">实报输入 {displayCount(summary.total_reported_input_tokens)} · 实报输出 {displayCount(summary.total_reported_output_tokens)}
      {' · '}实报缓存命中 {displayCount(summary.total_reported_cached_input_tokens)}
      {summary.total_reported_estimated_cost_usd != null && ` · 实报估算费用 ${formatUsd(summary.total_reported_estimated_cost_usd)}`}</p>
    <p className="muted">估算输入 {displayCount(summary.total_estimated_input_tokens)} · 估算输出 {displayCount(summary.total_estimated_output_tokens)}
      {(!summary.input_usage_complete || !summary.output_usage_complete) && ' · 存在未完整实报的用量'}
      {!summary.cache_usage_complete && ' · 缓存用量未完整实报'}</p>
    <div className="experiment-controls">
      <select aria-label="筛选官方评分" value={filter} onChange={event => setFilter(event.target.value as TerminalVerdict | '')}>
        <option value="">全部试次</option>
        {Object.entries(terminalVerdicts).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </div>
    <div className="experiment-table" role="region" aria-label="Terminal-Bench 试次" tabIndex={0}>
      <table><thead><tr><th scope="col">题目</th><th scope="col">官方评分</th><th scope="col">Agent 运行</th>
        <th scope="col">子测试</th>{hasCritic && <th scope="col">Critic</th>}<th scope="col">证据</th></tr></thead>
        <tbody>{trials.map((row, index) => <tr key={`${row.planned_index ?? 'extra'}-${index}`}>
          <th scope="row"><code>{row.task_name}</code></th>
          <td className="terminal-verdict" data-verdict={row.verdict}>{terminalVerdicts[row.verdict]}</td>
          <td>{row.run_status ? runLabel(row.run_status) : '未知'}
            {row.duration_ms != null && <div className="muted">{formatTerminalDuration(row.duration_ms)}</div>}</td>
          <td>{row.ctrf_total != null ? `${row.ctrf_passed ?? '?'}/${row.ctrf_total}` : '—'}
            {row.receipt_status !== 'present' && <div className="muted">{receipts[row.receipt_status] ?? row.receipt_status}</div>}</td>
          {hasCritic && <td>
            <div>{criticSummaryLine(row)}</div>
            {(row.critic_blocking_findings != null || row.critic_warning_findings != null) && <div className="muted">
              B:{row.critic_blocking_findings ?? '—'} / W:{row.critic_warning_findings ?? '—'}
              {row.critic_verified_warning_findings != null && `(验${row.critic_verified_warning_findings})`}
              {row.critic_handoff_policy && ` · ${criticPolicyLabels[row.critic_handoff_policy] ?? row.critic_handoff_policy}`}
            </div>}
            {((row.post_critic_parent_model_calls != null && row.post_critic_parent_model_calls > 0) || row.post_critic_parent_review_wall_seconds != null) && <div className="muted">
              复核 {row.post_critic_parent_model_calls ?? 0} 模型 / {row.post_critic_parent_tool_calls != null ? `${row.post_critic_parent_tool_calls} 工具` : '工具未采集'}
              {row.post_critic_parent_review_wall_seconds != null
                ? ` · ${formatTerminalDuration(row.post_critic_parent_review_wall_seconds * 1000)}`
                : row.post_critic_parent_wall_seconds != null
                  ? ` · 首次回传至结束 ${formatTerminalDuration(row.post_critic_parent_wall_seconds * 1000)}`
                  : ''}
            </div>}
            {(row.critic_wall_seconds != null || row.critic_admission_wall_seconds != null || row.critic_estimated_cost_usd != null) && <div className="muted">
              审查 {row.critic_wall_seconds != null ? formatTerminalDuration(row.critic_wall_seconds * 1000) : '—'}
              {row.critic_admission_wall_seconds != null && ` · 准入 ${formatTerminalDuration(row.critic_admission_wall_seconds * 1000)}`}
              {row.critic_estimated_cost_usd != null && ` · ${formatUsd(row.critic_estimated_cost_usd)}`}
            </div>}
          </td>}
          <td><Evidence title="试次详情" data={{
            official_reward: row.reward_valid ? row.reward : null,
            verifier_checks: row.ctrf_total != null ? `${row.ctrf_passed ?? '?'}/${row.ctrf_total}` : null,
            receipt_status: receipts[row.receipt_status] ?? row.receipt_status,
            model: row.planned_model, stop_reason: row.stop_reason, task_digest: row.task_digest,
            code_sha: row.code_sha, config_sha256: row.config_sha256, execution_sha256: row.execution_sha256,
            harbor_version: row.harbor_version, usage_source: row.usage_accounting_source,
            reported_input_tokens: row.reported_input_tokens, reported_output_tokens: row.reported_output_tokens,
            reported_cached_input_tokens: row.reported_cached_input_tokens,
            reported_estimated_cost_usd: row.reported_estimated_cost_usd,
            estimated_input_tokens: row.estimated_input_tokens,
            estimated_output_tokens: row.estimated_output_tokens, failed_estimated_input_tokens: row.failed_estimated_input_tokens,
            failed_estimated_output_tokens: row.failed_estimated_output_tokens,
            critic_mode: row.critic_mode, critic_budget_mode: row.critic_budget_mode,
            critic_handoff_policy: row.critic_handoff_policy, critic_state: row.critic_run_state,
            critic_verdicts: row.critic_verdicts, critic_comparison_valid: row.critic_comparison_valid,
            critic_blocking_findings: row.critic_blocking_findings,
            critic_warning_findings: row.critic_warning_findings,
            critic_verified_warning_findings: row.critic_verified_warning_findings,
            critic_handoff_triggered: row.critic_handoff_triggered,
            critic_handoff_blocked_reasons: row.critic_handoff_blocked_reasons,
            critic_workspace_audit_status: row.critic_workspace_audit_status,
            critic_model_calls: row.critic_model_calls, critic_tool_calls: row.critic_tool_calls,
            critic_wall_seconds: row.critic_wall_seconds, critic_estimated_cost_usd: row.critic_estimated_cost_usd,
            post_critic_parent_model_calls: row.post_critic_parent_model_calls,
            post_critic_parent_tool_calls: row.post_critic_parent_tool_calls,
            post_critic_parent_review_wall_seconds: row.post_critic_parent_review_wall_seconds,
            post_critic_parent_review_wall_seconds_basis: row.post_critic_parent_review_wall_seconds_basis,
            post_critic_parent_wall_seconds: row.post_critic_parent_wall_seconds,
            critic_admission_wall_seconds: row.critic_admission_wall_seconds,
            critic_report_protocol_version: row.critic_report_protocol_version,
            critic_final_candidate_reviewed: row.critic_final_candidate_reviewed,
            critic_final_candidate_change_category: row.critic_final_candidate_change_category,
          }} /></td>
        </tr>)}</tbody>
      </table>
      {!trials.length && <p className="muted">没有符合条件的试次。</p>}
    </div>
    {report.manifest.lock_sha256 && <p className="experiment-digest muted">计划锁 SHA-256 <code>{report.manifest.lock_sha256}</code></p>}
  </>
}

export function ExperimentPage({ token, onOpenNavigation, onReturn }: {
  token: string; onOpenNavigation: () => void; onReturn: () => void
}) {
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [selected, setSelected] = useState('')
  const [detail, setDetail] = useState<Detail | null>(null)
  const [kind, setKind] = useState<FilterKind | ''>('')
  const [revision, refresh] = useState(0)
  const [error, setError] = useState('')
  const [comparison, setComparison] = useState<Comparison | null>(null)
  const [compareError, setCompareError] = useState('')
  const [compareWith, setCompareWith] = useState('')
  const [variation, setVariation] = useState('')
  const [comparing, setComparing] = useState(false)
  const compareRequest = useRef<AbortController | null>(null)

  useEffect(() => () => compareRequest.current?.abort(), [])
  useEffect(() => {
    const abort = new AbortController()
    setError('')
    void api<Catalog>(token, 'experiments', { signal: abort.signal }).then(data => {
      if (abort.signal.aborted) return
      setCatalog(data)
      setSelected(previous => data.reports.some(entry => entry.id === previous)
        ? previous : data.reports[0]?.id ?? '')
    }).catch(err => { if (!abort.signal.aborted) setError(String(err.message ?? err)) })
    return () => abort.abort()
  }, [token, revision])
  useEffect(() => {
    setDetail(null)
    if (!selected) return
    const abort = new AbortController()
    setError('')
    void api<Detail>(token, 'experiments/' + encodeURIComponent(selected), { signal: abort.signal })
      .then(data => { if (!abort.signal.aborted) setDetail(data) })
      .catch(err => { if (!abort.signal.aborted) setError(String(err.message ?? err)) })
    return () => abort.abort()
  }, [token, selected, revision])

  function resetComparison() {
    compareRequest.current?.abort()
    setComparison(null)
    setCompareError('')
    setComparing(false)
  }

  async function compareReports() {
    resetComparison()
    const abort = new AbortController()
    compareRequest.current = abort
    setComparing(true)
    const query = new URLSearchParams({ left: selected, right: compareWith, vary: variation })
    try {
      const result = await api<Comparison>(token, 'experiments/compare?' + query, { signal: abort.signal })
      if (!abort.signal.aborted) setComparison(result)
    } catch (err) {
      if (!abort.signal.aborted) setCompareError(err instanceof Error ? err.message : String(err))
    } finally {
      if (!abort.signal.aborted) setComparing(false)
    }
  }

  const entries = catalog?.reports.filter(entry => !kind || filterKind(entry.kind) === kind) ?? []
  const alternatives = catalog?.reports.filter(entry => entry.kind === detail?.kind && entry.id !== selected) ?? []
  return <section className="experiment-page" aria-labelledby="experiments-heading">
    <header className="topbar">
      <button className="icon-btn nav-toggle" type="button" aria-label="打开线程导航" onClick={onOpenNavigation}>☰</button>
      <div className="thread-heading"><h1 id="experiments-heading">实验记录</h1></div>
      <div className="actions">
        <button type="button" onClick={() => { resetComparison(); refresh(n => n + 1) }}>刷新</button>
        <button type="button" onClick={onReturn}>返回会话</button>
    </div></header>
    <div className="experiment-content">
    {error && <p className="notice" role="alert">{error}</p>}
    {!error && !catalog && <p className="muted" role="status">正在读取实验记录…</p>}
    {catalog && <div className="experiment-layout">
      <aside className="experiment-index" aria-label="实验列表">
        <select aria-label="筛选实验类型" value={kind} onChange={event => {
          const next = event.target.value as FilterKind | ''
          setKind(next); resetComparison(); setCompareWith(''); setVariation('')
          const available = catalog.reports.filter(entry => !next || filterKind(entry.kind) === next)
          if (!available.some(entry => entry.id === selected)) setSelected(available[0]?.id ?? '')
        }}>
          <option value="">全部记录</option>
          {Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        {entries.map(entry => <button type="button" key={entry.id} aria-pressed={entry.id === selected}
          onClick={() => { resetComparison(); setCompareWith(''); setVariation(''); setSelected(entry.id) }}>
          <strong>{titles[entry.id] ?? entry.title}</strong>
          <small>{kinds[filterKind(entry.kind)]} · {entry.planned == null ? '分母未知' : `${entry.planned} 项`}</small>
          {entry.timestamp && <small>{entry.timestamp_source === 'run' ? '运行' : '文件更新'}{' '}
            <time dateTime={entry.timestamp}>{new Date(entry.timestamp).toLocaleString()}</time></small>}
        </button>)}
        {!entries.length && <p className="muted">没有可显示的记录。</p>}
        {catalog.unavailable.length > 0 && <p className="notice">无法读取 {catalog.unavailable.length} 份已发布记录。</p>}
      </aside>
      <div className="experiment-detail">
        {selected && !detail && !error && <p className="muted" role="status">正在读取所选实验…</p>}
        {detail && detail.id === selected && <section>
          <div className="experiment-heading">
            <div><small className="muted">{kinds[filterKind(detail.kind)]}</small><h2>{titles[detail.id] ?? detail.title}</h2></div>
            <button type="button" onClick={() => download(detail)}>下载脱敏 JSON</button>
          </div>
          {detail.kind === 'legacy' && <LegacyDetail key={detail.id} report={detail.report} />}
          {detail.kind === 'security' && <SecurityDetail report={detail.report} />}
          {(detail.kind === 'swebench' || detail.kind === 'swebench_group') && <BatchDetail key={detail.id} report={detail.report} />}
          {detail.kind === 'terminal_bench' && <TerminalDetail key={detail.id} report={detail.report} />}
          {(detail.kind === 'swebench' || detail.kind === 'terminal_bench') && alternatives.length > 0 &&
            <section className="experiment-compare" aria-label="配对对照">
              <h3>配对对照</h3>
              <div className="experiment-controls">
                <select aria-label="选择对照实验" value={compareWith} onChange={e => { resetComparison(); setCompareWith(e.target.value) }}>
                  <option value="">选择对照实验</option>
                  {alternatives.map(entry => <option key={entry.id} value={entry.id}>{titles[entry.id] ?? entry.title}</option>)}
                </select>
                <select aria-label="声明对照变量" value={variation} onChange={e => { resetComparison(); setVariation(e.target.value) }}>
                  <option value="">相同控制条件</option>
                  <option value={detail.kind === 'terminal_bench' ? 'code_sha' : 'source_sha256'}>允许源码变化</option>
                  <option value="config_sha256">允许配置变化</option>
                  {detail.kind === 'terminal_bench' ? <>
                    <option value="code_sha,config_sha256">允许源码与配置同时变化</option>
                    <option value="planned_model,config_sha256">允许模型与关联配置变化</option>
                    <option value="tools_sha256,config_sha256">允许工具定义与关联配置变化</option>
                  </> : <><option value="prompt_sha256">允许提示变化</option>
                  <option value="tools_schema_sha256">允许工具定义变化</option>
                  <option value="config_sha256,tools_schema_sha256">允许配置与工具定义同时变化</option></>}
                </select>
                <button type="button" disabled={!compareWith || comparing} onClick={() => void compareReports()}>
                  {comparing ? '正在对照…' : '按题号对照'}
                </button>
              </div>
              {compareError && <p role="alert" className="notice">{compareError}</p>}
              {comparison && <>
                <Metrics items={[
                  ['共同计划', comparison.common_planned], ['可比已评分', comparison.paired_graded],
                  ['仅当前通过', comparison.pairs.left_only_resolved], ['仅对照通过', comparison.pairs.right_only_resolved],
                ]} />
                {comparison.planned_comparable === false && <p className="muted">缺少可核验的共同计划分母。</p>}
                {comparison.paired_graded === 0 && <p className="muted">目前没有达到配对条件的已评分样本。</p>}
                {Boolean(comparison.tasks?.length) && <div className="experiment-table" role="region" aria-label="逐题配对结果" tabIndex={0}>
                  <table><thead><tr><th scope="col">题目</th><th scope="col">当前</th><th scope="col">对照</th></tr></thead>
                    <tbody>{comparison.tasks?.map(task => <tr key={task.task_name}><th scope="row"><code>{task.task_name}</code></th>
                      <td>{terminalVerdicts[task.left]}</td><td>{terminalVerdicts[task.right]}</td></tr>)}</tbody>
                  </table>
                </div>}
                <Evidence title="条件差异与排除原因" data={comparison} />
              </>}
            </section>}
          <p className="experiment-digest muted">源记录 SHA-256 <code>{detail.sha256}</code></p>
        </section>}
      </div>
    </div>}
    </div>
  </section>
}
