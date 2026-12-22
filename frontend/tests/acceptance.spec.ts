import { expect, test } from '@playwright/test'

for (const status of ['active', 'completed']) test('delivery and budget · ' + status, async ({page}) => {
  const run = {
    run_id: 'current', session_id: 'thread', workspace_id: 'project', status, title: '检查项目',
    prompt: '请检查', mode: 'read-only', has_report: status === 'completed', job_state: status === 'active' ? 'running' : 'done', can_continue: true,
  }
  const sent: unknown[] = []
  const payload = {run_id: 'current', verification: 'stale', total: 1, counts: {unverified: 1}, checks: [
      {operation_id: 'op1', tool: 'run_command', state: 'stale', observed: 'passed', exit_code: 0, categories: ['test']},
    ],
    gap_codes: [], omitted: 0, checks_omitted: 0, items: [{id: 'R1', label: '验证要求', source_index: 0,
      status: 'unverified', categories: ['test'], operations: ['op1'], reason_codes: ['STALE_VERIFICATION']}]}
  const events = status === 'active' ? [{seq: 1, type: 'budget.updated', payload: {targets: {minutes: 30}, revision: 1}}]
    : [{seq: 8,type: 'run.completed',payload:{}}, {seq: 7,type:'acceptance.finalized',payload},
       {seq: 7,type:'acceptance.finalized',payload}, {seq: 4,type:'acceptance.finalized',payload:{...payload,verification:'passed'}}]
  await page.route('**/api/v1/**', async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({json:{password:true}})
    if (path === 'workspaces') return route.fulfill({json:{provider:'fake',repair_enabled:false,context_window_tokens:200000,
      workspaces:[{id:'project',kind:'project',label:'项目'}]}})
    if (path === 'runs' || path === 'threads') {
      if (req.method() === 'POST') sent.push(req.postDataJSON())
      return route.fulfill({json:[run]})
    }
    if (path === 'runs/current') return route.fulfill({json:{...run, inputs:[]}})
    if (path === 'runs/current/inputs') return route.fulfill({json:[]})
    if (path === 'runs/current/report') return route.fulfill({json:{
      run_id: 'current', verification: 'stale', scope:'worktree', patches: [], changed_paths: [], baseline_comparable: true,
      checks:[{operation_id:'op1',state:'stale',observed:'passed',exit_code:0,argv:['pytest','tests/demo.py'],
        cwd:'.',stdout:'3 passed',stderr:''}],
    }})
    if (path === 'runs/current/events') return route.fulfill({contentType:'text/event-stream',
      body:events.map(event=>'data: '+JSON.stringify({...event,run_id:'current',session_id:'thread',schema_version:1})+'\n\n').join('')})
    if (path === 'runs/current/budget') {
      sent.push(req.postDataJSON())
      return route.fulfill({json:{revision:2,targets:{minutes:60}}})
    }
    return route.abort()
  })
  await page.goto('/?run=current')
  if (status === 'active') {
    await page.getByText(/软预算.*30/).click()
    await page.getByRole('button',{name:'60 分钟'}).click()
    await page.getByRole('button',{name:'更新预算'}).click()
    await expect(page.getByText(/已更新，下次请求前生效/)).toBeVisible()
    expect(sent).toEqual([{revision:1,targets:{minutes:60}}])
  } else {
    const link = page.getByRole('button',{name:/验收 · 验证已过期/})
    await expect(link).toHaveCount(1)
    await expect(page.locator('#run-inspector')).toHaveCount(0)
    await page.locator('#prompt').fill('已写草稿')
    await link.click()
    await expect(page.getByRole('heading',{name:'任务验收'})).toBeVisible()
    await expect(page.getByText(/最后修改后尚未复验/)).toBeVisible()
    await page.getByRole('button',{name:/run_command.*已过期/}).first().click()
    await expect(page.locator('#check-op1 pre')).toContainText('tests/demo.py')
    await page.getByRole('button',{name:'验收',exact:true}).click()
    await page.getByRole('button',{name:'继续处理缺口'}).click()
    await expect(page.locator('#prompt')).toHaveValue(/已写草稿\n请核对/)
    expect(sent).toEqual([])
    await page.reload()
    await expect(link).toHaveCount(1)
  }
})
