import { useRef, useState } from 'react'
import { api, type Run, type Writeback } from './api'
import './historyDelivery.css'

type FileInfo = {path:string; action:'create'|'modify'|'delete'; reason:string; before:string|null; after:string|null}
type Preview = {version:string; files:FileInfo[]; source:string; anchor:string; checkout:{branch?:string;head?:string}}
type Detail = FileInfo & {content?:string; diff?:string}
const labels = {create:'新增',modify:'修改',delete:'删除'}

export function HistoryDelivery({run,token,switched,onNew,onQueue}: {
  run:Run; token:string; switched:boolean; onNew:()=>void; onQueue:(id:string,item:Writeback)=>void
}) {
  const modal=useRef<HTMLDialogElement>(null)
  const [preview,setPreview]=useState<Preview>()
  const [selected,setSelected]=useState<string[]>([])
  const [detail,setDetail]=useState<Detail>()
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const url='runs/'+run.run_id+'/history-delivery'
  const chosen=preview?.files.filter(f=>selected.includes(f.path)) ?? []
  async function act(fn:()=>Promise<void>) {
    if (busy) return
    setBusy(true); setError('')
    try { await fn() } catch(e) { setError(String(e)) } finally { setBusy(false) }
  }
  function load() {
    if(!modal.current?.open) modal.current?.showModal()
    setSelected([]); setPreview(undefined); setDetail(undefined)
    void act(async()=>setPreview(await api<Preview>(token,url)))
  }
  function read(file:FileInfo,save:boolean) {
    void act(async()=>{
      const item=await api<Detail>(token,url+'?file='+encodeURIComponent(file.path))
      if(item.after!==file.after || item.before!==file.before) throw Error('文件有更新，请刷新预览')
      if(!save) { setDetail(item); return }
      if(item.content===undefined) throw Error('没有可下载的文件')
      const blob=new Blob([Uint8Array.from(atob(item.content),c=>c.charCodeAt(0))])
      const link=document.createElement('a')
      link.download=file.path.split('/').pop()!
      link.href=URL.createObjectURL(blob); link.click()
      setTimeout(()=>URL.revokeObjectURL(link.href),1000)
    })
  }
  function submit() {
    if(!preview || !chosen.length || !confirm('确认将所选文件写入原项目 '+preview.checkout.branch+'？不包含其他文件，未重新验证，不提交 Git。\n'+chosen.map(f=>labels[f.action]+' · '+f.path).join('\n'))) return
    void act(async()=>{
      const next=await api<{run_id:string;writeback:Writeback}>(token,url,{
        method:'POST',body:JSON.stringify({version:preview.version,paths:selected})
      })
      modal.current?.close()
      onQueue(next.run_id,next.writeback)
    })
  }
  return <div className="history-delivery">
    {switched && <span>项目已启用直接编辑，本会话仍使用独立工作树。</span>}
    <button type="button" onClick={load} disabled={busy}>历史文件交付</button>
    {switched && <button type="button" onClick={onNew}>新建直接编辑会话</button>}
    <dialog ref={modal} aria-label="历史文件交付" onCancel={e=>{if(busy)e.preventDefault()}}>
      <header><strong>历史文件交付</strong><button type="button" disabled={busy} onClick={()=>modal.current?.close()}>关闭</button></header>
      <p>使用已保存的快照，无需调用模型。写入前会重新检查原文件、分支和暂存区。</p>
      {preview && <>
        <p>来源轮次 {preview.source.slice(0,8)} · 目标 {preview.checkout.branch ?? '不可用'} {preview.checkout.head?.slice(0,8)}</p>
        {preview.source!==run.run_id && <p>本轮没有可用快照，已回溯至此前完成的轮次。</p>}
        {preview.anchor!==run.run_id && <p>正在查看旧版本，请核对差异。交付结果会显示在最新轮次。</p>}
        {!preview.files.length && <p>没有可以交付的差异。受保护和被忽略的文件不展示。</p>}
        {preview.files.map(f=><div key={f.path} className="history-file">
          <label><input type="checkbox" disabled={busy || !!f.reason} checked={selected.includes(f.path)}
            onChange={e=>setSelected(e.target.checked?[...selected,f.path]:selected.filter(n=>n!==f.path))}/>
            {labels[f.action]} · {f.path}{f.reason && <small>{f.reason}，禁止写入</small>}</label>
          <button type="button" disabled={busy} onClick={()=>read(f,false)}>查看差异</button>
          {f.after && <button type="button" disabled={busy} onClick={()=>read(f,true)}>下载文件</button>}
        </div>)}
        {detail && <><p>{detail.path} · 差异预览最多 64,000 字符</p><pre>{detail.diff || '无文本差异或内容过大，请下载后核对。'}</pre></>}
      </>}
      {error && <p role="alert">{error}</p>}
      <footer><button type="button" disabled={busy} onClick={load}>刷新预览</button>
        <button type="button" className="primary" disabled={busy||!chosen.length||chosen.length>128} onClick={submit}>
          {busy?'处理中…':'写入原项目（'+chosen.length+'）'}</button></footer>
    </dialog>
  </div>
}
