import { expect, test } from '@playwright/test'

test('project alias editing and composer controls at desktop and mobile widths', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 })
  const path = 'D:/Projects/' + 'a-long-project-segment/'.repeat(12) + 'research'
  const id = 'project'
  const label = 'research'
  const renamed = '研究工作区'
  const username = 'Layout Admin'
  const run = {
    run_id: 'layout-run', session_id: 'layout-session', workspace_id: id,
    status: 'completed', mode: 'read-only', prompt: '布局测试', final_text: '已完成。',
    context_window_tokens: 100000,
  }
  let alias: string | null = null
  let loggedOut = false
  await page.route('**/api/v1/**', route => {
    const resource = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
    switch (resource) {
      case 'auth/config':
        return route.fulfill({ json: { oidc: false, bearer: false, password: true } })
      case 'auth/logout':
        expect(route.request().method()).toBe('POST')
        loggedOut = true
        return route.fulfill({ status: 204 })
      case 'workspaces':
        if (loggedOut) return route.fulfill({ status: 401, json: { detail: '请先登录。' } })
        return route.fulfill({ json: {
          provider: 'deepseek', repair_enabled: true, can_submit: true, manage_workspaces: true,
          account: { name: username, role: 'admin' },
          context_window_tokens: 200000, workspaces: [
            { id, path, label: alias ?? label, alias, default_label: label, kind: 'project' },
            { id: 'chat', kind: 'chat', label: '普通对话' },
          ],
        } })
      case 'workspaces/' + id:
        expect(route.request().method()).toBe('PATCH')
        alias = route.request().postDataJSON().alias || null
        return route.fulfill({ json: { alias, label: alias ?? label } })
      case 'threads':
        return route.fulfill({ json: [] })
      case 'skills':
        return route.fulfill({ json: { skills: [], sources: [], errors: [] } })
      case 'runs':
        return route.fulfill({ json: [run] })
      case 'runs/' + run.run_id:
        return route.fulfill({ json: run })
      case 'runs/' + run.run_id + '/events': {
        const frame = (seq: number, type: string, payload: object) => 'data: ' + JSON.stringify({
          seq, type, payload, schema_version: 1, run_id: run.run_id, session_id: run.session_id,
        }) + '\n\n'
        return route.fulfill({ contentType: 'text/event-stream', body:
          frame(1, 'model.started', { request_index: 1, input_tokens: 1000 }) +
          frame(2, 'model.completed', { request_index: 1, input_tokens: 1234, input_estimated: false }) +
          frame(3, 'tool.completed', { tool_name: 'load_skill', status: 'ok', skill_name: 'python-tests', skill_source: 'Agents' }),
        })
      }
      default:
        return route.abort()
    }
  })

  await page.goto('/?run=' + run.run_id)
  const accountRow = page.locator('.sidebar-account')
  const audit = accountRow.getByRole('button', { name: '审计与用量', exact: true })
  const account = accountRow.locator('.account-name')
  const logout = accountRow.getByRole('button', { name: '退出登录', exact: true })
  await expect(account).toHaveText(username)
  await expect(logout).toHaveClass(/sign-out/)
  await expect(logout).toHaveAccessibleName('退出登录')
  await expect(logout).not.toContainText('退出登录')
  await expect(logout.locator('svg, [aria-hidden="true"]').first()).toBeVisible()
  const [auditBox, accountBox, logoutBox] = await Promise.all([audit.boundingBox(), account.boundingBox(), logout.boundingBox()])
  const centerY = (box: { y: number; height: number }) => box.y + box.height / 2
  expect(auditBox!.x + auditBox!.width).toBeLessThanOrEqual(accountBox!.x)
  expect(accountBox!.x + accountBox!.width).toBeLessThanOrEqual(logoutBox!.x)
  expect(Math.abs(centerY(auditBox!) - centerY(accountBox!))).toBeLessThan(3)
  expect(Math.abs(centerY(accountBox!) - centerY(logoutBox!))).toBeLessThan(3)

  const edit = page.getByRole('button', { name: '修改 research 的别名' })
  const add = page.getByRole('button', { name: '在 research 新建任务' })
  await expect(edit).toBeVisible()
  expect((await edit.boundingBox())!.x).toBeLessThan((await add.boundingBox())!.x)
  await expect(page.locator('.project-edit')).toHaveCount(1)
  await edit.click()
  const dialog = page.getByRole('dialog', { name: '修改工作区别名' })
  await dialog.getByLabel('工作区别名', { exact: true }).fill('  ' + renamed + '  ')
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('.project-label').first()).toHaveText(renamed)
  expect(alias).toBe(renamed)
  await page.reload()
  await expect(page.locator('.project-label').first()).toHaveText(renamed)
  await page.getByRole('button', { name: '修改 ' + renamed + ' 的别名' }).click()
  await expect(dialog.getByLabel('工作区别名', { exact: true })).toHaveValue(renamed)
  await dialog.getByLabel('工作区别名', { exact: true }).fill('')
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.locator('.project-label').first()).toHaveText(label)

  const trigger = page.getByTestId('context-usage').getByRole('button')
  const tooltip = page.getByRole('tooltip')
  await expect(trigger).toHaveAttribute('aria-label', /1,234 \/ 100,000/)
  await expect(tooltip).toHaveCount(0)
  await trigger.hover()
  await expect(tooltip).toHaveText(/上下文\s*1,234 \/ 100,000/)
  await page.mouse.move(0, 0)
  await expect(tooltip).toHaveCount(0)
  await trigger.focus()
  await expect(tooltip).toBeVisible()
  await trigger.press('Escape')
  await expect(tooltip).toHaveCount(0)

  const activity = page.getByRole('button', { name: /执行过程.*次工具调用/ })
  await activity.click()
  await expect(page.getByText('python-tests', { exact: true })).toHaveAttribute('title', 'Agents')
  await activity.click()

  const footnote = page.locator('.composer-footnote')
  const projectPath = footnote.locator('.composer-path')
  const model = footnote.locator('.model-label')
  async function expectComposerFootnote(viewportWidth: number) {
    await expect(projectPath).toHaveAttribute('title', path)
    await expect(projectPath).toHaveCSS('text-overflow', 'ellipsis')
    expect(await projectPath.evaluate(el => el.scrollWidth > el.clientWidth)).toBe(true)
    await expect(model).toHaveText('DeepSeek · deepseek-flash')
    const [noteBox, pathBox, modelBox, toolbar] = await Promise.all([
      footnote.boundingBox(), projectPath.boundingBox(), model.boundingBox(), page.locator('.composer-toolbar').boundingBox(),
    ])
    expect(noteBox!.y).toBeGreaterThanOrEqual(toolbar!.y + toolbar!.height - 1)
    expect(Math.abs(centerY(pathBox!) - centerY(modelBox!))).toBeLessThan(3)
    expect(pathBox!.x + pathBox!.width).toBeLessThanOrEqual(modelBox!.x)
    const rightInset = await footnote.evaluate(el => Number.parseFloat(getComputedStyle(el).paddingRight))
    expect(Math.abs(noteBox!.x + noteBox!.width - rightInset - modelBox!.x - modelBox!.width)).toBeLessThan(2)
    expect(pathBox!.x).toBeGreaterThanOrEqual(0)
    expect(modelBox!.x + modelBox!.width).toBeLessThanOrEqual(viewportWidth)
  }
  await expectComposerFootnote(1280)

  await page.setViewportSize({ width: 320, height: 720 })
  const continuation = page.locator('.composer-continuation').getByRole('combobox', { name: '继续方式' })
  await expect(continuation).toHaveValue('history')
  await expect(continuation.locator('option')).toHaveText(['续接历史', '仅本轮忽略', '从本轮清空'])
  const mode = page.getByLabel('运行模式')
  await expect(mode).toHaveValue('read-only')
  await expect(mode.locator('option')).toHaveText(['auto', '只读', '修改'])
  const send = page.getByRole('button', { name: '发送追问' })
  const skills = page.getByRole('button', { name: '技能', exact: true })
  const [circle, plus, selector, submit, toolbar, continuationBox] = await Promise.all([
    trigger.boundingBox(), skills.boundingBox(), mode.boundingBox(), send.boundingBox(), page.locator('.composer-toolbar').boundingBox(),
    continuation.boundingBox(),
  ])
  expect(continuationBox!.x - toolbar!.x).toBeLessThan(14)
  expect(continuationBox!.width).toBeLessThan(122)
  if (Math.abs(centerY(continuationBox!) - centerY(circle!)) < 5) {
    expect(continuationBox!.x + continuationBox!.width).toBeLessThan(circle!.x)
  } else {
    expect(continuationBox!.y + continuationBox!.height).toBeLessThanOrEqual(circle!.y)
  }
  expect(circle!.x + circle!.width).toBeLessThan(plus!.x)
  expect(plus!.x + plus!.width).toBeLessThan(selector!.x)
  expect(selector!.x + selector!.width).toBeLessThan(submit!.x)
  expect(Math.abs(selector!.y - submit!.y)).toBeLessThan(5)
  expect(submit!.x + submit!.width).toBeLessThan(320)
  await expectComposerFootnote(320)
  await skills.click()
  const menu = page.getByRole('region', { name: '技能', exact: true })
  await expect(menu).toBeVisible()
  const popup = (await menu.boundingBox())!
  expect(popup.x).toBeGreaterThanOrEqual(0)
  expect(popup.x + popup.width).toBeLessThanOrEqual(320)
  await skills.press('Escape')
  await expect(menu).toBeHidden()

  await page.setViewportSize({ width: 1280, height: 900 })
  await add.click()
  await expect(mode).toHaveValue('auto')
  await expect(trigger).toHaveAttribute('aria-label', /等待统计 \/ 200,000/)
  await expect(continuation).toHaveCount(0)

  await logout.click()
  await expect(page.getByRole('heading', { name: '登录工作台' })).toBeVisible()
  expect(loggedOut).toBe(true)
})
