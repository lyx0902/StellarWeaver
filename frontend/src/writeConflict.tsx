import { useState } from 'react'
import type { WriteIssue } from './api'
import './writeConflict.css'

export const messages: Record<string,string> = {
  FILE_CONTENT_CHANGED:'文件内容已被其他程序修改', FILE_IDENTITY_CHANGED:'文件已被重新保存或替换',
  FILE_ALREADY_EXISTS:'同名文件已经存在', FILE_MISSING:'原文件已删除或移动', FILE_MODE_CHANGED:'文件权限已改变',
  UNSUPPORTED_FILE_TYPE:'文件类型或链接数不支持安全写入', UNSAFE_LINK:'路径或链接不安全',
  GIT_HEAD_CHANGED:'当前提交已改变', GIT_BRANCH_CHANGED:'当前分支已改变', GIT_TARGET_STAGED:'目标存在暂存修改或不受支持的 Git 状态',
  GIT_STATE_CHANGED:'Git 状态或忽略规则在发布期间改变', GIT_UNAVAILABLE:'仓库正在执行 Git 操作或当前分支不可用',
  DIRECT_REVOKED:'项目直接编辑授权已撤销', GRANT_CHANGED:'授权版本或任务已失效', AUTHORIZATION_CHANGED:'任务状态或写入权限已改变',
  PROTECTED_PATH:'目标属于受保护配置', IGNORED_PATH:'目标被项目忽略规则排除', ACCESS_DENIED:'文件访问权限不足',
  WRITER_LATE:'Writer 已在任务中断后确认写入，请勿重复执行', WRITER_TIMEOUT:'写入前等待超时，请求已取消', POST_WRITE_CONFLICT:'发布后文件再次变化', WRITE_UNCONFIRMED:'未取得完整写入证据',
}
const states: Record<string,string> = {
  not_written:'本次操作未写入', written_unconfirmed:'已写入，需复核', partially_written:'部分文件已写入',
  rolled_back:'已恢复写前内容', unknown:'写入结果待核对', written_verified:'已确认写入',
}
const phase:Record<string,string>={preflight:'写前检查',claimed:'准备修改',applying:'发布与复核'}
const short = (v?:string|null) => v === null ? '不存在' : v ? v.slice(0,12)+'…' : '未确认'
export function WriteIssueCard({issue,runId}:{issue:WriteIssue;runId:string}) {
  const [copied,setCopied]=useState('')
  async function copy(text:string,label:string) {
    try { await navigator.clipboard.writeText(text); setCopied(label+'已复制') }
    catch { setCopied('无法访问剪贴板，请手动复制') }
  }
  const {reason,files=[],operation_id:op,write_state:state}=issue
  const recovery = '/recovery/' + (op ? 'direct/'+runId+'/'+op : runId)
  const canCopy = [runId,...(op?[op]:[])].every(id=>/^[0-9a-f-]{36}$/i.test(id))
  const hint = state==='written_verified' ? '核对原目录中的最新版本，再决定后续操作。' : state==='rolled_back' ? '请先确认工作区，再重新提交。' : state!=='not_written'
    ? '不要重复执行。先备份当前修改，再逐项核对 Git 差异和恢复清单。'
    : /GRANT|REVOKED|AUTHORIZATION/.test(reason) ? '请在设置中检查项目授权，旧任务不会因重新授权而恢复。'
    : reason==='WRITER_TIMEOUT' ? '请在系统与部署中确认 Writer 心跳，再重新提交。'
    : '请在 IDE 中检查目标和分支，解决冲突后重新提交。'
  return <section className="write-issue" data-state={state} aria-label="写入诊断">
    <strong>{states[state] ?? states.unknown} · {messages[reason] ?? '请检查执行记录'}</strong>
    <p>{hint}</p>
    <details><summary>查看诊断{files.length ? ' · '+files.length+' 个文件' : ''}</summary>
      <p>{phase[issue.phase] ?? issue.phase} · {op ?? runId} {issue.at && new Date(issue.at*1000).toLocaleString()}</p>
      {files.map(f=><div key={f.path}><code>{f.path}</code> · {states[f.state]} {f.path===issue.path && ' · 冲突目标'}
        <button type="button" onClick={()=>copy(f.path,'路径')}>复制路径</button>
        <small>写前 {short(f.expected)}　预期写后 {short(f.after)}　当时观察 {short(f.actual)}</small></div>)}
      {issue.manifest && canCopy && <><p>恢复清单 · <code>{recovery}</code>。新建文件没有写前副本。先将副本导出到安全目录，再对照 manifest.json 人工合并。</p>
        <button type="button" onClick={()=>copy('docker cp stellarweaver-writer-1:'+recovery+' ./sw-recovery-'+(op??runId),'导出命令')}>复制恢复命令</button></>}
      <button type="button" onClick={()=>copy(JSON.stringify({runId,...issue},null,2),'诊断信息')}>复制诊断信息</button>
      <span role="status">{copied}</span>
    </details>
  </section>
}
