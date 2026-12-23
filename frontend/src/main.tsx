import { Suspense, lazy, useEffect, useRef, useState, type FormEvent, type PointerEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { api, ApiError, downloadRun, receive, type Approval, type ApprovalDecision, type AuthOptions, type Continuation, type Delivery, type Mode, type PatchPreflight, type ReviewFeedback, type Run, type RunEvent, type SkillSelection, type Thread, type UndoTarget, type Workspace, type Workspaces } from './api'
import { InputQueue } from './input-queue'
import type { RunInput } from './api'
import { ErrorBoundary } from './error-boundary'
import { ApprovalCard, ContextMeter, Turn, runLabel } from './conversation'
import { WriteIssueCard } from './writeConflict'
import { HistoryDelivery } from './historyDelivery'
import { WritebackNotice } from './writeback'
import { BudgetEditor, type Targets } from './acceptance'
import { Inspector, type InspectorTab } from './inspector'
import { extractLiveDiff } from './plan'
import { DeleteThreadDialog, ProjectAliasDialog, ProjectPicker, WorkspaceGroup } from './projects'
import { ComposerSkills } from './skills'
import { ArchiveOutput, ForkDialog } from './run-actions'
import { ModelPicker, useModelSelection, type ModelTarget } from './model-selection'
import './style.css'

const AdminPanel = lazy(() => import('./admin').then(m => ({ default: m.AdminPanel })))
const SkillsPage = lazy(() => import('./skills').then(m => ({ default: m.SkillsPage })))
const SettingsPage = lazy(() => import('./settings'))
const ExperimentPage = lazy(() => import('./experiment').then(m => ({ default: m.ExperimentPage })))

const tokenKey = 'stellarweaver.local-token'
const widthKey = 'stellarweaver.inspector-width'
const readRunId = () => new URLSearchParams(location.search).get('run') ?? ''
type WorkbenchView = 'conversation' | 'experiments' | 'skills' | 'settings'
function readView(): WorkbenchView {
  const value = new URLSearchParams(location.search).get('view')
  return value === 'settings' || value === 'experiments' || value === 'skills' ? value : 'conversation'
}
const clampWidth = (width: number) => Math.min(680, Math.max(330, width))

function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem(tokenKey) ?? '')
  const [draftToken, setDraftToken] = useState('')
  const [authMode, setAuthMode] = useState<'login' | 'register'>('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [authorizing, setAuthorizing] = useState(false)
  const [authOptions, setAuthOptions] = useState<AuthOptions | null>(null)
  const [browserSession, setBrowserSession] = useState(false)
  const [showAdmin, setShowAdmin] = useState(false)
  const [forkTarget, setForkTarget] = useState<Run | null>(null)
  const [view, setView] = useState(readView)
  const [listing, setListing] = useState<Workspaces | null>(null)
  const [workspace, setWorkspace] = useState('')
  const [threads, setThreads] = useState<Thread[]>([])
  const [turns, setTurns] = useState<Run[]>([])
  const [draft, setDraft] = useState('')
  const [targets, setTargets] = useState<Targets>({})

  const [skillDraft, setSkillDraft] = useState<{ key: string; items: SkillSelection[] } | null>(null)
  const [undoTarget, setUndoTarget] = useState<UndoTarget | null>(null)
  const [selectedMode, setMode] = useState<Mode | null>(null)
  const [runId, setRunId] = useState(readRunId)
  const [snapshot, setSnapshot] = useState<Run | null>(null)
  const [events, setEvents] = useState<RunEvent[]>([])
  const [delivery, setDelivery] = useState<Delivery | null>(null)
  const [approval, setApproval] = useState<Approval | null>(null)
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [reconnecting, setReconnecting] = useState(false)
  const [deciding, setDeciding] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [continuation, setContinuation] = useState<Continuation>('history')
  const [acknowledged, setAcknowledged] = useState(false)
  const [panel, setPanel] = useState<InspectorTab | null>(null)
  const [showNavigation, setShowNavigation] = useState(false)
  const [showPicker, setShowPicker] = useState(false)
  const [renameTarget, setRenameTarget] = useState<Workspace | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<{ thread: Thread; label: string; project: boolean } | null>(null)
  const [width, setWidth] = useState(() => clampWidth(Number(localStorage.getItem(widthKey)) || 420))
  const request = useRef<{ input: string; id: string } | null>(null)
  const reviewRequest = useRef<{ input: string; id: string } | null>(null)
  const forkRequest = useRef<{ input: string; id: string } | null>(null)
  const deletedSessions = useRef(new Set<string>())
  const scroll = useRef<HTMLDivElement>(null)
  const composer = useRef<HTMLTextAreaElement>(null)
  const nearBottom = useRef(true)
  const drag = useRef<{ x: number; width: number } | null>(null)
  const signedIn = Boolean((token && authOptions?.bearer) || browserSession)
  const writable = listing?.can_submit !== false

  const run = snapshot?.run_id === runId ? snapshot : null
  const activeThread = threads.find(thread => thread.session_id === run?.session_id)
  const visibleEvents = run ? events : []
  const historyTurns = run ? turns.filter(turn => turn.session_id === run.session_id) : []
  const newest = historyTurns[0]
  const latestIsKnown = !newest || newest.run_id === runId
  const latestStatus = latestIsKnown ? run?.status : newest.status
  const threadWorkspace = run?.workspace_id
  const selectedWorkspace = runId ? threadWorkspace : workspace
  const currentProject = listing?.workspaces.find(item => item.id === selectedWorkspace)
  const chatWorkspace = listing?.workspaces.find(item => item.kind === 'chat')
  const chatting = currentProject?.kind === 'chat'
  const projectPrefs = listing?.project_preferences?.[selectedWorkspace ?? '']
  const defaults = projectPrefs ?? listing?.preferences
  const modelListing = projectPrefs && listing ? { ...listing, default_model: projectPrefs.model ?? listing.deployment_model ?? listing.default_model,
    models: listing.models?.map(m => ({ ...m, default_thinking: projectPrefs.efforts?.[m.id] ?? listing.deployment_efforts?.[m.id] ?? m.default_thinking })) } : listing
  const mode = listing?.repair_enabled && !chatting ? selectedMode ?? run?.mode ?? defaults?.mode ?? 'auto' : 'read-only'
  const direct = run ? !!run.direct_edit : !chatting && mode !== 'read-only' && defaults?.delivery === 'direct'
  useEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const apply = () => {
      const theme = listing?.preferences?.theme
      document.documentElement.dataset.theme = theme === 'system' ? (media.matches ? 'dark' : 'light') : theme ?? 'light'
      document.documentElement.dataset.density = listing?.preferences?.density ?? 'standard'
    }
    apply()
    media.addEventListener('change', apply)
    return () => media.removeEventListener('change', apply)
  }, [listing?.preferences?.theme, listing?.preferences?.density])
  const watched = useRef<string | null>(null)
  useEffect(() => {
    if (run?.status === 'active') { watched.current = run.run_id; return }
    if (!run || watched.current !== run.run_id) return
    watched.current = null
    if (listing?.preferences?.notify && document.hidden && 'Notification' in window && Notification.permission === 'granted') {
      try { new Notification('StellarWeaver', { body: '当前任务已结束 · ' + runLabel(run.status), tag: run.run_id }) }
      catch { /* Browser may require a service worker. */ }
    }
  }, [run?.run_id, run?.status, listing?.preferences?.notify])
  const sameMode = Boolean(run?.isolated) === Boolean(!chatting && listing?.isolated)
  const canContinue = Boolean(threadWorkspace && sameMode && !run?.is_review && run?.can_continue !== false)
  const recovery = Boolean(run && latestIsKnown &&
    (run.status === 'interrupted' || run.outcome?.unfinished_tools))
  const needLatest = Boolean(canContinue && !latestIsKnown && newest?.requires_acknowledgement)
  const loaded = Boolean(!runId || run)
  const conversation = run ? [run, ...historyTurns.filter(turn => turn.run_id !== runId)]
    .sort((a, b) => (a.created_at ?? '').localeCompare(b.created_at ?? '') || a.run_id.localeCompare(b.run_id)) : []
  const inputRequest = useRef<{ input: string; id: string } | null>(null)
  const [inputRefresh, setInputRefresh] = useState(0)
  const lastInputEvent = events.filter(event => event.type.startsWith('input.')).at(-1)?.seq
  const accepting = writable && canContinue && run?.status === 'active' && !run.inputs_closed
    && !stopping && !run.is_undo && !activeThread?.archived
  const canQueue = accepting && Boolean(run?.job_state)
  const active = latestStatus === 'active'
  const [generation, setGeneration] = useState(0)
  const draftKey = JSON.stringify([selectedWorkspace, run?.session_id ?? generation])
  const selection = useModelSelection(modelListing, newest ?? run, draftKey)
  const [readyDraft, setReadyDraft] = useState('')
  const canSend = readyDraft === draftKey && Boolean(currentProject) && Boolean(selection.target) && writable && loaded && Boolean(selectedWorkspace) && (!runId || (canContinue && historyTurns.length > 0))
    && !activeThread?.archived && !needLatest && !active && (!recovery || acknowledged) && !submitting
  const currentReport = delivery?.run_id === runId ? delivery : null
  const liveDiff = extractLiveDiff(visibleEvents)
  const liveChangedFiles = !currentReport && liveDiff && liveDiff.total_files > 0 ? liveDiff.total_files : 0
  const showLiveDiffBadge = Boolean(
    !currentReport && liveDiff && (liveChangedFiles > 0 || liveDiff.diff_status === 'unavailable')
  )
  const skillKey = draftKey
  const pickedSkills = skillDraft?.key === skillKey
    ? skillDraft.items : newest?.skills ?? run?.skills ?? []
  const canPickSkills = writable && loaded && Boolean(selectedWorkspace) && !activeThread?.archived
    && (!runId || canContinue) && !active
  const canAskUndo = Boolean(runId && canContinue && latestIsKnown && run?.isolated && !run.direct_edit && !active
    && !activeThread?.archived && !recovery && listing?.repair_enabled && panel === 'changes')
  const canPickModel = writable && loaded && !active && !submitting && !activeThread?.archived
    && (!runId || canContinue)

  useEffect(() => {
    setUndoTarget(null)
    if (!canAskUndo) return
    const abort = new AbortController()
    void api<{ target: UndoTarget | null }>(token, 'runs/' + runId + '/undo', { signal: abort.signal })
      .then(result => { if (!abort.signal.aborted) setUndoTarget(result.target) })
      .catch(err => { if (!abort.signal.aborted) setError(String(err)) })
    return () => abort.abort()
  }, [canAskUndo, runId, token])

  useEffect(() => {
    const abort = new AbortController()
    void api<AuthOptions>('', 'auth/config', { signal: abort.signal }).then(async methods => {
      if (abort.signal.aborted) return
      setAuthOptions(methods)
      if ((methods.oidc || methods.password) && (!token || !methods.bearer)) {
        if (token && !methods.bearer) {
          sessionStorage.removeItem(tokenKey)
          setToken('')
        }
        try {
          await api<Workspaces>('', 'workspaces', { signal: abort.signal })
          if (!abort.signal.aborted) setBrowserSession(true)
        } catch {
          // The login page is also the signed-out state.
        }
      }
    }).catch(err => { if (!abort.signal.aborted) setError(String(err)) })
    return () => abort.abort()
  }, [token])

  useEffect(() => {
    if (!signedIn) return
    const abort = new AbortController()
    api<Workspaces>(token, 'workspaces', { signal: abort.signal })
      .then(config => {
        if (!abort.signal.aborted) {
          setListing(config)
          setContinuation(config.preferences?.history ?? 'history')
          setWorkspace(old => config.workspaces.some(item => item.id === old) ? old :
            config.workspaces.find(item => item.kind === 'chat')?.id ?? config.workspaces[0]?.id ?? '')
        }
      })
      .catch(err => { if (!abort.signal.aborted) setError(String(err)) })
    return () => abort.abort()
  }, [token, signedIn])

  useEffect(() => {
    if (!signedIn || !listing) return
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    async function refresh() {
      if (document.hidden) {
        if (!abort.signal.aborted) timer = setTimeout(refresh, 5000)
        return
      }
      try {
        const rows = await api<Thread[]>(token, 'threads', { signal: abort.signal })
        if (!abort.signal.aborted) setThreads(rows.filter(thread => !deletedSessions.current.has(thread.session_id)))
      } catch (err) {
        if (!abort.signal.aborted) setError(String(err))
      }
      if (!abort.signal.aborted) timer = setTimeout(refresh, 5000)
    }
    const onVisibility = () => {
      if (!document.hidden && !abort.signal.aborted) {
        if (timer) clearTimeout(timer)
        void refresh()
      }
    }
    document.addEventListener('visibilitychange', onVisibility)
    void refresh()
    return () => {
      abort.abort()
      if (timer) clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [token, signedIn, listing, runId, run?.status, approval?.id])

  useEffect(() => {
    if (!signedIn || !run?.session_id) return
    const abort = new AbortController()
    api<Run[]>(token, 'runs?session_id=' + run.session_id, { signal: abort.signal })
      .then(items => { if (!abort.signal.aborted) setTurns(items) })
      .catch(err => { if (!abort.signal.aborted) setError(String(err)) })
    return () => abort.abort()
  }, [token, signedIn, run?.session_id, run?.status, runId, activeThread?.status, activeThread?.run_id])

  useEffect(() => {
    if (!signedIn || !runId) return
    const abort = new AbortController()
    let cursor = 0
    let followSuccessor = false
    let pendingBatch: RunEvent[] = []
    let flushFrame = 0
    function flushEvents() {
      flushFrame = 0
      if (!pendingBatch.length || abort.signal.aborted) return
      const chunk = pendingBatch
      pendingBatch = []
      setEvents(prior => [...prior, ...chunk])
    }
    function enqueueEvent(event: RunEvent) {
      pendingBatch.push(event)
      if (event.type !== 'assistant.delta') {
        if (flushFrame) cancelAnimationFrame(flushFrame)
        flushEvents()
      } else if (!flushFrame) {
        flushFrame = requestAnimationFrame(flushEvents)
      }
    }
    async function follow() {
      while (!abort.signal.aborted) {
        try {
          const initial = await api<Run>(token, 'runs/' + runId, { signal: abort.signal })
          if (abort.signal.aborted) return
          if (initial.status === 'active') followSuccessor = true
          setSnapshot(initial)
          setApproval(initial.pending_approval ?? null)
          setStopping(Boolean(initial.cancel_requested))
          setReconnecting(false)
          await receive(token, runId, cursor, abort.signal, event => {
            if (abort.signal.aborted) return
            if (event.seq <= cursor) {
              if (['budget.updated','budget.progress','acceptance.finalized','run.receipt'].includes(event.type)) {
                if (flushFrame) cancelAnimationFrame(flushFrame)
                flushEvents()
                setEvents(prior => prior.some(row => row.seq === event.seq) ? prior :
                  [...prior,event].sort((a,b) => a.seq - b.seq))
              }
              return
            }
            cursor = event.seq
            enqueueEvent(event)
            if (event.seq <= (initial.through_seq ?? 0)) return
            if (event.type === 'run.claimed') setSnapshot(prior =>
              prior?.run_id === runId ? { ...prior, job_state: 'running' } : prior)
            const updatedTitle = event.payload.title
            if (event.type === 'thread.title_updated' && updatedTitle) {
              setSnapshot(prior => prior?.run_id === runId ? { ...prior, thread_title: updatedTitle } : prior)
              setThreads(prior => prior.map(thread => thread.session_id === event.session_id
                ? { ...thread, title: updatedTitle } : thread))
            }
            if (event.type === 'approval.requested') {
              const item = event.payload as Approval
              if (Date.parse(item.expires_at) > Date.now()) setApproval(item)
            }
            if (['approval.decided', 'approval.expired', 'approval.consumed', 'approval.invalidated'].includes(event.type)) {
              setApproval(prior => prior?.id === event.payload.id ? null : prior)
            }
            if (event.type === 'run.cancel_requested') {
              setApproval(null)
              setStopping(true)
            }
          })
          if (flushFrame) cancelAnimationFrame(flushFrame)
          flushEvents()
          const current = await api<Run>(token, 'runs/' + runId, { signal: abort.signal })
          if (abort.signal.aborted) return
          setSnapshot(current)
          if (current.status !== 'active') {
            setApproval(null)
            const child = current.inputs?.find(input => input.state === 'scheduled')?.next_run_id
            if (child && followSuccessor && readRunId() === runId && !new URL(location.href).searchParams.has('view')) {
              openRun(child, null, true, true)
              return
            }
            if (current.has_report) {
              const report = await api<Delivery>(token, 'runs/' + runId + '/report', { signal: abort.signal })
              if (!abort.signal.aborted) setDelivery(report)
            }
            return
          }
        } catch (err) {
          if (abort.signal.aborted) return
          if (/Run not found|access token required/i.test(String(err))) {
            setError(/Run not found/i.test(String(err)) ? '会话已不可用。' : String(err))
            return
          }
        }
        if (!abort.signal.aborted) setReconnecting(true)
        await new Promise(resolve => setTimeout(resolve, 750))
      }
    }
    void follow()
    return () => abort.abort()
  }, [token, signedIn, runId])

  useEffect(() => {
    if (!signedIn || !runId || run?.status !== 'active' || (!inputRefresh && !lastInputEvent)) return
    const controller = new AbortController()
    void api<RunInput[]>(token, 'runs/' + runId + '/inputs', { signal: controller.signal }).then(inputs => {
      if (!controller.signal.aborted) setSnapshot(previous =>
        previous?.run_id === runId && previous.status === 'active' ? { ...previous, inputs } : previous)
    }).catch(err => { if (!controller.signal.aborted) setError(String(err)) })
    return () => controller.abort()
  }, [token, signedIn, runId, run?.status, inputRefresh, lastInputEvent])

  useEffect(() => {
    if (!approval) return
    const timer = setTimeout(() => setApproval(null), Math.max(0, Date.parse(approval.expires_at) - Date.now()))
    return () => clearTimeout(timer)
  }, [approval])

  useEffect(() => {
    if (listing?.preferences?.auto_scroll !== false && nearBottom.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
  }, [view, runId, events.length, historyTurns.length, approval?.id])

  useEffect(() => {
    localStorage.setItem(widthKey, String(width))
  }, [width])

  useEffect(() => {
    const restore = () => {
      setView(readView())
      setShowNavigation(false)
      if (readRunId() === runId) return
      selection.reset()
      setForkTarget(null)
      setTurns([])
      setRunId(readRunId())
      setSnapshot(null)
      setEvents([])
      setApproval(null)
      setDelivery(null)
      setError('')
      setPanel(null)
      setAcknowledged(false)
      setContinuation(listing?.preferences?.history ?? 'history')
      setMode(null)
      setStopping(false)
      setReconnecting(false)
      nearBottom.current = true
    }
    window.addEventListener('popstate', restore)
    return () => window.removeEventListener('popstate', restore)
  }, [runId, listing?.preferences?.history])

  function openRun(id: string, destination: InspectorTab | null = null, replace = false, keepDraft = false) {
    setShowNavigation(false)
    setPanel(destination)
    const url = new URL(location.href)
    if (id === runId && !url.searchParams.has('view')) return
    url.searchParams.delete('view')
    if (id) url.searchParams.set('run', id)
    else url.searchParams.delete('run')
    if (replace) history.replaceState(null, '', url)
    else history.pushState(null, '', url)
    setView('conversation')
    if (id === runId) return
    if (!keepDraft) setDraft('')
    setForkTarget(null)
    setTurns([])
    setRunId(id)
    setSnapshot(null)
    setEvents([])
    setApproval(null)
    setDelivery(null)
    setError('')
    setAcknowledged(false)
    setContinuation(listing?.preferences?.history ?? 'history')
    setMode(null)
    selection.reset()
    setStopping(false)
    setReconnecting(false)
    nearBottom.current = true
  }

  function navigateView(next: WorkbenchView) {
    setShowNavigation(false)
    if (next === view) return
    const url = new URL(location.href)
    if (next === 'conversation') url.searchParams.delete('view')
    else url.searchParams.set('view', next)
    history.pushState(null, '', url)
    setView(next)
  }

  function switchWorkspace(id?: string) {
    if (id) setWorkspace(id)
    setGeneration(n => n + 1)
    selection.reset()
    setSkillDraft(null)
    setMode(null)
    setAcknowledged(false)
    setError('')
    setForkTarget(null)
    request.current = null
    inputRequest.current = null
  }

  function newThread(workspaceId?: string) {
    switchWorkspace(workspaceId ?? threadWorkspace ?? undefined)
    setDraft('')
    openRun('')
    if (listing?.preferences?.focus !== false) requestAnimationFrame(() => composer.current?.focus())
  }

  async function connect(event: FormEvent) {
    event.preventDefault()
    if (authOptions?.password) {
      if (authorizing) return
      setAuthorizing(true)
      setError('')
      try {
        await api<void>('', 'auth/' + authMode, {
          method: 'POST', body: JSON.stringify({ username, password }),
        })
        setPassword('')
        setBrowserSession(true)
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err))
      } finally {
        setAuthorizing(false)
      }
      return
    }
    const value = draftToken.trim()
    if (!value) return
    sessionStorage.setItem(tokenKey, value)
    setToken(value)
    setDraftToken('')
    setError('')
  }

  async function disconnect() {
    if (browserSession) {
      try {
        await api<void>('', 'auth/logout', { method: 'POST' })
      } catch (err) {
        setError(String(err))
        return
      }
      setBrowserSession(false)
    }
    sessionStorage.removeItem(tokenKey)
    setListing(null)
    setToken('')
    setAuthMode('login')
    setPassword('')
    setThreads([])
    setTurns([])
    setDraft('')
    setSkillDraft(null)
    setMode(null)
    setShowAdmin(false)
    setForkTarget(null)
    setShowPicker(false)
    openRun('', null, true)
    setError('')
  }

  async function sendInput(kind: RunInput['kind']) {
    if (!accepting || submitting || !draft.trim() || (kind === 'follow_up' && !canQueue)) return
    const content = draft.trim()
    const input = JSON.stringify([runId, kind, content])
    if (inputRequest.current?.input !== input) inputRequest.current = { input, id: crypto.randomUUID() }
    setSubmitting(true)
    setError('')
    try {
      await api(token, 'runs/' + runId + '/inputs', {
        method: 'POST', body: JSON.stringify({ kind, content, client_message_id: inputRequest.current.id }),
      })
      inputRequest.current = null
      if (readRunId() === runId) setDraft(value => value === draft ? '' : value)
      setInputRefresh(n => n + 1)
    } catch (err) {
      if (readRunId() === runId) setError(String(err))
    } finally {
      setSubmitting(false)
    }
  }

  async function submitWithModel(resource: string, body: object) {
    try {
      return await api<Run>(token, resource, { method: 'POST', body: JSON.stringify(body) })
    } catch (err) {
      // A deployment can change the catalog while a draft is open. Never replay the request.
      if (err instanceof ApiError && err.status === 422) {
        const fresh = await api<Workspaces>(token, 'workspaces').catch(() => null)
        if (fresh) setListing(current => current && current === listing ? {
          ...current, provider: fresh.provider, models: fresh.models, default_model: fresh.default_model,
        } : current)
      }
      throw err
    }
  }

  useEffect(() => {
    setReadyDraft(draftKey)
    setTargets(Object.fromEntries(Object.entries(defaults?.budget ?? {}).filter(([,v]) => v != null)))
    setContinuation(defaults?.history ?? 'history')
  }, [runId, draftKey, defaults?.history, JSON.stringify(defaults?.budget)])

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (accepting) return sendInput('steer')
    if (!canSend || readyDraft !== draftKey || !selection.target || !draft.trim()) return
    if (direct && (mode === 'read-only' || defaults?.delivery !== 'direct')) {
      setError('当前会话绑定直接编辑。请检查项目授权与运行模式，或新建隔离会话。')
      return
    }
    if (run?.outcome?.error_code === 'COMMAND_NOT_CONFIGURED' && draft.trim() === run.prompt.trim() &&
        !confirm('相同请求上次触发了未登记的命令。请先检查可用工具和已有改动。仍要重新调用模型？')) return
    if (direct && (!run || mode !== 'auto') && !confirm('直接编辑「' + workspaceName + '」？文件会立即写入原目录，包含未提交的修改。取消或验证失败不会自动回滚。')) return
    const payload = {
      ...(direct ? { direct_edit: true } : {}),
      ...(Object.keys(targets).length || defaults?.budget && Object.values(defaults.budget).some(v => v != null) ? {soft_budget: targets} : {}),
      workspace_id: selectedWorkspace, prompt: draft.trim(), mode: chatting ? 'read-only' : mode,
      ...selection.target,
      ...(pickedSkills.length || skillDraft?.key === skillKey ? {
        skills: pickedSkills.map(({ id, sha256 }) => ({ id, sha256 })),
      } : {}),
      ...(run ? { session_id: run.session_id, continuation, acknowledge_interrupted: acknowledged } : {}),
    }
    const input = JSON.stringify(payload)
    if (request.current?.input !== input) request.current = { input, id: crypto.randomUUID() }
    setSubmitting(true)
    setError('')
    try {
      const created = await submitWithModel('runs', { ...payload, request_id: request.current.id })
      request.current = null
      setSkillDraft(null)
      setDraft('')
      openRun(created.run_id)
    } catch (err) {
      setError(String(err))
    } finally {
      setSubmitting(false)
    }
  }

  async function forkRun(source: Run, prompt: string, mode: Mode, target: ModelTarget) {
    const payload = {
      workspace_id: source.workspace_id, fork_from_run_id: source.run_id, prompt, mode,
      ...target,
    }
    const input = JSON.stringify(payload)
    if (forkRequest.current?.input !== input) forkRequest.current = { input, id: crypto.randomUUID() }
    const created = await submitWithModel('runs', { ...payload, request_id: forkRequest.current.id })
    forkRequest.current = null
    setForkTarget(null)
    setSkillDraft(null)
    openRun(created.run_id)
  }

  function chooseSkill(skill: SkillSelection) {
    const previous = pickedSkills.find(item => item.id === skill.id)
    const remaining = pickedSkills.filter(item => item.id !== skill.id)
    setSkillDraft({
      key: skillKey,
      items: previous?.sha256 === skill.sha256
        ? remaining : [...remaining, { id: skill.id, sha256: skill.sha256, name: skill.name, source: skill.source }],
    })
  }

  async function undoChange(target: UndoTarget) {
    const input = JSON.stringify([runId, target.operation_id])
    if (reviewRequest.current?.input !== input) reviewRequest.current = { input, id: crypto.randomUUID() }
    const created = await api<Run>(token, 'runs/' + runId + '/undo', {
      method: 'POST',
      body: JSON.stringify({ operation_id: target.operation_id, request_id: reviewRequest.current.id }),
    })
    reviewRequest.current = null
    openRun(created.run_id, 'changes')
  }

  async function createProject(directory: { path: string; display_path: string }) {
    await api<void>(token, 'workspaces', { method: 'POST', body: JSON.stringify({ path: directory.path }) })
    const config = await api<Workspaces>(token, 'workspaces')
    setListing(config)
    setShowPicker(false)
    newThread(config.workspaces.find(item => item.path === directory.display_path)?.id)
  }

  async function renameProject(item: Workspace, alias: string) {
    const updated = await api<{ alias: string | null; label: string }>(token, 'workspaces/' + item.id, {
      method: 'PATCH', body: JSON.stringify({ alias }),
    })
    setListing(current => current ? {
      ...current,
      workspaces: current.workspaces.map(project => project.id === item.id ? { ...project, ...updated } : project),
    } : current)
  }

  async function archive(thread: Thread) {
    try {
      await api<void>(token, 'threads/' + thread.session_id, {
        method: 'PATCH', body: JSON.stringify({ archived: !thread.archived }),
      })
      const rows = await api<Thread[]>(token, 'threads')
      setThreads(rows.filter(row => !deletedSessions.current.has(row.session_id)))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  async function deleteThread(thread: Thread) {
    await api(token, 'threads/' + thread.session_id, { method: 'DELETE' })
    deletedSessions.current.add(thread.session_id)
    setThreads(rows => rows.filter(row => row.session_id !== thread.session_id))
    if (run?.session_id === thread.session_id || runId === thread.run_id) {
      setWorkspace(thread.workspace_id)
      setTurns([])
      setSkillDraft(null)
      openRun('', null, true)
    }
  }

  async function decide(item: Approval, decision: ApprovalDecision) {
    setDeciding(true)
    setError('')
    try {
      await api<void>(token, 'runs/' + runId + '/approvals/' + item.id, {
        method: 'POST', body: JSON.stringify({ decision }),
      })
      setApproval(prior => prior?.id === item.id ? null : prior)
    } catch (err) {
      setError(String(err))
    } finally {
      setDeciding(false)
    }
  }

  async function cancel() {
    setStopping(true)
    setError('')
    try {
      await api<void>(token, 'runs/' + runId + '/cancel', { method: 'POST' })
    } catch (err) {
      setError(String(err))
      setStopping(false)
    }
  }

  async function submitReview(hunks: string[]) {
    const input = JSON.stringify([runId, hunks])
    if (reviewRequest.current?.input !== input) reviewRequest.current = { input, id: crypto.randomUUID() }
    setError('')
    try {
      const created = await api<Run>(token, 'runs/' + runId + '/review', {
        method: 'POST', body: JSON.stringify({ hunks, request_id: reviewRequest.current.id }),
      })
      reviewRequest.current = null
      openRun(created.run_id, 'checks')
    } catch (err) {
      setError(String(err))
    }
  }

  async function submitFeedback(feedback: ReviewFeedback) {
    if (!selection.target) throw new Error(selection.warning)
    const payload = { ...feedback, ...selection.target }
    const input = JSON.stringify([runId, payload])
    if (reviewRequest.current?.input !== input) reviewRequest.current = { input, id: crypto.randomUUID() }
    const created = await submitWithModel('runs/' + runId + '/review/feedback', {
      ...payload, request_id: reviewRequest.current.id,
    })
    reviewRequest.current = null
    openRun(created.run_id)
  }

  function preflightReview(hunks: string[]) {
    return api<PatchPreflight>(token, 'runs/' + runId + '/review/preflight', {
      method: 'POST', body: JSON.stringify({ hunks }),
    })
  }

  function startDrag(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return
    event.currentTarget.setPointerCapture(event.pointerId)
    drag.current = { x: event.clientX, width }
  }

  if (!listing) return <main className="login-screen">
    <form className="access" onSubmit={event => void connect(event)}>
      <div className="brand"><span className="brand-mark">✦</span>StellarWeaver</div>
      <h1>{authOptions?.password ? authMode === 'login' ? '登录工作台' : '注册账号' : '连接本地工作台'}</h1>
      {error && <p className="notice" role="alert">{error}</p>}
      {authOptions?.password && <>
        <label htmlFor="username">账号名</label>
        <input id="username" autoComplete="username" value={username} required minLength={3} maxLength={40}
          onChange={event => setUsername(event.target.value)} />
        <label htmlFor="password">密码</label>
        <input id="password" type="password" autoComplete={authMode === 'login' ? 'current-password' : 'new-password'}
          value={password} required minLength={8} maxLength={128} onChange={event => setPassword(event.target.value)} />
        <button className="primary" disabled={authorizing}>{authMode === 'login' ? '登录' : '注册并登录'}</button>
        <button type="button" onClick={() => { setAuthMode(authMode === 'login' ? 'register' : 'login'); setError(''); setPassword('') }}>
          {authMode === 'login' ? '注册账号' : '返回登录'}</button>
      </>}
      {authOptions?.oidc && <a className="login-link" href="/api/v1/auth/login">使用组织账号登录</a>}
      {authOptions?.bearer && !authOptions.password && <>
        <label htmlFor="connection-token">访问令牌</label>
        <input id="connection-token" type="password" autoComplete="off" value={draftToken}
          onChange={event => setDraftToken(event.target.value)} />
        <button className="primary">连接</button>
      </>}
    </form>
  </main>

  const workspaceName = currentProject?.label
  const accountName = listing.account?.name ?? '本机工作台'
  const disconnectLabel = browserSession ? '退出登录' : '断开'
  const title = run?.is_review || activeThread?.is_review ? '补丁验证'
    : activeThread?.title.split('\n')[0] ?? run?.thread_title ?? run?.prompt.split('\n')[0] ?? (chatting ? '普通对话' : '新任务')
  const inExperiments = view === 'experiments' && listing.experiment_available
  const inSkills = view === 'skills'
  const inSettings = view === 'settings' && listing.settings_enabled
  const showingConversation = !inExperiments && !inSkills && !inSettings

  return <main className={'workbench' + (panel && showingConversation ? ' panel-open' : '') + (showNavigation ? ' nav-open' : '')}
    style={{ '--inspector-width': width + 'px' } as React.CSSProperties}
    onKeyDown={event => { if (event.key === 'Escape') { setPanel(null); setShowNavigation(false) } }}>
    {showNavigation && <button type="button" className="nav-scrim" aria-label="关闭线程导航" onClick={() => setShowNavigation(false)} />}
    <aside className="sidebar" aria-label="线程导航">
      <div className="brand"><span className="brand-mark" aria-hidden="true">✦</span><span>StellarWeaver</span></div>
      {writable ? <div className="sidebar-actions">
        <button className="new-thread" type="button" onClick={() => newThread(chatWorkspace?.id)}><span aria-hidden="true">＋</span> 新任务</button>
        {listing.manage_workspaces && <button className="new-workspace" type="button" onClick={() => setShowPicker(true)}>新建工作区</button>}
      </div>
        : <div className="sidebar-empty">查看模式</div>}
      <nav className="threads" aria-label="项目与线程">
        {listing.workspaces.map(item => <WorkspaceGroup key={item.id} item={item}
          threads={threads.filter(thread => thread.workspace_id === item.id)} selectedSession={showingConversation ? run?.session_id : undefined}
          runId={showingConversation ? runId : ''} selectedWorkspace={selectedWorkspace} waiting={Boolean(approval)} writable={writable}
          manage={Boolean(listing.manage_workspaces)} onNew={newThread} onOpen={openRun}
          onArchive={thread => void archive(thread)} onRename={setRenameTarget}
          onDelete={(thread, label, project) => setDeleteTarget({ thread, label, project })} />)}
        {!threads.length && <p className="sidebar-empty">还没有线程。</p>}
      </nav>
      <div className="sidebar-footer">
        <button type="button" className="sidebar-skills" aria-current={inSkills ? 'page' : undefined}
          onClick={() => navigateView('skills')}>Skills 库</button>
        {listing.settings_enabled && <button type="button" aria-current={inSettings ? 'page' : undefined}
          onClick={() => navigateView('settings')}><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="M2 7h5m4 0h11M2 17h11m4 0h5"/><circle cx="9" cy="7" r="2.5"/><circle cx="15" cy="17" r="2.5"/></svg>设置</button>}
        <div className="sidebar-account">
          {listing.account?.role === 'admin' && <button className="account-audit" type="button"
            onClick={() => setShowAdmin(true)}>审计与用量</button>}
          <span className="local-indicator" title={accountName}><i aria-hidden="true" />
            <span className="account-name">{accountName}</span></span>
          <button className="sign-out" type="button" aria-label={disconnectLabel} title={disconnectLabel}
            onClick={() => void disconnect()}><span className="power-icon" aria-hidden="true" /></button>
        </div>
      </div>
    </aside>

    {inSettings ? <Suspense fallback={<p>正在加载设置…</p>}><SettingsPage token={token} repair={listing.repair_enabled}
      projects={listing.workspaces.filter(p => p.kind !== 'chat')} onSkills={() => navigateView('skills')}
      onAudit={listing.account?.role === 'admin' ? () => setShowAdmin(true) : undefined}
      onReturn={() => navigateView('conversation')} onMenu={() => setShowNavigation(true)}
      onSaved={async () => {
        const fresh = await api<Workspaces>(token, 'workspaces')
        setListing(fresh)
        if (!runId) { selection.reset(); setMode(null) }
      }} /></Suspense> : inExperiments ? <Suspense fallback={<section className="conversation"><p className="muted" style={{ padding: 24 }}>正在加载实验记录…</p></section>}><ExperimentPage token={token} onOpenNavigation={() => setShowNavigation(true)}
      onReturn={() => navigateView('conversation')} /></Suspense> : inSkills ? <Suspense fallback={<section className="conversation"><p className="muted" style={{ padding: 24 }}>正在加载 Skills 库…</p></section>}><SkillsPage
        key={loaded ? selectedWorkspace : undefined} token={token} workspace={loaded ? selectedWorkspace : undefined}
        workspaceLabel={workspaceName} waitingForWorkspace={!loaded && !error} picks={pickedSkills}
        onPick={canPickSkills ? chooseSkill : undefined}
        onTrustChange={enabled => {
          if (!enabled) setSkillDraft(previous => previous && previous.key !== skillKey ? previous : {
            key: skillKey, items: (previous?.items ?? pickedSkills).filter(skill => skill.source !== '项目'),
          })
        }} onOpenNavigation={() => setShowNavigation(true)} onReturn={() => navigateView('conversation')} /></Suspense>
      : <section className="conversation" aria-label="当前对话">
      <header className="topbar">
        <button className="icon-btn nav-toggle" type="button" aria-label="打开线程导航" onClick={() => setShowNavigation(true)}>☰</button>
        <div className="thread-heading"><h1 title={title}>{title}</h1>
          <div className="thread-meta">
            {workspaceName && <span>{workspaceName}</span>}
            {!chatting && (run?.isolated || (!runId && listing.isolated)) && <span className={'meta-segment' + (direct ? ' direct-label' : '')}>{direct ? '直接编辑 · 立即写入原目录' : '独立工作区'}</span>}
            {!run?.write_issues?.length && run?.outcome?.error_code?.startsWith('DIRECT_') && <strong className="direct-label">已停止直接写入，请核对本地变更与恢复副本</strong>}
            {run?.fork_from_run_id && <span className="meta-segment">分叉自 {run.fork_from_run_id.slice(0, 8)}</span>}
            {run && <><span className="meta-segment" data-testid="run-status" aria-label={runLabel(run.status)}>{runLabel(run.status)}</span>
              <span className="sr-only" data-testid="session-id">{run.session_id}</span></>}
          </div>
        </div>
        {run?.can_fork && writable && <button type="button" onClick={() => setForkTarget(run)}>从此轮分叉</button>}
        {run && showLiveDiffBadge && <button className="live-diff-badge" type="button"
          aria-expanded={panel === 'changes'} aria-controls={panel ? 'run-inspector' : undefined}
          onClick={() => setPanel(panel === 'changes' ? null : 'changes')}>
          {liveDiff?.diff_status === 'unavailable' && liveChangedFiles === 0
            ? '改动 · 暂不可用'
            : `改动 · ${liveChangedFiles}`}
        </button>}
        {run && <button className="panel-toggle" type="button" aria-expanded={Boolean(panel)} aria-controls={panel ? 'run-inspector' : undefined}
          onClick={() => setPanel(panel ? null : (run.has_report || showLiveDiffBadge) ? 'changes' : 'logs')}>运行详情</button>}
      </header>

      <div className="chat-scroll" ref={scroll}
        onScroll={event => { const el = event.currentTarget; nearBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 110 }}>
        {error && <p className="notice chat-width" role="alert">{error}</p>}
        {reconnecting && <p className="chat-width muted" role="status">正在重新连接运行事件…</p>}
        {runId && !run && !error && <p className="chat-width muted" role="status">正在加载对话…</p>}
        {!runId && <div className="empty-state">
          <span className="empty-mark" aria-hidden="true">✦</span>
          <h2>今天想完成什么？</h2>
          <p>{chatting ? '直接开始对话。' : direct ? '直接编辑原项目，测试仍在沙箱内执行。已写入的文件不会随任务取消而回滚。' : listing.isolated ? defaults?.source === 'local' ? '新线程将从本地修改创建独立工作区。' : '新线程从仓库已提交的 HEAD 创建独立工作区。' : '选择项目，开始一个新任务。'}</p>
        </div>}
        <div className="chat-width">
          {conversation.map(turn => <Turn collapse={listing.preferences?.collapse} key={turn.run_id} run={turn} focused={turn.run_id === runId}
            events={turn.run_id === runId ? visibleEvents : undefined}
            hasReport={Boolean(turn.has_report)} approval={turn.run_id === runId && approval && run?.status === 'active' && !stopping
              ? <ApprovalCard item={approval} busy={deciding} onDecision={decision => void decide(approval, decision)} /> : null}
            onResume={turn.run_id === runId && newest?.run_id === runId && canSend && !active &&
              !activeThread?.archived && !turn.outcome?.unfinished_tools && !turn.requires_acknowledgement ? () => {
                const updates = turn.inputs?.filter(i => i.kind === 'steer' && ['injected','requested'].includes(i.state))
                  .map(i => i.content) ?? []
                const resume = ['请继续上一轮未完成的工作。先核对当前文件、已有改动和验证结果，避免重复执行已经完成的操作。原任务与补充要求如下。',
                  turn.prompt, ...updates].join('\n')
                setDraft(prev => prev.includes(resume) ? prev : [resume, prev].filter(Boolean).join('\n\n'))
                composer.current?.focus()
              } : undefined}
            onOpen={() => openRun(turn.run_id)}
            onLogs={() => openRun(turn.run_id, 'logs')}
            onReview={() => openRun(turn.run_id, 'changes')}
            onAcceptance={() => openRun(turn.run_id, 'acceptance')}
            onChecks={() => openRun(turn.run_id, 'checks')} />)}
        </div>
      </div>

      <div className="composer-wrap">
        <form className="composer" onSubmit={submit}>
          {activeThread?.archived && <div className="composer-notice"><span>此会话已归档。</span>
            {writable && <button type="button" onClick={() => void archive(activeThread)}>恢复会话</button>}
          </div>}
          {recovery && <div className="recovery">
            <label className="inline-label"><input type="checkbox" checked={acknowledged}
              onChange={event => setAcknowledged(event.target.checked)} />我已检查中断记录，确认继续</label>
          </div>}
          {needLatest && <div className="composer-notice"><span>最新一轮已中断。</span>
            <button type="button" onClick={() => newest && openRun(newest.run_id)}>查看中断记录</button>
          </div>}
          {continuation === 'reset' && canContinue && !active && <p className="composer-notice">
            发送后，后续追问只使用从本轮开始的历史，工作区和可查看的对话记录保留。
          </p>}
          {run && writable && !canContinue && !run.is_review && <div className="composer-notice">
            <span>此线程仅供查看。</span><button type="button" onClick={() => newThread()}>开始新任务</button>
          </div>}
          {run?.is_review && writable && <div className="composer-notice">
            <span>这是独立的补丁验证记录。</span><button type="button" onClick={() => newThread()}>开始新任务</button>
          </div>}
          {run && writable && canContinue && <InputQueue key={runId} token={token} run={run}
            editable={Boolean(accepting)} onRefresh={() => setInputRefresh(n => n + 1)}
            onRestore={body => { setDraft(previous => previous ? previous + '\n' + body : body); composer.current?.focus() }}
            onOpen={id => openRun(id)} />}
          {!active && run?.write_issues?.map(issue=><WriteIssueCard key={issue.operation_id} runId={runId} issue={issue}/>)}
          {run?.can_deliver_history && canContinue && writable && !active && !activeThread?.archived &&
            <HistoryDelivery key={'history-'+runId} run={run} token={token} switched={defaults?.delivery==='direct'}
              onNew={() => {
                const text=draft
                newThread(threadWorkspace)
                setMode(defaults?.mode==='repair'?'repair':'auto')
                setDraft(text)
              }} onQueue={(id,item)=>{
                if(readRunId()!==runId) return
                if(id!==runId) openRun(id,null,false,true)
                else setSnapshot(prev=>prev?.run_id===id?{...prev,writeback:item}:prev)
              }}/>}
          {run?.writeback && !active && <WritebackNotice onDiff={()=>setPanel('changes')} key={runId} token={token} run={run} allowed={writable && canContinue && latestIsKnown} />}
          {writable && (!active || accepting) && !run?.is_review && <BudgetEditor
            key={runId + String(accepting)} runId={runId} events={visibleEvents} live={Boolean(accepting)}
            token={token} value={targets} change={setTargets} />}
          <label className="sr-only" htmlFor="prompt">任务说明</label>
          <textarea id="prompt" ref={composer} value={draft} maxLength={8000} rows={2} disabled={!writable}
            onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) {
                event.preventDefault()
                if (event.ctrlKey && accepting) void sendInput('follow_up')
                else event.currentTarget.form?.requestSubmit()
              }
            }}
            placeholder={!writable ? '你的角色可以查看此项目的会话。' : accepting ? '补充当前要求，或安排完成后的追问…' : active ? '本轮运行中，可先写下追问…' : canContinue ? '继续追问这个线程…' : '描述我可以帮你完成的任务…'} />
          <div className="composer-toolbar">
            <div className="composer-meta">
              {!runId && listing.workspaces.length > 1 && <label className="inline-label composer-workspace">项目
                <select value={workspace} disabled={submitting} onChange={event => switchWorkspace(event.target.value)}>
                  {listing.workspaces.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
                </select></label>}
              {run && writable && canContinue && !activeThread?.archived && !active && <label className="inline-label composer-continuation">
                <span className="sr-only">继续方式</span><select value={continuation}
                  onChange={event => setContinuation(event.target.value as Continuation)}>
                  <option value="history">续接历史</option>
                  <option value="fresh">仅本轮忽略</option>
                  <option value="reset">从本轮清空</option>
                </select></label>}
            </div>
            <div className="composer-end">
              {writable && run?.status === 'active' && <button type="button" disabled={stopping} onClick={() => void cancel()}>
                {stopping ? '正在取消…' : '取消运行'}</button>}
              <div className="composer-submit">
                <ContextMeter events={visibleEvents} limit={run && run.status !== 'active'
                  ? run.context_window_tokens ?? null : run?.context_window_tokens ?? defaults?.window ?? listing.context_window_tokens} />
                {canPickSkills && <ComposerSkills key={skillKey} token={token} workspace={selectedWorkspace}
                  picks={pickedSkills} onPick={chooseSkill} onLibrary={() => navigateView('skills')} />}
                {listing.repair_enabled && !chatting && !active && <label className="inline-label composer-mode">
                  <span className="sr-only">运行模式</span>
                  <select value={mode} onChange={event => setMode(event.target.value as Mode)}>
                    <option value="auto">auto</option><option value="read-only">只读</option><option value="repair">修改</option>
                  </select></label>}
                {canQueue && <button type="button" title="本轮正常完成后，按当前模式续接历史（Ctrl + Enter）"
                  disabled={submitting || !draft.trim()} onClick={() => void sendInput('follow_up')}>排队追问</button>}
                <button className="primary send-button" title={accepting ? '已启动的操作仍可能完成，下一次模型请求将收到补充' : undefined}
                  disabled={(!accepting && !canSend) || submitting || !draft.trim()}>
                  {submitting ? '提交中…' : accepting ? '立即补充' : runId ? '发送追问' : chatting ? '发送' : mode === 'read-only' ? '运行只读任务' : mode === 'repair' ? '运行修复任务' : '运行任务'}
                </button>
              </div>
            </div>
          </div>
          {selection.warning && loaded && !active && !run?.is_review &&
            <div className="model-notice" role="status">{selection.warning}</div>}
          <div className="composer-footnote">
            {currentProject?.path && <code className="composer-path" title={currentProject.path}>{currentProject.path}</code>}
            <ModelPicker selection={selection} disabled={!canPickModel} />
          </div>
        </form>
      </div>
    </section>}
    {panel && showingConversation && <>
      <div className="resize-handle" role="separator" aria-label="调整运行详情宽度" aria-orientation="vertical"
        aria-valuenow={width} aria-valuemin={330} aria-valuemax={680} tabIndex={0}
        onPointerDown={startDrag} onPointerMove={event => {
          if (drag.current) setWidth(clampWidth(drag.current.width + drag.current.x - event.clientX))
        }}
        onPointerUp={() => { drag.current = null }} onLostPointerCapture={() => { drag.current = null }}
        onKeyDown={event => {
          if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
            event.preventDefault()
            setWidth(clampWidth(width + (event.key === 'ArrowLeft' ? 24 : -24)))
          }
        }} />
      <button className="panel-scrim" type="button" aria-label="收起运行详情" onClick={() => setPanel(null)} />
      <Inspector key={runId} active={panel} onSelect={setPanel} onClose={() => setPanel(null)}
        runId={runId} running={run?.status === 'active'}
        onDraft={writable && canContinue && !active && latestIsKnown && !activeThread?.archived ? body => {
          setDraft(previous => previous ? previous + '\n' + body : body)
          setPanel(null)
          composer.current?.focus()
        } : undefined}
        delivery={currentReport} events={visibleEvents}
        canApply={run?.status === 'completed' && Boolean(listing.isolated && listing.repair_enabled)}
        feedbackModel={selection}
        canFeedback={Boolean(historyTurns.length && canContinue && !activeThread?.archived && latestIsKnown && !active)}
        exportRun={run && run.status !== 'active' ? format => downloadRun(token, runId, format) : undefined}
        renderArchive={event => event.payload.operation_id && event.payload.archive_streams?.length
          ? <ArchiveOutput token={token} runId={runId} operationId={event.payload.operation_id} streams={event.payload.archive_streams} />
          : null}
        undoTarget={canAskUndo ? undoTarget : null} onUndo={undoChange}
        isReview={Boolean(run?.is_review)} targetLabel={currentProject?.path ?? currentProject?.label}
        onReview={submitReview} onFeedback={submitFeedback} onPreflight={preflightReview} />
    </>}
    {showAdmin && <Suspense fallback={null}><AdminPanel token={token} onClose={() => setShowAdmin(false)} /></Suspense>}

    {forkTarget && <ForkDialog listing={listing} run={forkTarget} allowRepair={listing.repair_enabled}
      onClose={() => setForkTarget(null)} onFork={(prompt, mode, target) => forkRun(forkTarget, prompt, mode, target)} />}
    {showPicker && <ProjectPicker onClose={() => setShowPicker(false)} onCreate={createProject} />}
    {renameTarget && <ProjectAliasDialog item={renameTarget} onClose={() => setRenameTarget(null)}
      onSave={alias => renameProject(renameTarget, alias)} />}
    {deleteTarget && <DeleteThreadDialog title={deleteTarget.label} project={deleteTarget.project}
      onClose={() => setDeleteTarget(null)} onDelete={() => deleteThread(deleteTarget.thread)} />}
  </main>
}

createRoot(document.getElementById('root')!).render(
  <ErrorBoundary>
    <App />
  </ErrorBoundary>
)
