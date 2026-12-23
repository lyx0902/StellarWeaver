import { useState } from 'react'
import type { Run, Workspaces } from './api'

export type ModelTarget = { provider?: string; model?: string; reasoning_effort?: string }
type Choice = { key: string; id: string; effort: string | null }

export function modelIdentity(run: Run) {
  return [run.model, run.reasoning_effort].filter(Boolean).join(' · ')
}

// A selection belongs to one source turn. Never reuse it across sessions or auto-follow-ups.
export function useModelSelection(listing: Workspaces | null, source?: Run | null, scope = "") {
  const [choice, setChoice] = useState<Choice | null>(null)
  const key = JSON.stringify([scope, source?.session_id, source?.run_id, source?.provider, source?.model, source?.reasoning_effort])
  const manual = choice?.key === key ? choice : null
  const models = listing?.models ?? []
  const onlineHistory = source && source.provider !== 'fake' && !source.is_review
  const id = manual?.id ?? (onlineHistory ? source.model : listing?.default_model)
  const spec = models.find(item => item.id === id)
  const effort = manual ? manual.effort : (onlineHistory ? source.reasoning_effort : null) ?? spec?.default_thinking
  const available = models.some(item => item.available)
  const mismatch = !manual && source?.provider && source.provider !== spec?.provider
  const usable = spec?.available && !mismatch && (spec.thinking_options.length || !effort) ? spec : null
  const validEffort = usable && (usable.thinking_options.length
    ? usable.thinking_options.some(opt => opt.id === effort) : !effort)
  // Only older offline workbenches can safely submit without an explicit model directory.
  const legacy = listing?.provider === 'fake' && listing.models === undefined && !source?.model
    && (!source?.provider || source.provider === 'fake')
  const legacyLabel = listing && listing.models === undefined && !source?.model
    ? new Map([['deepseek', 'DeepSeek · deepseek-flash'], ['gemini', 'Gemini 4 Neon'],
      ['fake', 'FakeModel · 离线']]).get(listing.provider) : null
  const target: ModelTarget | null = legacy ? {} : usable && validEffort
    ? { provider: usable.provider, model: usable.model, ...(effort ? { reasoning_effort: effort } : {}) }
    : null
  let warning = ''
  if (!target && listing) {
    if (!available) warning = '当前没有可用模型，请检查工作台配置。'
    else if (!id) warning = source ? '历史轮次未记录模型，请选择本轮模型。' : '请选择本轮模型。'
    else if (!spec) warning = id + ' 已移除，请重新选择模型。'
    else if (!usable) warning = spec.label + ' 当前不可用，请重新选择模型。'
    else warning = spec.label + ' 不支持原思考档位，请重新选择档位。'
  }
  function selectModel(nextId: string) {
    const next = models.find(item => item.id === nextId && item.available)
    if (!next) return
    setChoice({ key, id: nextId, effort: next.thinking_options.some(opt => opt.id === effort)
      ? effort ?? null : next.default_thinking ?? next.thinking_options[0]?.id ?? null })
  }
  return {
    models, usable, target, warning, available, legacyLabel, effort: validEffort ? effort : null,
    reset: () => setChoice(null), selectModel,
    selectEffort: (value: string) => {
      if (usable?.thinking_options.some(item => item.id === value))
        setChoice({ key, id: usable.id, effort: value })
    },
  }
}

export function ModelPicker({ selection, disabled, prefix = '' }: {
  selection: ReturnType<typeof useModelSelection>; disabled: boolean; prefix?: string
}) {
  const { models, usable, available, effort, selectModel, selectEffort } = selection
  if (selection.legacyLabel) return <span className="model-label">{selection.legacyLabel}</span>
  if (models.length === 1 && usable && !usable.thinking_options.length && !selection.warning)
    return <span className="model-label">{usable.label}</span>
  if (!models.length && !selection.warning) return null
  return <div className="composer-model-controls" role="group" aria-label={prefix + '模型与思考档位'}>
    <label className="inline-label composer-model">
      <select aria-label={prefix + '选择模型'} disabled={disabled || !available}
        value={usable?.id ?? ''} onChange={event => selectModel(event.target.value)}>
        {!usable && <option value="" disabled>{available ? '请选择模型' : '无可用模型'}</option>}
        {models.map(item => <option key={item.id} value={item.id} disabled={!item.available}>
          {item.label}{item.available ? '' : '（不可用）'}
        </option>)}
      </select>
    </label>
    {usable && usable.thinking_options.length > 0 && <label className="inline-label composer-thinking">
      <select aria-label={prefix + '思考档位'} disabled={disabled}
        value={effort ?? ''} onChange={event => selectEffort(event.target.value)}>
        {!effort && <option value="" disabled>请选择档位</option>}
        {usable.thinking_options.map(opt => <option key={opt.id} value={opt.id}>{opt.label}</option>)}
      </select>
    </label>}
  </div>
}
