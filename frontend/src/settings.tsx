import { useEffect, useState } from 'react'
import { api, type Mode, type ModelOption } from './api'
import './settings.css'
import { SystemPanel, HistoryPanel, fieldNames, type HistoryEntry } from './settingsSystem'
import { Advanced, type Resources } from './settingsAdvanced'
import type { Workspace } from './api'
import type { Targets } from './acceptance'

type Fields = Record<string, boolean | number | string>
type Profile = 'existing' | 'standard' | 'enhanced' | 'custom'
export type Preferences = {
  window?: number | null; budget?: Targets; recall?: boolean; reuse_grants?: boolean
  discover_skills?: boolean; chat_skills?: boolean; commands?: string[][] | null
  source?: 'head' | 'local'; untracked?: boolean; delivery?: 'isolated' | 'manual' | 'auto' | 'direct'
  requirement_gate_mode?: 'off' | 'record_only' | 'smart' | 'strict'
  theme?: 'light' | 'dark' | 'system'; density?: 'compact' | 'standard' | 'relaxed'; notify?: boolean
  profile: Profile; overrides: Fields; mode: Mode; history: 'history' | 'fresh'
  auto_title: boolean; auto_scroll: boolean; focus: boolean; collapse: boolean
  model: string | null; efforts: Record<string, string>; native_search: boolean; tavily: boolean
}
type Data = Resources & {
  personal_defaults?: Preferences; project_fields?:string[]
  requirement_gate?: { requested: string; effective: string; source: string; reason?: string | null }
  invalid_models?: string[]; admin?: boolean; history?: HistoryEntry[]
  revision: number; preferences: Preferences; deployment: Fields; builtin: Fields; effective: Fields
  profiles: Record<string, Fields>; bounds: Record<string, [number, number]>
  models: ModelOption[]; default_model: string; vault: boolean; online: boolean
  keys: Record<string, { personal: boolean; shared: boolean; suffix: string | null }>
  probe: { service?: string; status?: string; requested?: number }
  last: { direct_lsp?:Record<string,number>; mode: string; revision: number | null; harness: Fields } | null
}
const labels: Record<string, string> = {
  smart_tool_truncation: '智能截断工具输出', calibrated_context_budget: '校准上下文预算',
  sticky_context_checkpoint: '压缩时保留关键上下文', protect_fresh_tool_output: '保护近期工具输出',
  fresh_tool_rounds: '保护轮数', stream_repetition_detection: '检测流式输出重复',
  max_length_continuations: '截断后续写次数', repeated_failure_soft_threshold: '连续失败提醒阈值',
  repeated_failure_hard_threshold: '连续失败阻断阈值', max_retries: '模型请求重试次数', pipeline_metrics: '流水线指标',
  issue_navigation: '问题定位', navigation_prefilter: '导航预筛选', import_aware_repomap: '依赖感知仓库地图',
  parallel_read_tools: '并行读取', task_plan_tool: '任务计划', subagent_exploration: '子 Agent 探索',
  exploration_max_model_calls: '探索模型调用上限', exploration_max_tool_calls: '探索工具调用上限',
  exploration_timeout_seconds: '探索超时（秒）', exploration_stall_rounds: '探索停滞轮数',
  multi_edit_tools: '批量编辑', multi_file_apply: '跨文件应用', post_edit_syntax_hook: '修改后检查语法',
  post_edit_lsp_diagnostics: '修改后运行 LSP 诊断', include_linter: '包含静态检查', scoped_test_grants: '限定范围的测试授权',
  incremental_sandbox_snapshots: '增量沙箱快照', soft_test_failure_reminder: '测试失败提醒',
  requirement_completion_gate: '需求完成检查', repair_controller: '修复控制器', patch_staging: '补丁暂存',
  task_evidence: '任务证据', budget_guidance: '旧版预算提示（未启用硬预算）',
}
const locked = ['scoped_test_grants', 'budget_guidance']
const modes: Record<Profile, string> = { existing: '沿用部署', standard: '常规模式', enhanced: '增强模式', custom: '自定义' }
const descriptions = { existing: '跟随服务配置', standard: '减少探索与诊断开销', enhanced: '独立探索、诊断与修复反馈', custom: '逐项调整能力和上限' }
const services: Record<string, string> = { deepseek: 'DeepSeek', gemini: 'Google Gemini', tavily: 'Tavily' }
const statuses: Record<string, string> = { pending: '等待 Worker 检查…', ok: '连接正常', auth: '认证失败或权限不足', rate: '请求受限', network: '网络不可达', missing: '未配置密钥', invalid: '密钥无法读取', error: '服务异常', expired: '检查已超时' }
const display = (value: Fields[string] | undefined) => value === undefined ? '—' : typeof value === 'boolean' ? (value ? '开' : '关') : String(value)
const tabs = ['常规', '模型与密钥', 'Agent 能力', '联网搜索', '工作区与 Git', '上下文与预算', '安全与权限', '配置诊断', '外观与通知', '配置历史', '系统与部署']
function Switch({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return <button type="button" role="switch" aria-label={label} aria-checked={checked} className="pref-switch" onClick={() => onChange(!checked)} />
}

export default function SettingsPage({token, repair, projects, onSaved, onReturn, onMenu, onAudit, onSkills}: {
  projects: Workspace[]; onAudit?: () => void; onSkills: () => void
  token: string; repair: boolean; onSaved: () => Promise<void>; onReturn: () => void; onMenu: () => void
}) {
  const [data, setData] = useState<Data>()
  const [pins,setPins]=useState<string[]>([])
  const [draft, setDraft] = useState<Preferences>()
  const [scope, setScope] = useState('')
  const url = scope ? 'settings?workspace=' + encodeURIComponent(scope) : 'settings'
  const [tab, setTab] = useState(0)
  const [query, setQuery] = useState('')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState('')
  const [secret, setSecret] = useState('')
  const [probe, setProbe] = useState<Data['probe']>({})
  function accept(next: Data) {
    setData(next); setPins(next.project_fields??[]); setDraft(next.preferences); setProbe(next.probe)
  }
  useEffect(() => {
    const abort = new AbortController()
    api<Data>(token, url, { signal: abort.signal }).then(accept).catch(err => { if (!abort.signal.aborted) setError(String(err)) })
    return () => abort.abort()
  }, [token, url])
  useEffect(() => {
    if (probe.status !== 'pending') return
    const abort = new AbortController()
    let timer = setTimeout(check, 1500)
    async function check() {
      try {
        const next = await api<Data>(token, 'settings', { signal: abort.signal })
        if (abort.signal.aborted) return
        if (next.probe.status !== 'pending') setProbe(next.probe)
        else if (Date.now() / 1000 - (probe.requested ?? 0) > 65) setProbe({ ...probe, status: 'expired' })
        else timer = setTimeout(check, 1800)
      } catch (err) { if (!abort.signal.aborted) { setProbe({}); setError(String(err)) } }
    }
    return () => { clearTimeout(timer); abort.abort() }
  }, [token, probe])

  async function revoke() {
    if (!scope || !confirm('立即撤销此项目的直接编辑授权？未发布的旧请求将失效，已写入的文件保留。当前草稿将放弃。')) return
    setBusy(true)
    try {
      await api(token,'settings/projects/'+encodeURIComponent(scope)+'/revoke-direct',{method:'POST'})
      setError('')
      setMessage('已撤销直接编辑授权，已落盘的修改保持不变。')
      setScope(''); setData(undefined); setDraft(undefined)
      await onSaved()
    } catch(err) { setError(String(err)) } finally { setBusy(false) }
  }
  if (!data || !draft) return <section className="pref-loading"><button onClick={onReturn}>返回会话</button>{error || '正在读取设置…'}{scope && error && <button disabled={busy} onClick={revoke}>撤销直接编辑授权</button>}</section>
  const change = (value: Partial<Preferences>) => { setDraft({ ...draft, ...value }); setMessage(''); setError('') }
  const defaults=data.personal_defaults
  const projectKeys=defaults ? Object.keys(defaults).filter(k=>!['theme','density','notify','chat_skills','auto_scroll','focus','collapse','overrides'].includes(k)) : []
  const custom=(k:string)=>pins.includes(k) || JSON.stringify(draft[k as keyof Preferences])!==JSON.stringify(defaults?.[k as keyof Preferences])
  const dirty = JSON.stringify(pins)!==JSON.stringify(data.project_fields??[]) || JSON.stringify(draft) !== JSON.stringify(data.preferences)
  const values: Fields = { ...data.deployment, ...data.profiles[draft.profile], ...draft.overrides }
  const visibleKeys = Object.keys(values).filter(key => key !== 'requirement_completion_gate')
  const changes = visibleKeys.filter(key => data.effective[key] !== values[key])
  const matching = visibleKeys.filter(key => (labels[key] + ' SW_WEB_' + key).toLowerCase().includes(query.trim().toLowerCase()))
  const gateLabels: Record<string, string> = { off: '关闭', record_only: '仅记录', smart: '智能提醒', strict: '严格验收' }
  function profile(p: Profile) {
    change({ profile: p, overrides: p === 'custom' ? Object.fromEntries(Object.entries(values).filter(([k]) => !locked.includes(k) && k !== 'requirement_completion_gate')) : {} })
  }
  async function save(service?: string, action?: string, reset = false) {
    if (!data || busy) return
    for (const [k, [min, max]] of Object.entries(data.bounds)) {
      const value = values[k]
      if (typeof value !== 'number' || !Number.isInteger(value) || value < min || value > max) {
        setError(labels[k] + ' 应为 ' + min + ' 至 ' + max + ' 的整数')
        return
      }
    }
    if (values.repeated_failure_soft_threshold > values.repeated_failure_hard_threshold) {
      setError('连续失败阻断阈值不能低于提醒阈值')
      return
    }
    const enablingDirect = !service && !reset && draft?.delivery === 'direct' && data.preferences.delivery !== 'direct'
    if (enablingDirect && !confirm('确认允许直接编辑「' + projects.find(p => p.id === scope)?.label + '」？新建修改任务将立即更改原目录，可能修改未提交文件。请先备份，避免与 IDE 并发编辑。')) return
    if (!service && !reset && draft?.delivery === 'auto' && data.preferences.delivery !== 'auto' && !confirm('确认启用验证后自动写回？')) return
    if (reset && !confirm('清除此项目的所有覆盖，恢复跟随个人设置？')) return
    if (action === 'remove' && !confirm('移除个人密钥？后续任务将使用部署密钥（如有）。使用旧密钥的排队任务需重新提交。')) return
    setBusy(true); setError(''); setMessage('')
    try {
      const next = await api<Data>(token, service ? 'settings/keys/' + service : url, {
        method: service ? 'POST' : 'PUT', body: JSON.stringify({ revision: data.revision,
          ...(service ? { action, secret: action === 'replace' ? secret : undefined } : { preferences: draft, reset, ...(scope ? {pins} : {}), ...(enablingDirect ? {confirm_direct:true} : {}) }) }),
      })
      accept(next)
      setSecret(''); setEditing('')
      if (action !== 'test') {
        setMessage('已保存至 v' + next.revision + '，下次提交生效')
        await onSaved()
      }
    } catch (err) { setError(String(err)) } finally { setBusy(false) }
  }
  function toggle(key: 'auto_title'|'focus'|'auto_scroll'|'collapse'|'native_search'|'tavily', title: string, hint?: string) {
    if (!draft) return null
    return <div className="pref-row"><div>{title}{hint && <small>{hint}</small>}</div>
      <Switch label={title} checked={draft[key]} onChange={v => change({ [key]: v })} /></div>
  }
  function keyRow(service: string) {
    if (!data) return null
    if (scope) return <p key={service}>{services[service]} 密钥统一在「个人默认」中管理。</p>
    const key = data.keys[service]
    return <div className="pref-key" key={service}>
      <div className="pref-row"><div><b>{services[service]}</b>
        <small>{key.personal ? '个人密钥 · •••• ' + key.suffix : key.shared ? '使用部署密钥' : '尚未配置'}
          {probe.service === service && ' · ' + statuses[probe.status ?? '']}</small></div>
        <div className="pref-actions">
          <button disabled={dirty || !data.online || !(key.shared || key.personal) || probe.status === 'pending' || !!editing} onClick={() => save(service, 'test')}>测试连接</button>
          <button disabled={dirty || !data.vault} onClick={() => { setEditing(service); setSecret('') }}>{key.personal ? '替换' : '配置密钥'}</button>
          {key.personal && <button disabled={dirty || !!editing} onClick={() => save(service, 'remove')}>移除</button>}
        </div></div>
      {editing === service && <div className="pref-editor">
        <input aria-label={services[service] + ' API Key'} type="password" autoComplete="new-password" value={secret} placeholder="粘贴 API Key" onChange={e => setSecret(e.target.value)} />
        <button onClick={() => { setEditing(''); setSecret('') }}>取消</button>
        <button className="primary" disabled={dirty || !secret.trim()} onClick={() => save(service,'replace')}>保存密钥</button>
      </div>}
    </div>
  }
  return <section className="pref-page" aria-label="工作台设置">
    <header className="topbar"><button className="pref-menu" onClick={onMenu}>菜单</button>
      <h1>设置</h1><span className="pref-revision">个人配置 · v{data.revision}</span>
      <select aria-label="配置范围" title="配置范围" value={scope} disabled={busy} onChange={e => {
        if ((dirty || secret) && !confirm('切换配置范围会放弃未保存的修改，继续吗？')) return
        setSecret(''); setEditing(''); setMessage(''); setError(''); setData(undefined); setScope(e.target.value)
      }}>
        <option value="">个人默认</option>
        {projects.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}
      </select>
      <button className="quiet" onClick={onReturn}>返回会话 →</button></header>
    <div className="pref-layout">
      <nav aria-label="设置分类">{tabs.map((name, i) => i === 10 && !data.admin ? null : <button key={name} aria-current={i === tab ? 'page' : undefined}
        onClick={() => { setTab(i); setQuery(''); setSecret(''); setEditing('') }}>{name}</button>)}</nav>
      <div className="pref-scroll" key={tab}><fieldset disabled={busy}>
        <h2>{tabs[tab]}</h2>
        {scope && <div className="pref-scope"><div><b>{projects.find(p => p.id === scope)?.label}</b> · {data.overridden ? '已设置项目覆盖' : '跟随个人默认'}
          <small>可按项恢复继承，历史恢复可固定当时的值。密钥和界面偏好由账户共享。</small></div>
          {data.preferences.delivery === 'direct' && <button onClick={revoke}>撤销直接编辑授权</button>}
          {data.overridden && <button onClick={() => save(undefined, undefined, true)}>恢复继承</button>}</div>}
        {scope && defaults && <details className="pref-diff"><summary>查看配置来源与单项继承</summary>
          {projectKeys.map(k=><div className="pref-row" key={k}>{fieldNames[k]??k}
            {custom(k)?<span>项目自定义　<button onClick={()=>{
              const keys=k==='profile'?['profile','overrides']:[k]
              setPins(pins.filter(name=>!keys.includes(name)))
              change(Object.fromEntries(keys.map(name=>[name,defaults[name as keyof Preferences]])))
            }}>恢复继承</button></span>:<span>继承个人设置</span>}</div>)}
        </details>}
        {!!data.invalid_models?.length && <div className="pref-diff">已失效的模型或档位 · {data.invalid_models.join('、')}。请清理旧选项并重新选择后保存。
          <button onClick={() => change({
            model: draft.model && data.invalid_models?.includes(draft.model) ? null : draft.model,
            efforts:Object.fromEntries(Object.entries(draft.efforts).filter(([k]) => !data.invalid_models?.includes(k))),
          })}>清理失效选项</button></div>}
        {tab >= 4 && tab <= 6 && <Advanced tab={tab} prefs={draft} data={data} change={change} project={scope}
          onAudit={onAudit} onSkills={onSkills} fields={values} setField={(k,v) => change({profile: 'custom', overrides: {
            ...Object.fromEntries(Object.entries(values).filter(([name]) => !locked.includes(name))), [k]: v,
          }})} />}
        {tab === 8 && (scope ? <p>外观与通知跟随账户，请在顶部切换至个人默认。</p> : <>
          <p>保存后立即应用。系统主题会随设备切换。</p>
          <h3>外观</h3>
          <label className="pref-row">颜色主题<select value={draft.theme ?? 'light'} onChange={e => change({theme:e.target.value as Preferences['theme']})}>
            <option value="light">浅色</option><option value="dark">深色</option><option value="system">跟随系统</option>
          </select></label>
          <label className="pref-row">界面密度<select value={draft.density ?? 'standard'} onChange={e => change({density:e.target.value as Preferences['density']})}>
            <option value="compact">紧凑</option><option value="standard">标准</option><option value="relaxed">宽松</option>
          </select></label>
          <h3>桌面通知</h3>
          <div className="pref-row"><div>当前任务结束时通知<small>仅在此页面位于后台时通知，不包含会话内容。每台设备都需要浏览器授权。</small></div>
            <Switch label="任务结束通知" checked={!!draft.notify} onChange={async notify => {
              if (notify && (!('Notification' in window) || await Notification.requestPermission().catch(() => 'denied') !== 'granted')) {
                setError('此浏览器暂未允许通知，请先检查网站权限。'); return
              }
              change({notify})
            }}/></div>
        </>)}
        {tab === 9 && <HistoryPanel entries={data.history ?? []} labels={labels} current={draft} pins={pins} restore={(before, restoredPins) => {
          if (dirty && !confirm('放弃当前草稿并载入历史设置？')) return
          setPins(restoredPins)
          setDraft(scope ? {...before, theme:draft.theme,density:draft.density,notify:draft.notify,focus:draft.focus,auto_scroll:draft.auto_scroll,collapse:draft.collapse,chat_skills:draft.chat_skills} : before)
          setError(''); setMessage('已载入历史设置，检查并保存后才会生效')
        }} />}
        {tab === 10 && data.admin && <SystemPanel token={token} deployment={data.deployment} labels={labels} />}
        {tab === 0 && <>
          <p>偏好跟随当前工作台账户。已提交的任务继续使用提交时的配置。</p>
          <h3>新任务默认值</h3>
          <label className="pref-row">项目运行模式<select disabled={!repair} value={repair ? draft.mode : 'read-only'} onChange={e => change({mode: e.target.value as Mode})}>
            <option value="auto">自动</option><option value="read-only">只读</option><option value="repair">修改</option></select></label>
          <label className="pref-row">追问时的上下文<select value={draft.history} onChange={e => change({ history: e.target.value as Preferences['history'] })}>
            <option value="history">续接历史</option><option value="fresh">仅本轮忽略</option></select></label>
          {toggle('auto_title','完成后自动更新会话名称')}
          {!scope && <><h3>会话体验</h3>
          {toggle('collapse','自动折叠已结束的执行过程')}
          {toggle('auto_scroll','跟随新消息滚动','手动向上翻阅时暂停跟随')}
          {toggle('focus','新建会话时聚焦输入框')}</>}
        </>}
        {(tab === 1 || tab === 3) && <>
          <p>{data.vault ? '个人密钥加密保存，优先于部署密钥。替换后，依赖旧密钥的排队任务需要重新提交。' : '此部署暂未开放个人密钥写入。'}
            连接测试仅检查服务访问权限，不运行对话。</p>
          {dirty && <p>请先保存或放弃偏好更改，再操作密钥。</p>}
          {tab === 1 ? <>
            <h3>模型服务</h3>{keyRow('deepseek')}{keyRow('gemini')}
            <h3>新会话默认模型</h3>
            <label className="pref-row">模型<select value={draft.model ?? ''} onChange={e => change({model: e.target.value || null})}>
              <option value="">跟随部署 · {data.default_model}</option>
              {data.models.map(m => <option key={m.id} value={m.id} disabled={!m.available}>{m.label}{!m.available && '（不可用）'}</option>)}
            </select></label>
            {data.models.filter(m => m.thinking_options.length > 0).map(m => <label className="pref-row" key={m.id}>{m.label} 思考档位
              <select value={draft.efforts[m.id] ?? ''} onChange={e => {
                const efforts = {...draft.efforts}
                if (e.target.value) efforts[m.id] = e.target.value
                else delete efforts[m.id]
                change({ efforts })
              }}><option value="">跟随部署 · {m.default_thinking}</option>
                {m.thinking_options.map(opt => <option key={opt.id} value={opt.id}>{opt.label}</option>)}</select></label>)}
          </> : <>
            <h3>搜索工具</h3>
            {toggle('native_search','厂商原生搜索','仅向支持原生联网的模型提供。')}
            {toggle('tavily','Tavily 搜索','密钥可用时独立提供，可与原生搜索同时启用。')}
            <h3>第三方服务</h3>{keyRow('tavily')}
          </>}
        </>}
        {tab === 2 && <>
          <p>选择模式后可先预览差异。项目工具仍受运行模式和沙箱权限约束。</p>
          <div className="pref-cards">{(Object.keys(modes) as Profile[]).map(p =>
            <button key={p} aria-pressed={draft.profile === p} onClick={() => { if (draft.profile !== p) profile(p) }}>
              <b>{modes[p]}</b><small>{descriptions[p]}</small>
            </button>)}</div>
          {changes.length > 0 && <div className="pref-diff"><b>保存后将调整 {changes.length} 项能力</b>
            {changes.map(k => <div key={k}>{labels[k]}　{display(data.effective[k])} → {display(values[k])}</div>)}</div>}
          <h3>需求完成检查模式</h3>
          <label className="pref-row"><div>检查策略<small>单一控制入口。智能提醒仅在存在高置信度真实遗漏时追加检查，避免纯阅读/分析任务被无意义打断。</small></div>
            <select aria-label="需求完成检查模式" disabled={data.deployment.requirement_completion_gate === false}
              value={data.deployment.requirement_completion_gate === false ? 'off' : (draft.requirement_gate_mode ?? 'smart')}
              onChange={e => change({ requirement_gate_mode: e.target.value as Preferences['requirement_gate_mode'] })}>
              <option value="off">关闭（不触发检查）</option>
              <option value="record_only">仅记录（生成验收证据，不追加调用）</option>
              <option value="smart">智能提醒（默认，仅高置信度缺口追加）</option>
              <option value="strict">严格验收（任何缺口均追加提醒）</option>
            </select></label>
          {data.deployment.requirement_completion_gate === false && <p className="muted">当前部署已通过环境变量禁用了主动需求检查，生效模式固定为「关闭」。</p>}
          <h3>能力明细</h3>
          <p>修改任一项将切换到自定义模式。授权和预算策略由部署管理。</p>
        </>}
        {tab === 7 && <>
          <p>左起为代码默认、服务环境、当前已保存设置，以及最近一次实际运行。项目、只读和普通对话启用的能力不同。</p>
          <div className="pref-diff">当前使用 {modes[data.preferences.profile]} · v{data.revision}
            {data.requirement_gate && <div>需求完成检查 · 希望使用 {gateLabels[data.requirement_gate.requested] ?? data.requirement_gate.requested} · 实际生效 {gateLabels[data.requirement_gate.effective] ?? data.requirement_gate.effective}{data.requirement_gate.reason === 'deployment_disabled' ? '（部署已禁用）' : data.requirement_gate.source === 'migrated_legacy_false' ? '（沿用旧版关闭设置）' : ''}</div>}
            {data.last?.direct_lsp && <p>最近直接编辑 · Worker 诊断完成 {data.last.direct_lsp.completed} 个文件 · 未启用 {data.last.direct_lsp.disabled} · 超时 {data.last.direct_lsp.timeout} · 已过期 {data.last.direct_lsp.stale} · 耗时 {data.last.direct_lsp.elapsed_ms} ms</p>}
            <div>{data.last ? '最近运行 · ' + data.last.mode + ' · ' + (data.last.revision == null ? '旧版收据' : 'v' + data.last.revision) : '还没有可供对比的运行收据'}</div>
          </div>
          <p>端口、挂载、沙箱、部署密钥和环境变量变更需要重建对应容器。个人设置无需重启。</p>
        </>}
        {(tab === 2 || tab === 7) && <>
          <input type="search" aria-label="筛选配置" placeholder="按名称或 SW_WEB_ 变量筛选" value={query} onChange={e => setQuery(e.target.value)} />
          {tab === 7 && <div className="pref-matrix"><span>配置项</span><span>默认</span><span>部署</span><span>保存</span><span>运行</span></div>}
          {!matching.length && <p>未找到匹配项</p>}
          {matching.map(k => {
            const label = labels[k] ?? k
            const v = values[k]
            const title = <div>{label}<small>SW_WEB_{k.toUpperCase()}</small></div>
            if (tab === 7) return <div className="pref-matrix" key={k}>{title}
              {[data.builtin, data.deployment, data.effective, data.last?.harness].map((source,i,arr) =>
                <span key={i} className={i && source && source[k] !== arr[i-1]?.[k] ? 'pref-delta' : ''}>{display(source?.[k])}</span>)}
            </div>
            const update = (val: Fields[string]) => change({profile: 'custom', overrides: {
              ...Object.fromEntries(Object.entries(values).filter(([name]) => !locked.includes(name))), [k]: val,
            }})
            return <div className="pref-row" key={k}>{title}
              {locked.includes(k) ? <span className="muted">由部署管理 · {display(v)}</span>
                : typeof v === 'boolean' ? <Switch label={label} checked={v} onChange={update} />
                : typeof v === 'number' ? <input type="number" aria-label={label} value={Number.isNaN(v) ? '' : v}
                  min={data.bounds[k][0]} max={data.bounds[k][1]} onChange={e => update(e.target.valueAsNumber)} />
                : <select aria-label={label} value={v} onChange={e => update(e.target.value)}>
                  <option value="off">关闭</option><option value="feedback">反馈</option><option value="enforce">强制</option></select>}
            </div>
          })}
        </>}
      </fieldset></div>
    </div>
    <footer><span role={error ? 'alert' : 'status'}>{error || message || (dirty ? '有未保存的更改' : '已与服务同步')}</span>
      <button disabled={busy || !dirty} onClick={() => { setDraft(data.preferences); setPins(data.project_fields??[]); setError(''); setMessage('') }}>放弃更改</button>
      <button className="primary" disabled={busy || !dirty || !!editing} onClick={() => save()}>{busy ? '处理中…' : '保存设置'}</button></footer>
  </section>
}
