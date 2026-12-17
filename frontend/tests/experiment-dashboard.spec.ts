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
  await page.getByRole('button', { name: '实验记录', exact: true }).click()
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
