import { useEffect, useState } from 'react'
import { WriteIssueCard, messages } from './writeConflict'
import { api, type Run, type Writeback } from './api'

const actions: Record<string,string> = {create:'新增',modify:'修改',delete:'删除'}
const labels: Record<string,string> = {
  ready: '可写回原项目', queued: '等待写回', applying: '正在写回', applied: '已写回原项目',
  conflict: '本地文件或暂存区冲突，未写回', blocked: '写回被阻止，请检查项目和恢复副本',
  rolled_back: '写回失败，已回滚', interrupted: '写回中断，请核对恢复副本', superseded: '已有后续轮次，已停止写回',
}
export function WritebackNotice({run, token, allowed, onDiff}: {run:Run; token:string; allowed:boolean; onDiff:()=>void}) {
  const [item,setItem] = useState(run.writeback)
  const [retry,setRetry] = useState(0)
  useEffect(()=>setItem(run.writeback),[run.writeback])
  const [error,setError] = useState('')
  const [busy,setBusy] = useState(false)
  const path = 'runs/' + run.run_id
  useEffect(() => {
    if (item?.status !== 'queued' && item?.status !== 'applying') return
    const abort = new AbortController()
    const timer = setTimeout(() => {
      api<Run>(token,path,{signal:abort.signal}).then(next => {setError(''); setItem(next.writeback)})
        .catch(err => { if (!abort.signal.aborted) {setError(String(err));setRetry(n=>n+1)} })
    },Math.min(15000,2000+retry*2000))
    return () => { clearTimeout(timer); abort.abort() }
  },[item,path,token,retry])
  const describe = (p:string) => (actions[item?.actions?.[p] ?? ''] ?? '未确认')+' · '+p
  async function apply() {
    if (!confirm((item?.cumulative ? '确定将含前轮在内的累计改动写入原项目？' : '确定将本轮以下改动写入原项目？') + (item?.verified ? '' : '本轮没有完整的验证通过证据。') + '\n' + item?.paths?.map(describe).join('\n'))) return
    setBusy(true); setError('')
    try { setItem(await api<Writeback>(token,path + '/writeback',{method:'POST'})) }
    catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  if (!item || item.status === 'empty') return null
  return <div className="composer-notice"><div><b>{labels[item.status]}</b>
    {item.historical && <p>历史文件交付 · 未重新验证{item.checkpoint===false && ' · 已交付所选文件，仍有其他差异'}</p>}
    {item.reason && messages[item.reason] && <p>{messages[item.reason]}</p>}
    {item.detail && <WriteIssueCard issue={item.detail} runId={item.recovery_id??run.run_id} />}
    {item.cumulative && <p>包含前轮尚未交付的修改，请审阅全部文件后确认。{item.source_rounds && '涉及 '+item.source_rounds+' 轮修改'}</p>}
    {item.reason==='different_baseline' && <p>本地项目与验证基线不一致，已停止自动写回。请先核对依赖文件。</p>}
    {item.reason==='unproven_changes' && <p>部分文件缺少连续修改证据或受忽略规则影响，禁止写回。</p>}
    {item.actions && <p>{Object.entries(actions).map(([key,label])=>label+' '+Object.values(item.actions!).filter(v=>v===key).length).join('　')}</p>}
    {item.paths && <details><summary>{item.historical?'历史':item.cumulative ? '累计' : '本轮'} {item.paths.length} 个文件 · {item.verified ? '验证通过' : '未完整验证'}</summary>
      <div style={{maxHeight:120,overflow:'auto'}}>{item.paths.map(p => <div key={p}>{describe(p)}</div>)}</div></details>}
    {item.conflicts?.length ? <p>{item.conflicts.join('、')}</p> : null}
    {item.status === 'applied' && <small>恢复副本 · {item.recovery_id??run.run_id}</small>}
    {!!item.prior_receipts?.length && <details><summary>以前的恢复记录</summary>{item.prior_receipts.map(r=><p key={r.recovery_id}>{labels[r.status]} · {r.recovery_id}</p>)}</details>}
    {error && <p role="alert">{error}</p>}</div>
    {!item.historical && run.has_report && item.paths?.length && <button type="button" onClick={onDiff}>查看项目差异</button>}
    {allowed && !item.historical && ['ready','conflict'].includes(item.status) &&
      <button disabled={busy} type="button" onClick={apply}>一键写回</button>}</div>
}
