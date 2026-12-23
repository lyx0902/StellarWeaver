# 离线质量门禁与评测体系指南

本文档分为两部分：
1. **日常离线质量门禁（持续维护）**：面向每次日常开发的标准离线回归命令、跨版本评测行为一致性门禁（`@pytest.mark.eval_regression`）与端到端隔离测试入口。
2. **基准评测运行器技术档案（已收官归档参考）**：完整保留 **Terminal-Bench 4.1（Harbor 原生适配器）** 与 **SWE-bench Lite（批量评测器与统一契约）** 的架构、冻结参数与离线复算参考。

> **关联文档**：
> - Terminal-Bench 4.1 归档报告：[V2 全量 19 题报告（1214，`13/19 = 68.4%`）](TB4.1_EVAL-V2.md) · [23 题基准档案](TB4.1_SUBSET.md) · [V1 历史实测报告](archive/TB4.1_EVAL.md)
> - SWE-bench Lite `dev` 23 题归档报告：[SWEBENCH_EVAL.md](archive/SWEBENCH_EVAL.md)
> - 工具安全边界夹具：[SECURITY.md](SECURITY.md#六本地工具边界评测与外部套件归档) · 当前路线图与收官边界：[ROADMAP.md](ROADMAP.md) · 阶段验收归档：[ACCEPTANCE_2026-12-23.md](archive/ACCEPTANCE_2026-12-23.md)

---

## 复现入口

以下离线命令可在无外网、零付费模型调用环境下完整复现静态检查、单元测试、隔离集成测试与前端 E2E（CI 同步执行单元测试、评测回归、Ruff、Mypy 与前端构建；`pyproject.toml` 已默认启用 `pytest --import-mode=importlib`）：

```powershell
# 1. 环境自检、离线修复演示与静态检查
uv sync --locked --extra web
uv run --locked --offline stellarweaver doctor --offline
uv run --locked --offline python -m stellarweaver.demo
uv run --locked --extra web ruff check src tests
uv run --locked --extra web mypy src
Push-Location frontend; npm exec -- tsc --noEmit; npm run build; Pop-Location

# 2. 全量离线单元测试（Windows 下若 Git 不在默认 PATH，先将 Git\cmd 前置加入 PATH）
.\.venv\Scripts\python.exe -m pytest -q tests/unit

# 3. 跨版本评测行为一致性离线回归门禁（每次改动共享代码或 Web 适配层必跑）
.\.venv\Scripts\python.exe -m pytest -q -m eval_regression
.\.venv\Scripts\python.exe tests/fixtures/eval_regression/refresh_baselines.py
```

### 一次性 PostgreSQL 17 集成测试与隔离 Playwright E2E

集成测试与浏览器 E2E 严禁指向在用工作台数据库或端口，必须绑定独立临时资源：

```powershell
# 临时 PG17 集成测试（先对独立临时库执行 Alembic 迁移，测试结束销毁临时容器）
$env:STELLARWEAVER_TEST_DATABASE_DSN = 'postgresql+psycopg://stellarweaver_app:<pw>@127.0.0.1:<tmp_port>/stellarweaver'
.\.venv\Scripts\python.exe -m pytest -q -rs tests/integration/test_web_answer_continuity_pg.py tests/integration/test_web_preferences_pg.py tests/integration/test_web_g5.py

# 前端 Playwright 模拟接口 E2E（独立临时 Vite 端口，避免触碰 8787 在用服务）
$env:SW_WEB_E2E_BASE_URL = 'http://127.0.0.1:15173'
Push-Location frontend
npm run test:e2e -- tests/answer-continuity.spec.ts tests/model-recovery.spec.ts tests/settings.spec.ts tests/history-delivery.spec.ts tests/model-selector.spec.ts
Pop-Location
```

---

## 跨版本评测行为一致性离线回归

为防止日常 Web 工作台升级、新模型接入或共享 Runtime 重构在不知情的情况下改变 CLI 或评测 Agent 行为（如早期 `9c97d2a` 因向共享消息模型新增 `provider_extra=None` 空字段导致 DeepSeek 预算估算漂移 `+1,488` 并提前触发压缩），仓库在纯测试层维护一套零 API 费用、零生产代码侵入的行为一致性门禁（[tests/fixtures/eval_regression/](../tests/fixtures/eval_regression/README.md)）：

- **三层 11 份离线冻结基线**：
  - **5 份有效配置基线**（`tb41_fast19`、`tb41_shared_shadow`、`tb41_shared_active`、`swe_baseline`、`swe_full`）：读取仓库真实 `deploy/harbor-tb41-*.yaml` 与 `swebench.RunConfiguration.from_manifest()`，强锁模型参数、`request_timeout_seconds`、`effective_stream`、`ExecutionConfig`、工具名称/顺序与 Schema SHA-256、System Prompt / 完成提醒 / Critic 模板 SHA-256 以及全部已启用开关与数值参数，仅忽略未启用的 Web 默认 `False` 布尔开关。
  - **5 份完整外发 HTTP 请求包基线**（`wire/*.json`）：经真实 `StellarWeaverHarborAgent.run()` 与 `swebench.solve_task()` 离线捕获归一化后冻结，覆盖顶层字段、System Prompt、动态证据/预算、`reasoning_content`、工具调用与返回、完成提醒与 Critic 回传正文。
  - **1 份上下文压缩结果基线**（`context_compaction.json`）：冻结 `cd1ca7c` 20 组 Bash 临界压缩结果（`355,533 -> 234,673`、保留工具 ID `7..19`、`projection_sha256`）及三套真实配置跨阈值压缩结果。
- **独立实验与二版样本隔离**：[always_report 三份样本](../tests/fixtures/eval_regression/always_report/)与 [eval_regression_v2 三份脱敏快照](../tests/fixtures/eval_regression_v2/) 物理独立维护，绝不改写原有 11 份旧基线。
- **四份核心离线回归套件（合计 158 passed 规模，均带 `@pytest.mark.eval_regression`）**：
  1. [test_eval_behavior_baselines.py](../tests/unit/test_eval_behavior_baselines.py)：5 套配置与外发请求包基线比对、Harbor YAML 解析对照、SWE 真实授权执行 `run_visible_tests` 以及经真实 `StellarWeaverHarborAgent.run()` 贯通的 Critic 端到端矩阵。
  2. [test_eval_context_and_traces.py](../tests/unit/test_eval_context_and_traces.py)：压缩基线与临界矩阵、粘性前缀复用、真实入口多轮异常/重试/用量分桶轨迹，以及 13 项进程内真实故障注入验证。
  3. [test_tb41_critic_always_report.py](../tests/unit/test_tb41_critic_always_report.py) 与 [test_tb41_critic_always_report_ops.py](../tests/unit/test_tb41_critic_always_report_ops.py)：覆盖 C01–C20、发现 ID 规范化与证据绑定、候选范围变化、二审、报告完整性及 20 项故障注入。
  4. [test_tb41_critic_evidence_v2.py](../tests/unit/test_tb41_critic_evidence_v2.py)、[test_tb41_critic_evidence_v2_hardening.py](../tests/unit/test_tb41_critic_evidence_v2_hardening.py) 与 [test_tb41_critic_evidence_v2_faults.py](../tests/unit/test_tb41_critic_evidence_v2_faults.py)：覆盖 L1–L5、G01–G10、独立冻结合成变体与 F01–F15 故障注入，验证计划/观察/终审共用本轮收据、逐条处置及常规终审与 JSON 恢复均不可跳过证据校验。

> **基线维护纪律**：常规 `pytest` 与 `refresh_baselines.py` 干跑严格只读；出现基线漂移时必须先排查 Web/CLI 共享泄漏（也可配合 `git archive <baseline_sha>` 做非 Web 行为零差异对照），**禁止通过刷新基线掩盖意外漂移**。仅在经审核的有意评测变更时允许手工执行：
> ```powershell
> .\.venv\Scripts\python.exe tests/fixtures/eval_regression/refresh_baselines.py --update-baselines --reason "<变更原因>"
> ```

---

## Terminal-Bench 4.1 与 Harbor 评测体系

> **归档状态**：Terminal-Bench 4.1 已完成 `DeepSeek-V4.1-Flash-1214` Fullpower + `evidence_v2` 全量 19 题正式实测（`13 / 19 = 68.4%`，0 异常、0 非预期前缀分歧、98.05% 缓存命中，详见 [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md)）并按 [ROADMAP.md](ROADMAP.md) 收官归档。以下完整保留其运行器设计与冻结参数，供离线复算与历史核查使用。

### 1. 架构与执行全流程

完全复用官方 `harbor==0.25.0` 的任务容器生命周期与官方 Verifier，确保分数与官方排行榜同口径：

```mermaid
flowchart LR
    CLI["harbor run --config &lt;yaml&gt;"] --> Lock["作业根 lock.json<br/>(TrialLock 计划清单)"]
    Lock --> Agent["StellarWeaverHarborAgent<br/>(继承 Harbor BaseAgent)"]
    Agent --> Build["build_terminal_agent()<br/>terminal-minimal 单 bash 工具"]
    Build --> Loop["Agent 主循环<br/>512k 上下文 + 流式容错 + 可选 Critic"]
    Loop <-->|"TerminalExecutor → docker exec"| Box["Harbor 持久 Docker 容器<br/>(支持 apt / 后台 daemon 保活)"]
    Loop --> Archive["短路径归档 logs_dir/sw/<br/>session.sqlite3 + manifest.json + trial-report.json"]
    Box --> Verifier["官方独立 Verifier<br/>verifier/reward.txt + ctrf.json + result.json"]
    Archive --> Agg["collect_harbor_job_reports()<br/>严格 TrialLock 分母 + v2 用量溯源"]
    Verifier --> Agg
```

- **Harbor 原生适配器（[terminal_bench.py](../src/stellarweaver/evals/terminal_bench.py)）**：继承 `harbor.agents.base.BaseAgent`，声明 `AgentCapabilities(reasoning_effort=True)`，负责凭证解析、指纹冻结（`config_sha256`、`tools_sha256`、`code_sha`）及退出前 `AgentContext` 回填。
- **容器工具（[terminal.py](../src/stellarweaver/tools/terminal.py)）**：默认仅开放容器内 `bash`（委托 `BaseEnvironment.exec()`）；Fullpower 额外为主 Agent 开放 `update_plan`，Critic 仅开放 `bash` 与 `submit_critique`。
- **短路径归档与超时传播**：会话与 SQLite 统一落在 `<trial>/agent/sw/` 规避 Windows `MAX_PATH`；触发外层 `asyncio.CancelledError` 时先完整落盘 `trial-report.json` 与用量再向上抛出。

### 2. Harbor YAML 配置矩阵与关键参数

标准 19 题配置为 [fast19](../deploy/harbor-tb41-fast19.yaml)（另有 [5 题冒烟](../deploy/harbor-tb41-smoke5.yaml)），以下四份实验配置均对应 19 题并独立输出目录（历史诊断与小试配置归档于 `deploy/archive/`）：

| 配置 | 主 Agent | Critic | `jobs_dir` |
| --- | --- | --- | --- |
| [Fullpower](../deploy/harbor-tb41-fullpower.yaml) | 启用 `task_plan_tool`、`terminal_verification_gate`、`wall_clock_convergence_reminder`（阈值 `0.80`） | `verified_warnings` + `anti_anchoring`，最多 2 轮 | `.validation/tb41-fullpower` |
| [Always Report v1](../deploy/harbor-tb41-fast19-always-report.yaml) | 单 `bash`，关闭 `completion_evidence_reminder` | `always_report`（省略 `review_profile`），来源标注 + 独立验证 + 按交付物变化复审 | `.validation/tb41-fast19-always-report` |
| [Always Report v2](../deploy/harbor-tb41-fast19-always-report-v2.yaml) | 单 `bash`，关闭 `completion_evidence_reminder` | `always_report` + `evidence_v2`（需求覆盖清单、R2 延迟线索门、短收据 `R{k}-E###`、6400 字回传、父逐条处置与有界争议追问、5 维 R2 预算） | `.validation/tb41-fast19-always-report-v2` |
| [Fast19 V2（联合正式配置）](../deploy/harbor-tb41-fast19-v2.yaml) | 合并 Fullpower 父增强（`max_wall_seconds=28800`） | `always_report` + `evidence_v2`（1214 实跑 **`13/19 = 68.4%`**） | `.validation/tb41-fast19-v2` |

关键配置与环境变量：
- `agents[].model_name`：`deepseek/deepseek-flash`（剥离前缀为 `deepseek-flash`）；`agents[].kwargs.reasoning_effort`：`max`；
- `completion_evidence_reminder` 与 `fresh_context_critic` **严格互斥**；
- `fresh_context_critic_mode`（`shadow` | `active`）、`fresh_context_critic_budget_mode`（`limited` | `shared`）、`fresh_context_critic_handoff_policy`（`blocking_only` | `verified_warnings` | `always_report`）、`fresh_context_critic_max_rounds`（`1` | `2`）、`fresh_context_critic_review_profile`（省略 v1 | `evidence_v2`，仅 `always_report + active` 允许）；
- 必备运行环境变量：`PYTHONUTF8=1`（防止 Windows 中文编码异常）与 `LITELLM_LOCAL_MODEL_COST_MAP=True`（禁止 Harbor 内嵌 LiteLLM 联网拉取远端价目表）。

### 3. `long_horizon_deepseek_flash(harness_profile="terminal-minimal")` 冻结参数

定义位于 [config.py](../src/stellarweaver/config.py#L204-L284)：

| 维度 | 冻结值 |
| --- | --- |
| 模型 / 思考 / 窗口 / 单次输出 | `deepseek-flash` / `thinking=enabled, effort=max` / `512,000` / `65,536` |
| 请求超时与重试 | `240s` / `max_retries=5`（退避 `1s–60s`） |
| 总预算上限 | `max_model_calls=None` · `max_tool_calls=2000` · `max_wall_seconds=10800s` · 输入 `300M` · 输出 `3M` |
| 命令执行与压缩 | 默认 `120s` / 最大 `1800s` / `1 MiB/stream`；压缩 `0.80 → 0.55`、保护 `6` 完整轮与 `2` 新鲜工具轮、开启校准与粘性前缀 |
| 长程容错 | `max_length_continuations=3` · 软/硬重复失败 `3/6` · `stream_repetition_detection=True`（上限 `2`） |
| 极简裁剪 | 关闭 `development_tools`、`issue_navigation`、`include_linter`、`subagent_exploration`、`patch_staging`、`task_evidence`、`budget_guidance`、`import_aware_repomap`、`soft_test_failure_reminder` |

### 4. 裁决分类、严格 `TrialLock` 分母与 v2 用量溯源

由 [terminal_bench.py](../src/stellarweaver/evals/terminal_bench.py) 的 `collect_harbor_job_reports()` / `summarize_harbor_job()` 统一执行：
1. **Verdict 优先级**：`reward_valid and reward >= 1.0 → passed` → `AgentTimeoutError/VerifierTimeoutError → timeout` → `reward_valid and reward < 1.0 → failed` → `unscored`；同步解析 `verifier/ctrf.json` 子测试计数。
2. **严格 `TrialLock` 分母**：作业根 `lock.json` 唯一定义计划分母；Pass 1 按 `task_digest`/`agent_name`/`model_name`/`kwargs`/`environment`/`verifier` 做等价匹配。缺锁或坏锁强制 `planned_denominator_verifiable=False`、`tasks=None`、`resolved_rate=None`、`batch_complete=False`；计划外目录标为 `unplanned` 并排除出主通过率与主用量。
3. **v2 用量溯源与前缀审计**：按 `input_estimated`/`output_estimated` 严格分桶 `reported`/`estimated`/`unknown`；`cache_hit_ratio` 仅基于经确认的 `reported` 计算；零字节断连不虚扣输出；`PrefixCacheAuditor` 旁路统计 `unexpected_prefix_divergences`；旧收据可从限域 WAL 只读快照补齐。
4. **Critic 报告与耗时对账**：校验 `agent/critic/r{k}.json`、`index.json`、`critic_protocol_valid`、`critic_report_artifacts_valid` 与 `critic_candidate_verifiable`；区分兼容字段 `post_critic_parent_wall_seconds` 与互斥字段 `post_critic_parent_review_wall_seconds`（配合 `basis` 与 `critic_admission_wall_seconds`）。
5. **计价口径**：按 DeepSeek API 公开标准价折算美元（命中 `\$0.006/1M`、未命中 `\$0.30/1M`、输出 `\$1.20/1M`；谷期享 50% 折扣）。

### 5. Docker 内存预检与离线汇总命令

`fast-agent` 19 题含 7 道 `8192 MiB` 重题（16 GB 宿主机建议 `.wslconfig` 配 `memory=10GB`、`n_concurrent_trials: 1`）：

```powershell
# 预检单容器内存容量
uv run --locked --offline python -m stellarweaver.evals.terminal_bench preflight --config deploy/harbor-tb41-fast19.yaml

# 带预检启动 Harbor（内存不足直接退出码 2 拦截；通过后自动注入 PYTHONUTF8 与 LITELLM_LOCAL_MODEL_COST_MAP）
uv run --locked --offline python -m stellarweaver.evals.terminal_bench run --config deploy/harbor-tb41-fast19.yaml --env-file .env

# 离线统一汇总作业目录（根锁分母 + ctrf.json + v2 用量；支持 --json）
uv run --locked --offline python -m stellarweaver.evals.terminal_bench summarize .validation/tb41-fast19/<job_timestamp>
```

---

## SWE-bench Lite 批量评测体系（已归档参考）

> **归档状态**：SWE-bench Lite 已完成 `dev` 23 题全量验证并收官归档（见 [SWEBENCH_EVAL.md](archive/SWEBENCH_EVAL.md)），后续不再推进 `test` 300 题或消融实验。

<a id="统一评测协议"></a>
### 1. 统一评测契约（[swebench_contract.py](../src/stellarweaver/evals/swebench_contract.py)）
- **四层数据与哈希强绑定**：`Manifest`（修订/SHA-256、题序、配置指纹）、`Attempt`、`Score`（独立官方断网评分）与 `Evidence`；评分强绑定 `instance_id`、`attempt_id`、`patch_sha256`、`scorer_sha256`、`image`、`grader_version`、`raw_report_sha256`，公开题面（`task.json`）与隐藏评分字段（`scorer.json`）物理隔离。
- **不可剔除分母与配对规则**：`resolved_rate = resolved / planned`；配对对照仅比较同条件下双方均有独立判定的题号，允许变化的自变量须通过 `--vary` 显式声明。

```powershell
# 生成标准契约报告并发布至工作台看板目录
uv run --locked --offline python -m stellarweaver.evals.swebench_contract report `
  .validation/<实验目录> --output .validation/workbench-experiment/reports/<报告名>.json

# 严格配对对照两份报告
uv run --locked --offline python -m stellarweaver.evals.swebench_contract compare `
  .validation/workbench-experiment/reports/<基线报告>.json `
  .validation/workbench-experiment/reports/<实验报告>.json `
  --vary config_sha256 --vary prompt_sha256 --vary tools_sha256
```

### 2. 五阶段批量流水线（[swebench.py](../src/stellarweaver/evals/swebench.py) & [swebench_eval_helper.py](../scripts/swebench_eval_helper.py)）
- 固定上游修订 `b0dde1093fe417d83b7184254edf8199c1f0dff5`，经 `prepare`（冻结题面与预算，默认 200k 窗口）→ `run`（`--harness-profile baseline|full` 与单因素开关覆盖）→ `export`（`predictions.jsonl`）→ `evaluate`（官方 `swebench` 断网容器评分，支持 `--instance-id` 定向重评）→ `report`；
- 配套 `swebench_eval_helper.py` 提供 `prepare-recipes`、`prefetch-assets` 与防误删 `prune-images`（仅当 `not_evaluated=0` 且 `evaluation_error=0` 才清理本批镜像）。
