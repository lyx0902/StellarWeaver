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
      id: 'gemini-helium',
      provider: 'gemini',
      model: 'gemini-helium',
      label: 'Gemini Helium',
      available: true,
      thinking_options: [
        { id: 'minimal', label: 'minimal' },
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
    prompt: 'check with helium',
    status: 'active',
    mode: 'auto',
    provider: 'gemini',
    model: 'gemini-helium',
    reasoning_effort: 'minimal',
    job_state: 'running',
    isolated: true,
    can_continue: true,
    created_at: '2026-12-19T11:30:00Z',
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
          project_preferences: {other:{model:'gemini-helium',efforts:{'gemini-helium':'minimal'},mode:'read-only'}},
          workspaces: [{ id: 'project', kind: 'project', label: '项目', path: 'D:/Projects/Demo' },
            {id:'other',kind:'project',label:'其他项目'}],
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

  const workspace=page.locator('.composer-workspace select')
  const mode=page.locator('.composer-mode select')
  await page.locator('#prompt').fill('保留我的文本')
  await modelSelect.selectOption('gemini-4-neon')
  await mode.selectOption('repair')
  await workspace.selectOption('other')
  await expect(modelSelect).toHaveValue('gemini-helium')
  await expect(thinkingSelect).toHaveValue('minimal')
  await expect(mode).toHaveValue('read-only')
  await workspace.selectOption('project')
  await expect(modelSelect).toHaveValue('deepseek-flash')
  await expect(mode).toHaveValue('auto')
  await expect(page.locator('#prompt')).toHaveValue('保留我的文本')
  // Choose DeepSeek Flash 'max', then switch to Gemini 4 Neon -> resets to Neon's default 'high'
  await thinkingSelect.selectOption('max')
  await expect(thinkingSelect).toHaveValue('max')
  await modelSelect.selectOption('gemini-4-neon')
  await expect(thinkingSelect.locator('option')).toHaveText(['low', 'medium', 'high', 'extra high'])
  await expect(thinkingSelect).toHaveValue('high')

  // Select 'extra high' (xhigh) on Neon, then switch to Helium -> preserves 'xhigh' and exposes 'minimal'
  await thinkingSelect.selectOption('xhigh')
  await modelSelect.selectOption('gemini-helium')
  await expect(thinkingSelect.locator('option')).toHaveText(['minimal', 'low', 'medium', 'high', 'extra high'])
  await expect(thinkingSelect).toHaveValue('xhigh')

  // Select 'minimal' on Helium, then switch back to Neon -> Neon lacks 'minimal', resets to 'high'
  await thinkingSelect.selectOption('minimal')
  await expect(thinkingSelect).toHaveValue('minimal')
  await modelSelect.selectOption('gemini-4-neon')
  await expect(thinkingSelect).toHaveValue('high')

  // Switch back to Helium and pick 'minimal' before submitting
  await modelSelect.selectOption('gemini-helium')
  await thinkingSelect.selectOption('minimal')

  // Submit task and verify exact provider/model/reasoning_effort sent
  await page.getByPlaceholder(/输入任务|描述/).fill('check with helium')
  await page.getByRole('button', { name: '运行任务' }).click()
  await expect.poll(() => submitted.length).toBe(1)
  expect(submitted[0]).toMatchObject({
    provider: 'gemini',
    model: 'gemini-helium',
    reasoning_effort: 'minimal',
  })

  // While active, selectors lock as disabled and show the active run's model & thinking level
  await expect(modelSelect).toBeDisabled()
  await expect(thinkingSelect).toBeDisabled()
  await expect(modelSelect).toHaveValue('gemini-helium')
  await expect(thinkingSelect).toHaveValue('minimal')
  // The external recipient depends on the search tool, independently of the model.
  const approval = page.getByRole('region', { name: '待审批操作' })
  await expect(approval).toContainText('发送给 Tavily')
  await expect(approval).toContainText('src/demo.py example')
  await expect(approval.getByRole('button', { name: '批准一次' })).toBeVisible()
})

for (const scenario of ['retired', 'unavailable', 'no models', 'old effort', 'mixed', 'unknown', 'feedback', 'single', 'changed during draft', 'valid fork']) {
  test('historical model protection / ' + scenario, async ({ page }) => {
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
        id: 'gemini-helium',
        provider: 'gemini',
        model: 'gemini-helium',
        label: 'Gemini Helium',
        available: true,
        thinking_options: [
          { id: 'minimal', label: 'minimal' },
          { id: 'low', label: 'low' },
          { id: 'medium', label: 'medium' },
          { id: 'high', label: 'high' },
          { id: 'xhigh', label: 'extra high' },
        ],
        default_thinking: 'high',
      },
    ]
    if (scenario === 'single') models.splice(1)
    if (scenario === 'unavailable') models[1].available = false
    if (scenario === 'no models') models.forEach(item => { item.available = false })
    const legacyRun = {
      run_id: 'legacy-run-1',
      session_id: 'legacy-sess-1',
      workspace_id: 'project',
      prompt: 'old hydrogen run',
      status: 'completed',
      mode: 'read-only',
      provider: 'gemini',
      model: scenario === 'unknown' ? null : ['unavailable', 'old effort', 'valid fork'].includes(scenario)
        ? 'gemini-helium' : 'gemini-4-hydrogen',
      reasoning_effort: scenario === 'old effort' ? 'max' : 'high',
      can_fork: true,
      has_report: scenario === 'feedback',
      job_state: 'completed',
      isolated: true,
      can_continue: true,
      created_at: '2026-12-17T10:00:00Z',
      inputs: [],
    }

    await page.route('**/api/v1/**', async route => {
      const path = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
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
      if (path === 'threads') {
        return route.fulfill({
          json: [
            {
              session_id: legacyRun.session_id,
              workspace_id: 'project',
              title: 'Old Hydrogen Thread',
              latest_run_id: legacyRun.run_id,
              status: 'completed',
              mode: 'read-only',
              updated_at: legacyRun.created_at,
              archived: false,
              is_review: false,
              model: 'gemini-4-hydrogen',
              reasoning_effort: 'high',
            },
          ],
        })
      }
      if (route.request().method() === 'POST') {
        submitted.push(route.request().postDataJSON())
        if (scenario === 'changed during draft') models[0].available = false
        return route.fulfill({ status: 422, json: { detail: 'fixture safe rejection' } })
      }
      if (path === 'runs/legacy-run-1/report') return route.fulfill({ json: {
        run_id: legacyRun.run_id, verification: 'stale', patches: [], checks: [],
        review: { base: 'head', files: [{ path: 'app.py', header: '--- app.py',
          hunks: [{ id: 'a'.repeat(64), diff: '@@ -1 +1 @@\n-old\n+new\n' }] }] },
      } })
      if (path === 'runs') return route.fulfill({ json: scenario === 'mixed'
        ? [{ ...legacyRun, run_id: 'later', model: 'gemini-helium', reasoning_effort: 'minimal' }, legacyRun]
        : [legacyRun] })
      if (path === 'runs/legacy-run-1') return route.fulfill({ json: legacyRun })
      if (path === 'runs/legacy-run-1/events') return route.fulfill({ contentType: 'text/event-stream', body: '' })
      if (path.startsWith('skills')) return route.fulfill({ json: { skills: [], unavailable: [] } })
      return route.abort()
    })

    await page.goto('/?run=legacy-run-1')
    await page.getByLabel('访问令牌').fill('fixture-token')
    await page.getByRole('button', { name: '连接', exact: true }).click()

    const modelSelect = page.getByLabel('选择模型', { exact: true })
    const thinkingSelect = page.getByLabel('思考档位', { exact: true })
    const composer = page.locator('#prompt')
    await composer.fill('preserve draft')
    const send = page.locator('.composer-submit button.primary')
    if (scenario === 'valid fork') {
      await expect(modelSelect).toHaveValue('gemini-helium')
      await modelSelect.selectOption('deepseek-flash')
      await page.getByRole('button', { name: '从此轮分叉' }).click()
      await expect(page.getByLabel('分叉选择模型')).toHaveValue('gemini-helium')
      await expect(page.getByLabel('分叉思考档位')).toHaveValue('high')
      return
    }
    if (scenario === 'mixed') {
      await expect(modelSelect).toHaveValue('gemini-helium')
      await expect(thinkingSelect).toHaveValue('minimal')
    } else {
      await expect(send).toBeDisabled()
      await composer.press('Enter')
      expect(submitted).toHaveLength(0)
    }
    if (scenario === 'retired') {
      await expect(page.getByText(/gemini-4-hydrogen 已移除/)).toBeVisible()
      await page.reload()
      await expect(modelSelect).toHaveValue('')
      await composer.fill('preserve draft')
    }
    if (scenario === 'old effort') {
      await expect(thinkingSelect).toHaveValue('')
      await thinkingSelect.selectOption('medium')
      await expect(send).toBeEnabled()
      return
    }
    if (scenario === 'no models') {
      await expect(modelSelect).toBeDisabled()
      await expect(page.getByText(/当前没有可用模型/)).toBeVisible()
      return
    }
    if (scenario === 'feedback') {
      await page.getByRole('button', { name: '运行详情', exact: true }).click()
      await page.locator('.diff-file summary').click()
      await page.getByRole('button', { name: '反馈此改动块' }).click()
      await page.getByLabel('审阅意见').fill('keep feedback')
      const button = page.getByRole('button', { name: '发送到原线程并修订' })
      await expect(button).toBeDisabled()
      await page.getByLabel('反馈选择模型').selectOption('gemini-helium')
      await page.getByLabel('反馈思考档位').selectOption('minimal')
      await button.click()
      await expect.poll(() => submitted.length).toBe(1)
      expect(submitted[0]).toMatchObject({ text: 'keep feedback', hunk: 'a'.repeat(64),
        provider: 'gemini', model: 'gemini-helium', reasoning_effort: 'minimal' })
      await expect(page.getByLabel('审阅意见')).toHaveValue('keep feedback')
      return
    }
    if (scenario !== 'mixed') {
      await expect(modelSelect).toHaveValue('')
      await modelSelect.selectOption('deepseek-flash')
      await expect(send).toBeEnabled()
      await expect(composer).toHaveValue('preserve draft')
      await send.click()
      await expect.poll(() => submitted.length).toBe(1)
      expect(submitted[0]).toMatchObject({ model: 'deepseek-flash', provider: 'deepseek',
        session_id: legacyRun.session_id, prompt: 'preserve draft' })
      if (scenario === 'changed during draft') {
        await expect(modelSelect).toHaveValue('')
        await expect(composer).toHaveValue('preserve draft')
        await expect(send).toBeDisabled()
        await modelSelect.selectOption('gemini-helium')
        await expect(send).toBeEnabled()
        expect(submitted).toHaveLength(1)
      }
      if (scenario !== 'retired') return
    }
    await expect(page.locator('.turn-model').filter({ hasText: 'gemini-4-hydrogen' })).toBeVisible()
    await page.getByRole('button', { name: '从此轮分叉' }).click()
    await page.getByLabel('新任务说明').fill('fork old turn')
    const fork = page.getByRole('button', { name: '创建分支线程' })
    await expect(fork).toBeDisabled()
    await page.getByLabel('分叉选择模型').selectOption('gemini-helium')
    await page.getByLabel('分叉思考档位').selectOption('low')
    await fork.click()
    await expect(page.getByRole('dialog').getByText(/fixture safe rejection/)).toBeVisible()
    expect(submitted.at(-1)).toMatchObject({ fork_from_run_id: legacyRun.run_id,
      provider: 'gemini', model: 'gemini-helium', reasoning_effort: 'low' })
    await expect(page.getByLabel('新任务说明')).toHaveValue('fork old turn')
    await page.getByRole('button', { name: '取消', exact: true }).click()
    await expect(modelSelect).toHaveValue(scenario === 'mixed' ? 'gemini-helium' : 'deepseek-flash')
  })
}
