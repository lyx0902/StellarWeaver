import { expect, test } from '@playwright/test'

test('composer model selector and thinking-level selector adapt per model, submit selected config, and lock while active', async ({ page }) => {
  const submitted: Record<string, unknown>[] = []
  const models = [
    {
      id: 'deepseek-flash',
      provider: 'deepseek',
      model: 'deepseek-flash',
      label: 'DeepSeek Flash',
      available: true,
      thinking_options: [
        { id: 'off', label: 'null' },
        { id: 'low', label: 'low' },
        { id: 'high', label: 'high' },
        { id: 'max', label: 'max' },
      ],
      default_thinking: 'high',
    },
    {
      id: 'gemini-4-neon',
      provider: 'gemini',
      model: 'gemini-4-neon',
      label: 'Gemini 4 Neon',
      available: true,
      thinking_options: [
        { id: 'low', label: 'low' },
        { id: 'medium', label: 'medium' },
        { id: 'high', label: 'high' },
        { id: 'xhigh', label: 'extra high' },
      ],
      default_thinking: 'high',
    },
    {
      id: 'gemini-4-hydrogen',
      provider: 'gemini',
      model: 'gemini-4-hydrogen',
      label: 'Gemini 4 Hydrogen',
      available: true,
      thinking_options: [
        { id: 'low', label: 'low' },
        { id: 'medium', label: 'medium' },
        { id: 'high', label: 'high' },
        { id: 'xhigh', label: 'extra high' },
      ],
      default_thinking: 'high',
    },
  ]
  const activeRun = {
    run_id: 'model-run-1',
    session_id: 'model-sess-1',
    workspace_id: 'project',
    prompt: 'check with hydrogen',
    status: 'active',
    mode: 'auto',
    provider: 'gemini',
    model: 'gemini-4-hydrogen',
    reasoning_effort: 'xhigh',
    job_state: 'running',
    isolated: true,
    can_continue: true,
    created_at: '2026-12-17T11:30:00Z',
    pending_approval: {
      tool: 'tav_search', query: 'src/demo.py example', expires_at: '2030-12-17T11:35:00Z',
    },
    inputs: [],
  }

  await page.route('**/api/v1/**', async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { bearer: true, oidc: false, password: false } })
    if (path === 'workspaces') {
      return route.fulfill({
        json: {
          provider: 'deepseek',
          default_model: 'deepseek-flash',
          models,
          repair_enabled: true,
          isolated: true,
          context_window_tokens: 200000,
          workspaces: [{ id: 'project', kind: 'project', label: '项目', path: 'D:/Projects/Demo' }],
        },
      })
    }
    if (path === 'threads') return route.fulfill({ json: [] })
    if (path === 'runs' && req.method() === 'POST') {
      submitted.push(req.postDataJSON() as Record<string, unknown>)
      return route.fulfill({ status: 202, json: { run_id: activeRun.run_id, session_id: activeRun.session_id } })
    }
    if (path === 'runs' && req.method() === 'GET') {
      return route.fulfill({ json: [activeRun] })
    }
    if (path === 'runs/model-run-1') return route.fulfill({ json: activeRun })
    if (path === 'runs/model-run-1/events') {
      return route.fulfill({ contentType: 'text/event-stream', body: '' })
    }
    if (path.startsWith('skills')) return route.fulfill({ json: { skills: [], unavailable: [] } })
    return route.abort()
  })

  await page.goto('/')
  await page.getByLabel('访问令牌').fill('fixture-token')
  await page.getByRole('button', { name: '连接', exact: true }).click()

  const modelSelect = page.getByLabel('选择模型', { exact: true })
  const thinkingSelect = page.getByLabel('思考档位', { exact: true })
  await expect(modelSelect).toBeVisible()
  await expect(thinkingSelect).toBeVisible()
  await expect(modelSelect).toHaveValue('deepseek-flash')
  await expect(thinkingSelect).toHaveValue('high')
  await expect(thinkingSelect.locator('option')).toHaveText(['null', 'low', 'high', 'max'])

  // Choose DeepSeek Flash 'max', then switch to Gemini 4 Neon -> resets to Neon's default 'high'
  await thinkingSelect.selectOption('max')
  await expect(thinkingSelect).toHaveValue('max')
  await modelSelect.selectOption('gemini-4-neon')
  await expect(thinkingSelect.locator('option')).toHaveText(['low', 'medium', 'high', 'extra high'])
  await expect(thinkingSelect).toHaveValue('high')

  // Select '极高思考' (xhigh) on Neon, then switch to Hydrogen -> preserves 'xhigh'
  await thinkingSelect.selectOption('xhigh')
  await modelSelect.selectOption('gemini-4-hydrogen')
  await expect(thinkingSelect).toHaveValue('xhigh')

  // Submit task and verify exact provider/model/reasoning_effort sent
  await page.getByPlaceholder(/输入任务|描述/).fill('check with hydrogen')
  await page.getByRole('button', { name: '运行任务' }).click()
  await expect.poll(() => submitted.length).toBe(1)
  expect(submitted[0]).toMatchObject({
    provider: 'gemini',
    model: 'gemini-4-hydrogen',
    reasoning_effort: 'xhigh',
  })

  // While active, selectors lock as disabled and show the active run's model & thinking level
  await expect(modelSelect).toBeDisabled()
  await expect(thinkingSelect).toBeDisabled()
  await expect(modelSelect).toHaveValue('gemini-4-hydrogen')
  await expect(thinkingSelect).toHaveValue('xhigh')
  // The external recipient depends on the search tool, independently of the model.
  const approval = page.getByRole('region', { name: '待审批操作' })
  await expect(approval).toContainText('发送给 Tavily')
  await expect(approval).toContainText('src/demo.py example')
  await expect(approval.getByRole('button', { name: '批准一次' })).toBeVisible()
})
