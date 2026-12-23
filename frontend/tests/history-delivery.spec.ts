import { expect, test } from '@playwright/test'

test('deliver a snapshot after a blocked turn without starting a model', async ({page}) => {
  let runs=0, deliveries=0
  const run={run_id:'latest',session_id:'session',workspace_id:'project',prompt:'deliver',
    status:'blocked',mode:'auto',isolated:true,can_continue:true,can_deliver_history:true,
    created_at:'2026-12-19T10:00:00Z',inputs:[],outcome:{error_code:'COMMAND_NOT_CONFIGURED'}}
  const file={path:'new.py',action:'create',before:null,after:'a',reason:''}
  const writeback={historical:true,paths:['new.py'],status:'applied'}
  await page.route('**/api/v1/**', async route=>{
    const req=route.request()
    const url=new URL(req.url())
    const path=url.pathname.slice('/api/v1/'.length)
    const reply=(json:unknown)=>route.fulfill({json})
    if(path==='auth/config')return reply({bearer:true,oidc:false,password:false})
    if(path==='workspaces')return reply({provider:'fake',context_window_tokens:200000,repair_enabled:true,isolated:true,
      project_preferences:{project:{delivery:'direct',mode:'auto',efforts:{}}},
      workspaces:[{id:'project',kind:'project',label:'Demo',path:'D:/Demo'}]})
    if(path==='threads')return reply([{...run,title:'Demo',latest_run_id:'latest'}])
    if(path==='runs'){
      if(req.method()==='POST')runs++
      return reply([run])
    }
    if(path==='runs/latest')return reply(deliveries?{...run,writeback}:run)
    if(path==='runs/latest/events')return route.fulfill({contentType:'text/event-stream',body:''})
    if(path.startsWith('skills'))return reply({skills:[],unavailable:[]})
    if(path==='runs/latest/history-delivery'){
      if(req.method()==='POST'){
        expect(req.postDataJSON()).toEqual({paths:['new.py'],version:'v1'})
        deliveries++
        return reply({run_id:'latest',writeback:{...writeback,status:'queued'}})
      }
      if(url.searchParams.has('file'))return reply({...file,diff:'+hello',content:'aGVsbG8='})
      return reply({source:'older',anchor:'latest',checkout:{branch:'master'},version:'v1',
        files:[file,{...file,path:'local.py',reason:'本地冲突'}]})
    }
    return route.abort()
  })
  await page.goto('/?run=latest')
  await page.getByLabel('访问令牌').fill('local')
  await page.getByRole('button',{name:'连接',exact:true}).click()
  await expect(page.getByText(/项目已启用直接编辑/)).toBeVisible()
  await page.getByRole('button',{name:'历史文件交付'}).click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.getByText(/已回溯/)).toBeVisible()
  await expect(dialog.getByRole('checkbox').last()).toBeDisabled()
  await dialog.getByRole('checkbox').first().check()
  await dialog.getByText('查看差异').first().click()
  await expect(dialog.locator('pre')).toContainText('+hello')
  page.once('dialog',d=>d.accept())
  await dialog.getByRole('button',{name:/写入原项目/}).click()
  await expect(page.getByText('已写回原项目')).toBeVisible()
  expect(deliveries).toBe(1)
  await page.locator('#prompt').fill('continue')
  await page.getByRole('button',{name:'新建直接编辑会话'}).click()
  await expect(page.locator('#prompt')).toHaveValue('continue')
  await expect(page.getByText(/直接编辑 · 立即写入原目录/)).toBeVisible()
  expect(runs).toBe(0)
})
