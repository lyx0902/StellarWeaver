import type { Preferences } from './settings'
import type { Targets } from './acceptance'

export type Resources = {
  last?: {tools?: string[]; executor?: string; network?: string} | null
  direct?: boolean; overridden?: boolean; window_limit?: number; sync?: boolean; writeback?: boolean; repair?: boolean
  repository?: { branch?: string; head?: string }
  sandbox?: { image: string; profile: string; development: boolean; commands: string[][] }
  usage?: { today: { tokens: number; requests: number }; quota: { limit_tokens: number; used_tokens: number } }
  deployment: Record<string, unknown>
}
const limits = { minutes: '主动执行时间（分钟）', input_tokens: '输入 Token', output_tokens: '输出 Token', usd: '预计费用（USD）' }
const contexts = { calibrated_context_budget: '动态校准上下文预算', sticky_context_checkpoint: '压缩时保留关键上下文',
  protect_fresh_tool_output: '保护近期工具输出', smart_tool_truncation: '智能截断工具输出' }

function Option({ name, active, toggle, disabled }: {name: string; active: boolean; toggle: (v: boolean) => void; disabled?: boolean}) {
  return <div className="pref-row">{name}<button className="pref-switch" role="switch" aria-checked={active}
    disabled={disabled} aria-label={name} onClick={() => toggle(!active)} /></div>
}

export function Advanced({ tab, prefs, data, change, project, onAudit, onSkills, fields, setField }: {
  tab: number; prefs: Preferences; data: Resources; change: (v: Partial<Preferences>) => void
  project: string; onAudit?: () => void; onSkills: () => void
  fields: Record<string, unknown>; setField: (key: string, value: boolean | number) => void
}) {
  const commands = data.sandbox?.commands ?? []
  const targets = prefs.budget ?? {}
  function budget(k: keyof Targets, n?: number) {
    const next = { ...targets }
    if (n == null) delete next[k]
    else next[k] = n
    change({ budget: next })
  }
  const quota = data.usage?.quota
  if (tab === 4) return <>
    <p>默认在独立 Git 工作树中编辑。切换策略不会搬迁已建立的会话。</p>
    {project && data.repository && <div className="pref-diff">{data.repository.head
      ? <><b>{data.repository.branch}</b>　HEAD <code>{data.repository.head.slice(0, 12)}</code></>
      : '无法读取项目 Git 版本，请确认仓库可用。'}</div>}
    {prefs.delivery !== 'direct' && <><h3>新会话的起点</h3>
    <div className="pref-cards">
      <button aria-pressed={prefs.source !== 'local'} onClick={() => change({source:'head',untracked:false})}>
        <b>最近一次提交</b><small>从当前 HEAD 开始，不带入本地改动。</small></button>
      <button aria-pressed={prefs.source === 'local'} disabled={!data.sync} onClick={() => change({source:'local'})}>
        <b>当前工作区</b><small>同步已跟踪文件的未提交内容和删除。不会修改暂存区。</small></button>
    </div>
    {prefs.source === 'local' && <Option name="包含未跟踪文件" active={!!prefs.untracked} toggle={untracked => change({untracked})} />}
    <p>始终排除受保护文件及 Git 忽略的未跟踪文件。历史分叉从所选轮次的快照建立。完整补丁仍以 HEAD 为基准，可能包含同步来的本地修改。</p></>}
    <h3>工作区策略</h3>
    {([['isolated','仅展示修改','保留在工作树，继续使用现有审阅与补丁下载。'],
      ['manual','显示一键写回','查看本轮文件清单后，手动应用到原项目。'],
      ['auto','验证通过后自动写回','全部必需检查通过且无冲突时应用，否则保留供手动审阅。'],
      ['direct','直接编辑原项目', !project ? '请先在顶部选择具体项目。' : !data.direct ? '需本机所有者、启用直接编辑的部署和可用 Git 分支。' : '仅修改模式与自动模式。读写当前文件，测试继续隔离。']] as const)
      .map(([id,label,detail]) => <label className="pref-row" key={id}><div><b>{label}</b><small>{detail}</small></div>
        <input type="radio" name="delivery" checked={(prefs.delivery ?? 'isolated') === id}
          disabled={id === 'direct' ? !project || !data.direct : id !== 'isolated' && !data.writeback}
          onChange={() => { change({delivery:id}) }} /></label>)}
    {!data.writeback && <p>写回仅向部署已开启写回服务的本机初始管理员开放。</p>}
    {prefs.delivery === 'direct' ? <div className="pref-diff direct-label">每次写入立即生效。修改前保存恢复副本，目标版本或暂存区冲突时停止后续写入。取消、失败和停用不会撤回已落盘内容。此模式不支持分叉、整轮补丁复验或一键撤销。</div> : <div className="pref-diff">写回前核对 HEAD、暂存区和文件版本，并保存恢复副本。只应用本轮改动，遇到冲突整批停止。不会自动提交或推送。</div>}
  </>
  if (tab === 5) return <>
    <p>窗口上限由部署决定。任务软预算只提醒，不中断执行。</p>
    <label className="pref-row">上下文窗口（Token）
      <input type="number" min={2048} max={data.window_limit} placeholder={'自动 · ' + data.window_limit}
        value={prefs.window ?? ''} onChange={e => change({window: e.target.value ? Number(e.target.value) : null})} /></label>
    <div className="pref-actions">{[32000,64000,128000,200000].filter(v => v <= (data.window_limit ?? 0)).map(v =>
      <button key={v} aria-pressed={prefs.window === v} onClick={() => change({window:v})}>{v/1000}k</button>)}
      <button onClick={() => change({window:null})}>跟随部署</button></div>
    <h3>上下文管理</h3><p>调整下列 Agent 能力会切换到自定义模式。</p>
    {Object.entries(contexts).map(([k,name]) => <Option key={k} name={name} active={!!fields[k]} toggle={v => setField(k,v)} />)}
    <label className="pref-row">保护轮数<input type="number" min={1} max={8} value={Number(fields.fresh_tool_rounds)}
      onChange={e => setField('fresh_tool_rounds',Number(e.target.value))} /></label>
    <Option name="历史证据召回" active={prefs.recall !== false} toggle={recall => change({recall})} />
    <h3>单任务软预算</h3>
    <div className="pref-actions">{[15,30,60,120].map(m => <button key={m} aria-pressed={targets.minutes === m}
      onClick={() => budget('minutes',m)}>{m} 分钟</button>)}<button onClick={() => change({budget:{}})}>清除预算</button></div>
    {(Object.keys(limits) as (keyof Targets)[]).map(k => <label className="pref-row" key={k}>{limits[k]}
      <input type="number" step={k === 'usd' ? 'any' : 1} min={k === 'usd' ? 0 : 1} placeholder="不限制" value={targets[k] ?? ''}
        onChange={e => budget(k,e.target.value ? Number(e.target.value) : undefined)} /></label>)}
    <p>发送前可在输入框单独调整。费用估算依赖部署费率，未配置时无法计算。</p>
    {quota && <><h3>账户用量</h3>
      <div className="pref-row">本周 Token <b>{quota.used_tokens.toLocaleString()} / {quota.limit_tokens.toLocaleString()}</b></div>
      <progress value={quota.used_tokens} max={Math.max(1,quota.limit_tokens)} />
      <div className="pref-row">今日 {data.usage?.today.requests} 次请求 · {data.usage?.today.tokens.toLocaleString()} Token
        {onAudit && <button onClick={onAudit}>审计与用量</button>}</div></>}
  </>
  return <>
    <p>这些选项只能在部署允许的范围内调整。普通对话始终只读。</p>
    <h3>默认项目权限</h3>
    {([['read-only','只读','仅阅读、检索与分析。'],['repair','修改','编辑和验证前请求审批。'],['auto','自动','允许范围内的编辑和登记检查可自动执行。']] as const)
      .map(([id,label,hint]) => <label className="pref-row" key={id}><div><b>{label}</b><small>{hint}</small></div>
        <input type="radio" name="mode" disabled={!data.repair && id !== 'read-only'} checked={(data.repair ? prefs.mode : 'read-only') === id}
          onChange={() => change({mode:id})} /></label>)}
    <Option name="复用同范围的测试授权" disabled={!data.deployment.scoped_test_grants}
      active={!!data.deployment.scoped_test_grants && prefs.reuse_grants !== false} toggle={reuse_grants => change({reuse_grants})} />
    <p>敏感文件保护、工作区边界和高风险操作限制始终有效。</p>
    <h3>隔离执行与验证</h3>
    {data.sandbox ? <>
      <div className="pref-diff">{data.sandbox.profile} · 开发工具{data.sandbox.development ? '已启用' : '已禁用'}
        <small>{data.sandbox.image}</small></div>
      <p>可从部署登记的命令中选择至少一项。本轮验证仍受执行器约束。</p>
      {commands.map(cmd => {
        const selected = prefs.commands ?? commands
        const match = (c:string[]) => JSON.stringify(c) === JSON.stringify(cmd)
        return <label key={JSON.stringify(cmd)} className="pref-row"><code>{cmd.join(' ')}</code>
          <input type="checkbox" checked={selected.some(match)} disabled={selected.length === 1 && selected.some(match)}
            onChange={e => change({commands:e.target.checked ? [...selected,cmd] : selected.filter(c => !match(c))})} /></label>
      })}
      <button onClick={() => change({commands:null})}>跟随全部登记命令</button>
    </> : <p>未检测到部署的验证镜像。</p>}
    {data.last?.tools?.length ? <details className="pref-diff"><summary>最近一次运行实际可用的工具 · {data.last.tools.length} 项</summary>
      <p>执行后端 {data.last.executor} · 命令网络 {data.last.network === 'disabled' ? '已禁用' : data.last.network}</p>
      <small>{data.last.tools.join(' · ')}</small></details> : null}
    <h3>Skills</h3>
    <Option name="自动发现并按需加载 Skills" active={prefs.discover_skills !== false} toggle={discover_skills => change({discover_skills})} />
    {!project && <Option name="普通对话允许自动发现全局 Skills" disabled={prefs.discover_skills === false} active={!!prefs.chat_skills}
      toggle={chat_skills => change({chat_skills})} />}
    <div className="pref-row"><small>手动选择和项目技能信任仍由 Skills 库管理。</small><button onClick={onSkills}>查看 Skills 库</button></div>
  </>
}
