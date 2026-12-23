import { expect, test } from '@playwright/test'

test('non-focused history turn and focused turn render identical resolved primary answer and separated supplements', async ({ page }) => {
  const fullReview = '# Task2_v2.py 代码审查报告\n\n核心发现：修复 Alpha-Beta 等值剪枝与置换表命中。'
  const clarification = 'R1 中的路径在当前工作区不存在，无需创建或修改。'
  const followUpAnswer = '已完成 Task2_v2.py 全部优化并验证通过。'

  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url())
    const path = url.pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') return route.fulfill({ json: {
      provider: 'gemini', context_window_tokens: 200000, repair_enabled: true, settings_enabled: true,
      workspaces: [{ id: 'ws-ict', kind: 'project', label: 'ICT' }],
      preferences: { profile: 'existing', overrides: {}, requirement_gate_mode: 'smart', mode: 'auto', history: 'history',
        auto_title: true, auto_scroll: true, collapse: true, focus: true, model: null, efforts: {}, native_search: true, tavily: true },
    } })
    if (path === 'threads') return route.fulfill({ json: [
      { run_id: 'run-b', session_id: 'sess-1', workspace_id: 'ws-ict', title: 'Task2 优化', status: 'completed', needs_approval: false, is_review: false },
    ] })
    if (path === 'runs') return route.fulfill({ json: [
      {
        run_id: 'run-b', session_id: 'sess-1', status: 'completed', prompt: '直接开始修改 Task2_v2.py',
        final_text: followUpAnswer,
      },
      {
        run_id: 'run-a', session_id: 'sess-1', status: 'completed', prompt: '请你读取我的Task2_v2.py，看看哪里还能优化提升',
        final_text: fullReview,
        answer_selection: { schema_version: 1, source: 'legacy_events', mode: 'preserved_primary', reason: 'clarification_only', primary_seq: 20, reminded_seq: 21, followup_seq: 23 },
        system_supplements: [{ kind: 'requirement_gate', content: clarification, prominent: false, seq: 23 }],
      },
    ] })
    if (path === 'runs/run-b') return route.fulfill({ json: {
      run_id: 'run-b', session_id: 'sess-1', workspace_id: 'ws-ict', status: 'completed',
      prompt: '直接开始修改 Task2_v2.py', final_text: followUpAnswer, can_continue: true,
      outcome: { run_status: 'completed', final_text: followUpAnswer },
    } })
    if (path === 'runs/run-b/events') return route.fulfill({ json: [
      { seq: 30, session_id: 'sess-1', run_id: 'run-b', type: 'assistant.completed', schema_version: 1, payload: { content: followUpAnswer, has_tools: false } },
    ] })
    if (path === 'runs/run-a') return route.fulfill({ json: {
      run_id: 'run-a', session_id: 'sess-1', workspace_id: 'ws-ict', status: 'completed',
      prompt: '请你读取我的Task2_v2.py，看看哪里还能优化提升', final_text: fullReview, can_continue: true,
      answer_selection: { schema_version: 1, source: 'legacy_events', mode: 'preserved_primary', reason: 'clarification_only', primary_seq: 20, reminded_seq: 21, followup_seq: 23 },
      system_supplements: [{ kind: 'requirement_gate', content: clarification, prominent: false, seq: 23 }],
      outcome: {
        run_status: 'completed', final_text: fullReview,
        answer_selection: { schema_version: 1, source: 'legacy_events', mode: 'preserved_primary', reason: 'clarification_only', primary_seq: 20, reminded_seq: 21, followup_seq: 23 },
        system_supplements: [{ kind: 'requirement_gate', content: clarification, prominent: false, seq: 23 }],
      },
    } })
    if (path === 'runs/run-a/events') return route.fulfill({ json: [
      { seq: 20, session_id: 'sess-1', run_id: 'run-a', type: 'assistant.completed', schema_version: 1, payload: { content: fullReview, has_tools: false } },
      { seq: 21, session_id: 'sess-1', run_id: 'run-a', type: 'requirement_gate.reminded', schema_version: 1, payload: { gap_count: 1, gap_codes: ['UNVERIFIED_DELIVERABLE_PATH'] } },
      { seq: 23, session_id: 'sess-1', run_id: 'run-a', type: 'assistant.completed', schema_version: 1, payload: { content: clarification, has_tools: false } },
    ] })
    if (path === 'settings') return route.fulfill({ json: {
      revision: 2,
      preferences: { profile: 'custom', overrides: { max_retries: 4 }, requirement_gate_mode: 'smart', mode: 'auto', history: 'history',
        auto_title: true, auto_scroll: true, collapse: true, focus: true, model: null, efforts: {}, native_search: true, tavily: true },
      requirement_gate: { requested: 'smart', effective: 'smart', source: 'explicit', reason: null },
      deployment: { requirement_completion_gate: true, max_retries: 4, fresh_tool_rounds: 2 },
      effective: { requirement_completion_gate: true, max_retries: 4, fresh_tool_rounds: 2 },
      builtin: { requirement_completion_gate: true, max_retries: 4, fresh_tool_rounds: 2 },
      profiles: { standard: {}, enhanced: {} },
      bounds: { max_retries: [0, 8], fresh_tool_rounds: [1, 8] },
      models: [], default_model: 'deepseek-flash', vault: false, online: true,
      keys: { deepseek: { personal: false, shared: true, suffix: null }, gemini: { personal: false, shared: true, suffix: null }, tavily: { personal: false, shared: false, suffix: null } },
      probe: {}, last: null,
    } })
    return route.fulfill({ json: [] })
  })

  // Open run-b: run-a is non-focused (no events loaded for run-a) yet must show fullReview + folded supplement!
  await page.goto('/?run=run-b')
  await expect(page.getByText(/核心发现：修复 Alpha-Beta 等值剪枝/)).toBeVisible()
  await expect(page.getByText('系统验收补充 · 1 条')).toBeVisible()
  await expect(page.getByText(followUpAnswer)).toBeVisible()

  // Switch focus to run-a: even with late assistant.completed (clarification) in events, primary MUST remain fullReview!
  await page.getByRole('button', { name: '查看本轮过程' }).click()
  await expect(page.getByText(/核心发现：修复 Alpha-Beta 等值剪枝/)).toBeVisible()
  await expect(page.getByText('系统验收补充 · 1 条')).toBeVisible()

  // Settings page exposes single 4-mode select and hides legacy requirement_completion_gate boolean switch.
  await page.getByRole('button', { name: '设置' }).click()
  await page.getByRole('button', { name: 'Agent 能力' }).click()
  await expect(page.getByLabel('需求完成检查模式')).toHaveValue('smart')
  await expect(page.getByText('SW_WEB_REQUIREMENT_COMPLETION_GATE')).toHaveCount(0)
})
