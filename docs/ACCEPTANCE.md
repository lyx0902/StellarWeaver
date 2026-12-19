# Harness 实施与验收记录（2026-12-20 新周期）

本文件用于记录 **2026-12-20 起**的新一轮功能实施、安全验证与基准验收。截至 **2026-12-19** 的全部历史交付与逐阶段验收证据已完整归档：

- **截至 2026-12-19 已实现改进统一总账**：[07_SUMMARY.md](archive/07_SUMMARY.md) · **分模块详细设计全录**：[07_DETAILS.md](archive/07_DETAILS.md)
- **历史逐阶段原始验收记录（M0–M10、N 阶段、Phase 1–4 至 2026-12-19）**：[archive/07_ACCEPTANCE.md](archive/07_ACCEPTANCE.md)
- **当前未推进事项与演进规划**：[ROADMAP.md](ROADMAP.md)

## 当前实现进度核对

截至 **2026-12-20**，Terminal-Bench 4.1 已增加 Fullpower 和 `always_report` 两份独立实验配置。评测专项回归 112 项通过，原有 11 份冻结基线未改动。第三轮复审同意先做三题小试，尚未启动真实评测。详细验证结果与限制见[本期验收](#新周期实施与验收记录2026-12-20-起)。

| 架构层 | 当前已落地能力 | 当前边界与后续入口 |
| --- | --- | --- |
| 交互与工作台 | CLI M0–M5（含并发 `/steer`/`/queue`/`/unqueue`/`/cancel` 与审批焦点协调）；Web G0–G16（账号与 OIDC、独立 Git worktree、运行收据、分页输出与 `read_archived_output`、G13 快照分叉、G14 自动标题、G15 运行中立即补充与排队追问、实时计划 `update_plan`、1.5s 有界实时 Diff 与 8 态 `read_status`、全页实验看板与 Skills 库）。 | 会话树与多模型方案对比、后台进程面板、单任务软预算与受控记忆见 [ROADMAP.md](ROADMAP.md#主线-bweb-工作台与-cli-产品能力)。 |
| 模型、搜索与扩展 | CLI/评测默认 DeepSeek Flash；Web 模型与思考档位选择器支持 **DeepSeek Flash**（`null`/`low`/`high`/`max`）、**Gemini 4 Neon**（4 档）与 **Gemini Helium**（5 档，含 `minimal`），纯内存透传 `thought_signature`，已移除 `gemini-4-hydrogen` 并完善退役模型续接/分叉/反馈/队列保护；支持 `ds_search`、`google_search`、`tav_search` 统一外发防护；普通对话默认跳过全局 Skills 扫描，CLI 支持可信 Skills 与 stdio MCP。 | Web 运行时 MCP 接入与项目模式 Skills 进一步瘦身暂缓；真实线上模型 API 联调按需单独核验。 |
| 共享 Runtime 与上下文 | 实测 Token 动态校准、粘性压缩前缀检查点、最新 2 轮工具原文保护、双流头尾截断、`protect_initial_user`；`long_horizon`（512k/64k、3h/2000 次/300M/3M）、`length` 安全续写、3/6 级重复失败引导、流式复读检测；4 路保序只读并发、3 路滑动探索子 Agent；`requirement_completion_gate` 交卷需求复核（共享 `verification_receipts.py`）。 | 基于证据重要性的混合上下文召回（A4）与生命周期 Hook 扩展（B5）见 [ROADMAP.md](ROADMAP.md)。 |
| 编辑、LSP 与隔离验证 | 多处原子 `edit_file`（LF/CRLF 兼容）、跨文件事务 `apply_patch` 与成组撤销、`stage_patch` 与选块复验、写后 Python 语法检查；Python（`basedpyright`）/ TS（`typescript-language-server`）stdio LSP 写后增量基线差分诊断（落盘与取消解耦、6s 共享预算、5 文件/15 条上限）；断网 Docker 执行器与 `SnapshotCache` 增量快照、作用域测试授权复用、统一终态交付校准 `reconcile_final_verification()`。 | LSP 独立受限隔离容器（C1）留作 P2 独立专项；全套配置开关见 [USAGE.md](USAGE.md#harness-增强开关速查)。 |
| 安全边界与联合恢复 | P0.1 隐式工作区 `stellarweaver.toml` 默认隔离（`--config`/`--trust-workspace`）、精确控制路径保护、四入口能力快照、17 对离线安全矩阵（`0/17` 未授权副作用、`11/11` 拦截、`17/17` 合法通过）；P0.2 五类中断恢复判定、旧审批与失效授权回收、独立 PG17 + 状态卷联合备份演练（17 表强制 RLS，跨租户 0 行）。 | 外部安全套件（`CodeIPI`/`RepoGuardBench`）处于准入评估阶段（C4）；联合演练规程见 [DATABASE.md](DATABASE.md#独立联合恢复演练)。 |
| 评测体系与防漂移门禁 | SWE-bench Lite `dev` 23 题收官归档（原始 `9/23`，有效 `9/15 = 60.0%`）；TB 4.1 Harbor `0.25.0` 原生 `terminal-minimal` 单 `bash` 适配、严格 `TrialLock`、`ctrf.json`、v2 用量溯源、`PrefixCacheAuditor`、Critic Phase 1、`verified_warnings` 与 `always_report` 实验策略（单次基线 `5/19`，跨迭代累计 `8/19` / `10/23`）；跨版本离线回归 `@pytest.mark.eval_regression` 经真实 `Harbor.run()` 与 `swebench.solve_task()` 冻结 11 份三层基线（5 配置 + 5 HTTP 请求包 + 1 压缩结果），旧套件含 13 项进程内故障注入，新策略另有 20 项。 | `fast19` 新单次基线刷新与留出集（A1）、Harbor 重评小试（A2）及 Critic Phase 2（A3）见 [ROADMAP.md](ROADMAP.md#主线-a评测基准与-agent-研究)；复现命令见 [EVALUATION.md](EVALUATION.md#复现入口)。 |

---

## 对代码评测体系整体提升任务的两轮审查缺陷修复与收官（2026-12-19）

> 归档总账 [07_SUMMARY.md](archive/07_SUMMARY.md)（§10）与 [07_DETAILS.md](archive/07_DETAILS.md)（§6.6）记录于 P2.1 初版节点（`31 passed`、`5/5` 配置基线、`724 passed, 5 skipped`）。此后针对两轮独立外部代码审核与进程内故障注入（Mutation Testing）暴露的测试盲区、假阳性与边界缺陷，在**保持 `src/` 评测核心代码、`deploy/` Harbor YAML 与既有 `config_sha256` 零改动**的前提下完成了全部修复并正式收官。

### 第一轮审查修复：消除入口旁路、SWE 隐式拒停与跨版本假阳性（3 P0 + 5 P1 + 4 P2）

针对初版存在的 6 类变异漏报（`Harbor.run` 失效、流式关闭、Critic `stall_rounds` 漂移、Provider 外发 System 消息被改写、压缩多丢 1 轮历史、SWE 正常用例静默 `denied`）逐项根治：

- **P0.1 贯通真实评测入口，消除手动重装旁路**：TB 4.1（`fast19` / `shared-shadow` / `shared-active`）全部改走真实 `StellarWeaverHarborAgent.run(instruction, env, ctx)`，并验证 `manifest.json`、`AgentContext` 回填与 `SessionStore.open(session_id)` 真实事件回读；SWE `baseline` / `full` 全部改走真实 `swebench.solve_task(...)`（不再绕过真实 Adapter 手动拼接 `completion_critic` 或 `build_terminal_agent`）。
- **P0.2 修复 SWE 正常用例隐式权限拒绝缺陷**：初版测试遗漏 `policy_file`，导致 `swe_full` 正常用例里 `run_visible_tests` 实际返回 `denied`（`Operation is outside the frozen benchmark policy`），却因 `benchmark_allow_denied_tool_continue=True` 仍以 `completed` 假绿通过。现经真实 `swebench.solve_task()` 生成冻结 `policy.json` 授权，`RecordingCommandRunner` 返回与 `execute_command()` 匹配的完整契约结构，强断言 `runner.call_count == 1`、精确 `argv`/`cwd`、`status == "ok"`、`exit_code == 0`、无意外 `denied` 及第 3 次外发请求与 `Derived tool evidence` 均携带通过结果；独立拒停回归显式构造空授权 `grants: []` 并断言 `status == "denied"` 且 `runner.call_count == 0`。
- **P0.3 冻结完整 DeepSeek 外发 HTTP 请求包（新增 Wire 基线层）**：新增 `tests/fixtures/eval_regression/wire/` 下 5 份规范化请求包基线（`tb41_fast19`、`tb41_shared_shadow`、`tb41_shared_active`、`swe_baseline`、`swe_full`），仅归一化随机 `operation_id`/`duration_ms`/`wall_seconds_remaining`/临时路径与 scratch ID，跨版本冻结全部顶层键、System Prompt SHA-256、动态 `task_evidence`/`budget_guidance`、`reasoning_content`、工具调用与返回、完成提醒与 Critic 回传正文。
- **P1.1 冻结压缩历史保留结果与真实 Profile 压缩（新增 Compaction 基线层）**：新增 [context_compaction.json](../tests/fixtures/eval_regression/context_compaction.json)，取代初版同版本重复自比，跨版本冻结 `cd1ca7c` 临界压缩结果（`355,533 -> 234,673`、保留工具 ID `7..19`、丢弃 `0..6`、`projection_sha256`）及 `tb41_fast19` / `swe_baseline` / `swe_full` 携带真实 System Prompt 与工具 Schema 调用 `ContextManager.build()` 的跨阈值压缩结果。
- **P1.2 补齐全部有效参数冻结（配置基线升至 `schema_version=2`）**：移除“与当前默认值一致即过滤”的漏检逻辑；显式分类 `HarnessConfig` 全部非布尔字段（配完备性单测防新增未分类字段漏网），无条件冻结 `fresh_context_critic_stall_rounds`、`stream_repetition_max_retries`、SWE 探索预算、Critic 分模式上限、`request_timeout_seconds`、`model.effective_stream` 与 `ExecutionConfig`，同时保持对未来默认 `False` Web 布尔开关的免误报兼容。
- **P1.3 用真实进程内故障注入替换形式化负例**：剥离 `diff_snapshots()` 独立单测，新增 10 项真实 `monkeypatch` 故障注入直接作用于生产调用路径并经正常基线断言验证失败；独立外挂脚本复测上述 6 类变异在排除 `test_mutation_*` 后被正常回归用例 **6/6 全部检出**。
- **P1.4 强化 Critic 收据结构、16 条截断与共享预算对账**：在真实 HTTP 外发请求中核验 `verified_receipts:`、`- receipt [call_id] exit_code=... cmd=...`、`output_excerpt:`、未匹配收据（`critic_b2`/`critic_noise`）彻底剥离与单次注入；补齐 16 条阻塞发现跨双探针 `<= 3600` 字符截断端到端测试；明确断言 `critic.skipped` 精确原因 `insufficient_model_calls`；全量核对 Parent / Critic / Post-Critic 模型调用、工具调用（含 `submit_critique`）及 Token 归集（与 `AgentContext` 一致、零重复计账）。
- **P1.5 收紧多轮轨迹、重试与 v2 估算断言**：锁定重复失败精确终止态（`run_status == "failed"`、`reason == "6 identical tool failures"`、3 次 `repair.soft_guidance`）；锁定 503 零字节断连（`failed_estimated_input_tokens=1648`、`failed_estimated_output_tokens=0`）、缺失 usage 轮次估算标记与正常轮次实报 `520 / 25` 的 v2 分桶口径。
- **P2.1–P2.4 工程隔离与溯源**：[refresh_baselines.py](../tests/fixtures/eval_regression/refresh_baselines.py) 优先通过 `shutil.which("git")` 查找 Git，记录 40 位完整 SHA、`eval_source_dirty` 与依赖版本并覆盖三层 11 份基线；Harbor YAML 校验单 Agent 与类名、缺 PyYAML 显式 `skip` 对照；移除 `sys.path` 注入与通用名 `harness.py`，迁入规范包 [tests/_eval_regression/support.py](../tests/_eval_regression/support.py)（[pyproject.toml](../pyproject.toml) 新增 `pythonpath = ["tests"]`）并以 `offline_litellm_env()` 作用域恢复环境变量不泄漏全局；同步修正 [EVALUATION.md](EVALUATION.md#跨版本评测行为一致性离线回归) 与归档验收锚点。

### 第二轮复审收尾：补齐 3 项隐藏漏检与 2 项脚本溯源边界（3 P1 + 2 P2）

第一轮全部 6 项原漏报复审通过后，扩展故障注入进一步定位并修复以下 5 项尾项：

- **P1-A 校验 `trial-report.json` 实际落盘及返回值一致性**：修复“抑制磁盘写入 `trial-report.json` 仅靠内存返回值仍可通过测试”的缺口；`run_harbor_trial_offline()` 强制校验 `manifest.json` 与 `trial-report.json` 落盘存在、反序列化后与返回值等价、与 `manifest` 的 `session_id`/`config_sha256` 一致且核心用量与 Critic 字段齐全，下游 Harbor 断言一律针对落盘制品。
- **P1-B 16 条发现逐条块级 HTTP 收据绑定校验**：修复“仅篡改单条摘录 `FAIL_TOKEN_01_B -> BAD_TOKEN_01_B` 漏检”的缺口；新增 `assert_multi_finding_16_handoff_receipts()` 将外发 HTTP 回传正文按 `[B01]`～`[B16]` 切片逐块解析，校验每条展示发现的奇偶探针匹配（奇数 `critic_b2`/`probe_b.py`/`FAIL_TOKEN_XX_B`，偶数 `critic_b1`/`probe_a.py`/`FAIL_TOKEN_XX_A`）、禁止跨块借用收据或重复编号、核对省略数等于 `16 - len(shown_ids)` 且省略发现无残留孤立摘录。
- **P1-C 递归保留 `tool_calls[].function` 全部嵌套字段与原始类型**：修复“规范化重建 `function` 字典滤掉 `extra_unknown` 且 `str(...get(..., ""))` 弱化缺失键与空字符串差异”的缺口；改用 `_normalize_json_value()` 递归保留所有嵌套键与原始类型（不合成缺失 `arguments`，严格区分缺失 / `""` / `None`）。
- **P2-A 禁止 `refresh_baselines.py` 空检查组合返回退出码 0**：显式拒绝 `--scenario ... --kind context`（退出码 2 报错），并在输出前统一加 `if not results: parser.error(...)` 防空跑守卫。
- **P2-B 补齐基线溯源核心源码目录**：`EVAL_SENSITIVE_PATHS` 补齐 `src/stellarweaver/domain`、`session`、`changes`、`instructions`、`extensions` 与 `__init__.py`（覆盖全部非 Web/UI 共享核心层），并单独记录 `web_or_ui_source_dirty`。

### 收官验收汇总

- **专项离线回归**：`pytest -m eval_regression -v` **47 passed**（12.63 秒，零 API 调用，零基线写入；较初版 `31 passed` 净增 16 项真实入口、多发现逐条收据、故障注入与脚本边界用例）。
- **三层 11 份基线干跑**：`refresh_baselines.py` **11/11 `PASS`**（5 配置 + 5 HTTP wire + 1 压缩结果，均绑定 `d1e1bf79ca21325495373bd65ec8a9963ee7ea6a` 且 `eval_source_dirty=false`）；空组合 `--scenario tb41_fast19 --kind context` 返回退出码 2 拦截。
- **独立变异注入复核**：两轮共 9 项针对正常回归用例的进程内独立故障注入（第一轮 6 项 + 第二轮新增 P1-A/B/C 3 项，均排除 `test_mutation_*` 自测）实现 **9/9 全部 `CAUGHT`**。
- **全量与静态检查**：第一轮收口时全量 `tests/unit` 实测 **736 passed, 5 skipped**（随后仅在测试层追加 4 项 P2.1 收尾用例）；`ruff check src tests` 0 错、`mypy src`（121 文件）0 错、`git diff --check` 0 错；`src/` 评测核心目录与 `deploy/` 零改动。

---

## 新周期实施与验收记录（2026-12-20 起）

> 本节自 2026-12-20 起按实际交付顺序追加新的验收条目；2026-12-19 及之前的完整逐批次证据请查阅 [archive/07_ACCEPTANCE.md](archive/07_ACCEPTANCE.md)、[archive/07_SUMMARY.md](archive/07_SUMMARY.md) 与 [archive/07_DETAILS.md](archive/07_DETAILS.md)。

### Terminal-Bench 4.1 两组独立实验与第三轮复审（2026-12-20）

本次使用 Harbor `0.25.0` 和 DeepSeek Flash。两份配置沿用 `fast19` 的题目和顺序，使用独立输出目录。尚未调用真实模型或生成新的官方分数。

| 模块 | 已验证行为 | 证据 |
|---|---|---|
| Fullpower | 可选 `update_plan`、交付前验证提醒、80% 时间提醒与防锚定提示。Critic 使用 `verified_warnings`。 | [配置](../deploy/harbor-tb41-fullpower.yaml) · [11 项离线测试](../tests/unit/test_tb41_fullpower_enhancements.py) |
| 全结果回传 | 独立会话按公开任务及 T0 来源标签检查候选。审计和预算允许时回传 PASS、混合 FAIL 或未决报告。无有效 Bash 收据时只转发运行时事实。每条发现使用内部 ID 直接绑定同轮证据，回传上限 3600 字符。 | [配置](../deploy/harbor-tb41-fast19-always-report.yaml) · [核心测试](../tests/unit/test_tb41_critic_always_report.py) |
| 有条件二审 | R1 审计通过、实际注入且主模型响应后，只有确认交付物变化且预算充足才启动 R2。范围不确定时保留 `unknown`。R2 先独立检查，再按条件提供历史线索。最多两轮。 | [候选比较器](../src/stellarweaver/runtime/critic_always_report.py) · [审查执行器](../src/stellarweaver/runtime/critic.py) |
| 报告与看板 | 保存 `critic/r{k}.json`、`critic/index.json` 与 `trial-report.json`。分别追踪注入、父请求、响应和用量。实验记录兼容旧策略、缺失字段和“全部有效审阅回传”标签。 | [报告与故障注入测试](../tests/unit/test_tb41_critic_always_report_ops.py) · [看板回归](../frontend/tests/experiment-dashboard.spec.ts) |

#### 离线验证

- 提交前复跑 `pytest -m eval_regression -q`，112 项通过，包含旧套件 47 项和新策略 65 项。新策略覆盖 C01–C20，含 20 项故障注入和 [3 份独立样本](../tests/fixtures/eval_regression/always_report/)。旧冻结文件无差异。
- Fullpower、原有 Critic 和实验记录合计 66 项通过。另从仅含 Fullpower 改动的暂存快照独立复跑 11 项，全部通过。前端 `tsc --noEmit`、Edge Playwright 实验看板 3 项及 `git diff --check` 通过。
- 实施阶段记录的全量单测为 816 项通过、5 项跳过，跳过项涉及 Windows 符号链接和 POSIX 权限。实施阶段的 Ruff、mypy、Vite 构建及 11 份旧基线干跑通过。
- 第三轮复审在模拟 Harbor 入口复现了未知文件删除、混合变化和有效补修。前两例跳过 R2 并保留 `unknown`，补修例完成两次注入。注入 0.8 秒探针延迟后，正常启动二审的分轮耗时对账通过。
- Docker 预检覆盖 19 题，单容器最大要求 8192 MiB，本机当时上限 9.71 GiB，并发 1。此项只检查容量，未加载真实任务或执行评分。

#### 小试范围与待修边界

按[任务书](TB41_CRITIC_ALWAYS_REPORT_PLAN.md#13-第三轮复审与小试范围)先验证三道交付范围明确的题目。当前仍共享任务容器。安装目录源码、目录下默认过滤的文件和题面提到的禁止路径需要单独核对。跳过二审时的耗时归属及缺失 Manifest 身份的处理仍待完善。正式扩跑前复核这些边界，所有定向试次单列，保留原有历史成绩。
