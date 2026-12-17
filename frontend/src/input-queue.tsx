import { useState } from 'react'
import { api, type Run, type RunInput } from './api'

type Props = {
  token: string; run: Run; editable: boolean; onRefresh: () => void
  onRestore: (text: string) => void; onOpen: (id: string) => void
}

export function InputQueue({ token, run, editable, onRefresh, onRestore, onOpen }: Props) {
  const [edit, setEdit] = useState<{ item: RunInput; text: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const items = (run.inputs ?? []).filter(item => !['requested', 'injected'].includes(item.state))
  const stale = edit && (!editable || !items.some(i => i.id === edit.item.id && i.version === edit.item.version))
  async function change(item: RunInput, content?: string) {
    setBusy(true)
    setError('')
    const route = 'runs/' + run.run_id + '/inputs/' + item.id
    try {
      if (content === undefined) {
        await api(token, route + '?version=' + item.version, { method: 'DELETE' })
      } else {
        await api(token, route, { method: 'PATCH', body: JSON.stringify({ content, version: item.version }) })
      }
      setEdit(null)
    } catch (err) {
      setError(String(err))
    } finally {
      setBusy(false)
      onRefresh()
    }
  }

  if (!items.length && !edit && !error) return null
  return <section className="input-queue" aria-label="运行消息队列">
    {items.some(item => item.state === 'paused') &&
      <p>追问未自动启动，请先核对上轮结果、项目权限和额度。</p>}
    {items.map(item => <div className="queue-row" key={item.id}>
      <span className={'queue-kind ' + item.kind}>
        {item.state === 'paused' ? '追问已暂停' : item.state === 'expired' ? '未投递' :
          item.state === 'scheduled' ? '已安排' : item.kind === 'steer' ? '待补充' : '排队追问'}
      </span>
      <span className="queue-text" title={item.content}>{item.content}</span>
      {item.state === 'pending' && editable && <>
        <button type="button" disabled={busy || !!edit} onClick={() => setEdit({ item, text: item.content })}>编辑</button>
        <button type="button" disabled={busy || !!edit} onClick={() => void change(item)}>撤回</button>
      </>}
      {item.next_run_id && <button type="button" onClick={() => onOpen(item.next_run_id!)}>查看下一轮</button>}
      {['paused', 'expired'].includes(item.state) &&
        <button type="button" onClick={() => onRestore(item.content)}>取回草稿</button>}
    </div>)}
    {edit && <div className="queue-edit">
      <textarea aria-label="编辑排队消息" value={edit.text} maxLength={8000} disabled={busy}
        onChange={e => setEdit({ ...edit, text: e.target.value })} />
      {stale && <span>原消息已变化，编辑内容仍可取回。</span>}
      <button type="button" disabled={busy} onClick={() => setEdit(null)}>取消</button>
      {stale ? <button type="button" onClick={() => { onRestore(edit.text); setEdit(null) }}>取回草稿</button> :
        <button type="button" disabled={busy || !edit.text.trim()}
          onClick={() => void change(edit.item, edit.text)}>保存</button>}
    </div>}
    {error && <p role="alert">{error}</p>}
  </section>
}
