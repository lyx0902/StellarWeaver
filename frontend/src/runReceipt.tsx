import { UsageLine, type Progress } from './acceptance'
import type { RunEvent } from './api'
import { runLabel } from './conversation'
import './runReceipt.css'

type Settings = {
  preferences?: {
    profile: string; revision: number; workspace?: string; source?: string; delivery?: string
    requirement_gate_mode?: string; requirement_gate?: { requested: string; effective: string; source: string; reason?: string | null }
    native_search: boolean; tavily: boolean
  }
  release: string; revision: string | null; config_sha256: string
  purpose: 'agent' | 'undo' | 'reverify'; policy: string; continuation: string | null
  model: {
    provider: string; model: string; thinking: string | null; reasoning_effort: string | null
    context_window_tokens: number; max_output_tokens: number; request_timeout_seconds: number | null
  } | null
  context: { fresh_tool_rounds: number } | null
  retry: { max_retries: number } | null
  harness: Record<string, boolean | number | string> | null
  budget: {
    cumulative_run_limits: boolean | null; member_token_quota: string; guidance: string
    approval_ttl_seconds: number | null
  }
  verification: {
    runner: string; isolation: string; image_sha256: string | null; config_sha256: string; command_count: number
  } | null
}

type TokenAmount = {
  reported_tokens: number; estimated_tokens: number; reported_requests: number
  estimated_requests: number; unknown_requests: number
}

type Receipt = {
  budget?: Progress
  details?: {
    direct_lsp?:Record<string,number>; plans: number; tools: number; denied: number; cancelled: number; approvals: number; explorations: number
    last_edit_at?: string; response_model?: string; system_fingerprint?: string
    failed_input?: { reported: number; estimated: number }
    cache_efficiency?: {
      reported_requests: number; total_requests: number; covered_input_tokens: number
      cache_hit_tokens: number; hit_rate: number | null
    }
    system_followups?: {
      count: number; input_tokens: number; output_tokens: number
      cache_hit_tokens: number; tool_calls: number; substantive_edits: number
    }
  }
  settings: Settings
  events_truncated: boolean
  inputs?: { injected: number; requested: number; scheduled: number; expired: number; paused: number }
  activity: {
    model_requests: number; model_failures: number; retries_scheduled: number
    output_continuations: number; context_compactions: number; context_retries: number
    cache_prefix_divergences: number
    cache_tail_refreshes?: number
    cache_unexpected_divergences?: number
  }
  usage: Record<'input' | 'output' | 'cache_hit' | 'cache_miss', TokenAmount>
  result: { run_status?: string; error_code?: string; failure_phase?: string; duration_ms?: number; stop_detail?: string }
}

const modes: Record<string, string> = { 'read-only': '只读', ask: '逐项审批', auto: '自动执行' }
const purposes = { agent: 'Agent 任务', undo: '撤销改动', reverify: '补丁复验' }
const failures: Record<string, string> = {
  model: '模型', runtime: '运行时', worker: '执行服务', journal: '记录存储', tool: '工具',
  approval: '审批', verification: '验证', undo: '撤销', skill: '技能',
}
const stopDetails: Record<string, string> = {
  output_limit: '触及输出长度上限', incomplete_response: '模型回复不完整',
  repeated_tool_failure: '相同工具调用连续失败', cleanup_unconfirmed: '无法确认任务资源已清理',
}
const features: Record<string, string> = {
  development_tools: '开发验证工具', issue_navigation: '按问题导航', task_evidence: '任务证据',
  patch_staging: '补丁暂存', pipeline_metrics: '分段指标', multi_edit_tools: '多点编辑',
  post_edit_syntax_hook: '编辑后语法校验', smart_tool_truncation: '保留长输出首尾',
  navigation_prefilter: '导航预过滤', multi_file_apply: '多文件补丁', parallel_read_tools: '并行读取',
  scoped_test_grants: '作用域测试授权', incremental_sandbox_snapshots: '增量快照',
  import_aware_repomap: '导入关系仓库图', subagent_exploration: '探索子 Agent',
  calibrated_context_budget: '上下文校准', sticky_context_checkpoint: '粘性检查点',
  protect_fresh_tool_output: '保留近期工具输出', include_linter: '代码检查工具',
  soft_test_failure_reminder: '失败测试提醒', stream_repetition_detection: '流式复读检测',
}

const number = (value: number) => value.toLocaleString()

function Usage({ usage }: { usage: Receipt['usage'] }) {
  const entries = [
    ['输入', usage.input], ['输出', usage.output], ['缓存命中', usage.cache_hit], ['缓存未命中', usage.cache_miss],
  ] as const
  return <table className="receipt-usage" aria-label="Token 用量">
    <thead><tr><th scope="col">Token</th><th scope="col">实报</th><th scope="col">估算</th>
      <th scope="col">未知请求</th></tr></thead>
    <tbody>{entries.map(([label, amount]) => <tr key={label}>
      <th scope="row">{label}</th>
      <td>{amount.reported_requests ? number(amount.reported_tokens) : '—'}</td>
      <td>{amount.estimated_requests ? number(amount.estimated_tokens) : '—'}</td>
      <td>{number(amount.unknown_requests)}</td>
    </tr>)}</tbody>
  </table>
}

export function RunReceipt({ events }: { events: RunEvent[] }) {
  const receipt = events.find(item => item.type === 'run.receipt')?.payload as unknown as Receipt | undefined
  const requested = events.find(item => item.type === 'run.settings')?.payload as unknown as Settings | undefined
  const settings = receipt?.settings ?? requested
  if (!settings) return null
  const enabled = Object.entries(features).filter(([key]) => settings.harness?.[key] === true)
  const budget = settings.budget
  const lsp=receipt?.details?.direct_lsp
  const result = receipt?.result
  const checks = settings.verification
  const model = settings.model
  return <section className="receipt" aria-label="运行收据">
    <div className="receipt-heading">
      <h2>运行收据</h2>
      <span>{purposes[settings.purpose]} · {modes[settings.policy] ?? settings.policy}</span>
    </div>
    {lsp && <details><summary>直接编辑 · Worker 诊断完成 {lsp.completed} 个文件 · {lsp.elapsed_ms} ms</summary>
      <p>新增错误 {lsp.new_errors} · 新增警告 {lsp.new_warnings} · 无基线问题 {lsp.unclassified}</p>
      <p>未开启 {lsp.disabled} · 不支持 {lsp.unsupported} · 服务不可用 {lsp.unavailable} · 超时 {lsp.timeout} · 版本变化 {lsp.stale} · 超出预算 {lsp.skipped_budget}</p></details>}
    {model && <p className="receipt-model"><strong>{model.model}</strong>
      <span>{number(model.context_window_tokens)} Token 窗口</span>
    </p>}
    {result && <p className="receipt-status">
      {result.run_status && <strong>{runLabel(result.run_status)}</strong>}
      {result.failure_phase && <span>{failures[result.failure_phase] ?? result.failure_phase}</span>}
      {result.stop_detail && <span>{stopDetails[result.stop_detail] ?? result.stop_detail}</span>}
      {result.error_code && <code>{result.error_code}</code>}
      {typeof result.duration_ms === 'number' && <span>{(result.duration_ms / 1000).toLocaleString(undefined, { maximumFractionDigits: 1 })} 秒</span>}
    </p>}
    {receipt && settings.purpose === 'agent' && <>
      <div className="receipt-counts" aria-label="运行计数">
        <span>{receipt.activity.model_requests} 次请求</span>
        {receipt.inputs && receipt.inputs.injected > 0 &&
          <span>本轮补充 {receipt.inputs.injected} 条 · 已发起请求 {receipt.inputs.requested} 条</span>}
        {!!receipt.inputs?.scheduled && <span>已安排下一轮追问</span>}
        {!!receipt.inputs?.paused && <span>追问队列已暂停</span>}
        {!!receipt.inputs?.expired && <span>{receipt.inputs.expired} 条补充未投递</span>}
        <span>{receipt.activity.model_failures} 次失败</span>
        <span>{receipt.activity.retries_scheduled} 次安排重试</span>
        <span>{receipt.activity.output_continuations} 次截断续写</span>
        <span>{receipt.activity.context_compactions} 次压缩</span>
        {receipt.activity.context_retries > 0 && <span>{receipt.activity.context_retries} 次窗口重试</span>}
        {typeof receipt.activity.cache_unexpected_divergences === 'number'
          ? <>
            {receipt.activity.cache_unexpected_divergences > 0 && <span>{receipt.activity.cache_unexpected_divergences} 次非预期前缀变化</span>}
            {(receipt.activity.cache_tail_refreshes ?? 0) > 0 && <span>{receipt.activity.cache_tail_refreshes} 次尾部证据刷新</span>}
            {receipt.activity.cache_unexpected_divergences === 0 && (receipt.activity.cache_tail_refreshes ?? 0) === 0 && <span>0 次前缀变化</span>}
          </>
          : <span>{receipt.activity.cache_prefix_divergences} 次缓存前缀变化</span>}
        {receipt.details?.cache_efficiency?.hit_rate != null &&
          <span>缓存命中率 {(receipt.details.cache_efficiency.hit_rate * 100).toFixed(1)}%（{receipt.details.cache_efficiency.reported_requests}/{receipt.details.cache_efficiency.total_requests}）</span>}
      </div>
      <Usage usage={receipt.usage} />
      {receipt.details && <details><summary>执行与预算明细</summary>
        <p>计划更新 {receipt.details.plans} 次 · 工具 {receipt.details.tools} 次 · 审批请求 {receipt.details.approvals} 次
          · 拒绝 {receipt.details.denied} 次 · 取消 {receipt.details.cancelled} 次 · 探索请求 {receipt.details.explorations} 次</p>
        {receipt.details.failed_input && <p>失败请求输入（已计入总量） · 已上报 {number(receipt.details.failed_input.reported)} · 估算 {number(receipt.details.failed_input.estimated)}，估算不代表实际计费。</p>}
        {receipt.details.cache_efficiency && <p>缓存统计：
          {receipt.details.cache_efficiency.hit_rate != null
            ? `命中率 ${(receipt.details.cache_efficiency.hit_rate * 100).toFixed(1)}%（上报 ${receipt.details.cache_efficiency.reported_requests}/${receipt.details.cache_efficiency.total_requests}）`
            : `未上报缓存命中（0/${receipt.details.cache_efficiency.total_requests}）`}
          {typeof receipt.activity.cache_tail_refreshes === 'number' &&
            ` · 尾部证据刷新 ${receipt.activity.cache_tail_refreshes} 次 · 非预期前缀变化 ${receipt.activity.cache_unexpected_divergences ?? 0} 次`}
        </p>}
        {receipt.details.system_followups && receipt.details.system_followups.count > 0 && <p>
          系统追加调用（需求检查）{receipt.details.system_followups.count} 次 · 额外输入 {number(receipt.details.system_followups.input_tokens)} · 额外输出 {number(receipt.details.system_followups.output_tokens)} · 追加工具 {receipt.details.system_followups.tool_calls} 次（文件修改 {receipt.details.system_followups.substantive_edits} 次）
        </p>}
        {receipt.details.last_edit_at && <p>末次编辑 {new Date(receipt.details.last_edit_at).toLocaleString()}</p>}
        <p>响应模型 {receipt.details.response_model ?? '未采集'} · 指纹 {receipt.details.system_fingerprint ?? '未采集'}</p>
        {receipt.budget && <UsageLine value={receipt.budget} />}
      </details>}
    </>}
    {receipt?.events_truncated && <p className="muted">记录超出收据的汇总范围，用量与计数只覆盖已纳入的部分。</p>}
    <details className="receipt-config">
      <summary>生效配置和预算</summary>
      <dl>
        <dt>版本</dt><dd>{settings.release}{settings.revision && <> · <code title={settings.revision}>{settings.revision.slice(0, 12)}</code></>}</dd>
        {settings.preferences && <><dt>工作台设置</dt><dd>v{settings.preferences.revision} · {settings.preferences.profile}
          {settings.preferences.requirement_gate_mode && ` · 需求检查 ${({ off: '关闭', record_only: '仅记录', smart: '智能提醒', strict: '严格验收' } as Record<string, string>)[settings.preferences.requirement_gate_mode] ?? settings.preferences.requirement_gate_mode}`}
          {' · 原生搜索' + (settings.preferences.native_search ? '开' : '关') + ' · Tavily ' + (settings.preferences.tavily ? '开' : '关')}</dd></>}
        {settings.preferences?.source && <><dt>配置范围</dt><dd>{settings.preferences.workspace ? '项目覆盖' : '个人默认'}
          {' · ' + (new Map([['direct','原项目'],['head','HEAD'],['local','本地快照'],['fork','历史分叉'],['session','沿用会话']]).get(settings.preferences.source) ?? '隔离')}
          {' · ' + (settings.preferences.delivery === 'direct' ? '直接编辑' : settings.preferences.delivery === 'auto' ? '验证后写回' : settings.preferences.delivery === 'manual' ? '手动写回' : '仅隔离')}</dd></>}
        <dt>配置指纹</dt><dd><code title={settings.config_sha256}>{settings.config_sha256.slice(0, 16)}</code></dd>
        {model && <>
          <dt>模型设置</dt><dd>单次输出上限 {number(model.max_output_tokens)} Token
            {model.thinking === 'enabled' && model.reasoning_effort && ` · 思考强度 ${model.reasoning_effort === 'xhigh' ? 'extra high' : model.reasoning_effort}`}
            {model.thinking === 'disabled' && ' · 思考强度 null'}</dd>
          <dt>请求限制</dt><dd>{model.request_timeout_seconds ? `${model.request_timeout_seconds} 秒 · ` : ''}
            最多重试 {settings.retry?.max_retries ?? 0} 次{budget.approval_ttl_seconds ? ` · 审批有效 ${budget.approval_ttl_seconds} 秒` : ''}</dd>
          <dt>单次累计预算</dt><dd>{budget.cumulative_run_limits ? '启用' : '未启用'}</dd>
          <dt>成员周额度</dt><dd>{budget.member_token_quota === 'weekly' ? '适用' : '不适用'}</dd>
          <dt>预算余量提示</dt><dd>{budget.guidance === 'inactive_without_run_limits' ? '已配置，当前运行无单次限额可计算' : '未启用'}</dd>
        </>}
        {checks && <>
          <dt>验证执行</dt><dd>{checks.runner === 'broker' ? '隔离执行服务' : 'Docker'} · {checks.isolation} · {checks.command_count} 项配置命令
            {checks.image_sha256 && <> · <code title={checks.image_sha256}>{checks.image_sha256.slice(0, 12)}</code></>}</dd>
          <dt>验证配置指纹</dt><dd><code title={checks.config_sha256}>{checks.config_sha256.slice(0, 16)}</code></dd>
        </>}
        {settings.harness && <>
          <dt>增强功能</dt><dd>{enabled.map(([, label]) => label).join('、') || '使用默认运行配置'}</dd>
          {typeof settings.harness.max_length_continuations === 'number' && <>
            <dt>恢复限制</dt><dd>最多续写 {settings.harness.max_length_continuations} 次
              {typeof settings.harness.repeated_failure_hard_threshold === 'number'
                && ` · 连续失败软/硬阈值 ${settings.harness.repeated_failure_soft_threshold}/${settings.harness.repeated_failure_hard_threshold}`}</dd>
          </>}
          {settings.harness.protect_fresh_tool_output && <><dt>近期输出</dt><dd>保留 {settings.context?.fresh_tool_rounds} 轮</dd></>}
        </>}
      </dl>
    </details>
  </section>
}
