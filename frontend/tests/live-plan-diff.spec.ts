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
