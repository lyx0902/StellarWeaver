import type { LiveDiff, LiveDiffFile, PlanStep, RunEvent, TaskPlan } from './api'

export function extractTaskPlan(events?: RunEvent[]): TaskPlan | null {
  if (!events?.length) return null
  for (let i = events.length - 1; i >= 0; i--) {
    const event = events[i]
    if (event.type !== 'plan.updated') continue
    const steps = event.payload.steps
    if (!Array.isArray(steps) || !steps.length) continue
    const normalized: PlanStep[] = steps.filter(
      (item): item is PlanStep =>
        Boolean(item) && typeof item.step === 'string' && ['pending', 'in_progress', 'completed'].includes(item.status),
    )
    if (!normalized.length) continue
    const completed = typeof event.payload.completed === 'number'
      ? event.payload.completed
      : normalized.filter(s => s.status === 'completed').length
    return {
      revision: typeof event.payload.revision === 'number' ? event.payload.revision : 1,
      explanation: typeof event.payload.explanation === 'string' ? event.payload.explanation : null,
      steps: normalized,
      completed,
      in_progress: typeof event.payload.in_progress === 'number'
        ? event.payload.in_progress
        : normalized.filter(s => s.status === 'in_progress').length,
      total: typeof event.payload.total === 'number' ? event.payload.total : normalized.length,
    }
  }
  return null
}

export function extractLiveDiff(events?: RunEvent[]): LiveDiff | null {
  if (!events?.length) return null
  for (let i = events.length - 1; i >= 0; i--) {
    const event = events[i]
    if (event.type !== 'diff.updated') continue
    const files = Array.isArray(event.payload.files) ? (event.payload.files as LiveDiffFile[]) : []
    return {
      revision: typeof event.payload.revision === 'number' ? event.payload.revision : 1,
      base: typeof event.payload.base === 'string' ? event.payload.base : null,
      edits: typeof event.payload.edits === 'number' ? event.payload.edits : 0,
      verification_state: event.payload.verification_state ?? 'not_run',
      total_files: typeof event.payload.total_files === 'number' ? event.payload.total_files : files.length,
      total_additions: typeof event.payload.total_additions === 'number' ? event.payload.total_additions : 0,
      total_deletions: typeof event.payload.total_deletions === 'number' ? event.payload.total_deletions : 0,
      truncated: Boolean(event.payload.truncated),
      stats_partial: Boolean(event.payload.stats_partial),
      files,
    }
  }
  return null
}

const stepSymbols: Record<PlanStep['status'], string> = {
  completed: '✓',
  in_progress: '●',
  pending: '○',
}
const stepLabels: Record<PlanStep['status'], string> = {
  completed: '已完成',
  in_progress: '进行中',
  pending: '待处理',
}

function StepList({ plan }: { plan: TaskPlan }) {
  return <>
    {plan.explanation && <p className="plan-note muted">{plan.explanation}</p>}
    <ol className="plan-steps">
      {plan.steps.map((item, idx) => <li key={`${idx}-${item.step}`} className={'plan-step plan-' + item.status}>
        <span className="plan-mark" aria-label={stepLabels[item.status]}>{stepSymbols[item.status]}</span>
        <span className="plan-text">{item.step}</span>
      </li>)}
    </ol>
  </>
}

export function PlanCard({ plan, active }: { plan: TaskPlan; active: boolean }) {
  const current = plan.steps.find(item => item.status === 'in_progress')
  if (!active) {
    return <details className="plan-card settled" aria-label="任务计划">
      <summary>
        <strong>任务计划</strong>
        <span className="muted"> · {plan.completed}/{plan.total} 已完成</span>
      </summary>
      <StepList plan={plan} />
    </details>
  }
  return <section className="plan-card" aria-label="任务计划">
    <div className="plan-head">
      <strong>任务计划</strong>
      <span className="muted">{plan.completed}/{plan.total}{current ? ` · 正在进行：${current.step}` : ''}</span>
    </div>
    <StepList plan={plan} />
  </section>
}
