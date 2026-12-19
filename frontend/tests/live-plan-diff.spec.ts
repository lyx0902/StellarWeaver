import { expect, test } from '@playwright/test'

test('renders live task plan card, topbar change badge, and live diff panel without auto-opening', async ({ page }) => {
  const run = {
    run_id: 'live-run',
    session_id: 'thread-live',
    workspace_id: 'project',
    status: 'active',
    title: '优化连接池',
    prompt: '优化数据库连接池，不要改表结构',
    mode: 'repair',
    job_state: 'running',
    can_continue: true,
    has_report: false,
  }
  const sseBody = [
    {
      run_id: run.run_id, session_id: run.session_id, seq: 1, schema_version: 1,
      type: 'plan.updated',
      payload: {
        revision: 2,
        explanation: '已按补充约束跳过表结构迁移',
        completed: 1,
        in_progress: 1,
        total: 3,
        steps: [
          { step: '检查现有连接池实现', status: 'completed' },
          { step: '调整 pool.py 最大连接数', status: 'in_progress' },
          { step: '运行单元测试验证', status: 'pending' },
        ],
      },
    },
    {
      run_id: run.run_id, session_id: run.session_id, seq: 2, schema_version: 1,
      type: 'diff.updated',
      payload: {
        revision: 1,
        base: 'abcdef1234567890',
        edits: 1,
        verification_state: 'stale',
        total_files: 2,
        total_additions: 5,
        total_deletions: 1,
        truncated: false,
        files: [
          {
            path: 'src/db/pool.py',
            status: 'modified',
            additions: 3,
            deletions: 1,
            diff: '@@ -10,2 +10,4 @@\n-MAX_POOL = 5\n+MAX_POOL = 20\n+IDLE_TIMEOUT = 30\n',
            truncated: false,
          },
          {
            path: 'tests/test_pool.py',
            status: 'added',
            additions: 2,
            deletions: 0,
            diff: '@@ -0,0 +1,2 @@\n+def test_pool_cap():\n+    assert True\n',
            truncated: false,
          },
        ],
      },
    },
  ].map(event => 'data: ' + JSON.stringify(event) + '\n\n').join('')

  let releaseEvents!: () => void
  const keepOpen = new Promise<void>(resolve => { releaseEvents = resolve })
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') {
      return route.fulfill({
        json: {
          provider: 'fake',
          repair_enabled: true,
          isolated: true,
          context_window_tokens: 200000,
          workspaces: [{ id: 'project', kind: 'project', label: '项目' }],
        },
      })
    }
    if (path === 'threads' || path === 'runs') return route.fulfill({ json: [run] })
    if (path === 'runs/live-run') return route.fulfill({ json: { ...run, inputs: [] } })
    if (path === 'runs/live-run/events') {
      return route.fulfill({ contentType: 'text/event-stream', body: sseBody })
    }
    return route.abort()
  })

  await page.goto('/?run=live-run')
  const planCard = page.getByRole('region', { name: '任务计划' })
  await expect(planCard).toBeVisible()
  await expect(planCard).toContainText('1/3')
  await expect(planCard).toContainText('已按补充约束跳过表结构迁移')
  await expect(planCard).toContainText('调整 pool.py 最大连接数')

  // Inspector must NOT auto-open; topbar badge should show file count.
  await expect(page.locator('#run-inspector')).toHaveCount(0)
  const badge = page.getByRole('button', { name: '改动 · 2' })
  await expect(badge).toBeVisible()

  await badge.click()
  const livePanel = page.getByRole('region', { name: '运行中实时改动' })
  await expect(livePanel).toBeVisible()
  await expect(livePanel).toContainText('改动后验证已过期')
  await expect(livePanel).toContainText('+5 / -1')
  await expect(livePanel).toContainText('src/db/pool.py')
  await expect(livePanel).toContainText('MAX_POOL = 20')
  await expect(livePanel).toContainText('tests/test_pool.py')
  releaseEvents()
  await keepOpen
})

test('handles unavailable live diff by preserving last valid snapshot and recovers when complete', async ({ page }) => {
  const run = {
    run_id: 'live-degrade-run',
    session_id: 'thread-degrade',
    workspace_id: 'project',
    status: 'active',
    title: '降级测试',
    prompt: '测试实时 diff 降级与恢复',
    mode: 'repair',
    job_state: 'running',
    can_continue: true,
    has_report: false,
  }
  const sseBody = [
    {
      run_id: run.run_id, session_id: run.session_id, seq: 1, schema_version: 1,
      type: 'diff.updated',
      payload: {
        revision: 1,
        base: '111111111111',
        edits: 1,
        verification_state: 'partial',
        diff_status: 'complete',
        diff_reason: null,
        total_files: 1,
        total_additions: 2,
        total_deletions: 0,
        truncated: false,
        stats_partial: false,
        files: [
          {
            path: 'src/app.py',
            status: 'modified',
            additions: 2,
            deletions: 0,
            diff: '@@ -1 +1,3 @@\n+a = 1\n+b = 2\n',
            truncated: false,
          },
        ],
      },
    },
    {
      run_id: run.run_id, session_id: run.session_id, seq: 2, schema_version: 1,
      type: 'diff.updated',
      payload: {
        revision: 2,
        base: '111111111111',
        edits: 2,
        verification_state: 'stale',
        diff_status: 'unavailable',
        diff_reason: 'time_budget_exceeded',
        total_files: 0,
        total_additions: 0,
        total_deletions: 0,
        truncated: true,
        stats_partial: true,
        files: [],
      },
    },
  ].map(event => 'data: ' + JSON.stringify(event) + '\n\n').join('')

  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') {
      return route.fulfill({
        json: {
          provider: 'fake',
          repair_enabled: true,
          isolated: true,
          context_window_tokens: 200000,
          workspaces: [{ id: 'project', kind: 'project', label: '项目' }],
        },
      })
    }
    if (path === 'threads' || path === 'runs') return route.fulfill({ json: [run] })
    if (path === 'runs/live-degrade-run') return route.fulfill({ json: { ...run, inputs: [] } })
    if (path === 'runs/live-degrade-run/events') {
      return route.fulfill({ contentType: 'text/event-stream', body: sseBody })
    }
    return route.abort()
  })

  await page.goto('/?run=live-degrade-run')
  const badge = page.getByRole('button', { name: '改动 · 1' })
  await expect(badge).toBeVisible()
  await badge.click()
  const livePanel = page.getByRole('region', { name: '运行中实时改动' })
  await expect(livePanel).toContainText('实时改动扫描超时')
  await expect(livePanel).toContainText('以下保留最近一次已知改动，可能已过期')
  await expect(livePanel).toContainText('src/app.py')
  await expect(livePanel).not.toContainText('当前工作区相对基线暂无改动')
})

test('live diff recovers cleanly from initial unavailable timeout to complete snapshot', async ({ page }) => {
  const run = {
    run_id: 'live-recover-run',
    session_id: 'live-recover-sess',
    workspace_id: 'project',
    prompt: 'recover diff after timeout',
    title: '超时恢复演示',
    status: 'running',
    mode: 'auto',
    provider: 'fake',
    created_at: '2026-12-17T10:10:00Z',
    updated_at: '2026-12-17T10:10:05Z',
    outcome: null,
    report: null,
    approvals: [],
  }
  let stage = 0
  const eventUnavailable = {
    run_id: run.run_id, session_id: run.session_id, seq: 1, schema_version: 1,
    type: 'diff.updated',
    payload: {
      revision: 1, base: '111111111111', edits: 1, verification_state: 'not_run',
      diff_status: 'unavailable', diff_reason: 'time_budget_exceeded',
      total_files: 0, total_additions: 0, total_deletions: 0, truncated: true, stats_partial: true, files: [],
    },
  }
  const eventRecovered = {
    run_id: run.run_id, session_id: run.session_id, seq: 2, schema_version: 1,
    type: 'diff.updated',
    payload: {
      revision: 2, base: '111111111111', edits: 2, verification_state: 'passed',
      diff_status: 'complete', diff_reason: null,
      total_files: 1, total_additions: 1, total_deletions: 0, truncated: false, stats_partial: false,
      files: [{ path: 'src/recovered.py', status: 'modified', additions: 1, deletions: 0, diff: '@@ -1 +1,2 @@\n+ok = True\n', truncated: false }],
    },
  }

  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') {
      return route.fulfill({
        json: {
          provider: 'fake', repair_enabled: true, isolated: true, context_window_tokens: 200000,
          workspaces: [{ id: 'project', kind: 'project', label: '项目' }],
        },
      })
    }
    if (path === 'threads' || path === 'runs') return route.fulfill({ json: [run] })
    if (path === 'runs/live-recover-run') return route.fulfill({ json: { ...run, inputs: [] } })
    if (path === 'runs/live-recover-run/events') {
      const items = stage === 0 ? [eventUnavailable] : [eventUnavailable, eventRecovered]
      const body = items.map(e => 'data: ' + JSON.stringify(e) + '\n\n').join('')
      return route.fulfill({ contentType: 'text/event-stream', body })
    }
    return route.abort()
  })

  await page.goto('/?run=live-recover-run')
  const badge = page.getByRole('button', { name: '改动 · 暂不可用' })
  await expect(badge).toBeVisible()
  await badge.click()
  const livePanel = page.getByRole('region', { name: '运行中实时改动' })
  await expect(livePanel).toContainText('实时改动扫描超时')
  await expect(livePanel).not.toContainText('当前工作区相对基线暂无改动')

  // Simulate replay/recovery with complete diff event
  stage = 1
  await page.reload()
  const recoveredBadge = page.getByRole('button', { name: '改动 · 1' })
  await expect(recoveredBadge).toBeVisible()
  await recoveredBadge.click()
  await expect(livePanel).toContainText('src/recovered.py')
  await expect(livePanel).not.toContainText('实时改动扫描超时')
})

for (const width of [1280, 375]) {
  test('live file read states, totals and recovery at ' + width + 'px', async ({ page }) => {
    await page.setViewportSize({ width, height: 850 })
    const run = {
      run_id: 'file-status', session_id: 'history', workspace_id: 'project', title: '改动统计',
      status: 'active', mode: 'repair', job_state: 'running', prompt: 'Diff state checks',
    }
    const issue = (read_status: string) => ({
      path: read_status + '.txt', status: 'added', read_status, additions: null, deletions: null, diff: '',
    })
    const good = { path: 'main.py', status: 'modified', read_status: 'ok',
      additions: 12, deletions: 3, diff: '@@ -1 +1 @@\n+updated\n' }
    const files = [good, { ...issue('empty'), additions: 0, deletions: 0 },
      ...['missing', 'unreadable', 'binary', 'too_large', 'non_regular', 'incomplete'].map(issue)]
    const snapshots = [
      { files, total_files: files.length, total_additions: 12, total_deletions: 3,
        stats_partial: true, diff_status: 'partial', diff_reason: 'file_unavailable' },
      { files: [issue('unreadable')], total_files: 1, total_additions: 0, total_deletions: 0,
        stats_partial: true, diff_status: 'partial', diff_reason: 'file_unavailable' },
      { files: [{ ...good, truncated: true }], total_files: 1, total_additions: 12, total_deletions: 3,
        stats_partial: false, truncated: true, diff_status: 'partial', diff_reason: 'size_limit' },
      { files: [], total_files: 0, total_additions: 0, total_deletions: 0,
        stats_partial: false, truncated: false, diff_status: 'complete' },
    ]
    let stage = 0
    await page.route('**/api/v1/**', async route => {
      const url = new URL(route.request().url())
      const path = url.pathname.slice('/api/v1/'.length)
      if (path === 'auth/config') return route.fulfill({ json: { password: true } })
      if (path === 'workspaces') return route.fulfill({ json: {
        provider: 'fake', repair_enabled: true, isolated: true, context_window_tokens: 200000,
        workspaces: [{ id: 'project', kind: 'project', label: '项目' }],
      } })
      if (path === 'threads' || path === 'runs') return route.fulfill({ json: [run] })
      if (path === 'runs/file-status') return route.fulfill({ json: { ...run, inputs: [] } })
      if (path === 'runs/file-status/events') {
        const frame = { run_id: run.run_id, session_id: run.session_id, seq: stage + 1,
          type: 'diff.updated', schema_version: 1, payload: { ...snapshots[stage], revision: stage + 1 } }
        const body = Number(url.searchParams.get('after')) <= stage ? 'data: ' + JSON.stringify(frame) + '\n\n' : ''
        return route.fulfill({ contentType: 'text/event-stream', body })
      }
      return route.abort()
    })
    await page.goto('/?run=file-status')
    await page.getByRole('button', { name: '改动 · 8' }).click({ timeout: 5000 })
    const panel = page.getByRole('region', { name: '运行中实时改动' })
    await expect(panel).toContainText('已统计 +12 / -3')
    await expect(panel).toContainText('行数统计不完整')
    for (const label of ['空文件', '文件已不存在', '读取失败', '二进制文件', '文件过大', '非普通文件', '差异不完整']) {
      await expect(panel.locator('.file-read-state').filter({ hasText: label })).toBeVisible()
    }
    await expect(panel).not.toContainText('+0 / -0')
    await expect(panel).not.toContainText('null')
    expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
    stage = 1
    await expect(panel).toContainText('行数未知')
    await expect(panel).not.toContainText('main.py')
    stage = 2
    await expect(panel).toContainText('该文件差异已截断')
    await expect(panel).toContainText('+12 / -3')
    await expect(panel).not.toContainText('行数统计不完整')
    await expect(panel).not.toContainText('读取失败')
    stage = 3
    await expect(panel).toContainText('当前工作区相对基线暂无改动')
    await expect(panel).not.toContainText('该文件差异已截断')
  })
}
