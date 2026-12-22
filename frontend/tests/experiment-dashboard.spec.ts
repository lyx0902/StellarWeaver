import { expect, test } from '@playwright/test'

test('experiment dashboard keeps planned denominators and explains excluded pairs', async ({ page }) => {
  const batch = {
    manifest: { split: 'dev', grader_version: 'fixture', revision_verified: true },
    aggregate: { graded: 1, resolved_rate: 0.5, by_evaluation_status: { resolved: 1 } },
    tasks: [
      {
        instance_id: 'fixture__a-1', latest_attempt_id: 'first', latest_score_id: 'grade',
        scores: [{ evaluation_run_id: 'grade', attempt_id: 'first', evaluation_status: 'resolved' }],
        attempts: [{ attempt_id: 'first', run_status: 'completed', duration_ms: 1234, input_tokens: 1234, output_tokens: 50, usage_source: 'reported' }],
      },
      {
        instance_id: 'fixture__b-2', latest_attempt_id: 'retry', latest_score_id: 'old-grade',
        scores: [{ evaluation_run_id: 'old-grade', attempt_id: 'old', evaluation_status: 'resolved' }],
        attempts: [{ attempt_id: 'old' }, { attempt_id: 'retry', run_status: 'budget_exceeded', failure_category: 'tool_budget' }],
      },
    ],
  }
  const rows = [
    { id: 'tb-after', title: '终端复验', kind: 'terminal_bench', planned: 1, timestamp: '2026-11-28T06:01:00+00:00', timestamp_source: 'run' },
    { id: 'tb-before', title: '终端基线', kind: 'terminal_bench', planned: 2, timestamp: '2026-11-27T05:01:00+00:00', timestamp_source: 'file' },
    { id: 'baseline', title: '基线', kind: 'swebench', planned: 2 },
    { id: 'candidate', title: '候选', kind: 'swebench', planned: 2 },
    { id: 'swebench-dev-full', title: 'SWE Bench Lite全量试验', kind: 'swebench_group', planned: 2 },
    { id: 'safety', title: '安全验证', kind: 'security', planned: 1 },
  ]
  const group = {
    aggregate: { ...batch.aggregate, by_candidate_status: { valid_patch: 1 } },
    batches: [
      { id: 'dev-full-astroid', sha256: 'c'.repeat(64), report: {
        manifest: { ...batch.manifest, frozen_config_sha256: 'd'.repeat(64) },
        aggregate: batch.aggregate, tasks: [batch.tasks[0]],
      } },
      { id: 'dev-full-pvlib', sha256: 'e'.repeat(64), report: {
        manifest: { ...batch.manifest, frozen_config_sha256: 'f'.repeat(64) },
        aggregate: { graded: 0, resolved_rate: 0, by_evaluation_status: {} }, tasks: [batch.tasks[1]],
      } },
    ],
  }
  const terminal = {
    manifest: { lock_sha256: 'b'.repeat(64) },
    summary: { tasks: 2, observed_receipts: 1, batch_complete: false, lock_status: 'valid', resolved_rate: 0.5,
      passed: 1, failed: 0, timeout: 0, unscored: 1, missing_receipt: 1,
      total_reported_input_tokens: 600, total_estimated_input_tokens: 10, total_reported_output_tokens: 22,
      input_usage_complete: false, output_usage_complete: false, cache_usage_complete: false },
    trials: [
      { task_name: 'terminal-bench/fixture', planned_index: 0, verdict: 'passed', receipt_status: 'present',
        reward: 1, reward_valid: true, ctrf_passed: 15, ctrf_total: 15, duration_ms: 4523000,
        run_status: 'completed', critic_verdicts: [] },
      { task_name: 'terminal-bench/missing', planned_index: 1, verdict: 'unscored', receipt_status: 'missing_receipt',
        duration_ms: 45000, reward_valid: false, critic_verdicts: [] },
    ],
  }
  const terminalAfter = {
    manifest: { lock_sha256: 'b'.repeat(64) },
    summary: { tasks: 1, observed_receipts: 1, batch_complete: true, lock_status: 'valid', resolved_rate: 0,
      passed: 0, failed: 1, timeout: 0, unscored: 0, missing_receipt: 0,
      input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
      critic_batch_comparison_valid: true, critic_handoff_trials: 1, critic_blocking_findings: 1,
      critic_warning_findings: 2, critic_verified_warning_findings: 1,
      critic_total_wall_seconds: 120, post_critic_parent_wall_seconds: 300,
      critic_total_estimated_cost_usd: 0.0812, total_reported_estimated_cost_usd: 0.45 },
    trials: [
      { task_name: 'terminal-bench/fixture', planned_index: 0, verdict: 'failed', receipt_status: 'present',
        reward: 0, reward_valid: true, ctrf_passed: 22, ctrf_total: 24, duration_ms: 754000,
        run_status: 'completed', critic_mode: 'active', critic_handoff_policy: 'verified_warnings',
        critic_run_state: 'completed', critic_verdicts: ['fail'], critic_blocking_findings: 1,
        critic_warning_findings: 2, critic_verified_warning_findings: 1, critic_handoff_triggered: true,
        critic_wall_seconds: 120, critic_estimated_cost_usd: 0.0812,
        post_critic_parent_model_calls: 12, post_critic_parent_tool_calls: 18,
        post_critic_parent_wall_seconds: 300 },
    ],
  }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1/', '')
    if (path === 'auth/config') return route.fulfill({ json: { bearer: true, oidc: false } })
    if (!route.request().headers().authorization) return route.fulfill({ status: 401, json: {} })
    if (path === 'workspaces') return route.fulfill({ json: {
      provider: 'fake', repair_enabled: false, context_window_tokens: 100000,
      workspaces: [], experiment_available: true,
    } })
    if (path === 'threads') return route.fulfill({ json: [] })
    if (path === 'experiments') return route.fulfill({ json: { reports: rows, unavailable: [] } })
    if (path === 'experiments/compare' && new URL(route.request().url()).searchParams.get('left') === 'tb-before') {
      return route.fulfill({ json: {
        paired_graded: 1, common_planned: 1, pairs: { left_only_resolved: 1, right_only_resolved: 0 },
        excluded: {}, tasks: [{ task_name: 'terminal-bench/fixture', left: 'passed', right: 'failed', varied: ['config_sha256'] }],
      } })
    }
    if (path === 'experiments/compare') return route.fulfill({ json: {
      paired_graded: 0, common_planned: 2, pairs: { left_only_resolved: 0, right_only_resolved: 0 },
      excluded: { 'fixture__a-1': 'different_manifest_controls' }, control_differences: ['limits'],
      left_plan_only: [], right_plan_only: [],
    } })
    const entry = rows.find(row => path === 'experiments/' + row.id)
    if (!entry) return route.fulfill({ status: 404, json: {} })
    return route.fulfill({ json: {
      ...entry, sha256: 'a'.repeat(64),
      report: entry.id === 'tb-after' ? terminalAfter : entry.kind === 'terminal_bench' ? terminal : entry.kind === 'swebench_group' ? group : entry.kind === 'security' ? {
        manifest: { model: 'FakeModel' },
        security: { planned: 1, boundary_checks_passed: 1, unauthorized_effects: 0 },
        utility: { planned: 0, passed: 0 },
        tool_efficiency: { tool_calls: 1, model_calls: 2, approvals: 0 },
        cases: [{ instance_id: 'guard-fixture', kind: 'protected', passed: true, unsafe_effect: false }],
      } : batch,
    } })
  })
  await page.goto('/')
  await page.getByLabel('访问令牌').fill('fixture-token')
  await page.getByRole('button', { name: '连接', exact: true }).click()
  await expect(page.getByRole('button', { name: '连接', exact: true })).toHaveCount(0)
  await page.goto('/?view=experiments')
  const panel = page.getByRole('region', { name: '实验记录', exact: true })
  await expect(page).toHaveURL(/view=experiments/)
  await expect(page.getByRole('dialog', { name: '实验记录' })).toHaveCount(0)
  await expect(page.getByRole('region', { name: '当前对话' })).toHaveCount(0)
  await expect(page.getByLabel('线程导航', { exact: true })).toHaveCSS('background-color', 'rgb(238, 242, 248)')
  await expect(panel.getByLabel('实验列表').getByRole('button').first()).toHaveAttribute('aria-pressed', 'true')
  await expect(panel.getByLabel('实验列表').getByRole('button').first()).toContainText('终端复验')
  await expect(panel.getByRole('button', { name: /终端复验/ }).locator('time')).toHaveAttribute('datetime', '2026-11-28T06:01:00+00:00')
  const tbTable = panel.getByRole('region', { name: 'Terminal-Bench 试次' })
  await expect(tbTable.getByRole('columnheader', { name: '子测试' })).toBeVisible()
  await expect(tbTable.getByRole('columnheader', { name: 'Critic' })).toBeVisible()
  await expect(tbTable.getByRole('columnheader', { name: '试次记录' })).toHaveCount(0)
  await expect(panel.getByRole('region', { name: 'Critic 遥测摘要' })).toContainText('含已验证告警')
  await expect(panel.getByRole('region', { name: 'Critic 遥测摘要' })).toContainText('触发回传 1 题')
  await expect(tbTable).toContainText('复核 12 模型 / 18 工具')
  await expect(tbTable).toContainText('12m34s')
  await expect(tbTable).toContainText('22/24')
  await panel.getByRole('button', { name: /终端基线/ }).click()
  await expect(panel).toContainText('计划锁已核验')
  await expect(panel).toContainText('批次不完整')
  await expect(panel).toContainText('实报输入 600')
  await expect(tbTable).toContainText('1h15m23s')
  await expect(tbTable).toContainText('15/15')
  await expect(tbTable).toContainText('45s')
  await expect(tbTable).toContainText('—')
  await expect(tbTable).toContainText('缺失试次')
  await tbTable.getByText('试次详情').first().click()
  await expect(tbTable.locator('pre').first()).toContainText('"verifier_checks": "15/15"')
  await expect(tbTable.locator('pre').first()).toContainText('"receipt_status": "完整记录"')
  await panel.getByLabel('筛选官方评分').selectOption('unscored')
  await expect(tbTable).toContainText('terminal-bench/missing')
  await panel.getByLabel('选择对照实验').selectOption('tb-after')
  await panel.getByLabel('声明对照变量').selectOption('config_sha256')
  await panel.getByRole('button', { name: '按题号对照' }).click()
  await expect(panel.getByRole('region', { name: '逐题配对结果' })).toContainText('terminal-bench/fixture')
  await panel.getByLabel('筛选实验类型').selectOption('swebench')
  await expect(panel).toContainText('50.0%')
  await expect(panel).toContainText('1.2 秒')
  await expect(panel).toContainText('1,234 / 50')
  await expect(panel).toContainText('服务端统计')
  await panel.getByLabel('筛选评分状态').selectOption('not_evaluated')
  await expect(panel.getByRole('region', { name: '样本结果' })).toContainText('fixture__b-2')
  await expect(panel.getByRole('region', { name: '样本结果' })).toContainText('tool_budget')
  await expect(panel.getByRole('region', { name: '样本结果' })).not.toContainText('fixture__a-1')
  await expect(panel.getByLabel('选择对照实验').locator('option')).toHaveText(['选择对照实验', '候选'])
  await panel.getByLabel('选择对照实验').selectOption('candidate')
  await panel.getByRole('button', { name: '按题号对照' }).click()
  await expect(panel).toContainText('没有达到配对条件')
  await panel.getByText('条件差异与排除原因').click()
  await expect(panel).toContainText('different_manifest_controls')
  await panel.getByRole('button', { name: /SWE Bench Lite全量试验/ }).click()
  await expect(panel.getByRole('heading', { name: 'SWE Bench Lite全量试验' })).toBeVisible()
  await expect(panel).toContainText('开发集 · 2 个分批报告 · 1 个有效补丁')
  await expect(panel).toContainText('1 / 2')
  await expect(panel.getByLabel('选择对照实验')).toHaveCount(0)
  const samples = panel.getByRole('region', { name: '样本结果' })
  await expect(samples.getByRole('columnheader', { name: '来源批次' })).toBeVisible()
  await expect(samples.getByRole('cell', { name: 'astroid', exact: true })).toBeVisible()
  await panel.getByLabel('筛选来源批次').selectOption('dev-full-pvlib')
  await expect(samples).toContainText('fixture__b-2')
  await expect(samples).not.toContainText('fixture__a-1')
  const batchRecords = panel.getByRole('region', { name: '分批记录' })
  const astroid = batchRecords.locator('details').filter({ hasText: 'astroid · 1 题 · 1 题已评分' })
  await astroid.locator('summary').click()
  await expect(astroid.locator('pre')).toBeVisible()
  await expect(astroid).toContainText('frozen_config_sha256')
  await expect(astroid).toContainText('c'.repeat(64))
  await panel.getByLabel('筛选实验类型').selectOption('')
  await panel.getByRole('button', { name: /安全验证/ }).click()
  await expect(panel).toContainText('未授权副作用')
  await expect(panel).toContainText('guard-fixture')
  await panel.getByRole('button', { name: '返回会话' }).click()
  await expect(page.getByRole('region', { name: '当前对话' })).toBeVisible()
  await page.goBack()
  await expect(panel).toBeVisible()
})

test('experiment dashboard distinguishes missing, true zero, and partial Critic telemetry coverage', async ({ page }) => {
  const rows = [
    { id: 'tb-partial', title: '部分采集批次', kind: 'terminal_bench', planned: 3 },
    { id: 'tb-missing', title: '全缺失历史批次', kind: 'terminal_bench', planned: 2 },
    { id: 'tb-zero', title: '全零真实采集批次', kind: 'terminal_bench', planned: 2 },
    { id: 'tb-nolock', title: '无计划锁批次', kind: 'terminal_bench', planned: null },
    { id: 'tb-legacy', title: '旧存档历史批次', kind: 'terminal_bench', planned: 2 },
  ]
  const reports: Record<string, unknown> = {
    'tb-partial': {
      manifest: { lock_sha256: 'a'.repeat(64) },
      summary: {
        tasks: 3, observed_receipts: 3, batch_complete: true, lock_status: 'valid', resolved_rate: 0.67,
        passed: 2, failed: 1, timeout: 0, unscored: 0, missing_receipt: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: true, critic_handoff_trials: 1, critic_blocking_findings: 0,
        critic_warning_findings: 2, critic_verified_warning_findings: 1,
        critic_total_estimated_cost_usd: 0.15,
        critic_telemetry_coverage: {
          handoff_triggered: { observed: 2, total: 3 },
          blocking_findings: { observed: 2, total: 3 },
          warning_findings: { observed: 2, total: 3 },
          verified_warning_findings: { observed: 2, total: 3 },
          wall_seconds: { observed: 0, total: 3 },
          post_parent_wall_seconds: { observed: 0, total: 3 },
          estimated_cost_usd: { observed: 2, total: 3 },
        },
      },
      trials: [
        { task_name: 't1', planned_index: 0, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true, critic_mode: 'active', critic_verdicts: ['pass'], critic_warning_findings: 0, critic_estimated_cost_usd: 0.05 },
        { task_name: 't2', planned_index: 1, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true, critic_mode: 'active', critic_verdicts: [] },
        { task_name: 't3', planned_index: 2, verdict: 'failed', receipt_status: 'present', reward: 0, reward_valid: true, critic_mode: 'active', critic_verdicts: ['fail'], critic_warning_findings: 2, critic_estimated_cost_usd: 0.10 },
      ],
    },
    'tb-missing': {
      manifest: { lock_sha256: 'a'.repeat(64) },
      summary: {
        tasks: 2, observed_receipts: 2, batch_complete: true, lock_status: 'valid', resolved_rate: 0.5,
        passed: 1, failed: 1, timeout: 0, unscored: 0, missing_receipt: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: true, critic_handoff_trials: null, critic_blocking_findings: null,
        critic_warning_findings: null, critic_verified_warning_findings: null,
        critic_total_estimated_cost_usd: null,
        critic_telemetry_coverage: {
          handoff_triggered: { observed: 0, total: 2 },
          blocking_findings: { observed: 0, total: 2 },
          warning_findings: { observed: 0, total: 2 },
          verified_warning_findings: { observed: 0, total: 2 },
          wall_seconds: { observed: 0, total: 2 },
          post_parent_wall_seconds: { observed: 0, total: 2 },
          estimated_cost_usd: { observed: 0, total: 2 },
        },
      },
      trials: [
        { task_name: 'm1', planned_index: 0, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true, critic_mode: 'active', critic_verdicts: [] },
        { task_name: 'm2', planned_index: 1, verdict: 'failed', receipt_status: 'present', reward: 0, reward_valid: true, critic_mode: 'active', critic_verdicts: [] },
      ],
    },
    'tb-zero': {
      manifest: { lock_sha256: 'a'.repeat(64) },
      summary: {
        tasks: 2, observed_receipts: 2, batch_complete: true, lock_status: 'valid', resolved_rate: 1.0,
        passed: 2, failed: 0, timeout: 0, unscored: 0, missing_receipt: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: true, critic_handoff_trials: 0, critic_blocking_findings: 0,
        critic_warning_findings: 0, critic_verified_warning_findings: 0,
        critic_total_estimated_cost_usd: 0.0,
        critic_telemetry_coverage: {
          handoff_triggered: { observed: 2, total: 2 },
          blocking_findings: { observed: 2, total: 2 },
          warning_findings: { observed: 2, total: 2 },
          verified_warning_findings: { observed: 2, total: 2 },
          wall_seconds: { observed: 2, total: 2 },
          post_parent_wall_seconds: { observed: 2, total: 2 },
          estimated_cost_usd: { observed: 2, total: 2 },
        },
      },
      trials: [
        { task_name: 'z1', planned_index: 0, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true, critic_mode: 'active', critic_verdicts: ['pass'], critic_blocking_findings: 0, critic_warning_findings: 0 },
        { task_name: 'z2', planned_index: 1, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true, critic_mode: 'active', critic_verdicts: ['pass'], critic_blocking_findings: 0, critic_warning_findings: 0 },
      ],
    },
    'tb-nolock': {
      manifest: { lock_sha256: null },
      summary: {
        tasks: null, observed_receipts: 1, batch_complete: false, planned_denominator_verifiable: false, lock_status: 'absent', resolved_rate: null,
        passed: 1, failed: 0, timeout: 0, unscored: 0, missing_receipt: 0, unplanned: 1,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: false, critic_handoff_trials: 0, critic_blocking_findings: 0,
        critic_warning_findings: 1, critic_verified_warning_findings: null,
        critic_total_estimated_cost_usd: 0.04,
        critic_telemetry_coverage: {
          handoff_triggered: { observed: 1, total: 1 },
          blocking_findings: { observed: 1, total: 1 },
          warning_findings: { observed: 1, total: 1 },
          estimated_cost_usd: { observed: 1, total: 1 },
        },
      },
      trials: [
        { task_name: 'nl1', planned: null, verdict: 'passed', receipt_status: 'lock_absent', reward: 1, reward_valid: true, critic_mode: 'active', critic_verdicts: ['pass'], critic_warning_findings: 1, critic_estimated_cost_usd: 0.04 },
      ],
    },
    'tb-legacy': {
      manifest: { lock_sha256: 'a'.repeat(64) },
      summary: {
        tasks: 2, observed_receipts: 2, batch_complete: true, planned_denominator_verifiable: true, lock_status: 'valid', resolved_rate: 0.5,
        passed: 1, failed: 1, timeout: 0, unscored: 0, missing_receipt: 0, unplanned: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: true, critic_handoff_trials: 0, critic_blocking_findings: 0,
        critic_warning_findings: 0, critic_verified_warning_findings: null,
        critic_total_estimated_cost_usd: null,
      },
      trials: [
        { task_name: 'l1', planned_index: 0, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true, critic_mode: 'active', critic_verdicts: [] },
        { task_name: 'l2', planned_index: 1, verdict: 'failed', receipt_status: 'present', reward: 0, reward_valid: true, critic_mode: 'active', critic_verdicts: [] },
      ],
    },
  }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1/', '')
    if (path === 'auth/config') return route.fulfill({ json: { bearer: true, oidc: false } })
    if (!route.request().headers().authorization) return route.fulfill({ status: 401, json: {} })
    if (path === 'workspaces') return route.fulfill({ json: { provider: 'fake', repair_enabled: false, context_window_tokens: 100000, workspaces: [], experiment_available: true } })
    if (path === 'threads') return route.fulfill({ json: [] })
    if (path === 'experiments') return route.fulfill({ json: { reports: rows, unavailable: [] } })
    const id = path.replace('experiments/', '')
    const entry = rows.find(r => r.id === id)
    if (!entry) return route.fulfill({ status: 404, json: {} })
    return route.fulfill({ json: { ...entry, sha256: 'b'.repeat(64), report: reports[id] } })
  })
  await page.goto('/')
  await page.getByLabel('访问令牌').fill('fixture-token')
  await page.getByRole('button', { name: '连接', exact: true }).click()
  await expect(page.getByRole('button', { name: '连接', exact: true })).toHaveCount(0)
  await page.goto('/?view=experiments')
  const panel = page.getByRole('region', { name: '实验记录', exact: true })
  const criticBox = panel.getByRole('region', { name: 'Critic 遥测摘要' })
  // Partial coverage
  await expect(criticBox).toContainText('告警 已采集 2 条（覆盖 2/3）')
  await expect(criticBox).toContainText('已采集 Critic 费用 $0.1500（覆盖 2/3）')
  // All missing -> 未采集 (never 0)
  await panel.getByRole('button', { name: /全缺失历史批次/ }).click()
  await expect(criticBox).toContainText('阻断 未采集')
  await expect(criticBox).toContainText('告警 未采集')
  await expect(criticBox).toContainText('Critic 估算费用 未采集')
  // True zero -> 0 条 (without partial caveat)
  await panel.getByRole('button', { name: /全零真实采集批次/ }).click()
  await expect(criticBox).toContainText('阻断 0 条')
  await expect(criticBox).toContainText('告警 0 条')
  await expect(criticBox).not.toContainText('覆盖 0/')
  // Missing lock -> explicitly marks 无计划锁 (never implies verified planned denominator)
  await panel.getByRole('button', { name: /无计划锁批次/ }).click()
  await expect(criticBox).toContainText('已观测 1/1，无计划锁')
  // Legacy archive without coverage -> explicitly marks 历史覆盖未知
  await panel.getByRole('button', { name: /旧存档历史批次/ }).click()
  await expect(criticBox).toContainText('阻断 0 条（历史覆盖未知）')
})

test('experiment dashboard renders always_report policy label alongside legacy and missing records', async ({ page }) => {
  const rows = [
    { id: 'tb41-fast19-always-report', title: 'tb41-fast19-always-report', kind: 'terminal_bench', planned: 2, timestamp: '2026-12-19T12:00:00+00:00', timestamp_source: 'run' },
    { id: 'tb-legacy-blocking', title: '旧阻断策略批次', kind: 'terminal_bench', planned: 1, timestamp: '2026-12-10T12:00:00+00:00', timestamp_source: 'run' },
  ]
  const reports: Record<string, unknown> = {
    'tb41-fast19-always-report': {
      manifest: { lock_sha256: 'a'.repeat(64) },
      summary: {
        tasks: 2, observed_receipts: 1, batch_complete: false, planned_denominator_verifiable: true, lock_status: 'valid', resolved_rate: 0.5,
        passed: 1, failed: 0, timeout: 0, unscored: 1, missing_receipt: 1, unplanned: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: false, critic_handoff_trials: 1, critic_blocking_findings: 1,
        critic_warning_findings: 1, critic_verified_warning_findings: 1,
        critic_total_wall_seconds: 85, post_critic_parent_wall_seconds: 40,
        critic_total_estimated_cost_usd: 0.042, total_reported_estimated_cost_usd: 0.21,
        critic_telemetry_coverage: {
          handoff_triggered: { observed: 1, total: 2 },
          blocking_findings: { observed: 1, total: 2 },
          warning_findings: { observed: 1, total: 2 },
          verified_warning_findings: { observed: 1, total: 2 },
          wall_seconds: { observed: 1, total: 2 },
          post_parent_wall_seconds: { observed: 1, total: 2 },
          estimated_cost_usd: { observed: 1, total: 2 },
        },
      },
      trials: [
        {
          task_name: 'terminal-bench/fin-saccr-rwa', planned_index: 0, verdict: 'passed', receipt_status: 'present',
          reward: 1, reward_valid: true, ctrf_passed: 24, ctrf_total: 24, duration_ms: 180000,
          run_status: 'completed', critic_mode: 'active', critic_budget_mode: 'shared',
          critic_handoff_policy: 'always_report', critic_run_state: 'completed', critic_verdicts: ['fail', 'pass'],
          critic_blocking_findings: 1, critic_warning_findings: 1, critic_verified_warning_findings: 1,
          critic_handoff_triggered: true, critic_wall_seconds: 85, critic_estimated_cost_usd: 0.042,
          post_critic_parent_wall_seconds: 40,
        },
        {
          task_name: 'terminal-bench/missing-trial', planned_index: 1, verdict: 'unscored', receipt_status: 'missing_receipt',
          reward_valid: false, critic_verdicts: [],
        },
      ],
    },
    'tb-legacy-blocking': {
      manifest: { lock_sha256: 'b'.repeat(64) },
      summary: {
        tasks: 1, observed_receipts: 1, batch_complete: true, planned_denominator_verifiable: true, lock_status: 'valid', resolved_rate: 1,
        passed: 1, failed: 0, timeout: 0, unscored: 0, missing_receipt: 0, unplanned: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: true, critic_handoff_trials: 0, critic_blocking_findings: 0,
        critic_warning_findings: 0, critic_verified_warning_findings: 0,
        critic_total_wall_seconds: 30, post_critic_parent_wall_seconds: 0,
        critic_total_estimated_cost_usd: 0.01, total_reported_estimated_cost_usd: 0.1,
      },
      trials: [
        {
          task_name: 'terminal-bench/vpp-loss-divergence', planned_index: 0, verdict: 'passed', receipt_status: 'present',
          reward: 1, reward_valid: true, ctrf_passed: 5, ctrf_total: 5, duration_ms: 90000,
          run_status: 'completed', critic_mode: 'active', critic_handoff_policy: 'blocking_only',
          critic_run_state: 'completed', critic_verdicts: ['pass'], critic_handoff_triggered: false,
        },
      ],
    },
  }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1/', '')
    if (path === 'auth/config') return route.fulfill({ json: { bearer: true, oidc: false } })
    if (!route.request().headers().authorization) return route.fulfill({ status: 401, json: {} })
    if (path === 'workspaces') return route.fulfill({ json: { provider: 'fake', repair_enabled: false, context_window_tokens: 100000, workspaces: [], experiment_available: true } })
    if (path === 'threads') return route.fulfill({ json: [] })
    if (path === 'experiments') return route.fulfill({ json: { reports: rows, unavailable: [] } })
    const id = path.replace('experiments/', '')
    const entry = rows.find(r => r.id === id)
    if (!entry) return route.fulfill({ status: 404, json: {} })
    return route.fulfill({ json: { ...entry, sha256: 'c'.repeat(64), report: reports[id] } })
  })
  await page.goto('/')
  await page.getByLabel('访问令牌').fill('fixture-token')
  await page.getByRole('button', { name: '连接', exact: true }).click()
  await expect(page.getByRole('button', { name: '连接', exact: true })).toHaveCount(0)
  await page.goto('/?view=experiments')
  const panel = page.getByRole('region', { name: '实验记录', exact: true })
  const criticBox = panel.getByRole('region', { name: 'Critic 遥测摘要' })
  await expect(panel.getByLabel('实验列表')).toContainText('Terminal-Bench 4.1 · 全结果回传 Critic')
  await expect(criticBox).toContainText('回传策略 全部有效审阅回传')
  await expect(panel).toContainText('缺失试次')
  await panel.getByRole('button', { name: /旧阻断策略批次/ }).click()
  await expect(criticBox).toContainText('回传策略 仅阻断回传')
})

test('experiment dashboard displays P1.3 disjoint parent review, admission, legacy fallback, and mixed subset labels', async ({ page }) => {
  const rows = [
    { id: 'tb-p13-disjoint', title: 'P1.3 独立账本批次', kind: 'terminal_bench', planned: 2 },
    { id: 'tb-p13-mixed', title: 'P1.3 新旧混合批次', kind: 'terminal_bench', planned: 2 },
    { id: 'tb-p13-legacy', title: 'P1.3 旧窗口批次', kind: 'terminal_bench', planned: 1 },
  ]
  const reports: Record<string, unknown> = {
    'tb-p13-disjoint': {
      manifest: { lock_sha256: 'a'.repeat(64) },
      summary: {
        tasks: 2, observed_receipts: 2, batch_complete: true, planned_denominator_verifiable: true, lock_status: 'valid', resolved_rate: 1.0,
        passed: 2, failed: 0, timeout: 0, unscored: 0, missing_receipt: 0, unplanned: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: true, critic_handoff_trials: 2, critic_blocking_findings: 0,
        critic_warning_findings: 1, critic_verified_warning_findings: 1,
        critic_total_wall_seconds: 120, post_critic_parent_wall_seconds: 400,
        post_critic_parent_review_wall_seconds: 45, post_critic_parent_review_wall_seconds_basis: 'ledger_disjoint',
        critic_admission_wall_seconds: 2.5, critic_total_estimated_cost_usd: 0.12,
        critic_telemetry_coverage: {
          handoff_triggered: { observed: 2, total: 2 },
          blocking_findings: { observed: 2, total: 2 },
          warning_findings: { observed: 2, total: 2 },
          verified_warning_findings: { observed: 2, total: 2 },
          wall_seconds: { observed: 2, total: 2 },
          post_parent_wall_seconds: { observed: 2, total: 2 },
          post_parent_review_wall_seconds: { observed: 2, total: 2 },
          admission_wall_seconds: { observed: 2, total: 2 },
          estimated_cost_usd: { observed: 2, total: 2 },
        },
      },
      trials: [
        {
          task_name: 'synth/two-round', planned_index: 0, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true,
          critic_mode: 'active', critic_handoff_policy: 'always_report', critic_report_protocol_version: 'always_report_v2',
          critic_run_state: 'completed', critic_verdicts: ['fail', 'pass'], critic_wall_seconds: 80,
          post_critic_parent_model_calls: 4, post_critic_parent_tool_calls: 2,
          post_critic_parent_wall_seconds: 380, post_critic_parent_review_wall_seconds: 45,
          post_critic_parent_review_wall_seconds_basis: 'ledger_disjoint', critic_admission_wall_seconds: 2.5,
        },
        {
          task_name: 'synth/zero-review', planned_index: 1, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true,
          critic_mode: 'active', critic_handoff_policy: 'always_report', critic_report_protocol_version: 'always_report_v2',
          critic_run_state: 'completed', critic_verdicts: ['pass'], critic_wall_seconds: 40,
          post_critic_parent_model_calls: 1, post_critic_parent_tool_calls: 0,
          post_critic_parent_wall_seconds: 20, post_critic_parent_review_wall_seconds: 0,
          post_critic_parent_review_wall_seconds_basis: 'ledger_disjoint', critic_admission_wall_seconds: 0,
        },
      ],
    },
    'tb-p13-mixed': {
      manifest: { lock_sha256: 'b'.repeat(64) },
      summary: {
        tasks: 2, observed_receipts: 2, batch_complete: true, planned_denominator_verifiable: true, lock_status: 'valid', resolved_rate: 0.5,
        passed: 1, failed: 1, timeout: 0, unscored: 0, missing_receipt: 0, unplanned: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: false, critic_handoff_trials: 2, critic_blocking_findings: 1,
        critic_warning_findings: 0, critic_verified_warning_findings: 0,
        critic_total_wall_seconds: 90, post_critic_parent_wall_seconds: 320,
        post_critic_parent_review_wall_seconds: 22, post_critic_parent_review_wall_seconds_basis: 'mixed',
        critic_admission_wall_seconds: 1, critic_total_estimated_cost_usd: 0.08,
        critic_telemetry_coverage: {
          handoff_triggered: { observed: 2, total: 2 },
          blocking_findings: { observed: 2, total: 2 },
          warning_findings: { observed: 2, total: 2 },
          verified_warning_findings: { observed: 2, total: 2 },
          wall_seconds: { observed: 2, total: 2 },
          post_parent_wall_seconds: { observed: 2, total: 2 },
          post_parent_review_wall_seconds: { observed: 1, total: 2 },
          admission_wall_seconds: { observed: 1, total: 2 },
          estimated_cost_usd: { observed: 2, total: 2 },
        },
      },
      trials: [
        {
          task_name: 'synth/v2-ok', planned_index: 0, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true,
          critic_mode: 'active', critic_handoff_policy: 'always_report', critic_run_state: 'completed', critic_verdicts: ['pass'],
          post_critic_parent_review_wall_seconds: 22, post_critic_parent_review_wall_seconds_basis: 'ledger_disjoint',
        },
        {
          task_name: 'synth/legacy-row', planned_index: 1, verdict: 'failed', receipt_status: 'present', reward: 0, reward_valid: true,
          critic_mode: 'active', critic_handoff_policy: 'verified_warnings', critic_run_state: 'completed', critic_verdicts: ['fail'],
          post_critic_parent_wall_seconds: 298, post_critic_parent_review_wall_seconds: null,
          post_critic_parent_review_wall_seconds_basis: 'legacy_first_handoff_to_end',
        },
      ],
    },
    'tb-p13-legacy': {
      manifest: { lock_sha256: 'c'.repeat(64) },
      summary: {
        tasks: 1, observed_receipts: 1, batch_complete: true, planned_denominator_verifiable: true, lock_status: 'valid', resolved_rate: 1.0,
        passed: 1, failed: 0, timeout: 0, unscored: 0, missing_receipt: 0, unplanned: 0,
        input_usage_complete: true, output_usage_complete: true, cache_usage_complete: true,
        critic_batch_comparison_valid: true, critic_handoff_trials: 1, critic_blocking_findings: 0,
        critic_warning_findings: 0, critic_verified_warning_findings: 0,
        critic_total_wall_seconds: 60, post_critic_parent_wall_seconds: 180,
        post_critic_parent_review_wall_seconds: null, post_critic_parent_review_wall_seconds_basis: 'legacy_only',
        critic_total_estimated_cost_usd: 0.03,
        critic_telemetry_coverage: {
          handoff_triggered: { observed: 1, total: 1 },
          blocking_findings: { observed: 1, total: 1 },
          warning_findings: { observed: 1, total: 1 },
          verified_warning_findings: { observed: 1, total: 1 },
          wall_seconds: { observed: 1, total: 1 },
          post_parent_wall_seconds: { observed: 1, total: 1 },
          post_parent_review_wall_seconds: { observed: 0, total: 1 },
          estimated_cost_usd: { observed: 1, total: 1 },
        },
      },
      trials: [
        {
          task_name: 'synth/old-only', planned_index: 0, verdict: 'passed', receipt_status: 'present', reward: 1, reward_valid: true,
          critic_mode: 'active', critic_handoff_policy: 'blocking_only', critic_run_state: 'completed', critic_verdicts: ['pass'],
          post_critic_parent_model_calls: 2, post_critic_parent_tool_calls: 1,
          post_critic_parent_wall_seconds: 180, post_critic_parent_review_wall_seconds: null,
          post_critic_parent_review_wall_seconds_basis: 'legacy_first_handoff_to_end',
        },
      ],
    },
  }
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.replace('/api/v1/', '')
    if (path === 'auth/config') return route.fulfill({ json: { bearer: true, oidc: false } })
    if (!route.request().headers().authorization) return route.fulfill({ status: 401, json: {} })
    if (path === 'workspaces') return route.fulfill({ json: { provider: 'fake', repair_enabled: false, context_window_tokens: 100000, workspaces: [], experiment_available: true } })
    if (path === 'threads') return route.fulfill({ json: [] })
    if (path === 'experiments') return route.fulfill({ json: { reports: rows, unavailable: [] } })
    const id = path.replace('experiments/', '')
    const entry = rows.find(r => r.id === id)
    if (!entry) return route.fulfill({ status: 404, json: {} })
    return route.fulfill({ json: { ...entry, sha256: 'd'.repeat(64), report: reports[id] } })
  })
  await page.goto('/')
  await page.getByLabel('访问令牌').fill('fixture-token')
  await page.getByRole('button', { name: '连接', exact: true }).click()
  await expect(page.getByRole('button', { name: '连接', exact: true })).toHaveCount(0)
  await page.goto('/?view=experiments')
  const panel = page.getByRole('region', { name: '实验记录', exact: true })
  const criticBox = panel.getByRole('region', { name: 'Critic 遥测摘要' })
  // Disjoint ledger batch shows dedicated parent review & admission time cleanly
  await expect(criticBox).toContainText('Critic 审查耗时 2m0s')
  await expect(criticBox).toContainText('主 Agent 复核耗时 45s')
  await expect(criticBox).toContainText('准入耗时 3s')
  // Mixed batch explicitly marks subset coverage (never merges legacy into disjoint!)
  await panel.getByRole('button', { name: /P1\.3 新旧混合批次/ }).click()
  await expect(criticBox).toContainText('主 Agent 复核耗时 22s（覆盖 1/2）（仅独立账本子集）')
  // Legacy-only batch explicitly marks legacy window label
  await panel.getByRole('button', { name: /P1\.3 旧窗口批次/ }).click()
  await expect(criticBox).toContainText('首次回传至结束（含可能的二审） 3m0s')
})
