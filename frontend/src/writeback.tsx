import { useEffect, useState } from 'react'
import { api, type Run, type Writeback } from './api'

const labels: Record<string,string> = {
  ready: '可写回原项目', queued: '等待写回', applying: '正在写回', applied: '已写回原项目',
  conflict: '本地文件或暂存区冲突，未写回', blocked: '写回被阻止，请检查项目和恢复副本',
  rolled_back: '写回失败，已回滚', interrupted: '写回中断，请核对恢复副本', superseded: '已有后续轮次，已停止写回',
}
export function WritebackNotice({run, token, allowed}: {run:Run; token:string; allowed:boolean}) {
  const [item,setItem] = useState(run.writeback)
  const [error,setError] = useState('')
  const [busy,setBusy] = useState(false)
  const path = 'runs/' + run.run_id
  useEffect(() => {
    if (item?.status !== 'queued' && item?.status !== 'applying') return
    const abort = new AbortController()
    const timer = setTimeout(() => {
      api<Run>(token,path,{signal:abort.signal}).then(next => setItem(next.writeback))
        .catch(err => { if (!abort.signal.aborted) setError(String(err)) })
    },2000)
    return () => { clearTimeout(timer); abort.abort() }
  },[item,path,token])
  async function apply() {
    if (!confirm('确定将本轮以下改动写入原项目？' + (item?.verified ? '' : '本轮没有完整的验证通过证据。') + '\n' + item?.paths?.join('\n'))) return
    setBusy(true); setError('')
    try { setItem(await api<Writeback>(token,path + '/writeback',{method:'POST'})) }
    catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  if (!item || item.status === 'empty') return null
  return <div className="composer-notice"><div><b>{labels[item.status]}</b>
    {item.paths && <details><summary>本轮 {item.paths.length} 个文件 · {item.verified ? '验证通过' : '未完整验证'}</summary>
      <div style={{maxHeight:120,overflow:'auto'}}>{item.paths.map(p => <div key={p}>{p}</div>)}</div></details>}
    {item.conflicts?.length ? <p>{item.conflicts.join('、')}</p> : null}
    {item.status === 'applied' && <small>恢复副本 · {run.run_id}</small>}
    {error && <p role="alert">{error}</p>}</div>
    {allowed && ['ready','conflict'].includes(item.status) &&
      <button disabled={busy} type="button" onClick={apply}>一键写回</button>}</div>
}
