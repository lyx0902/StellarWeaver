import { useEffect, useRef, useState } from 'react'

const maxBytes = 8 * 1024 * 1024
const maxRecords = 10_000
const sessionIdPattern = /^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i
const recordTypes = ['run', 'message', 'tool_execution', 'tool_result', 'event', 'checkpoint'] as const
const statuses: Record<string, string> = {
  active: '运行中', completed: '已完成', failed: '失败', interrupted: '已中断',
  cancelled: '已取消', budget_exceeded: '达到预算',
}
type RecordType = typeof recordTypes[number]
type ImportSummary = { id: string; schema: number; status: string; records: Record<RecordType, number> }

function readCliExport(source: string): ImportSummary {
  const lines = source.trim().split(/\r?\n/)
  if (lines.length > maxRecords) throw new Error('记录数量超过 10,000 条。')
  const records = Object.fromEntries(recordTypes.map(type => [type, 0])) as ImportSummary['records']
  let summary: ImportSummary | undefined
  for (const [index, line] of lines.entries()) {
    const item = JSON.parse(line)
    const origin = item?.source
    if (!origin || origin.mode !== 'historical' || typeof origin.session_id !== 'string' ||
        !sessionIdPattern.test(origin.session_id) || !Number.isSafeInteger(origin.schema_version) ||
        origin.schema_version < 1 || !item.payload || typeof item.payload !== 'object' || Array.isArray(item.payload)) {
      throw new Error('请选择 StellarWeaver CLI 导出的历史 JSONL。')
    }
    if (index === 0) {
      if (item.record_type !== 'session' || item.payload.session_id !== origin.session_id) {
        throw new Error('缺少有效的会话记录。')
      }
      const status = item.payload.status
      summary = {
        id: origin.session_id,
        schema: origin.schema_version,
        status: typeof status === 'string' && Object.hasOwn(statuses, status) ? statuses[status] : '未知',
        records,
      }
    } else if (!summary || origin.session_id !== summary.id || origin.schema_version !== summary.schema ||
        !recordTypes.includes(item.record_type)) {
      throw new Error('文件含有不一致的会话来源或无法识别的记录。')
    } else {
      records[item.record_type as RecordType]++
    }
  }
  if (!summary) throw new Error('文件中没有会话记录。')
  return summary
}

export function CliRecordPreview({ onClose }: { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const selection = useRef(0)
  const [summary, setSummary] = useState<ImportSummary | null>(null)
  const [error, setError] = useState('')

  useEffect(() => { dialog.current?.showModal() }, [])

  async function openFile(file: File | undefined) {
    const version = ++selection.current
    setSummary(null)
    setError('')
    if (!file) return
    try {
      if (file.size > maxBytes) throw new Error('文件超过 8 MiB。')
      let parsed: ImportSummary
      try {
        parsed = readCliExport(await file.text())
      } catch (cause) {
        if (cause instanceof SyntaxError) throw new Error('文件包含无效的 JSONL。')
        throw cause
      }
      if (selection.current === version) setSummary(parsed)
    } catch (cause) {
      if (selection.current === version) setError(cause instanceof Error ? cause.message : '读取文件失败。')
    }
  }

  return <dialog ref={dialog} className="admin-panel" aria-label="查看 CLI 运行记录"
    onCancel={event => { event.preventDefault(); onClose() }}>
    <header className="panel-header"><h2>查看 CLI 运行记录</h2>
      <button type="button" onClick={onClose}>关闭</button></header>
    <p>选择 CLI 导出的历史 JSONL。记录在当前浏览器中读取，仅展示会话信息与记录数量。</p>
    <pre><code>stellarweaver export SESSION_ID --format jsonl --output session.jsonl</code></pre>
    <label>CLI 记录 <input type="file" accept=".jsonl,.ndjson,application/json" onChange={event => {
      void openFile(event.currentTarget.files?.[0])
    }} /></label>
    {error && <p role="alert">{error}</p>}
    {summary && <dl className="experiment-metrics" aria-label="CLI 会话摘要">
      <div><dt>会话 ID</dt><dd><code>{summary.id}</code></dd></div>
      <div><dt>记录版本</dt><dd>{summary.schema}</dd></div>
      <div><dt>会话状态</dt><dd>{summary.status}</dd></div>
      <div><dt>运行轮次</dt><dd>{summary.records.run}</dd></div>
      <div><dt>消息</dt><dd>{summary.records.message}</dd></div>
      <div><dt>工具操作</dt><dd>{summary.records.tool_execution}</dd></div>
      <div><dt>工具结果</dt><dd>{summary.records.tool_result}</dd></div>
      <div><dt>事件</dt><dd>{summary.records.event}</dd></div>
      <div><dt>检查点</dt><dd>{summary.records.checkpoint}</dd></div>
    </dl>}
  </dialog>
}
