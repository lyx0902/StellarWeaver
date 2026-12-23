import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { Preferences } from './settings'

type Labels = Record<string, string>
type Fields = Record<string, string | number | boolean>
type Preview = {preferences:Preferences; pins:string[]; warnings:string[]}
export type HistoryEntry = {
  schema_version?:number; previews?:{values?:Preview;inherit?:Preview}
  revision: number; time: number; before?: Preferences; changes?: Partial<Preferences>
  revoked?:boolean; reset?: boolean; service?: string; action?: string
}
export const fieldNames: Labels = {
  profile:'能力预设', overrides:'自定义能力', model:'默认模型', efforts:'思考档位', mode:'运行模式', history:'历史上下文',
  auto_title:'自动命名', auto_scroll:'跟随滚动', focus:'自动聚焦', collapse:'折叠过程', window:'上下文窗口', budget:'任务预算',
  recall:'历史召回', reuse_grants:'验证授权复用', discover_skills:'发现技能', chat_skills:'对话技能', commands:'验证命令',
  source:'工作区起点', delivery:'工作区策略', requirement_gate_mode:'需求检查模式', untracked:'包含未跟踪文件', theme:'主题', density:'密度', notify:'桌面通知',
  native_search:'原生搜索', tavily:'Tavily',
}
function show(value: unknown) {
  if (typeof value === 'boolean') return value ? '开' : '关'
  if (value == null) return '默认'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
export function HistoryPanel({ entries, restore, labels, current, pins }: {
  entries: HistoryEntry[]; restore: (p: Preferences, pins:string[]) => void; labels: Labels
  current:Preferences; pins:string[]
}) {
  const [preview,setPreview]=useState<(Preview & {revision:number})>()
  const changed=preview && Object.keys(preview.preferences).filter(k=>JSON.stringify(current[k as keyof Preferences])!==JSON.stringify(preview.preferences[k as keyof Preferences]) || pins.includes(k)!==preview.pins.includes(k))
  return <>
    <p>账户保留最近 30 次设置变更，本页仅显示当前范围。恢复会把变更前的设置载入草稿，保存时重新校验。密钥仅记录操作。</p>
    {!entries.length && <div className="pref-diff">当前范围暂无变更记录</div>}
    {entries.map(({revision,time,before,changes,service,action,reset,revoked,previews,schema_version}) =>
      <article key={revision}>
        <h3>v{revision}　{new Date(time*1000).toLocaleString()} {reset && ' · 恢复继承'}</h3>
        {revoked && <p>已撤销直接编辑授权 · 恢复隔离</p>}
        {service && <p>{service} · {action === 'replace' ? '设置密钥' : '移除密钥'}</p>}
        {before && <>
          {Object.entries(changes ?? {}).map(([key,value]) =>
            <p key={key}>{fieldNames[key] ?? labels[key] ?? key}　{show(before[key as keyof Preferences])} → {show(value)}</p>)}
          {!schema_version && <small>旧版历史 · 仅保留当时的配置值</small>}
          {previews?.inherit && <button className="primary" onClick={()=>setPreview({...previews.inherit!,revision})}>恢复原有继承关系</button>}
          <button disabled={!!previews && !previews.values} onClick={()=>setPreview({...(previews?.values ?? {preferences:before,pins:[],warnings:[]}),revision})}>{previews?.inherit ? '恢复当时生效的配置' : '载入此次变更前的设置'}</button>
          {preview?.revision===revision && <section className="pref-diff">
            <b>恢复预览 · {changed?.length} 项变化</b>
            {preview.warnings.map(w=><p key={w}>{w}</p>)}
            {changed?.map(k=><p key={k}>{fieldNames[k]??k}　{show(current[k as keyof Preferences])} → {show(preview.preferences[k as keyof Preferences])} {preview.pins.includes(k)?' · 项目指定':pins.includes(k)?' · 跟随个人默认':''}</p>)}
            <button onClick={()=>setPreview(undefined)}>取消</button>
            <button disabled={!changed?.length} onClick={()=>{restore(preview.preferences,preview.pins);setPreview(undefined)}}>载入草稿</button>
          </section>}
        </>}
      </article>)}
  </>
}

const phases:Record<string,string>={approval:'等待审批',queued:'排队',model:'等待模型',tool:'执行工具',writer:'等待写入',running:'运行中',preparing:'准备修改',direct:'直接编辑',writeback:'写回中',idle:'空闲',verify:'执行验证'}
const stamp=(v?:number)=>v?new Date(v*1000).toLocaleString():'未知'
const age=(s?:number|null)=>s==null?'未知':s<60?Math.max(0,s)+' 秒':Math.floor(s/60)+' 分 '+s%60+' 秒'
type Pulse = {
  phase?:string; done?:number; total?:number; last_progress?:number
  recovery?:{direct:number;writeback:number;bytes:number;partial:boolean;at:number;latest?:number;oldest?:number}
  fresh:boolean; at:number; direct:boolean; slots?:number; executor?:boolean; revision?:string; harness?:Fields }
type System = {
  tasks?:{id:string;title:string;phase:string;age:number;heartbeat_age?:number;progress_age?:number;stale:boolean;quiet:boolean}[]
  sampled?:number; threshold?:number; attention?:number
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
  const removing=useRef(false)
  const inflight=useRef(false)
  // Coalesce tab restores during a full refresh instead of losing the activity poll.
  const pending=useRef<'manual'|'auto'|null>(null)
  const lastScan=useRef(0)
  const lastDb=useRef(0)
  const dirtyPorts=useRef(false)
  const stopped=useRef<AbortSignal|undefined>(undefined)
  async function refresh(signal:AbortSignal|undefined=stopped.current,auto=false) {
    if (removing.current || signal?.aborted) return
    if (inflight.current) {
      if (!auto || !pending.current) pending.current=auto ? 'auto' : 'manual'
      return
    }
    inflight.current=true
    if (!auto) setBusy(true)
    try {
      if (auto && lastScan.current) {
        const fresh = await api<Partial<System>>(token,'settings/system/activity',{signal})
        if (!signal?.aborted) setData(d=>d && {...d,...fresh})
        if (Date.now()-lastDb.current>=60000) {
          const scan=Date.now()-lastScan.current>=300000
          const capacity=await api<Partial<System>>(token,'settings/system/storage?scan='+scan,{signal})
          if (!signal?.aborted) {
            setData(d=>d && {...d,...capacity}); lastDb.current=Date.now()
            if(scan) lastScan.current=Date.now()
          }
        }
      } else {
        const next=await api<System>(token,'settings/system',{signal})
        if (!signal?.aborted) {
          lastDb.current=lastScan.current=Date.now()
          setData(next)
          if(!dirtyPorts.current) setPorts([next.port,next.pg_port,next.web_health.worker?.slots ?? 0])
        }
      }
      if(!signal?.aborted) setError('')
    } catch(e) { if (!signal?.aborted) setError('读取失败，保留上次数据。'+String(e)) }
    finally {
      if (!signal?.aborted) {
        inflight.current=false
        setBusy(false)
        const next=pending.current
        pending.current=null
        if (next) void refresh(signal,next==='auto')
      }
    }
  }
  useEffect(() => {
    const abort = new AbortController()
    stopped.current=abort.signal
    pending.current=null
    inflight.current=false
    void refresh(abort.signal)
    const poll=()=>{if(!document.hidden) void refresh(abort.signal,true)}
    const timer=setInterval(poll,10000)
    document.addEventListener('visibilitychange',poll)
    return () => { abort.abort(); clearInterval(timer); document.removeEventListener('visibilitychange',poll) }
  },[token])
  const {worker,writer} = data?.web_health ?? {}
  const status = (pulse?:Pulse) => !pulse ? '尚未上报' : pulse.fresh ? '在线' : '心跳过期'
  const archive = data?.archived.find(item => item.id === preview)
  const valid = ports.every((n,i) => Number.isInteger(n) && n >= 1 && n <= (i===2 ? 8 : 65535)) && ports[0] !== ports[1]
  const snippet = ['SW_WORKBENCH_PORT','SW_PG_PORT','SW_G5_EXECUTOR_SLOTS'].map((name,i) => name+'='+ports[i]).join('\n')
  async function remove() {
    if (inflight.current || removing.current || !archive || !confirm('永久删除归档会话「'+(archive.title || archive.id)+'」及其工作台文件？此操作不可撤销。')) return
    removing.current=true
    setBusy(true)
    try {
      await api(token,'threads/'+archive.id+'?archived_only=true',{method:'DELETE'})
      removing.current=false
      setPreview('')
      await refresh()
    } catch(e) { removing.current=false; setError(String(e)); setBusy(false) }
  }
  const diagnostics = worker?.fresh ? worker.harness : undefined
  const mismatch = Object.keys(deployment).filter(k => deployment[k] !== diagnostics?.[k])
  return <>
    <div className="pref-actions sys-tabs">{['服务状态','部署诊断','存储管理','部署参数'].map((item,i) =>
      <button key={item} aria-pressed={page===i} onClick={() => setPage(i)}>{item}</button>)}
      <button disabled={busy} onClick={() => refresh()}>{busy ? '读取中…' : '刷新状态'}</button></div>
    {error && <p role="alert">{error}</p>}
    {data && page===0 && <>
      <p>最近采样 {stamp(data.sampled)} · 每 10 秒刷新，服务心跳有效期 45 秒。端口为 Compose 配置值，未检测宿主机连通性。</p>
      <div className="pref-row">Web API <span>上次请求成功 · 127.0.0.1:{data.port}</span></div>
      <div className="pref-row">PostgreSQL <span>{data.postgres} · 上次查询成功 · 127.0.0.1:{data.pg_port}</span></div>
      <div className="pref-row">Worker <span>{status(worker)} · {worker?.slots ?? '—'} 个并发槽</span></div>
      <div className="pref-row">Executor <span>{!worker?.fresh ? '未知' : worker.executor ? '探测通过' : '探测失败'}</span></div>
      <div className="pref-row">Writer <span>{status(writer)} · {writer?.fresh && worker?.fresh && worker.direct && writer.direct && data.direct ? '允许按项目启用直接编辑' : '直接编辑未就绪'}</span></div>
      <div className="pref-diff">运行中 {data.running}　排队 {data.queued}　等待审批 {data.pending}　需核对记录 {data.attention??'—'}</div>
      {writer?.fresh && writer.phase && writer.phase!=='idle' && <div className="pref-row">Writer · {phases[writer.phase]} {writer.done}/{writer.total}<small>进展更新 {stamp(writer.last_progress)}{writer.last_progress && (data.sampled??0)-writer.last_progress>(data.threshold??300) && ' · 长时间未更新'}</small></div>}
      <h3>我的活动任务</h3>
      {!data.tasks?.length && <p>当前没有活动任务</p>}
      {data.tasks?.map(t=><div className="pref-row" key={t.id}>
        <div>{t.title||t.id.slice(0,8)}<small>入队至今 {age(t.age)}{t.phase!=='queued' && ' · 心跳距今 '+age(t.heartbeat_age)+' · 事件距今 '+age(t.progress_age)}</small></div>
        <span>{phases[t.phase]??t.phase}{t.stale?' · 心跳异常':t.quiet?' · 长时间无新事件':''}</span>
      </div>)}
      <small>上方统计覆盖当前租户，列表仅显示本账户最早入队的 50 项。长时间无新事件仅作提示。</small>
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
      <p>数据库为整库容量，其余仅统计当前租户状态卷的逻辑大小，恢复卷由 Writer 单独统计。{data.storage.partial && '部分文件未计入。'}</p>
      <div className="pref-row">PostgreSQL <span>{bytes(data.database_bytes)}</span></div>
      <div className="pref-row">工作区 <span>{bytes(data.storage.workspaces)}</span></div>
      <div className="pref-row">历史快照 <span>{bytes(data.storage.snapshots)}</span></div>
      <div className="pref-row">其他运行文件 <span>{bytes(data.storage.artifacts)}</span></div>
      <h3>恢复副本</h3>
      {writer?.recovery ? <>
        <div className="pref-row">独立恢复卷 · 直接编辑 {writer.recovery.direct} 份 · 写回 {writer.recovery.writeback} 份<span>{bytes(writer.recovery.bytes)}</span></div>
        <p>采样 {stamp(writer.recovery.at)} · 最早 {stamp(writer.recovery.oldest)} · 最近 {stamp(writer.recovery.latest)}
          {!writer.fresh && ' · 心跳过期'}{writer.recovery.partial && ' · 部分文件未计入'}</p>
      </>:<p>等待 Writer 上报恢复卷统计</p>}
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
        <input type="number" min={1} max={i===2 ? 8 : 65535} value={ports[i] || ''} onChange={e=>{dirtyPorts.current=true;setPreview('');setPorts(ports.map((n,j)=>i===j ? Number(e.target.value) : n))}}/>
      </label>)}
      {valid ? <><pre>{snippet}</pre><button onClick={() => navigator.clipboard?.writeText(snippet).catch(()=>setError('复制失败，请手动选择文本。'))}>复制配置片段</button></> : <p>请填写不同的有效端口，并发数为 1 至 8。</p>}
    </>}
  </>
}
