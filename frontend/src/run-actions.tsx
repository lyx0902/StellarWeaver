import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ModelPicker, modelIdentity, useModelSelection, type ModelTarget } from './model-selection'
import { api, type Workspaces, type Mode, type OutputStream, type Run } from './api'

export function ForkDialog({ run, listing, allowRepair, onClose, onFork }: {
  run: Run; listing: Workspaces; allowRepair: boolean; onClose: () => void
  onFork: (prompt: string, mode: Mode, target: ModelTarget) => Promise<void>
}) {
  const selection = useModelSelection(listing, run)
  const dialog = useRef<HTMLDialogElement>(null)
  const [prompt, setPrompt] = useState('')
  const [mode, setMode] = useState<Mode>('read-only')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => { dialog.current?.showModal() }, [])

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!prompt.trim() || busy || !selection.target) return
    setBusy(true)
    setError('')
    try {
      await onFork(prompt.trim(), mode, selection.target)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
      setBusy(false)
    }
  }

  return <dialog ref={dialog} className="admin-panel" aria-label="从此轮分叉" onCancel={event => {
    event.preventDefault()
    if (!busy) onClose()
  }}>
    <h2>从此轮分叉</h2>
    <p>从轮次 <code>{run.run_id.slice(0, 8)}</code> 结束时的文件快照创建独立工作区，并开始新对话。</p>
    <form onSubmit={submit}>
      <div className="fork-model">
        <span>源轮次模型　{modelIdentity(run) || '未记录'}</span>
        {selection.warning && <div className="model-notice" role="status">{selection.warning}</div>}
        <div>新分支模型　<ModelPicker selection={selection} disabled={busy} prefix="分叉" /></div>
      </div>
      <label htmlFor="fork-prompt">新任务说明</label>
      <textarea id="fork-prompt" value={prompt} maxLength={8000} rows={4} autoFocus required disabled={busy}
        onChange={event => setPrompt(event.target.value)} />
      {allowRepair && <label>运行模式 <select value={mode} disabled={busy}
        onChange={event => setMode(event.target.value as Mode)}>
        <option value="read-only">只读</option><option value="repair">修改</option><option value="auto">auto</option>
      </select></label>}
      {error && <p role="alert">{error}</p>}
      <div className="actions"><button type="button" disabled={busy} onClick={onClose}>取消</button>
        <button className="primary" disabled={busy || !prompt.trim() || !selection.target}>{busy ? '正在创建…' : '创建分支线程'}</button></div>
    </form>
  </dialog>
}

type OutputPage = {
  stream: OutputStream; text: string; offset: number; next_offset: number | null; total_chars: number
  source: 'retained' | 'preview'; complete: boolean; snapshot_sha256?: string | null
}

export function ArchiveOutput({ token, runId, operationId, streams }: {
  token: string; runId: string; operationId: string; streams: OutputStream[]
}) {
  const request = useRef<AbortController | null>(null)
  const [page, setPage] = useState<OutputPage | null>(null)
  const [older, setOlder] = useState<number[]>([])
  const [pending, setPending] = useState<OutputStream | null>(null)
  const [error, setError] = useState('')
  useEffect(() => () => request.current?.abort(), [])

  async function getPage(stream: OutputStream, offset = 0, trail: number[] = []) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setPending(stream)
    setError('')
    try {
      const query = new URLSearchParams({ stream, offset: String(offset) })
      const next = await api<OutputPage>(token, `runs/${runId}/operations/${operationId}/output?${query}`, {
        signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        setPage(next)
        setOlder(trail)
      }
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      if (!controller.signal.aborted) setPending(null)
    }
  }

  function close() {
    request.current?.abort()
    setPage(null)
    setPending(null)
    setError('')
  }

  return <div className="archive-output">
    <div className="actions">{streams.map(stream => <button key={stream} type="button" disabled={pending !== null}
      aria-pressed={page?.stream === stream} onClick={() => void getPage(stream)}>
      查看{stream === 'stdout' ? '标准输出' : '标准错误'}</button>)}
    {(page || pending) && <button type="button" onClick={close}>收起输出</button>}</div>
    {pending && <p role="status" className="muted">正在读取输出…</p>}
    {error && <p role="alert">{error}</p>}
    {page && <>
      <p className="muted">{page.complete ? '完整留存' : '仅留存部分输出'} · {page.source === 'retained' ? '归档' : '原日志'} · 已脱敏
        {' · '}{page.total_chars.toLocaleString()} 字符
        {page.snapshot_sha256 && <> · 验证快照 <code title={page.snapshot_sha256}>{page.snapshot_sha256.slice(0, 12)}</code></>}
      </p>
      <pre tabIndex={0}>{page.text || '（空）'}</pre>
      <div className="actions">
        <button type="button" disabled={!older.length || pending !== null}
          onClick={() => void getPage(page.stream, older.at(-1), older.slice(0, -1))}>上一页</button>
        <button type="button" disabled={page.next_offset == null || pending !== null}
          onClick={() => { if (page.next_offset != null) void getPage(page.stream, page.next_offset, [...older, page.offset]) }}>下一页</button>
      </div>
    </>}
  </div>
}
