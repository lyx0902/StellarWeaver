import { expect, test } from '@playwright/test'

test('active composer queues, edits, restores, withdraws and steers the same run', async ({ page }) => {
  const run = {
    run_id: 'current', session_id: 'thread', workspace_id: 'project', status: 'active',
    title: '项目检查', prompt: '检查项目', mode: 'read-only', job_state: 'running', can_continue: true,
  }
  const inputs: { id: string; content: string; kind: string; version: number; state: string }[] = []
  const posted: string[] = []
  let finish!: () => void
  const done = new Promise<void>(resolve => { finish = resolve })
  await page.route('**/api/v1/**', async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') return route.fulfill({ json: { provider: 'fake', repair_enabled: false, context_window_tokens: 200000,
      workspaces: [{ id: 'project', kind: 'project', label: '项目' }] } })
    if (path === 'threads' || path === 'runs') return route.fulfill({ json: [run] })
    if (path === 'runs/current') return route.fulfill({ json: { ...run, inputs } })
    if (path === 'runs/current/events') {
      await done
      return route.fulfill({ contentType: 'text/event-stream', body: 'data: ' + JSON.stringify({
        run_id: run.run_id, session_id: run.session_id, seq: 1, schema_version: 1,
        type: 'input.injected', payload: { id: inputs[0].id },
      }) + '\n\n' })
    }
    if (path === 'runs/current/inputs') {
      if (request.method() === 'GET') return route.fulfill({ json: inputs })
      const { content, kind, client_message_id } = request.postDataJSON()
      posted.push(kind)
      inputs.push({ id: client_message_id, content, kind, version: 1, state: 'pending' })
      return route.fulfill({ status: 202, json: inputs.at(-1) })
    }
    if (path.startsWith('runs/current/inputs/')) {
      if (request.method() === 'PATCH') {
        expect(request.postDataJSON().version).toBe(1)
        inputs[0].content = request.postDataJSON().content
        inputs[0].version++
      } else {
        expect(request.url()).toContain('?version=2')
        inputs.pop()
      }
      return route.fulfill({ status: 204 })
    }
    return route.abort()
  })
  await page.goto('/?run=current')
  const field = page.locator('#prompt')
  await expect(page.getByRole('button', { name: '立即补充' })).toBeVisible()
  await field.fill('写测试')
  await field.press('Control+Enter')
  await expect(page.getByText('写测试', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '编辑', exact: true }).click()
  await page.getByLabel('编辑排队消息').fill('检查测试')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('检查测试', { exact: true })).toBeVisible()
  await page.reload()
  await page.getByRole('button', { name: '撤回', exact: true }).click()
  await expect(page.getByLabel('运行消息队列')).toHaveCount(0)
  await field.fill('只看代码')
  await field.press('Enter')
  await expect(page.getByText('待补充')).toBeVisible()
  expect(posted).toEqual(['follow_up', 'steer'])
  inputs[0].state = 'requested'
  run.status = 'completed'
  finish()
  await expect(page.getByText(/你 · 追加指令 · 已随模型请求发送/)).toBeVisible()
  await expect(page.locator('.turn-user.steering')).toContainText('只看代码')
  await expect(page.getByRole('button', { name: '发送追问' })).toBeVisible()
})


test('follows only the scheduled successor and lets the owner recover paused text', async ({ page }) => {
  let completed = false
  let finish!: () => void
  const done = new Promise<void>(resolve => { finish = resolve })
  const session = { session_id: 'thread', workspace_id: 'project', mode: 'read-only',
    can_continue: true, title: '工作区测试' }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
    const first = { ...session, run_id: 'a', prompt: '检查代码', status: completed ? 'completed' : 'active',
      job_state: completed ? 'done' : 'running', inputs: [{ id: 'x', kind: 'follow_up',
        content: '运行测试', state: completed ? 'scheduled' : 'pending', next_run_id: completed ? 'b' : null }] }
    const second = { ...session, run_id: 'b', prompt: '运行测试', status: 'failed',
      inputs: [{ id: 'y', kind: 'follow_up', state: 'paused', content: '总结' }] }
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') return route.fulfill({ json: { provider: 'fake', context_window_tokens: 200000,
      workspaces: [{ id: 'project', kind: 'project', label: '项目' }] } })
    if (path === 'threads') return route.fulfill({ json: [completed ? second : first] })
    if (path === 'runs') return route.fulfill({ json: completed ? [second, first] : [first] })
    if (path === 'runs/a') return route.fulfill({ json: first })
    if (path === 'runs/b') return route.fulfill({ json: second })
    if (path === 'runs/a/events' || path === 'runs/b/events') {
      await done
      completed = true
      return route.fulfill({ contentType: 'text/event-stream', body: ': completed\n\n' })
    }
    return route.abort()
  })
  await page.goto('/?run=a')
  await expect(page.getByLabel('运行消息队列')).toContainText('运行测试')
  await page.locator('#prompt').fill('草稿')
  finish()
  await expect(page).toHaveURL(/run=b/)
  await expect(page.getByLabel('运行消息队列')).toContainText('追问已暂停')
  await page.getByRole('button', { name: '取回草稿' }).click()
  await expect(page.locator('#prompt')).toHaveValue('草稿\n总结')
})
