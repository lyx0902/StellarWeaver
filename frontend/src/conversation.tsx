import { ModelWait } from './modelWait'
import { AcceptanceLink } from './acceptance'
import { modelIdentity } from './model-selection'
import { useState } from 'react'
import Markdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Approval, ApprovalDecision, RecoveryClassification, Run, RunEvent } from './api'
import { extractTaskPlan, PlanCard } from './plan'

const markdownComponents: Components = {
  table: ({ children }) => <div className="answer-table" role="region" aria-label="回复表格" tabIndex={0}>
    <table>{children}</table>
  </div>,
  th: ({ node: _node, ...props }) => <th scope="col" {...props} />,
}

export function Answer({ text }: { text: string }) {
  return <div className="answer">
    <Markdown remarkPlugins={[remarkGfm]} components={markdownComponents}
      skipHtml disallowedElements={['img']}>{text}</Markdown>
  </div>
}

const stateNames: Record<string, string> = {
  active: '运行中', completed: '已完成', failed: '失败', cancelled: '已取消',
  interrupted: '已中断', blocked: '已阻止', budget_exceeded: '预算已耗尽',
}

const recoveryNames: Record<RecoveryClassification, string> = {
  not_entered_execution: '未进入执行',
  matches_precondition: '文件仍符合执行前条件',
  matches_expected_result: '文件符合预期结果',
  conflict: '文件状态冲突',
  unknown: '结果未知',
}

export function runLabel(status: string) {
  return stateNames[status] ?? status
}

const eventNames: Record<string, string> = {
  'run.claimed': '领取任务', 'run.started': '开始执行', 'run.completed': '运行结束',
  'thread.title_updated': '更新会话名称',
  'approval.invalidated': '审批已失效', 'input.accepted': '接收用户消息',
  'input.injected': '加入本轮补充', 'input.requested': '已随模型请求发送',
  'input.edited': '编辑待处理消息', 'input.withdrawn': '撤回待处理消息',
  'input.scheduled': '已安排下一轮', 'input.expired': '消息未投递', 'input.paused': '追问队列已暂停',
  'run.settings': '记录生效配置', 'run.receipt': '生成运行收据', 'cache.prefix_diverged': '缓存前缀变化',
  'model.started': '请求模型', 'model.completed': '收到模型回复',
  'model.failed': '模型请求失败', 'model.retry_scheduled': '等待重试',
  'context.compacted': '压缩上下文', 'approval.requested': '请求审批',
  'approval.decided': '收到审批决定', 'approval.expired': '审批已过期',
  'review.applying': '正在应用补丁', 'review.applied': '已应用补丁',
  'verification.started': '开始验证', 'verification.completed': '验证完成',
  'repair.diagnostic': '修复诊断', 'harness.profile': '运行配置',
  'plan.updated': '更新任务计划', 'diff.updated': '实时更新改动',
  'requirement_gate.evaluated': '交卷需求复核', 'requirement_gate.reminded': '交卷前缺口提醒',
  'assistant.answer_selected': '选定主回答',
  'task.evidence': '任务证据', 'budget.guidance': '预算提示',
  'skill.selected': '指定技能', 'context.prior_evidence': '复核续接证据',
  'changes.undo.started': '开始撤销文件修改', 'changes.undo.completed': '已撤销文件修改',
  'exploration.started': '开始子 Agent 探索', 'exploration.completed': '子 Agent 探索',
}

export function eventLabel(event: RunEvent) {
  if (event.type === 'cache.prefix_diverged' && event.payload.divergence_kind === 'ephemeral_tail_refresh') {
    return '尾部证据刷新'
  }
  if (event.payload.code === 'SUPERSEDED_BY_USER_INPUT') return (event.payload.tool_name ?? '操作') + ' · 已按补充要求跳过'
  if (event.type === 'exploration.tool') {
    return event.payload.tool_name ? '子 Agent · ' + event.payload.tool_name : '子 Agent 工具'
  }
  if (event.payload.tool_name === 'delegate_exploration') return '子 Agent 探索结果'
  return event.payload.tool_name ?? eventNames[event.type] ?? event.type
}

const explorationStates = { completed: '完成', partial: '部分完成', cancelled: '已取消' }
const explorationReasons: Record<string, string> = {
  stalled: '连续多轮检索重复或失败', safety_cap: '触及子任务安全上限',
  parent_budget: '触及父任务剩余预算', weekly_quota: '工作台本周模型额度不足',
  context_window: '超出可用上下文窗口', exploration_failed: '探索未能完成',
  cancelled: '用户取消',
}

export function eventStatus(event: RunEvent) {
  if (event.type === 'exploration.tool') {
    if (event.payload.status) return event.payload.status
    return event.payload.event === 'tool.started' ? '开始' : undefined
  }
  const { completion_status, stop_reason, status } = event.payload
  if (!completion_status) return status
  const reason = stop_reason ? explorationReasons[stop_reason] : undefined
  return reason ? explorationStates[completion_status] + ' · ' + reason
    : explorationStates[completion_status]
}

type ProcessEntry = { kind: 'single'; event: RunEvent } | { kind: 'model-group'; events: RunEvent[] }

function groupProcessEvents(events: RunEvent[]): ProcessEntry[] {
  const entries: ProcessEntry[] = []
  let run: RunEvent[] = []
  const flush = () => {
    if (run.length >= 3) {
      entries.push({ kind: 'model-group', events: run })
    } else {
      for (const event of run) entries.push({ kind: 'single', event })
    }
    run = []
  }
  for (const event of events) {
    if (event.type === 'model.started') {
      run.push(event)
    } else {
      if (run.length) flush()
      entries.push({ kind: 'single', event })
    }
  }
  if (run.length) flush()
  return entries
}

function modelRequestDetail(event: RunEvent) {
  const parts: string[] = []
  if (typeof event.payload.request_index === 'number') parts.push('#' + event.payload.request_index)
  if (event.payload.purpose === 'delegate_exploration') {
    parts.push(event.payload.exploration_phase === 'finalize' ? '子 Agent 总结' : '子 Agent 检索')
  }
  if (typeof event.payload.input_tokens === 'number') {
    parts.push('估算输入 ' + event.payload.input_tokens.toLocaleString() + ' token')
  }
  return parts.join(' · ')
}

function Process({ events, settled, onLogs, collapse }: {
  collapse?: boolean
  events: RunEvent[]; settled: boolean; onLogs: () => void
}) {
  const [choice, setChoice] = useState<{ settled: boolean; open: boolean }>()
  const open = choice?.settled === settled ? choice.open : !settled || collapse === false
  if (!events.length) return null
  const tools = events.filter(event => event.type === 'tool.completed').length
  const entries = groupProcessEvents(events)
  return <section className="process" aria-label="执行过程">
    <button className="process-toggle" type="button" aria-expanded={open}
      onClick={() => setChoice({ settled, open: !open })}>
      <span aria-hidden="true">{open ? '▾' : '▸'}</span>
      <span>执行过程{tools ? ' · ' + tools + ' 次工具调用' : ''}</span>
      <span className="muted">{settled ? '已结束' : '进行中'}</span>
    </button>
    {open && <div className="process-body">
      <ul>
        {entries.map(entry => entry.kind === 'model-group' ? (
          <li key={'model-group-' + entry.events[0].seq}>
            <details>
              <summary>
                <strong>请求模型</strong>
                <span> · 连续 {entry.events.length} 次</span>
                {entry.events.some(item => item.payload.purpose === 'delegate_exploration') && (
                  <span className="muted">
                    （含 {entry.events.filter(item => item.payload.purpose === 'delegate_exploration').length} 次子 Agent）
                  </span>
                )}
              </summary>
              <ul>
                {entry.events.map(item => <li key={item.seq}>
                  <strong>{eventLabel(item)}</strong>
                  {modelRequestDetail(item) && <span className="muted">{modelRequestDetail(item)}</span>}
                </li>)}
              </ul>
            </details>
          </li>
        ) : (() => {
          const event = entry.event
          return <li key={event.seq}>
          {event.type === 'assistant.completed'
            ? <Answer text={event.payload.content ?? ''} />
            : <><strong>{eventLabel(event)}</strong>{eventStatus(event) && <span>{eventStatus(event)}</span>}
              {event.type === 'model.started' && modelRequestDetail(event) && (
                <span className="muted">{modelRequestDetail(event)}</span>
              )}
              {event.payload.skill_name && <span title={event.payload.skill_source}>{event.payload.skill_name}</span>}
              {event.type === 'context.prior_evidence' && <span>
                {typeof event.payload.files === 'number' ? event.payload.files : 0} 个文件 · {event.payload.checks ?? 0} 项检查 · {event.payload.skills ?? 0} 个技能版本
              </span>}
              {event.type === 'context.compacted' && event.payload.after_tokens_estimated != null && <span>
                {event.payload.strategy === 'adaptive_complete_rounds' && '自适应压缩 · '}
                {event.payload.before_tokens_estimated?.toLocaleString()} → {event.payload.after_tokens_estimated.toLocaleString()} token（估算）
              </span>}
              {(event.type === 'exploration.started' || event.type === 'exploration.completed' || event.payload.tool_name === 'delegate_exploration')
                && event.payload.paths?.length ? (
                <span>{event.payload.paths.map(path => <code key={path}>{path}</code>)}</span>
              ) : null}
              {event.type === 'exploration.started' && event.payload.goal && (
                event.payload.goal.length > 160 ? <details>
                  <summary>任务说明：{event.payload.goal.slice(0, 160)}…</summary>
                  <pre>{event.payload.goal}</pre>
                </details> : <div className="muted">任务说明：{event.payload.goal}</div>
              )}
              {(event.type === 'exploration.completed' || event.payload.tool_name === 'delegate_exploration')
                && !event.payload.paths?.length && event.payload.goal && (
                <span className="muted">{event.payload.goal.length > 80 ? event.payload.goal.slice(0, 80) + '…' : event.payload.goal}</span>
              )}
              {event.type.startsWith('changes.undo.') && event.payload.path && <code>{event.payload.path}</code>}
              {event.payload.code && <code>{event.payload.code}</code>}
              {event.payload.staged_patch && <button type="button" onClick={() => {
                const url = URL.createObjectURL(new Blob([event.payload.staged_patch ?? ''], { type: 'text/x-diff' }))
                const link = document.createElement('a')
                link.href = url
                link.download = 'stellarweaver-staged.diff'
                link.click()
                setTimeout(() => URL.revokeObjectURL(url), 0)
              }}>下载待审补丁</button>}
              {event.payload.sources?.length ? <details>
                <summary>查看搜索来源（{event.payload.sources.length}）</summary>
                <div className="search-sources">{event.payload.sources.map(source =>
                  <a key={source.url} href={source.url} target="_blank" rel="noreferrer">{source.title || source.url}</a>
                )}</div>
              </details> : event.payload.content && <details><summary>查看工具输出</summary><pre>{event.payload.content}</pre></details>}</>}
        </li>
        })())}
      </ul>
      <button className="quiet" type="button" onClick={onLogs}>查看完整日志</button>
    </div>}
  </section>
}

export function ApprovalCard({ item, busy, onDecision }: {
  item: Approval; busy: boolean; onDecision: (decision: ApprovalDecision) => void
}) {
  return <section className="approval" aria-label="待审批操作">
    <h3>待审批操作</h3>
    <p><code>{item.tool}</code> {item.path}</p>
    {item.paths && <p>{item.paths.join(' · ')}</p>}
    {item.patch_sha256 && <p>补丁 SHA-256 <code>{item.patch_sha256}</code></p>}
    {item.query && <p>以下查询将发送给 {item.tool === 'google_search' ? 'Google Search' : item.tool === 'tav_search' ? 'Tavily' : 'DeepSeek 网页搜索'}，请确认可以公开。</p>}
    <pre>{item.query ?? item.diff ?? JSON.stringify(item.argv)}</pre>
    {item.security && <p>风险等级 {item.security.level} · {item.security.capabilities.join(' · ')}</p>}
    {item.argv && <p>工作目录 {item.cwd} · 超时 {item.timeout_seconds} 秒</p>}
    {(item.before_sha256 || item.after_sha256) && <details><summary>文件哈希</summary>
      {item.before_sha256 && <p>原始 <code>{item.before_sha256}</code></p>}
      {item.after_sha256 && <p>预期 <code>{item.after_sha256}</code></p>}
    </details>}
    <div className="actions">
      <button className="primary" type="button" disabled={busy} onClick={() => onDecision('approve')}>批准一次</button>
      {item.offer_test_scope && <button type="button" disabled={busy} onClick={() => onDecision('approve-session')}>允许本会话更换目标文件</button>}
      <button type="button" disabled={busy} onClick={() => onDecision('deny')}>拒绝</button>
      <span className="muted">有效至 {new Date(item.expires_at).toLocaleTimeString()}</span>
    </div>
  </section>
}

export function Turn({ collapse, run, events, focused, approval, hasReport, onOpen, onLogs, onReview, onChecks, onAcceptance, onResume }: {
  onResume?: () => void
  run: Run; events?: RunEvent[]; focused: boolean; approval?: React.ReactNode; hasReport: boolean
  onAcceptance: () => void
  collapse?: boolean
  onOpen: () => void; onLogs: () => void; onReview: () => void; onChecks: () => void
}) {
  const updates = run.inputs?.filter(i => i.kind === 'steer' && ['injected', 'requested'].includes(i.state)) ?? []
  const plan = focused ? extractTaskPlan(events) : null
  const boundaries = events?.filter(event => event.type === 'input.injected') ?? []
  const lastUpdate = boundaries.at(-1)?.seq ?? 0
  const answers = events?.filter(event => event.seq > lastUpdate &&
    event.type === 'assistant.completed' && !event.payload.has_tools && Boolean(event.payload.content)) ?? []
  const selection = run.answer_selection ?? run.outcome?.answer_selection ?? null
  const supplements = ((run.system_supplements?.length
    ? run.system_supplements
    : run.outcome?.system_supplements) ?? []).filter(item => Boolean(item.content))
  const prominentSupplements = supplements.filter(item => item.prominent)
  const foldedSupplements = supplements.filter(item => !item.prominent)
  const primaryFromSeq = selection?.primary_seq
    ? answers.find(event => event.seq === selection.primary_seq)
    : undefined
  const hiddenAssistantSeqs = new Set<number>()
  if (primaryFromSeq) hiddenAssistantSeqs.add(primaryFromSeq.seq)
  for (const item of supplements) {
    if (typeof item.seq === 'number') hiddenAssistantSeqs.add(item.seq)
  }
  const final = run.status === 'active'
    ? answers.at(-1)
    : (primaryFromSeq ?? (run.final_text ? answers.find(event => event.payload.content === run.final_text) : answers.at(-1)))
  if (final) hiddenAssistantSeqs.add(final.seq)
  const explorationResults = new Set(events?.filter(event =>
    event.type === 'tool.completed' && event.payload.tool_name === 'delegate_exploration'
      && event.payload.completion_status).map(event => event.payload.operation_id))
  const interim = events?.filter(event => {
    if (event.type === 'assistant.completed') {
      return !hiddenAssistantSeqs.has(event.seq) && Boolean(event.payload.content)
    }
    if (event.type === 'exploration.completed') return !explorationResults.has(event.payload.exploration_id)
    return ['tool.completed', 'model.started', 'model.failed', 'context.compacted',
      'approval.requested', 'approval.decided', 'approval.expired', 'approval.invalidated', 'review.applied',
      'verification.started', 'verification.completed', 'skill.selected', 'context.prior_evidence',
      'requirement_gate.evaluated', 'requirement_gate.reminded',
      'changes.undo.started', 'changes.undo.completed', 'exploration.started'].includes(event.type)
  }) ?? []
  const result = run.status === 'active'
    ? (final?.payload.content ?? run.final_text)
    : (run.final_text || final?.payload.content || null)
  const recovery = run.outcome?.recovery
  const recoveryOperations = recovery?.operations ?? run.unconfirmed_operations
  let live = ''
  for (const event of events ?? []) {
    if (event.type === 'assistant.delta') live = (live + (event.payload.content ?? '')).slice(-24000)
    if (['assistant.completed', 'model.started', 'model.failed', 'model.interrupted'].includes(event.type)) live = ''
  }
  return <article className="turn" aria-label="对话轮次">
    <div className="turn-user"><span>{run.is_review ? '补丁验证' : '你'}</span>
      <div className="user-text">{run.is_review ? '在独立工作区应用所选补丁并验证' : run.prompt}</div>
    </div>
    <div className="turn-agent">
      <div className="agent-label">
        <span className="agent-mark" aria-hidden="true">✦</span><strong>StellarWeaver</strong>
        <span className={'status status-' + run.status}>{runLabel(run.status)}</span>
        {run.model && !run.is_review && !run.is_undo &&
          <span className="turn-model" title={modelIdentity(run)}>{modelIdentity(run)}</span>}
      </div>
      {plan && <PlanCard plan={plan} active={run.status === 'active'} />}
      {focused && boundaries.map((event, index) => {
        const update = updates.find(item => item.id === event.payload.id)
        const from = boundaries[index - 1]?.seq ?? 0
        return <div key={event.seq}>
          <Process collapse={collapse} events={interim.filter(row => row.seq > from && row.seq < event.seq)} settled onLogs={onLogs} />
          {update && <div className="turn-user steering"><span>你 · 追加指令 · {update.state === 'requested'
            ? '已随模型请求发送' : run.status === 'active' ? '已加入本轮' : '未发起后续请求'}</span>
            <div className="user-text">{update.content}</div></div>}
        </div>
      })}
      {!focused && run.updates?.map((content, index) => <div className="turn-user steering" key={index}>
        <span>你 · 追加指令</span><div className="user-text">{content}</div>
      </div>)}
      {focused && <Process collapse={collapse} events={interim.filter(row => row.seq > lastUpdate)}
        settled={Boolean(final) || run.status !== 'active'} onLogs={onLogs} />}
      {approval}
      {result && <Answer text={result} />}
      {focused && run.status === 'completed' && !run.is_review && !run.is_undo &&
        (run.mode === 'read-only' || events?.some(e => e.type === 'acceptance.finalized')) &&
        <small className="muted">{events?.some(e => e.type === 'tool.completed' &&
          e.payload.status === 'ok' && ['create_file','edit_file','apply_patch'].includes(e.payload.tool_name ?? ''))
          ? '已执行文件修改 · 验证结果见验收记录'
          : run.mode === 'read-only' ? '只读分析完成' : '任务已结束 · 验证结果见验收记录'}</small>}
      {prominentSupplements.length > 0 && <section className="answer-supplements-prominent" aria-label="重要复核更正与状态提示">
        <strong>{prominentSupplements[0]?.kind === 'incomplete_followup' ? '后续验收状态提示' : '后续复核更正'}</strong>
        {prominentSupplements.map((item, idx) => <Answer key={idx} text={item.content} />)}
      </section>}
      {foldedSupplements.length > 0 && <details className="answer-supplements">
        <summary>{foldedSupplements[0]?.kind === 'superseded_draft'
          ? `查看验收前初版回答 · ${foldedSupplements.length} 条`
          : `系统验收补充 · ${foldedSupplements.length} 条`}</summary>
        <div className="answer-supplements-body">
          {foldedSupplements.map((item, idx) => <Answer key={idx} text={item.content} />)}
        </div>
      </details>}
      {live && <div className="live-answer" aria-label="实时回复" aria-live="polite"><Answer text={live} /></div>}
      {focused && !live && run.status === 'active' && !approval && !run.cancel_requested &&
        <ModelWait events={events ?? []} queued={run.job_state === 'queued'} />}
      {focused && run.status === 'failed' && run.outcome?.local_report && <section className="local-report">
        <strong>任务未完成 · 本地执行摘要</strong>
        <p>{run.outcome.local_report}</p>
        {onResume && <button type="button" onClick={onResume}>继续未完成工作（填入草稿）</button>}
      </section>}
      {focused && run.outcome?.error_code && <p className="run-warning">
        {({
          RUNNER_CLEANUP_UNCONFIRMED: '执行服务未确认验证结果及清理状态。',
          MODEL_RETRY_LIMIT: '模型连接重试已达保护上限，已停止自动请求。',
          MODEL_REQUEST_FAILED: '模型请求失败，本轮已停止。',
          WEEKLY_MODEL_QUOTA: '已达到工作台本周模型额度。',
          CREDENTIAL_CHANGED: '提交后个人密钥已更改或无法读取，请检查设置并重新提交。',
          LEGACY_COMMAND_UNAVAILABLE: '旧版工作台拦截了未登记的命令，未向你发起审批。请查看差异补丁或使用当前会话可用的交付方式。',
          COMMAND_NOT_CONFIGURED: '该命令不在验证列表中，继续请求审批无效。',
          APPROVAL_EXPIRED: '审批已过期，操作未执行。',
          APPROVAL_INVALIDATED: '审批已失效，操作未执行。',
          USER_DENIED: '你已拒绝该操作。',
          OPERATION_UNSUPPORTED: '工作台不支持此操作。',
          PREVIEW_UNAVAILABLE: '无法完整展示审批内容，请拆分修改。',
          MODEL_RETIRED: '原模型已移除。请选择可用模型，再发起新一轮。',
          MODEL_UNAVAILABLE: '执行服务无法使用这个模型，请检查配置或选择其他模型。',
          MODEL_EFFORT_UNSUPPORTED: '原思考档位不受支持，请重新选择档位。',
          MODEL_PROVIDER_MISMATCH: '原模型与厂商不匹配，请重新选择模型。',
          CONTEXT_WINDOW_EXCEEDED: '下一次模型请求超出上下文窗口。',
          UNDO_CONFLICT: '文件内容已变化，撤销未写入文件。',
          SKILL_VERSION_CHANGED: '所选技能的内容已更新，请重新选择版本。',
          SKILL_NOT_FOUND: '所选技能不可用，请检查工作区授权或移除该技能。',
        } as Record<string, string>)[run.outcome.error_code] ?? <code>{run.outcome.error_code}</code>}
        {run.outcome.budget_reason && <small title={run.outcome.budget_reason}> {run.outcome.budget_reason.split(';')[0]}</small>}
      </p>}
      {focused && run.status === 'interrupted' && <section className="run-warning">
        <strong>运行已中断</strong>
        {Boolean(run.outcome?.unfinished_tools) && <p>{run.outcome?.unfinished_tools} 项工具结果未确认</p>}
        {Boolean(recovery?.cancelled_approvals) && <p>{recovery?.cancelled_approvals} 项审批已取消</p>}
        {Boolean(recoveryOperations?.length) && <ul aria-label={recovery ? '操作核验结果' : '未确认的操作'}>
          {recoveryOperations?.map(operation => <li key={operation.operation_id}>
            {operation.tool_name} <code>{operation.path ?? operation.argv?.join(' ')}</code>
            {operation.recovery_classification && <> · {recoveryNames[operation.recovery_classification]}</>}
          </li>)}
        </ul>}
      </section>}
      <div className="turn-actions">
        {focused && events && <AcceptanceLink events={events} runId={run.run_id} open={onAcceptance} />}
        {!focused && <button type="button" className="quiet" onClick={onOpen}>查看本轮过程</button>}
        {hasReport && <button type="button" onClick={onReview}>查看改动</button>}
        {hasReport && <button type="button" className="quiet" onClick={onChecks}>查看验证</button>}
      </div>
    </div>
  </article>
}

export function ContextMeter({ events, limit }: { events: RunEvent[]; limit: number | null }) {
  const [open, setOpen] = useState(false)
  const started = events.filter(event => event.type === 'model.started' &&
    event.payload.purpose !== 'ds_search' &&
    event.payload.purpose !== 'google_search' &&
    event.payload.purpose !== 'delegate_exploration').at(-1)
  const completed = events.filter(event =>
    event.type === 'model.completed' && event.payload.request_index === started?.payload.request_index).at(-1)
  const payload = completed?.payload ?? started?.payload
  const used = payload?.input_tokens
  const window = started?.payload.context_window_tokens ?? limit
  const estimated = payload?.input_estimated ?? payload?.estimated ?? true
  const formatted = (n: number) => n.toLocaleString('zh-CN')
  const label = used === undefined ? '等待统计' : (estimated ? '约 ' : '') + formatted(used)
  const ratio = used === undefined || window === null ? 0 : Math.min(100, (used / window) * 100)
  const display = window === null ? '未记录' : label + ' / ' + formatted(window)
  return <span className="context-meter" data-testid="context-usage"
    onMouseEnter={() => setOpen(true)} onMouseLeave={event => {
      if (!event.currentTarget.contains(document.activeElement)) setOpen(false)
    }}>
    <button type="button" className="context-trigger"
      aria-label={'上下文用量 ' + display + (window === null ? '' : ' tokens')}
      onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} onClick={() => setOpen(true)}
      onKeyDown={event => {
        if (event.key === 'Escape' && open) {
          event.stopPropagation()
          setOpen(false)
        }
      }}>
      <span className="context-ring" aria-hidden="true"
        style={{ background: 'conic-gradient(var(--accent) ' + ratio + '%, var(--line) 0)' }} />
    </button>
    {open && <span className="context-tooltip" role="tooltip">
      <span>上下文</span><span>{window === null ? '未记录' : <><b>{label}</b> / {formatted(window)}</>}</span>
    </span>}
  </span>
}
