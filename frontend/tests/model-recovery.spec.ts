import { expect, test } from '@playwright/test'

test('model waiting, retry countdown and recovery draft follow the server state', async ({page}) => {
  let phase = 1
  let posts = 0
  const run = () => ({
    run_id:'current', session_id:'thread', workspace_id:'project', title:'测试',
    mode:'read-only', prompt:'请检查项目', can_continue:true,
    status:phase===4?'failed':'active', job_state:phase===4?'done':'running',
    outcome:phase===4?{run_status:'failed',error_code:'MODEL_RETRY_LIMIT',local_report:'原项目检测到 1 个文件变化'}:null,
  })
  await page.route('**/api/v1/**', async route=>{
    const req=route.request()
    const path=new URL(req.url()).pathname.slice('/api/v1/'.length)
    if(req.method()==='POST') posts++
    if(path==='auth/config') return route.fulfill({json:{password:true}})
    if(path==='workspaces') return route.fulfill({json:{provider:'fake',repair_enabled:false,context_window_tokens:200000,
      workspaces:[{id:'project',kind:'project',label:'项目'}]}})
    if(path==='runs'||path==='threads') return route.fulfill({json:[run()]})
    if(path==='runs/current') return route.fulfill({json:{...run(),inputs:[]}})
    if(path==='runs/current/events'){
      const rows=[
        {type:'model.started',payload:{request_index:1}},
        {type:'model.failed',payload:{request_index:1,status_code:429}},
        {type:'model.retry_scheduled',payload:{after_request_index:1,delay_seconds:30,next_retry_index:1,run_retries:6,run_retry_limit:6}},
        {type:'model.started',payload:{request_index:2,retry_index:1,run_retries:6,run_retry_limit:6}},
        {type:'run.failed',payload:{}}
      ]
      return route.fulfill({contentType:'text/event-stream',body:rows.slice(0,phase===1?1:phase+1).map((e,i)=>
        'data: '+JSON.stringify({...e,seq:i+1,run_id:'current',session_id:'thread',schema_version:1,
          timestamp:new Date(Date.now()-10000).toISOString()})+'\n\n').join('')})
    }
    return route.fulfill({json:[]})
  })
  await page.goto('/?run=current')
  await expect(page.getByLabel('模型请求状态')).toContainText(/已等待 0:1\d/)
  phase=2
  await expect(page.getByLabel('上游重试状态')).toContainText(/预计 \d+ 秒后重试/)
  await expect(page.getByLabel('上游重试状态')).toContainText('最后一次自动重试')
  await expect(page.getByLabel('上游重试状态')).toContainText('上游限流（429）')
  phase=3
  await expect(page.getByLabel('模型请求状态')).toContainText('正在重试上游')
  await expect(page.getByLabel('模型请求状态')).toContainText('最后一次自动重试')
  phase=4
  await expect(page.getByText('任务未完成 · 本地执行摘要')).toBeVisible()
  await expect(page.getByLabel('模型请求状态')).toHaveCount(0)
  await page.locator('#prompt').fill('额外约束')
  await page.getByRole('button',{name:/继续未完成工作/}).click()
  await expect(page.locator('#prompt')).toHaveValue(/请检查项目[\s\S]*额外约束/)
  expect(posts).toBe(0)
})
