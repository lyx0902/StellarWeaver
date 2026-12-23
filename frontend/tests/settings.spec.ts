import { test, expect } from '@playwright/test'

test('full-page account settings, profiles, credential actions and mobile diagnostics', async ({ page }) => {
  const deployment = { task_evidence: false, max_retries: 4, fresh_tool_rounds: 2 }
  const preferences = { profile: 'existing', overrides: {}, auto_title: true, auto_scroll: true, collapse: true, focus: true,
    native_search: true, tavily: true, efforts: {}, model: null, history: 'history', mode: 'auto' }
  const key = { personal: false, shared: true, suffix: '' }
  const data = {
    admin:true, direct:true, history:[{revision:1,time:12345,before:preferences,changes:{theme:'dark'}}],
    window_limit: 200000, sync: true, writeback: true, repair: true,
    sandbox: { image:'fixture',profile:'sandbox-workspace',development:false,commands:[['python','-m','unittest']] },
    revision: 0, preferences, deployment, effective: deployment, builtin: deployment, bounds: { max_retries: [0,8], fresh_tool_rounds: [1,8] },
    profiles: { enhanced: { task_evidence: true } }, models: [], keys: { deepseek: key, gemini: key, tavily: key },
    vault: true, online: true, probe: {}, default_model: 'deepseek-flash', last: null,
  }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({ json: { password: true } })
    if (path === 'workspaces') return route.fulfill({ json: {
      provider: 'fake', context_window_tokens: 200000, repair_enabled: true, settings_enabled: true, experiment_available: true,
      workspaces: [{ id: 'project', kind: 'project', label: '仓库' }], preferences: data.preferences,
    } })
    if (path === 'settings/projects/project/revoke-direct') {
      expect(route.request().method()).toBe('POST')
      Object.assign(data.preferences, { delivery:'isolated' })
      data.revision++
      return route.fulfill({status:204})
    }
    if (path === 'settings/system/activity') return route.fulfill({json:{pending:4}})
    if (path === 'settings/system') return route.fulfill({json:{port:8787, pg_port:15434, running:1,queued:2,pending:0,
      web_health:{worker:{fresh:true, slots:2, executor:true, harness:deployment}, writer:{fresh:true}},
      archived:[], storage:{artifacts:0, snapshots:0, workspaces:0}, database_bytes:1024}})
    if (path === 'settings' && route.request().method() === 'PUT') {
      const body = route.request().postDataJSON()
      expect(body.revision).toBe(data.revision)
      if (body.preferences.delivery === 'direct') expect(body.confirm_direct).toBe(true)
      data.preferences = body.preferences
      data.revision++
      data.effective = { ...deployment, task_evidence: true }
    }
    if (path === 'settings/keys/gemini') {
      expect(route.request().postDataJSON()).toEqual({ revision: 1, action: 'replace', secret: 'fixture-secret' })
      data.keys.gemini = { personal: true, suffix: 'cret', shared: false }
      data.revision++
    }
    return route.fulfill({ json: path.startsWith('settings') ? data : [] })
  })
  await page.goto('/')
  await expect(page.getByRole('button', { name: /实验记录|查看 CLI/ })).toHaveCount(0)
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await expect(page).toHaveURL(/view=settings/)
  await page.setViewportSize({width:2050,height:1000})
  const nav = await page.getByRole('navigation', {name:'设置分类'}).boundingBox()
  expect(nav!.x).toBeLessThan(280)
  expect((await page.locator('.pref-scroll').boundingBox())!.width).toBeGreaterThan(1450)
  await page.getByRole('button',{name:'工作区与 Git'}).click()
  await page.getByRole('button',{name:/当前工作区/}).click()
  await page.getByRole('switch',{name:'包含未跟踪文件'}).click()
  await page.getByText('显示一键写回').click()
  await page.getByRole('button',{name:'上下文与预算'}).click()
  await page.getByRole('button',{name:'64k'}).click()
  await page.getByRole('button',{name:'30 分钟'}).click()
  await page.getByRole('button',{name:'安全与权限'}).click()
  await expect(page.getByText('python -m unittest')).toBeVisible()
  await page.getByRole('button',{name:'常规',exact:true}).click()
  await page.getByRole('switch', { name: '完成后自动更新会话名称' }).click()
  await page.getByRole('button', { name: 'Agent 能力' }).click()
  await page.getByRole('button', { name: /增强模式/ }).click()
  await expect(page.getByText('任务证据　关 → 开')).toBeVisible()
  await page.getByRole('button', { name: '保存设置' }).click()
  await expect(page.getByText(/已保存至 v1/)).toBeVisible()
  expect(data.preferences.auto_title).toBe(false)
  expect(data.preferences.profile).toBe('enhanced')
  expect(data.preferences).toMatchObject({window:64000, budget:{minutes:30},source:'local',untracked:true,delivery:'manual'})
  await page.getByRole('button', { name: '模型与密钥' }).click()
  await page.getByRole('button', { name: '配置密钥' }).last().click()
  await page.getByLabel('Google Gemini API Key').fill('fixture-secret')
  await page.getByRole('button', { name: '保存密钥' }).click()
  await expect(page.getByText(/•••• cret/)).toBeVisible()
  await expect(page.getByLabel('Google Gemini API Key')).toHaveCount(0)
  await page.getByText('外观与通知').click()
  await page.getByLabel('颜色主题').selectOption('dark')
  await page.getByLabel('界面密度').selectOption('compact')
  await page.getByRole('button', {name:'保存设置'}).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark')
  await expect(page.locator('html')).toHaveAttribute('data-density','compact')
  await page.getByText('配置历史',{exact:true}).click()
  await expect(page.getByText('载入此次变更前的设置')).toBeVisible()
  await page.getByText('载入此次变更前的设置').click()
  await expect(page.getByText(/恢复预览/)).toBeVisible()
  await page.getByRole('button',{name:'取消',exact:true}).click()
  await page.getByText('系统与部署').click()
  await expect(page.getByText(/127.0.0.1:15434/)).toBeVisible()
  await page.getByText('部署参数',{exact:true}).click()
  await expect(page.getByText(/SW_PG_PORT=15434/)).toBeVisible()
  const port=page.getByRole('spinbutton').first()
  await port.fill('8989')
  await page.getByRole('button',{name:'刷新状态'}).click()
  await expect(port).toHaveValue('8989')
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  await expect(port).toHaveValue('8989')
  await page.getByText('服务状态',{exact:true}).click()
  await expect(page.getByText(/等待审批 4/)).toBeVisible()
  await page.getByText('工作区与 Git').click()
  await expect(page.getByRole('radio',{name:/直接编辑原项目/})).toBeDisabled()
  await page.getByLabel('配置范围').selectOption('project')
  await page.getByText('直接编辑原项目',{exact:true}).click()
  page.once('dialog',d => d.dismiss())
  await page.getByRole('button',{name:'保存设置'}).click()
  expect(data.revision).toBe(3)
  page.once('dialog',d => d.accept())
  await page.getByRole('button',{name:'保存设置'}).click()
  await expect(page.getByText(/已保存至 v4/)).toBeVisible()
  const revoke = page.getByRole('button',{name:'撤销直接编辑授权'})
  page.once('dialog',d => d.dismiss())
  await revoke.click()
  expect(data.revision).toBe(4)
  page.once('dialog',d => d.accept())
  await revoke.click()
  await expect(revoke).toHaveCount(0)
  await expect(page.getByText(/已撤销直接编辑授权/)).toBeVisible()
  expect(data.revision).toBe(5)
  await page.setViewportSize({width:390,height:844})
  await page.getByRole('button', { name: '配置诊断' }).click()
  await page.getByLabel('筛选配置').fill('SW_WEB_TASK')
  await expect(page.getByText('SW_WEB_TASK_EVIDENCE')).toBeVisible()
  expect(await page.locator('.pref-page').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.getByRole('button', { name: '返回会话 →' }).click()
  await expect(page.getByRole('region', { name: '当前对话' })).toBeVisible()
})

test('writeback requires confirmation before queuing and displays the final receipt', async ({ page }) => {
  let status = 'ready'
  const run = { run_id:'r', session_id:'session', workspace_id:'p', mode:'auto', prompt:'change',
    status:'completed', through_seq:0, can_continue:true, isolated:true }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
    if (path === 'auth/config') return route.fulfill({json:{password:true}})
    if (path === 'workspaces') return route.fulfill({json:{ provider:'fake', isolated:true, repair_enabled:true,
      context_window_tokens:200000, workspaces:[{id:'p',label:'Project',kind:'project'}] }})
    const wb = {status, paths:['example.txt'], verified:true,cumulative:true,source_rounds:2,actions:{'example.txt':'modify'},
      detail: status==='ready'?{reason:'FILE_CONTENT_CHANGED',phase:'preflight',write_state:'not_written',
        files:[{path:'example.txt',state:'not_written',expected:'abc123',actual:'def456'}]}:undefined}
    if (path === 'runs/r') return route.fulfill({json:{...run,writeback:wb}})
    if (path === 'runs/r/writeback') {
      expect(route.request().method()).toBe('POST')
      status = 'applied'
      return route.fulfill({json:{...wb,status:'queued'}})
    }
    if (path === 'threads') return route.fulfill({json:[{...run,title:'Test'}]})
    if (path === 'runs') return route.fulfill({json:[run]})
    if (path.endsWith('/events')) return route.fulfill({body:'',contentType:'text/event-stream'})
    return route.fulfill({json:[]})
  })
  await page.goto('/?run=r')
  await expect(page.getByText(/涉及 2 轮修改/)).toBeVisible()
  await page.getByText(/查看诊断/).click()
  await expect(page.getByText(/写前 abc123/)).toBeVisible()
  page.once('dialog',d => d.dismiss())
  await page.getByRole('button',{name:'一键写回'}).click()
  expect(status).toBe('ready')
  page.once('dialog',d => d.accept())
  await page.getByRole('button',{name:'一键写回'}).click()
  await expect(page.getByText('已写回原项目')).toBeVisible()
})
