import { useState } from 'react'
import { api, type Delivery, type RunEvent } from './api'
import './acceptance.css'

type Check = {
  operation_id: string; tool: string; state: string; observed: string; categories: string[]
  event_seq?: number; test_count?: number; exit_code?: number; zero_tests: boolean
}
type Item = {
  id: string; source_index: number; label: string; categories: string[]; status: string
  reason_codes: string[]; operations: string[]; omitted_operations: number
}
type Acceptance = {
  run_id: string; verification: string; total: number; counts: Record<string, number>
  pending?: number; coverage_incomplete: boolean; candidate_id?: string; items: Item[]; checks: Check[]
  proof?: {covered_checks?: number; required_checks?: number; reason?: string}
  omitted: number; checks_omitted: number; gap_codes: string[]
}
function latest<T>(events: RunEvent[], runId: string, kind: string): T | undefined {
  let found: RunEvent | undefined
  for (const e of events) {
    if (e.run_id === runId && e.type === kind && (!found || e.seq > found.seq)) found = e
  }
  return found?.payload as T | undefined
}
function acceptance(events: RunEvent[], runId: string) {
  const data = latest<Acceptance>(events, runId, 'acceptance.finalized')
  return data?.run_id === runId ? data : undefined
}
const states: Record<string, string> = {
  passed: '通过', failed: '失败', timed_out: '超时', cancelled: '已取消', skipped: '已跳过',
  stale: '已过期', not_run: '未运行', not_executed: '未执行', unconfirmed: '未确认',
  verified: '有证据', unverified: '待验证', violated: '违反约束', unknown: '需人工确认',
  superseded: '已替代', not_applicable: '不适用', partial: '部分覆盖',
}
const state = (value: string) => states[value] ?? value
const reasons: Record<string,string> = {
  REQUIREMENT_COVERAGE_INCOMPLETE: '部分要求未纳入自动核对',
  STALE_VERIFICATION: '最后修改后尚未复验',
  UNRESOLVED_CHECK_FAILURE: '仍有失败或中止的检查',
  UNSUPPORTED_PASS_CLAIM: '通过声明缺少匹配证据',
  NEGATIVE_CONSTRAINT_VIOLATION: '修改超出用户指定范围',
  FORBIDDEN_VERIFICATION_EXECUTED: '执行了用户禁止的检查',
  MISSING_VERIFICATION_EVIDENCE: '没有找到有效检查',
  UNVERIFIED_DELIVERABLE_PATH: '无法确认交付文件存在',
}
const explain = (codes: string[]) => codes.map(code => reasons[code] ?? code).join(' · ')
function verificationLabel(data: Acceptance) {
  if (data.verification === 'passed') return '已执行的验证通过'
  if (data.verification === 'failed') return '验证失败'
  if (data.verification === 'unconfirmed') {
    if (data.gap_codes?.includes('UNRESOLVED_CHECK_FAILURE')) return '仍有检查失败'
    if (data.checks?.some(c => c.state === 'passed')) return '部分检查通过 · 完整验证待确认'
    if (data.checks?.some(c => c.state === 'stale')) return '验证已过期'
  }
  return '验证' + state(data.verification)
}
function summary(data: Acceptance) {
  const verified = data.counts.verified ?? 0
  const pending = data.pending ?? data.total - verified
  return verificationLabel(data) + ' · 有证据 ' + verified + '/' + data.total
    + (pending ? ' · 待复核 ' + pending : '')
    + (data.coverage_incomplete ? ' · 覆盖不完整' : '')
}

export function AcceptanceLink({ events, runId, open }: {events: RunEvent[]; runId: string; open: () => void}) {
  const data = acceptance(events, runId)
  return data ? <button type="button" className="quiet" onClick={open}>验收 · {summary(data)}</button> : null
}

export function AcceptanceView({ events, runId, delivery, running, draft, locate, changes }: {
  events: RunEvent[]; runId: string; delivery: Delivery | null; running: boolean
  draft?: (body: string) => void; locate: (operation: string) => void; changes: () => void
}) {
  const data = acceptance(events, runId)
  const preview = latest<{gap_count: number}>(events, runId, 'requirement_gate.evaluated')
  if (!data) return <section><h2>任务验收</h2>
    <p>{running ? '进行中，任务结束后核对最终版本。' : '本轮未采集终态验收。'}</p>
    {running && preview && <p>最近一次预检发现 {preview.gap_count} 个缺口</p>}
    {running && <p>已记录 {events.filter(e => e.run_id === runId && e.type === 'tool.completed').length} 次工具结果</p>}
  </section>
  const gaps = data.items.filter(item => ['unverified','unknown','violated'].includes(item.status))
  const followUp = '请核对上一轮尚未确认的要求和证据，遵守已有范围与验证限制。' +
    gaps.slice(0, 8).map(i => i.id + ' ' + i.label + ' ' + i.categories.join('/')).join('、') +
    '。验证状态为' + state(data.verification) + '。请说明已解决和仍待确认的部分。'
  function evidence(id: string) {
    const check = data?.checks.find(c => c.operation_id === id)
    const source = delivery?.checks.find(c => c.operation_id === id)
    if (!check) return <span key={id}>证据不可用</span>
    const text = [check.tool, check.categories.join('/'), state(check.state),
      check.zero_tests ? '零测试' : check.test_count != null ? check.test_count + ' 项测试' : '',
      check.exit_code != null ? '退出码 ' + check.exit_code : '',
      check.state === 'stale' ? '版本已变化，原始结果' + state(check.observed) : '',
      check.event_seq ? '#' + check.event_seq : ''].filter(Boolean).join(' · ')
    return source ? <button type="button" key={id} onClick={() => locate(id)}>{text} ↗</button>
      : <p key={id}>{text} · 命令详情不可用</p>
  }
  return <section className="acceptance">
    <h2>任务验收</h2><strong>{summary(data)}</strong>
    {data.candidate_id && <p>交付快照 <code title={data.candidate_id}>{data.candidate_id.slice(0,12)}</code></p>}
    {!!data.proof?.required_checks && <p>正式检查 {data.proof.covered_checks}/{data.proof.required_checks} · {data.proof.reason}</p>}
    {data.proof?.reason === 'supplemental_only' && <p>已记录辅助检查，尚未覆盖要求的正式验证命令。</p>}
    {delivery?.verification_summary?.has_unresolved_failure && <p className="notice">仍有未解决的辅助检查失败，自动追问已暂停。</p>}
    <p className="muted">检查仅覆盖实际执行范围。文件存在和计划完成均不能证明功能正确。</p>
    {data.items.map(item => <details key={item.id} open={item.status !== 'verified'}>
      <summary>{item.id} · {item.label} {item.categories.join('/')} · {state(item.status)}</summary>
      <small>{item.source_index ? '追加指令 ' + item.source_index : '初始任务'} {explain(item.reason_codes)}</small>
      {item.operations.map(evidence)}
      {!!item.omitted_operations && <p>另有 {item.omitted_operations} 条证据未展示</p>}
    </details>)}
    {!!data.omitted && <p>另有 {data.omitted} 项要求未展示</p>}
    {!!data.checks.length && <details><summary>本轮检查范围</summary>{data.checks.map(c => evidence(c.operation_id))}</details>}
    {!!data.checks_omitted && <p>另有 {data.checks_omitted} 条检查未展示</p>}
    {!!data.gap_codes.length && <p>需求复核 · {explain(data.gap_codes)}</p>}
    {delivery && <button type="button" onClick={changes}>查看对应改动</button>}
    {draft && (delivery?.verification_summary?.has_unresolved_failure || !!gaps.length || data.coverage_incomplete || data.gap_codes.length > 0 ||
      !['passed','not_run'].includes(data.verification)) &&
      <button type="button" onClick={() => draft(followUp)}>继续处理缺口</button>}
  </section>
}

const fields = {minutes: '主动分钟', input_tokens: '输入 Token', output_tokens: '输出 Token', usd: '估算美元'}
export type Targets = Partial<Record<keyof typeof fields, number>>
type Settings = {revision: number; targets: Targets}
export type Progress = Settings & {
  active_seconds: number; approval_seconds: number; input_tokens: number; output_tokens: number
  estimated_usd: number | null; rate_version?: string; resource: keyof typeof fields; percent: number
  level: number; estimated: boolean; incomplete: boolean; elapsed_seconds: number
}
export function UsageLine({ value }: {value: Progress}) {
  const targets = Object.entries(value.targets).map(([key,amount]) => fields[key as keyof Targets] + ' ' + amount)
  return <p>{targets.length > 0 && <>目标 · {targets.join(' / ')}<br /></>}主动 {Math.round(value.active_seconds)} 秒 · 等待审批 {Math.round(value.approval_seconds)} 秒
    · 经过 {Math.round(value.elapsed_seconds)} 秒 · 输入 / 输出 {value.input_tokens} / {value.output_tokens}
    {value.incomplete ? '（用量不完整）' : value.estimated ? '（含估算）' : ''}
    {' · '}{value.estimated_usd == null ? '费用未知' : '约 $' + value.estimated_usd + ' · ' + value.rate_version}</p>
}
export function BudgetEditor({ events, runId, token, live, value, change }: {
  events: RunEvent[]; runId: string; token: string; live: boolean; value: Targets; change: (v: Targets) => void
}) {
  const progress = live ? latest<Progress>(events, runId, 'budget.progress') : undefined
  const remote = live ? latest<Settings>(events, runId, 'budget.updated') : undefined
  const [saved, setSaved] = useState<Settings>({revision: 0, targets: {}})
  const current = remote && remote.revision > saved.revision ? remote : saved
  const [edit,setEdit] = useState<Settings>()
  const [message,setMessage] = useState('')
  const [busy,setBusy] = useState(false)
  const targets = live ? (edit ?? current).targets : value
  const update = (next: Targets) => {
    setMessage('')
    if (live) setEdit({revision: (edit ?? current).revision, targets: next})
    else change(next)
  }
  async function save() {
    setBusy(true)
    try {
      const result = await api<Settings>(token, 'runs/' + runId + '/budget', {
        method: 'PUT', body: JSON.stringify(edit),
      })
      setSaved(result)
      setEdit(undefined)
      setMessage('已更新，下次请求前生效')
    } catch (err) { setMessage(String(err)) }
    finally { setBusy(false) }
  }
  return <details className="soft-budget">
    <summary>软预算{Object.keys(targets).length ? ' · ' + Object.entries(targets).map(([k,v]) =>
      fields[k as keyof Targets] + ' ' + v).join(' / ') : ' · 未设置'}
      {progress && !progress.resource && <> · 已用 {Math.round(progress.active_seconds)} 秒 · 输入 / 输出 {progress.input_tokens} / {progress.output_tokens}</>}
      {progress && progress.revision === current.revision && progress.resource &&
        <strong> · {fields[progress.resource]} {progress.percent}%{progress.level >= 100 ? ' 已达目标' : ''}</strong>}
    </summary>
    {progress && <UsageLine value={progress} />}
    <p>仅提醒，不会自动停止。费用缺少价格或用量时不参与判断。</p>
    <fieldset disabled={busy}>
      <legend className="sr-only">设置单任务目标</legend>
      <div>{[15,30,60,120].map(n => <button key={n} type="button" onClick={() => update({...targets, minutes:n})}>{n} 分钟</button>)}</div>
      {Object.entries(fields).map(([name,label]) => {
        const key = name as keyof Targets
        return <label key={name}>{label}<input type="number" min={key==='usd' ? 0.000001 : 1}
          step={key==='usd' ? 'any' : 1} max={key==='minutes' ? 10080 : key==='usd' ? 100000 : 1e10}
          value={targets[key] ?? ''} onKeyDown={e => { if(e.key==='Enter') e.preventDefault() }}
          onChange={e => {
            const next = {...targets}
            if (e.target.value) next[key]=Number(e.target.value)
            else delete next[key]
            update(next)
          }} /></label>
      })}
      <div><button type="button" onClick={() => update({})}>清除目标</button>
        {live && <button type="button" disabled={!edit} onClick={() => void save()}>更新预算</button>}
        {live && edit && <button type="button" onClick={() => {setEdit(undefined);setMessage('')}}>放弃编辑</button>}
      </div>
    </fieldset>
    <span role="status">{message}</span>
  </details>
}
