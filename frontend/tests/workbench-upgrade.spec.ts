import { expect, test } from '@playwright/test'

test('shows the persisted conversation title immediately on completion and after reload', async ({ page }) => {
  const prompt = '请把实验记录按最新时间排序，让最新的结果排在前面'
  const title = '实验记录时间倒序'
  let completed = false
  let finish!: () => void
  const completion = new Promise<void>(resolve => { finish = resolve })
  const run = { run_id: 'run', session_id: 'thread', workspace_id: 'project', prompt, mode: 'read-only' }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') return route.fulfill({ json: {
      provider: 'fake', repair_enabled: false, context_window_tokens: 200000,
      workspaces: [{ id: 'project', kind: 'project', label: '仓库' }],
    } })
    const snapshot = { ...run, status: completed ? 'completed' : 'active',
      thread_title: completed ? title : null, through_seq: completed ? 2 : 0 }
    if (path === 'runs/run') return route.fulfill({ json: snapshot })
    if (path === 'runs') return route.fulfill({ json: [snapshot] })
    if (path === 'threads') return route.fulfill({ json: [{ ...snapshot, title: completed ? title : prompt }] })
    if (path === 'runs/run/events') {
      const replay = completed
      await completion
      completed = true
      const event = (seq: number, type: string, payload: object) => 'data: ' + JSON.stringify({
        run_id: run.run_id, session_id: run.session_id, seq, schema_version: 1, type, payload,
      }) + '\n\n'
      return route.fulfill({ contentType: 'text/event-stream', body:
        event(1, 'thread.title_updated', { title: replay ? '早期标题' : title }) + event(2, 'run.completed', {}) })
    }
    return route.abort()
  })
  await page.goto('/?run=run')
  const heading = page.getByRole('heading', { level: 1 })
  const sidebar = page.getByTestId('thread-thread').locator('.thread-title')
  await expect(heading).toHaveText(prompt)
  await expect(sidebar).toHaveText(prompt)
  finish()
  await expect(heading).toHaveText(title)
  await expect(sidebar).toHaveText(title)
  await page.reload()
  await expect(heading).toHaveText(title)
  await expect(sidebar).toHaveText(title)
})

test('paginates retained output, resets context, and forks the selected historical run', async ({ page }) => {
  const original = {
    run_id: '12345678-source', session_id: 'thread', workspace_id: 'project',
    prompt: '检查原始候选', status: 'completed', mode: 'read-only', can_fork: true, isolated: true,
  }
  const reset = { ...original, run_id: 'reset-run', prompt: '以新上下文开始', can_fork: false }
  const branch = { ...original, run_id: 'branch-run', session_id: 'branch-thread',
    prompt: '检查分支候选', fork_from_run_id: original.run_id, can_fork: false }
  const submissions: Record<string, unknown>[] = []
  let runs = [original]
  await page.route('**/api/v1/**', route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') return route.fulfill({ json: {
      provider: 'fake', repair_enabled: true, isolated: true, can_submit: true,
      context_window_tokens: 200000, workspaces: [{ id: 'project', kind: 'project', label: '示例项目' }],
    } })
    if (path === 'threads') return route.fulfill({ json: [] })
    if (path === 'runs' && request.method() === 'POST') {
      const input = request.postDataJSON()
      submissions.push(input)
      const created = input.fork_from_run_id ? branch : reset
      runs = [created, ...runs]
      return route.fulfill({ json: created })
    }
    if (path === 'runs') return route.fulfill({ json: runs })
    const [, id, action] = path.split('/')
    if (!action) return route.fulfill({ json: runs.find(run => run.run_id === id) ?? original })
    if (action === 'undo') return route.fulfill({ json: { target: null } })
    if (action === 'events') return route.fulfill({ contentType: 'text/event-stream', body: id === original.run_id
      ? 'data: ' + JSON.stringify({ run_id: id, session_id: original.session_id, seq: 1, schema_version: 1,
        type: 'tool.completed', payload: { tool_name: 'run_tests', operation_id: 'check-1', archive_streams: ['stdout'] },
      }) + '\n\n' : '' })
    if (action === 'operations') {
      expect(path).toBe(`runs/${original.run_id}/operations/check-1/output`)
      expect(url.searchParams.get('stream')).toBe('stdout')
      const offset = Number(url.searchParams.get('offset'))
      return route.fulfill({ json: { stream: 'stdout', offset, complete: true, total_chars: 20,
        text: offset === 0 ? '第一段输出' : '第二段输出', next_offset: offset === 0 ? 10 : null } })
    }
    return route.abort()
  })

  await page.goto('/?run=' + original.run_id)
  await page.getByRole('button', { name: '运行详情' }).click()
  await page.getByRole('button', { name: '查看标准输出' }).click()
  await expect(page.getByText('第一段输出')).toBeVisible()
  await page.getByRole('button', { name: '下一页' }).click()
  await expect(page.getByText('第二段输出')).toBeVisible()
  await page.getByRole('button', { name: '上一页' }).click()
  await expect(page.getByText('第一段输出')).toBeVisible()
  await page.getByLabel('继续方式').selectOption('reset')
  await page.getByRole('textbox', { name: '任务说明' }).fill(reset.prompt)
  await page.getByRole('button', { name: '发送追问' }).click()
  await expect.poll(() => submissions[0]).toMatchObject({ session_id: 'thread', continuation: 'reset' })

  await page.goto('/?run=' + original.run_id)
  await page.getByRole('button', { name: '从此轮分叉' }).click()
  const dialog = page.getByRole('dialog', { name: '从此轮分叉' })
  await dialog.getByLabel('新任务说明').fill(branch.prompt)
  await dialog.getByRole('button', { name: '创建分支线程' }).click()
  await expect(page.getByText('分叉自 12345678')).toBeVisible()
  expect(submissions[1]).toMatchObject({ workspace_id: 'project', fork_from_run_id: original.run_id, mode: 'read-only' })
  expect(submissions[1]).not.toHaveProperty('session_id')
})

test('previews CLI metadata locally without displaying absolute paths or the transcript', async ({ page }) => {
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/auth/config')) return route.fulfill({ json: { password: true } })
    if (path.endsWith('/workspaces')) return route.fulfill({ json: {
      provider: 'fake', repair_enabled: false, context_window_tokens: 200000,
      workspaces: [{ id: 'chat', kind: 'chat', label: '对话' }],
    } })
    if (path.endsWith('/threads') || path.endsWith('/runs')) return route.fulfill({ json: [] })
    return route.abort()
  })
  await page.goto('/')
  await page.getByRole('button', { name: '查看 CLI 运行记录' }).click()
  const dialog = page.getByRole('dialog', { name: '查看 CLI 运行记录' })
  const session_id = 'e'.repeat(32)
  const source = { session_id, schema_version: 1, mode: 'historical', path: 'C:/private/session.sqlite3' }
  const lines = [
    { record_type: 'session', source, payload: { session_id, status: 'completed' } },
    { record_type: 'message', source, payload: { role: 'user', content: 'private transcript' } },
  ]
  await dialog.getByLabel('CLI 记录').setInputFiles({ name: 'session.jsonl', mimeType: 'application/json',
    buffer: Buffer.from(lines.map(line => JSON.stringify(line)).join('\n')) })
  await expect(dialog.getByText(session_id)).toBeVisible()
  await expect(dialog.getByText('已完成')).toBeVisible()
  await expect(dialog).not.toContainText('private transcript')
  await expect(dialog).not.toContainText('C:/private')
  await dialog.getByLabel('CLI 记录').setInputFiles({ name: 'broken.jsonl', mimeType: 'application/json', buffer: Buffer.from('{') })
  await expect(dialog.getByRole('alert')).toHaveText('文件包含无效的 JSONL。')
})

test('tracks effective settings and reverifies the whole stale candidate', async ({ page }) => {
  const run = { run_id: 'receipt-run', session_id: 'thread', workspace_id: 'project',
    status: 'completed', mode: 'repair', prompt: '更新候选', has_report: true, isolated: true }
  const receipt = {
    settings: {
      release: '0.1.0', config_sha256: 'actual-config-fingerprint', purpose: 'agent', policy: 'ask',
      model: { provider: 'fake', model: 'fake', context_window_tokens: 200000, max_output_tokens: 4096 },
      retry: { max_retries: 2 }, harness: { parallel_read_tools: true },
      budget: { cumulative_run_limits: false, member_token_quota: 'not_applied',
        guidance: 'inactive_without_run_limits', approval_ttl_seconds: 120 },
      verification: { runner: 'broker', isolation: 'sandbox-workspace', command_count: 1, config_sha256: 'runner-fingerprint' },
    },
    result: { run_status: 'completed' },
    activity: { model_requests: 2, model_failures: 0, retries_scheduled: 0, output_continuations: 0,
      context_compactions: 1, context_retries: 0, cache_prefix_divergences: 0 },
    usage: {
      input: { reported_tokens: 30, estimated_tokens: 9, reported_requests: 1, estimated_requests: 1, unknown_requests: 0 },
      output: { reported_tokens: 11, estimated_tokens: 0, reported_requests: 2, estimated_requests: 0, unknown_requests: 0 },
      cache_hit: { reported_tokens: 0, estimated_tokens: 0, reported_requests: 1, estimated_requests: 0, unknown_requests: 1 },
      cache_miss: { reported_tokens: 30, estimated_tokens: 0, reported_requests: 1, estimated_requests: 0, unknown_requests: 1 },
    },
  }
  const delivery = { run_id: run.run_id, verification: 'stale', baseline_comparable: true,
    proof: { state: 'stale', reason: 'candidate_snapshot_changed', snapshot_sha256: 'a'.repeat(64),
      patch_sha256: 'b'.repeat(64), covered_checks: 0, required_checks: 1 },
    patches: [], checks: [], review: { base: 'repository-head', files: ['a.py', 'b.py'].map(path => ({
      path, header: `--- ${path}\n`, hunks: [{ id: path, diff: '@@ -1 +1 @@\n-old\n+new\n' }],
    })) },
  }
  let reviewed: unknown
  await page.route('**/api/v1/**', route => {
    const request = route.request()
    const path = new URL(request.url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') return route.fulfill({ json: {
      provider: 'fake', repair_enabled: true, isolated: true, can_submit: true,
      context_window_tokens: 200000, workspaces: [{ id: run.workspace_id, kind: 'project', label: '示例项目' }],
    } })
    if (path === 'threads') return route.fulfill({ json: [] })
    if (path === 'runs') return route.fulfill({ json: [run] })
    const [, id, action] = path.split('/')
    if (!action) return route.fulfill({ json: { ...run, run_id: id, has_report: id === run.run_id } })
    if (action === 'undo') return route.fulfill({ json: { target: null } })
    if (action === 'events') return route.fulfill({ contentType: 'text/event-stream', body: id === run.run_id
      ? 'data: ' + JSON.stringify({ run_id: id, session_id: run.session_id,
        seq: 1, schema_version: 1, type: 'run.receipt', payload: receipt }) + '\n\n' : '' })
    if (action === 'report') return route.fulfill({ json: delivery })
    if (action === 'review') {
      reviewed = request.postDataJSON()
      return route.fulfill({ json: { ...run, run_id: 'review', is_review: true } })
    }
    return route.abort()
  })
  await page.goto('/?run=' + run.run_id)
  await page.getByRole('button', { name: '运行详情' }).click()
  await expect(page.getByText('原验证对应不同快照，当前候选需要复验。')).toBeVisible()
  const navigation = page.getByRole('navigation', { name: '运行详情视图' })
  await navigation.getByRole('button', { name: '日志' }).click()
  const card = page.getByRole('region', { name: '运行收据' })
  await expect(card.getByText('1 次压缩')).toBeVisible()
  await expect(card.getByRole('row', { name: /缓存命中/ }).getByRole('cell').first()).toHaveText('0')
  await card.getByText('生效配置和预算').click()
  await expect(card.getByText('已配置，当前运行无单次限额可计算')).toBeVisible()
  await navigation.getByRole('button', { name: '验证' }).click()
  await page.getByRole('button', { name: '在独立工作区复验完整补丁' }).click()
  await expect.poll(() => reviewed).toMatchObject({ hunks: ['a.py', 'b.py'] })
})
