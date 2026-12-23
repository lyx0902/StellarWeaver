import { useEffect, useState } from 'react'
import type { RunEvent } from './api'

function latestRequest(events: RunEvent[]) {
  for (let i = events.length - 1; i >= 0; i--) {
    const event = events[i]
    if (event.payload.purpose || event.payload.exploration_id) continue
    if (event.type === 'model.started') return event
    if (event.type === 'model.retry_scheduled') {
      const index = event.payload.after_request_index
      if (index == null) return event
      for (let j = i - 1; j >= 0; j--) {
        const prior = events[j]
        if (prior.type === 'model.failed' && prior.payload.request_index === index) {
          return { ...event, payload: { ...event.payload, status_code: prior.payload.status_code } }
        }
      }
      return event
    }
    if (['model.failed', 'model.completed', 'model.interrupted', 'assistant.completed',
      'assistant.delta', 'approval.requested', 'tool.started'].includes(event.type)) break
  }
}

function clock(seconds: number) {
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0')
}

// Event times survive tab suspension and SSE replay. Only this small component ticks.
function RequestClock({ event }: { event: RunEvent }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 500)
    return () => window.clearInterval(timer)
  }, [])
  const { payload: p } = event
  const start = Date.parse(event.timestamp ?? '')
  const elapsed = Number.isFinite(start) ? Math.max(0, (now - start) / 1000) : null
  if (event.type === 'model.retry_scheduled') {
    const remaining = elapsed != null && p.delay_seconds != null ? Math.ceil(p.delay_seconds - elapsed) : null
    return <p className="wait-state model-wait retry" aria-label="上游重试状态">
      {p.status_code === 429 ? '上游限流（429）' : p.status_code ? '上游错误（HTTP ' + p.status_code + '）' : '上游请求失败'} · 第 {p.next_retry_index} 次重试
      {remaining != null && (remaining > 0 ? ' · 预计 ' + remaining + ' 秒后重试' : ' · 等待重新连接')}
      {p.run_retries != null && p.run_retry_limit != null &&
        <span>本轮累计 {p.run_retries}/{p.run_retry_limit}{p.run_retries >= p.run_retry_limit && ' · 最后一次自动重试'}</span>}
    </p>
  }
  return <p className="wait-state model-wait" aria-label="模型请求状态">
    {p.retry_index ? '正在重试上游 · 第 ' + p.retry_index + ' 次' : '等待模型响应'}
    {elapsed != null && <span>已等待 {clock(Math.floor(elapsed))}</span>}
    {p.run_retry_limit != null && p.run_retries === p.run_retry_limit && <span>最后一次自动重试</span>}
  </p>
}

export function ModelWait({ events, queued }: { events: RunEvent[]; queued: boolean }) {
  const current = latestRequest(events)
  return current ? <RequestClock key={current.run_id + ':' + current.seq} event={current} />
    : <p className="wait-state" role="status">{queued ? '已排队，等待执行' : '正在处理任务…'}</p>
}
