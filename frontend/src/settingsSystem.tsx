import { useEffect, useState } from 'react'
import { api } from './api'
import type { Preferences } from './settings'

type Labels = Record<string, string>
type Fields = Record<string, string | number | boolean>
export type HistoryEntry = {
  revision: number; time: number; before?: Preferences; changes?: Partial<Preferences>
  reset?: boolean; service?: string; action?: string
}
const fieldNames: Labels = {
  profile:'能力预设', overrides:'自定义能力', model:'默认模型', efforts:'思考档位', mode:'运行模式', history:'历史上下文',
  auto_title:'自动命名', auto_scroll:'跟随滚动', focus:'自动聚焦', collapse:'折叠过程', window:'上下文窗口', budget:'任务预算',
  recall:'历史召回', reuse_grants:'验证授权复用', discover_skills:'发现技能', chat_skills:'对话技能', commands:'验证命令',
  source:'工作区起点', delivery:'工作区策略', untracked:'包含未跟踪文件', theme:'主题', density:'密度', notify:'桌面通知',
  native_search:'原生搜索', tavily:'Tavily',
}
function show(value: unknown) {
  if (typeof value === 'boolean') return value ? '开' : '关'
  if (value == null) return '默认'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
export function HistoryPanel({ entries, restore, labels }: {
  entries: HistoryEntry[]; restore: (p: Preferences) => void; labels: Labels
}) {
  return <>
    <p>账户保留最近 30 次设置变更，本页仅显示当前范围。恢复会把变更前的设置载入草稿，保存时重新校验。密钥仅记录操作。</p>
    {!entries.length && <div className="pref-diff">当前范围暂无变更记录</div>}
    {entries.map(({revision,time,before,changes,service,action,reset}) =>
      <article key={revision}>
        <h3>v{revision}　{new Date(time*1000).toLocaleString()} {reset && ' · 恢复继承'}</h3>
        {service && <p>{service} · {action === 'replace' ? '设置密钥' : '移除密钥'}</p>}
        {before && <>
          {Object.entries(changes ?? {}).map(([key,value]) =>
            <p key={key}>{fieldNames[key] ?? labels[key] ?? key}　{show(before[key as keyof Preferences])} → {show(value)}</p>)}
          <button onClick={() => restore(before)}>载入此次变更前的设置</button>
        </>}
      </article>)}
  </>
}

type Pulse = { fresh:boolean; at:number; direct:boolean; slots?:number; executor?:boolean; revision?:string; harness?:Fields }
type System = {
  port:number; pg_port:number; version:string; revision:string; postgres:string; web_revision:number
  direct:boolean; web_health:{ worker?:Pulse; writer?:Pulse }; running:number; queued:number; pending:number
  storage:{ workspaces:number; snapshots:number; artifacts:number; partial:boolean }; database_bytes:number
  archived:{id:string; title:string; rounds:number; direct_edit:boolean}[]
}
const bytes = (n:number) => (n / 1048576).toLocaleString(undefined,{maximumFractionDigits:1}) + ' MiB'

export function SystemPanel({token, deployment, labels}: {token:string; deployment:Fields; labels:Labels}) {
  const [data,setData] = useState<System>()
  const [error,setError] = useState('')
  const [busy,setBusy] = useState(false)
  const [page,setPage] = useState(0)
  const [ports,setPorts] = useState([0,0,0])
  const [preview,setPreview] = useState('')
  const [filter,setFilter] = useState(true)
  async function refresh(signal?:AbortSignal) {
    setBusy(true); setError(''); setPreview('')
    try {
      const next = await api<System>(token,'settings/system',{signal})
      if (!signal?.aborted) { setData(next); setPorts([next.port,next.pg_port,next.web_health.worker?.slots ?? 0]) }
    } catch(e) { if (!signal?.aborted) setError(String(e)) }
    finally { if (!signal?.aborted) setBusy(false) }
  }
  useEffect(() => {
    const abort = new AbortController()
    void refresh(abort.signal)
    return () => abort.abort()
  },[token])
  const {worker,writer} = data?.web_health ?? {}
  const status = (pulse?:Pulse) => !pulse ? '尚未上报' : pulse.fresh ? '在线' : '心跳过期'
  const archive = data?.archived.find(item => item.id === preview)
  const valid = ports.every((n,i) => Number.isInteger(n) && n >= 1 && n <= (i===2 ? 8 : 65535)) && ports[0] !== ports[1]
  const snippet = ['SW_WORKBENCH_PORT','SW_PG_PORT','SW_G5_EXECUTOR_SLOTS'].map((name,i) => name+'='+ports[i]).join('\n')
  async function remove() {
    if (!archive || !confirm('永久删除归档会话「'+(archive.title || archive.id)+'」及其工作台文件？此操作不可撤销。')) return
    setBusy(true)
    try {
      await api(token,'threads/'+archive.id+'?archived_only=true',{method:'DELETE'})
      await refresh()
    } catch(e) { setError(String(e)); setBusy(false) }
  }
  const diagnostics = worker?.fresh ? worker.harness : undefined
  const mismatch = Object.keys(deployment).filter(k => deployment[k] !== diagnostics?.[k])
  return <>
    <div className="pref-actions sys-tabs">{['服务状态','部署诊断','存储管理','部署参数'].map((item,i) =>
      <button key={item} aria-pressed={page===i} onClick={() => setPage(i)}>{item}</button>)}
      <button disabled={busy} onClick={() => refresh()}>{busy ? '读取中…' : '刷新状态'}</button></div>
    {error && <p role="alert">{error}</p>}
    {data && page===0 && <>
      <p>本机端口来自当前 Compose 映射配置。服务状态按最近 45 秒内的心跳判断。</p>
      <div className="pref-row">Web API <span>在线 · 127.0.0.1:{data.port}</span></div>
      <div className="pref-row">PostgreSQL <span>{data.postgres} · 127.0.0.1:{data.pg_port}</span></div>
      <div className="pref-row">Worker <span>{status(worker)} · {worker?.slots ?? '—'} 个并发槽</span></div>
      <div className="pref-row">Executor <span>{!worker?.fresh ? '未知' : worker.executor ? '探测通过' : '探测失败'}</span></div>
      <div className="pref-row">Writer <span>{status(writer)} · {writer?.fresh && worker?.fresh && worker.direct && writer.direct && data.direct ? '允许按项目启用直接编辑' : '直接编辑未就绪'}</span></div>
      <div className="pref-diff">运行中 {data.running}　排队 {data.queued}　等待审批 {data.pending}</div>
      <h3>关于 StellarWeaver</h3>
      <p>{data.version} · 配置 v{data.web_revision} · API {data.revision || '未记录版本'} · Worker {worker?.revision || '未记录版本'}</p>
      <a href="https://github.com/lyx0902/StellarWeaver" target="_blank" rel="noreferrer">项目主页与使用文档 ↗</a>
    </>}
    {data && page===1 && (!diagnostics ? <p>等待 Worker 上报实际配置。</p> : <>
      <p>对比 API 与 Worker 加载的部署默认值。个人和项目覆盖后的实际效果请在「配置诊断」中查看。</p>
      <label className="pref-row">仅显示差异（{mismatch.length}）<input type="checkbox" checked={filter} onChange={e=>setFilter(e.target.checked)}/></label>
      {(filter ? mismatch : Object.keys(deployment)).map(k => <div className="pref-row" key={k}>
        <div>{labels[k] ?? k}<small>{k}</small></div><span>API {show(deployment[k])} · Worker {show(diagnostics[k])}</span>
      </div>)}
    </>)}
    {data && page===2 && <>
      <p>数据库为整库容量，其余仅统计当前租户状态卷的逻辑大小，独立恢复卷不计入。{data.storage.partial && '部分文件未计入。'}</p>
      <div className="pref-row">PostgreSQL <span>{bytes(data.database_bytes)}</span></div>
      <div className="pref-row">工作区 <span>{bytes(data.storage.workspaces)}</span></div>
      <div className="pref-row">历史快照 <span>{bytes(data.storage.snapshots)}</span></div>
      <div className="pref-row">其他运行文件 <span>{bytes(data.storage.artifacts)}</span></div>
      <h3>归档会话清理</h3>
      <p>仅列出最早归档的 100 个可选会话。{!data.archived.length && '暂无可清理项。'}</p>
      {data.archived.map(item => <div key={item.id} className="pref-row">
        <div>{item.title || item.id}<small>{item.rounds} 轮 · {item.direct_edit ? '直接编辑' : '工作台会话'}</small></div>
        <button onClick={() => setPreview(item.id)}>预览清理</button>
      </div>)}
      {archive && <div className="pref-diff">删除「{archive.title || archive.id}」后将无法续接、分叉、复验或撤销。工作台会清理关联文件，保留审计和用量，原项目与恢复卷不受影响。
        <div className="pref-actions"><button onClick={() => setPreview('')}>取消</button><button disabled={busy} onClick={remove}>删除此会话</button></div>
      </div>}
    </>}
    {data && page===3 && <>
      <p>仅生成非敏感参数。合并到 workbench.compose.env 后重建相应服务生效，保存个人设置不会更改部署。</p>
      {['工作台端口','数据库端口','执行并发数'].map((name,i) => <label key={name} className="pref-row">{name}
        <input type="number" min={1} max={i===2 ? 8 : 65535} value={ports[i] || ''} onChange={e => setPorts(ports.map((n,j)=>i===j ? Number(e.target.value) : n))}/>
      </label>)}
      {valid ? <><pre>{snippet}</pre><button onClick={() => navigator.clipboard?.writeText(snippet).catch(()=>setError('复制失败，请手动选择文本。'))}>复制配置片段</button></> : <p>请填写不同的有效端口，并发数为 1 至 8。</p>}
    </>}
  </>
}
