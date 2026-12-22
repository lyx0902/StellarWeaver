# 评测体系与运行器技术指南

本文档是 StellarWeaver 双评测体系的工程技术参考，系统说明核心回归复现入口、**Terminal-Bench 4.1（Harbor 原生评测器）** 的执行链路与全部冻结参数，以及 **SWE-bench Lite（批量评测器与契约校验）** 的流水线设计。

> **相关文档**：
> - Terminal-Bench 4.1 实测报告：[V2 全量 19 题报告（1214，`13/19`）](TB4.1_EVAL-V2.md) · [V1 历史实测报告](TB4.1_EVAL.md) · [23 题基准档案与同模型标杆](TB4.1_SUBSET.md)
> - SWE-bench Lite `dev` 23 题报告与历史归档：[SWEBENCH_EVAL.md](SWEBENCH_EVAL.md)
> - Harness 新周期验收：[ACCEPTANCE.md](ACCEPTANCE.md) · 截至 2026-12-19 改进总账：[07_SUMMARY.md](archive/07_SUMMARY.md) · 后续路线图：[ROADMAP.md](ROADMAP.md)

## 目录

- [复现入口](#复现入口)
- [跨版本评测行为一致性离线回归](#跨版本评测行为一致性离线回归)
- [Terminal-Bench 4.1 与 Harbor 评测体系](#terminal-bench-41-与-harbor-评测体系)
- [SWE-bench Lite 批量评测体系（已归档参考）](#swe-bench-lite-批量评测体系已归档参考)
  - [统一评测协议](#统一评测协议)
  - [SWE-bench Lite 批量评测与单题试跑](#swe-bench-lite-批量评测与单题试跑)

---

## 复现入口

在仓库根目录执行以下命令，可在无外网环境下完整复现静态检查、核心 Demo 与离线回归套件：

```powershell
uv sync --locked --extra web
uv run --locked --offline stellarweaver doctor --offline
uv run --locked --offline python -m stellarweaver.demo
uv run --locked --extra web pytest -q -ra
uv run --locked --extra web ruff check .
uv run --locked --extra web mypy src/stellarweaver
```

前端 TypeScript 类型检查：

```powershell
Push-Location frontend; npm exec -- tsc --noEmit; Pop-Location
```

> 本地工具安全边界与固定安全夹具复现命令见 [SECURITY.md](SECURITY.md#本地工具边界评测)。注意在受限容器/沙箱内跑 `pytest` 时，需确保工作区外临时目录与 Git 路径可读；Windows 环境下若 Git 不在默认 PATH，可将其 `cmd` 目录前置加入 PATH 后运行。

---

## 跨版本评测行为一致性离线回归

为防止日常 Web 工作台升级、新模型接入或共享 Runtime 改动在不知情的情况下改变评测 Agent 行为（如早期 `9c97d2a` 因新增 `provider_extra=None` 空字段导致 DeepSeek 预算估算漂移 `+1,488` 并提前触发压缩），仓库在纯测试层维护一套零 API 费用、零生产代码侵入的跨版本行为一致性回归体系（[tests/fixtures/eval_regression/](../tests/fixtures/eval_regression/README.md)）：

- **三层 11 份离线冻结基线**：
  - **5 份有效配置基线**（`tb41_fast19`、`tb41_shared_shadow`、`tb41_shared_active`、`swe_baseline`、`swe_full`）：读取仓库真实 `deploy/harbor-tb41-*.yaml`（校验单 Agent 与类名 `StellarWeaverHarborAgent`）及 `swebench.RunConfiguration.from_manifest()`，强锁模型参数、`request_timeout_seconds`、`effective_stream`、`ExecutionConfig`、工具名称/顺序与 Schema SHA-256、System Prompt / 完成提醒 / Critic 模板 SHA-256、全部已启用开关与有效数值参数（含 `fresh_context_critic_stall_rounds`、`stream_repetition_max_retries`、SWE 探索预算与 Critic 分模式阈值），仅忽略未启用的 Web 默认 `False` 布尔开关。
  - **5 份完整外发 HTTP 请求包基线**（`wire/*.json`）：经真实 `StellarWeaverHarborAgent.run()` 与真实 `swebench.solve_task()`（含真实冻结 `policy.json` 授权 `run_visible_tests`）离线捕获并归一化后跨版本冻结，覆盖全部顶层字段、System Prompt、动态 `task_evidence`/`budget_guidance`、`reasoning_content`、工具调用与返回、完成提醒与 Critic 回传正文。
  - **1 份上下文压缩结果基线**（`context_compaction.json`）：冻结 `cd1ca7c` 20 组 Bash 临界压缩结果（`355,533 -> 234,673`、保留工具 ID `7..19`、`projection_sha256`）及 `tb41_fast19` / `swe_baseline` / `swe_full` 真实 System Prompt + 工具 Schema 下 `ContextManager.build()` 跨阈值压缩结果。
- **两份核心离线回归套件**：
  1. [test_eval_behavior_baselines.py](../tests/unit/test_eval_behavior_baselines.py)：5 套配置基线与字段分类完备性检查、Harbor YAML 解析器对照、默认关闭 Web 开关兼容与 LiteLLM 环境变量恢复、5 套真实入口 DeepSeek `stream=True` 外发请求包基线比对（含 `trial-report.json` 实际落盘一致性、工具调用嵌套字段完整保留及 SWE `baseline`/`full` 真实授权执行 `run_visible_tests` 校验），以及经真实 `StellarWeaverHarborAgent.run()` 贯通的 Critic 端到端矩阵（结构化 `verified_receipts`、未匹配收据剥离、16 条多发现 3600 字符截断边界与逐条块级收据绑定、`critic.skipped` 精确原因 `insufficient_model_calls`、工作区变更阻断、默认 `blocking_only` 隔离与共享预算用量对账）。
  2. [test_eval_context_and_traces.py](../tests/unit/test_eval_context_and_traces.py)：上下文压缩结果基线与真实三端 `ContextManager.build()` 临界矩阵、`terminal-bash` 去重投影与头尾截断、校准系数、`sticky_context_checkpoint` 复用、Critic 回传后压缩；经真实入口贯通的多轮轨迹（Bash 失败/超时、重复失败精确终止态 `failed` / `6 identical tool failures`、`length` 续写 + 503 重试 + v2 估算/实报/零字节断连分桶用量对账、SWE 无授权 `denied` 拒停 vs 恢复）；以及 13 项进程内真实故障注入与脚本防空跑验证（覆盖 `Harbor.run` 损坏、流式关闭、`stall_rounds` 漂移、改写 Provider 外发 System 消息、下调压缩目标比例多丢 1 轮历史、剥离 SWE 授权、复现 `9c97d2a` `+1,488` 漂移、污染工具 Schema / 泄漏 `update_plan`、泄漏厂商键、剥离 Critic 回传收据与 `shadow` 意外唤醒父代理、抑制 `trial-report.json` 落盘、篡改 16 条发现单条摘录、注入 `tool_calls[].function` 嵌套字段与缺省 `arguments` 差异、以及 `refresh_baselines.py` 空检查拦截与共享核心目录溯源）。
  3. [全结果回传核心测试](../tests/unit/test_tb41_critic_always_report.py)和[报告与故障注入测试](../tests/unit/test_tb41_critic_always_report_ops.py)共 65 项，沿用 `eval_regression` 标记。覆盖 C01–C20、发现 ID 规范化与证据绑定、候选范围变化、二审、报告完整性及 20 项故障注入。[三份实验样本](../tests/fixtures/eval_regression/always_report/)单独维护，保留原有 11 份冻结基线。
  4. [证据化二版核心与泛化测试](../tests/unit/test_tb41_critic_evidence_v2.py)、[加固与成对变形测试](../tests/unit/test_tb41_critic_evidence_v2_hardening.py)与[F01–F15 故障注入测试](../tests/unit/test_tb41_critic_evidence_v2_faults.py)沿用 `eval_regression` 标记，覆盖 L1–L5、P0.1–P0.3、P1.1–P1.5、G01–G10、独立冻结合成变体及 15 项进程内故障注入，并独立维护 3 份脱敏快照于 [tests/fixtures/eval_regression_v2/](../tests/fixtures/eval_regression_v2/)（与旧 11 份基线物理隔离）。
  5. v2 的计划、观察和最终报告共用本轮收据。终审沿用登记的要求原文、类型和来源，计划前的收据不能用于终审。主 Agent 可按 `[r1_f001] decision=accepted_and_fixed | receipt=<本次回传后的父工具调用 ID> | evidence=<复核结果>` 逐条处置。验证修复还需可确认的产物变化与修改后的有效补验。未展示的发现单独记录。常规终审和 JSON 恢复都不能跳过证据校验。

常用离线命令（常规 `pytest` 严格只读，绝不自动覆盖基线）：

```powershell
# 运行全部 P2.1 离线评测行为回归（~15 秒，零 API 费用；若 Windows 默认 PATH 不含 Git 请先前置加入 PATH）
.\.venv\Scripts\python.exe -m pytest -m eval_regression -q

# 仅干跑比对 5 套基线差异（不写文件，存在漂移返回退出码 1）
.\.venv\Scripts\python.exe tests/fixtures/eval_regression/refresh_baselines.py

# 仅在有意且经审核的评测变更后，手工显式刷新基线并附变更原因
.\.venv\Scripts\python.exe tests/fixtures/eval_regression/refresh_baselines.py --update-baselines --reason "<变更原因>"
```

---

## Terminal-Bench 4.1 与 Harbor 评测体系

Terminal-Bench 4.1 是 StellarWeaver 当前的核心迭代与能力标尺基准。工程上完全复用官方 `harbor==0.25.0` 的任务容器生命周期与官方 Verifier，**不自造题面解析器、容器编排或独立评分器**，从而确保分数与官方排行榜（Claude Code / Ante 等）100% 同口径。

### 1. 架构与执行全流程

```mermaid
flowchart LR
    CLI["harbor run --config &lt;yaml&gt;"] --> Lock["生成作业根 lock.json<br/>(TrialLock 计划清单)"]
    Lock --> Agent["StellarWeaverHarborAgent<br/>(继承 Harbor BaseAgent)"]
    Agent --> Build["build_terminal_agent()<br/>terminal-minimal 单 bash 工具"]
    Build --> Loop["Agent 主循环<br/>512k 上下文 + 流式容错 + 可选复核提醒"]
    Loop <-->|"TerminalExecutor → docker exec"| Box["Harbor 持久 Docker 容器<br/>(支持 apt / 后台 daemon 保活)"]
    Loop --> Archive["短路径持久化 logs_dir/sw/<br/>session.sqlite3 + manifest.json + trial-report.json"]
    Box --> Verifier["官方独立 Verifier<br/>verifier/reward.txt + ctrf.json + result.json"]
    Archive --> Agg["collect_harbor_job_reports()<br/>严格 TrialLock 分母 + v2 用量溯源"]
    Verifier --> Agg
```

关键模块职责：
- **Harbor 原生适配器（[terminal_bench.py](../src/stellarweaver/evals/terminal_bench.py)）**：`StellarWeaverHarborAgent` 原生继承 `harbor.agents.base.BaseAgent`，声明 `AgentCapabilities(reasoning_effort=True)`，负责解析凭证（`extra_env` → `.env` → `DEEPSEEK_API_KEY`）、冻结清单指纹（`config_sha256`、`tools_sha256`、`code_sha`，无 `git` 时回退读取 `.git/HEAD`）、装配运行时并在结束时回填 Harbor `AgentContext`。
- **容器工具**（[terminal.py](../src/stellarweaver/tools/terminal.py) 与 `build_terminal_agent()`）默认仅开放 `bash`，命令委托给 Harbor `BaseEnvironment.exec()`。Fullpower 额外为主 Agent 注册 `update_plan`，Critic 仅使用 `bash` 和 `submit_critique`。
- **短路径归档与超时取消传播**：会话与 SQLite 统一落在 `<trial>/agent/sw/`（缩短路径避免 Windows `MAX_PATH`）；即使触发 Harbor 外层超时 `asyncio.CancelledError`，仍先完整落盘 `trial-report.json` 与 `AgentContext` 再重新 `raise`，确保 Harbor 正确记录 `AgentTimeoutError` 且不错失真实已消耗用量。

### 2. Harbor YAML 配置与运行时环境变量详解

标准 19 题配置为 [fast19](../deploy/harbor-tb41-fast19.yaml)，另有 [5 题冒烟配置](../deploy/harbor-tb41-smoke5.yaml)。以下三份独立实验配置均选用 19 题，各自输出到单独的目录。

| 配置 | 主 Agent | Critic | jobs_dir |
|---|---|---|---|
| [Fullpower](../deploy/harbor-tb41-fullpower.yaml) | 启用 `task_plan_tool`、`terminal_verification_gate` 和 `wall_clock_convergence_reminder`，剩余时间提醒阈值由 `wall_clock_convergence_ratio=0.80` 指定，按已用时间占比计算 | `verified_warnings`，启用 `fresh_context_critic_anti_anchoring`，最多两轮 | `.validation/tb41-fullpower` |
| [Always Report v1](../deploy/harbor-tb41-fast19-always-report.yaml) | 保留单 `bash`，关闭 `completion_evidence_reminder` | `always_report`（省略 `fresh_context_critic_review_profile`），启用来源标注、独立验证和按交付物变化复审 | `.validation/tb41-fast19-always-report` |
| [Always Report v2](../deploy/harbor-tb41-fast19-always-report-v2.yaml) | 保留单 `bash`，关闭 `completion_evidence_reminder`（与 v1 同题单/同预算/同并发） | `always_report` + `fresh_context_critic_review_profile=evidence_v2`（协议 `always_report_v2`：需求覆盖清单、R2 延迟线索门、短收据 `R{k}-E###`、6400 字符回传、父逐条处置与最多 1 次有界争议追问、5 维 R2 风险分层预算） | `.validation/tb41-fast19-always-report-v2` |
| [Fast19 V2（联合正式配置）](../deploy/harbor-tb41-fast19-v2.yaml) | 合并 Fullpower 父增强（`update_plan`、`terminal_verification_gate`、`wall_clock_convergence_reminder`、`max_wall_seconds=28800`） | `always_report` + `fresh_context_critic_review_profile=evidence_v2`（2026-12-20–21 `DeepSeek-V4.1-Flash-1214` 实跑 `13/19 = 68.4%`，详见 [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md)） | `.validation/tb41-fast19-v2` |

各配置改变的变量不同，不能用分数差估计单一回传策略的收益。小试应从 Always Report 派生独立清单和输出目录，保留原模型、预算和并发。详见[小试范围](TB41_CRITIC_ALWAYS_REPORT_PLAN.md#13-第三轮复审与小试范围)。

#### Evidence v2 五题回归小试

[五题 YAML](../deploy/harbor-tb41-pilot5-always-report-v2.yaml) 只改动 Fast19 v2 的题单和输出目录。前三题沿用 [v1 小试](../deploy/harbor-tb41-pilot3-always-report.yaml) 的顺序，分别为 `mvcc-lsm-compaction`、`session-window-debug`、`fin-saccr-rwa`。另两题为 `react-lead-form` 和 `vpp-loss-divergence`，用于检查前端交付和已安装框架的覆盖边界。五题都有历史记录，不能当作独立留出集。

在仓库根目录运行以下命令。启动器先预检 Docker 内存，预检通过后才启动 Harbor，使用 DeepSeek Flash、单并发、每题一次。

```powershell
.\.venv\Scripts\python.exe -m stellarweaver.evals.terminal_bench run --config deploy/harbor-tb41-pilot5-always-report-v2.yaml --env-file .env
```

结果保存在 `.validation/tb41-pilot5-always-report-v2/<作业时间>/`。复盘时单列前三题与 v1 的对照，并记录五题的官方分数、覆盖缺口、父补验、二审准入原因和最终候选是否已审。安装目标无法可信定位时，保留覆盖未知状态。

| 配置字段 / 环境变量 | 典型值 | 工程作用与注意事项 |
| :--- | :--- | :--- |
| `jobs_dir` | `.validation/tb41-fast19` | Harbor 作业输出根目录（已 `.gitignore`），内含作业根 `lock.json`、作业级 `result.json` 与逐题 `<trial>/` 子目录。 |
| `n_attempts` | `1`（`pass@1`） | 每道题运行次数；正式榜单通常 `5`，低成本快速迭代与 A/B 推荐使用 `1`。 |
| `n_concurrent_trials` | `1` 或 `2` | 两份新配置均为 `1`，开跑前用实际清单执行 Docker 容量预检。 |
| `environment.type` | `docker` | 使用 Harbor 本地 Docker 环境驱动任务镜像。 |
| `environment.delete` | `true` / `false` | 两份新配置均为 `false`。扩跑前核对 Harbor 环境清理设置和本机磁盘余量。 |
| `datasets[].name` / `version` | `terminal-bench/terminal-bench` · `"4.1.0"` | 指定拉取 Harbor Hub 上冻结的 Terminal-Bench 4.1.0 官方任务定义与官方 Verifier。 |
| `datasets[].task_names` | `terminal-bench/<slug>` 列表 | 显式枚举待测题号，严禁中途随意增删以保证同分母对齐。 |
| `agents[].name` | `stellarweaver.evals.terminal_bench:StellarWeaverHarborAgent` | Harbor 动态加载的 Agent 类入口。 |
| `agents[].model_name` | `deepseek/deepseek-flash` | 传入 Harbor 模型标识；`_strip_provider_prefix()` 会剥离前缀映射为 `model="deepseek-flash"`（对应 DeepSeek-V4.1-Flash，早期基线为 `1017`，2026-12-20 起为 `1214`）。 |
| `agents[].kwargs.reasoning_effort` | `max`（可选 `low \| high \| max`） | 对齐 Harbor Hub 上同模型高分基线的思考强度。 |
| `agents[].kwargs.completion_evidence_reminder` | `true` / `false`（默认 `false`） | **交卷前通用复核提醒开关**。开启后，当模型首次准备无工具交卷且剩余预算充足时，最多追加 1 条仅引用公开题面的通用复核提示，让模型用原任务剩余预算补测并修掉漏网 Bug；压缩时由 `protect_initial_user` 保护初始题面不丢失，并按事件 `seq` 统计 `CancelledError`-safe 的 `post_reminder_*` 增量耗时与调用数。与 `fresh_context_critic` **严格互斥**。 |
| `agents[].kwargs.fresh_context_critic` | `true` / `false`（默认 `false`） | **独立新鲜上下文对抗审校开关**。开启后派生零历史 `FreshContextCriticAgent` 对候选交付执行反例核验，并执行前后跨根目录审计与 `/tmp/.sw_critic_*` 清理。 |
| `agents[].kwargs.fresh_context_critic_mode` | `shadow`（默认） \| `active` | `shadow` 只旁路记录裁决不回传父 Agent；`active` 在工作区 `unchanged` 且 `cleanup_ok=True` 时将带收据的 `fail` 报告交回父 Agent 补修（异常状态强制拦截）。 |
| `agents[].kwargs.fresh_context_critic_budget_mode` | `limited`（默认） \| `shared` | `limited` 启用 Critic 5 项独立上限（`12 / 18 / 300s / 2M / 120K`）；`shared` 取消独立硬上限、统一受父预算池约束并分三段截止（探索 / 总结 / 清理审计），`shared + active` 动态预留父级补修额度。 |
| `agents[].kwargs.fresh_context_critic_handoff_policy` | `blocking_only`（默认） \| `verified_warnings` \| `always_report` | 独立控制有效审阅报告的回传路由：`blocking_only` 仅回传有效 `fail`；`verified_warnings` 额外回传逐条验过单收据的 `warning`；`always_report`（实验配置见 [harbor-tb41-fast19-always-report.yaml](../deploy/harbor-tb41-fast19-always-report.yaml) 与 [harbor-tb41-fast19-v2.yaml](../deploy/harbor-tb41-fast19-v2.yaml)，已完成三题小试与全量 19 题实测，见 [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md)）将所有通过安全与审计校验的 `pass`/`fail`/`inconclusive` 报告统一回传父 Agent 自行决断。 |
| `agents[].kwargs.fresh_context_critic_max_rounds` | `1` 或 `2` | 轮次上限。两份实验配置都设为 2，`always_report` 在两轮模式要求候选变化。 |
| `fresh_context_critic_require_candidate_change` / `fresh_context_critic_source_isolation` / `fresh_context_critic_independent_verification` | `true` / `provenance` / `true` | 仅用于 `agents[].kwargs` 中的 `always_report`。控制候选变化检查、T0 来源标注与独立验证提示。禁止同时启用旧防锚定开关。 |
| `agents[].kwargs.fresh_context_critic_review_profile` | 省略（v1） \| `evidence_v2` | 仅在 `handoff_policy=always_report` 且 `mode=active` 下允许设为 `evidence_v2`（否则启动期校验拦截），开启 `always_report_v2` 证据化二版全套能力；旧版省略该字段。显式填写 `standard` 或未知值会被拒绝。 |
| `agents[].kwargs.stream` | `true`（默认 `true`） | 控制是否启用流式传输与流式断连精细计账。 |
| `agents[].kwargs.env_file` | 可选 `.env` 路径 | 指定凭证文件；不传时依次回退 `extra_env`、`cwd/.env` 与 `DEEPSEEK_API_KEY`。 |
| `PYTHONUTF8=1` | 必备环境变量 | 避免 Windows 中文编码导致 Harbor / Verifier 读写日志或补丁时抛 `UnicodeDecodeError`。 |
| `LITELLM_LOCAL_MODEL_COST_MAP=True` | 必备环境变量 | 禁止 Harbor 内嵌的 LiteLLM 启动时访问外网拉取远端价目表导致启动卡顿或离线失败。 |

### 3. `long_horizon_deepseek_flash(harness_profile="terminal-minimal")` 冻结参数

代码位于 [config.py](../src/stellarweaver/config.py#L204-L284)，专用于 40–120 分钟长程终端任务：

| 维度 | 参数 | 冻结值 | 设计依据 |
| :--- | :--- | :--- | :--- |
| **模型与思考** | `provider` / `model` / `thinking` / `reasoning_effort` | `deepseek` / `deepseek-flash` / `enabled` / `max` | 对应线上 `DeepSeek-V4.1-Flash`（历史基线 `1017` / 当前 `1214`）最大推理深度。 |
| **窗口与生成** | `context_window_tokens` / `max_output_tokens` | `512,000` / `65,536` | 经实测 API 探针确认的 512k 窗口与 64k 单次输出上限，避免长思考/大脚本生成被过早截断。 |
| **网络超时与重试** | `request_timeout_seconds` / `RetryConfig` | `240s` / `max_retries=5`（退避 `1s–60s`） | 覆盖 1017 ~40s 首字延迟与跨国长程流式瞬态断连。 |
| **总运行预算** | `max_model_calls` / `max_tool_calls` / `max_wall_seconds` | `None` / `2000` / `10800s`（3 小时） | 对标 Ante 0.3.5 / Claude Code 长程实耗（重题原生耗时 2–3 小时），解除 1h 与 300 次调用瓶颈；仍受 Harbor trial 原生超时约束。 |
| **Token 总上限** | `max_input_tokens_total` / `max_output_tokens_total` | `300,000,000` / `3,000,000` | 对标 Ante 19 题实耗上限（`vba` 输入 141.48M、`photonic` 输出 1.60M），输出由最初 `600K → 1M → 2M → 3M` 防止长程误杀。 |
| **命令执行** | `default_timeout_seconds` / `max_timeout_seconds` / 流截断 | `120s` / `1800s` / `1 MiB/stream` | 支持大型 C++/Rust 编译、模型训练与压测，Prompt 显式提示长命令传大超时。 |
| **上下文压缩** | `trigger_ratio` / `target_ratio` / `recent_complete_rounds` / `fresh_tool_rounds` | `0.80` / `0.55` / `6` / `2` | 开启 `calibrated_context_budget=True`、`sticky_context_checkpoint=True`、`protect_fresh_tool_output=True`，压缩后仍保持 97%+ 前缀缓存。 |
| **长程容错** | 截断续写 / 失败引导 / 复读检测 | `max_length_continuations=3` · 软/硬失败阈值 `3/6` · `stream_repetition_detection=True`（上限 `2`） | `length` 安全丢弃半截工具调用并续写；软引导贴附于 `tool` 尾部不打断 `reasoning_content`；监控推理复读并重连。 |
| **极简裁剪（关闭）** | `development_tools`、`issue_navigation`、`include_linter`、`subagent_exploration`、`patch_staging`、`task_evidence`、`budget_guidance`、`import_aware_repomap`、`soft_test_failure_reminder` | 全部 `False` | `terminal-minimal` 仅留 `bash`、并发/预算校准/粘性压缩/容错主干与 `pipeline_metrics=True`。 |

### 4. 裁决分类、严格 `TrialLock` 分母与 v2 用量溯源契约

离线汇总由 `collect_harbor_job_reports(job_dir)`、`aggregate_trial_reports(reports)` 与 `render_markdown_summary(reports)` 完成（均位于 [terminal_bench.py](../src/stellarweaver/evals/terminal_bench.py)）：

1. **Verdict 优先级分类（`_classify_harbor_verdict`）**：
   - `reward_valid` 依据 Harbor `error_policy.policy_for()`（离线回退 `_REWARD_VALID_EXCEPTIONS`，允许 `AgentTimeoutError` 等记录有效得分）。
   - 优先级：**① `reward_valid and reward >= 1.0` → `passed`**（即便带超时异常但官方已给满分仍计通过，并保留异常名）；**② `AgentTimeoutError` / `VerifierTimeoutError` → `timeout`**；**③ `reward_valid and reward < 1.0` → `failed`**；**④ 其余 → `unscored`**。
2. **作业级严格 `TrialLock` 分母契约（`collect_harbor_job_reports` / `summarize_harbor_job`）**：
   - 作业根 `lock.json`（Harbor `TrialLock`）唯一定义计划分母：要求存在有效 JSON、`trials` 列表非空且每条记录具备任务身份（`task.name` / `task_name`）。Pass 1 对计划条目与 `<trial>/lock.json` 执行完整等价匹配，校验 `task_digest`、`agent_name`、`model_name`、`kwargs`、`environment` 与 `verifier`；仅当子 `lock.json` 缺失时走 Pass 2 无歧义字段兼容回退。
   - **缺锁 / 坏锁强制降级**：`lock_status="corrupt"`（含 `trials` 为空或缺少身份字段）或 `lock_status="absent"`（缺根锁，含空目录）时，强制 `planned_denominator_verifiable = False`、`tasks = None`、`resolved_rate = None`、`batch_complete = False`，Markdown 与 JSON 由 `summarize_harbor_job()` 共享统一结果：缺锁仅汇报已观测收据数与通过数并注明计划分母与通过率未知，绝不把残缺目录当完整分母。
   - 磁盘上多出的额外试验标为 `planned = False`、`receipt_status = "unplanned"`，**保留审计但排除出主通过率与主用量统计**；Harbor 全局 `n_pending_trials` 仅作作业级 `job_pending_trials` 展示。
3. **`verifier/ctrf.json` 子测试诊断**：若存在，解析 `results.summary` 提取 `total` / `passed` / `failed` / `skipped`，用于区分「差一点（如 `59/60`、`95/97`）」与「方向性失败」。
4. **v2 逐字段用量溯源、`PrefixCacheAuditor` 与报错去噪**：
   - `_summarize_usage_events()` 通过 `input_estimated` 与 `output_estimated` 独立把输入/输出归类为 `reported` / `estimated` / `unknown`，分别输出 `input_usage_complete`、`output_usage_complete` 与 `cache_usage_complete`。**`cache_hit_ratio` 仅基于经确认的 `reported_cached_input_tokens / reported_input_tokens` 计算**。
   - **零字节断连不虚扣**：流式请求 `chunk_count == 0` 且无部分流时，输出预算记 `0`；仅中途断连按已收字符保守估算并记入 `failed_estimated_*`（彻底与 `reported_*` 剥离）。
   - 缺少 v2 字段的旧收据通过限域 WAL 只读快照安全回读 `sw/session.sqlite3` 补齐实报用量；不可证实部分显式记为 `unknown` 或 `legacy_mixed_unverified`。
   - **只读前缀分歧审计（[cache_audit.py](../src/stellarweaver/context/cache_audit.py)）**：`PrefixCacheAuditor` 在每次主循环请求发出前旁路对比 `model`、`tools` 与消息前缀（计划压缩轮不误报）；一旦发现非预期改写即记录 `cache.prefix_diverged` 事件（含首处分歧段、字符偏移与前后样本）并汇总为 `unexpected_prefix_divergences`（纯只读观测，零改写请求）。
   - **报错去噪归一化与 `bash` 主体区分（[loop.py](../src/stellarweaver/runtime/loop.py)、[repair.py](../src/stellarweaver/runtime/repair.py)）**：`normalize_error_text()` 仅在内部重复失败签名判定时剥离十六进制地址（`0x...`）、时间戳、临时路径、PID 与小数耗时，避免同错因噪声漏触发 `3/6` 软引导/熔断；`RepairController` 同步识别 `data["command"]` 区分不同 `bash` 命令。
5. **`verification_status` 语义**：命令去重键 `[tool_name, argv ?? command, cwd]` 修复 `bash` 键碰撞问题；`terminal-minimal` 模式下普通 `bash` 不再把任意 `exit_code=0` 判为已验证（无显式 `CompletionProof` 时如实记为 `not_run`）。
6. **Critic 报告核对**。批次使用作业根 `lock.json` 确认计划分母、实跑配置和有效官方评分。单题目录不能证明批次可比。批次另检查审计、清理和报告协议，失败或缺失的试次仍计入原分母。查看 `critic_batch_comparison_valid` 时同时核对下列信息。
   - 逐轮查 `agent/critic/r{k}.json` 和 `index.json`，对照 `agent/trial-report.json` 和合并结果中的 `critic_protocol_valid`、`critic_report_artifacts_valid` 与 `critic_candidate_verifiable`（这些校验结果在合并试次时生成）。手工核对 `manifest.json` 存在，且会话和配置身份与试次报告一致。
   - `critic_delivery_rounds` 区分建议回传、实际注入、父请求及响应。用 `critic_round_ledgers` 对账，汇总查看 `critic_always_report_metrics`。汇总同时保留历史兼容字段 `post_critic_parent_wall_seconds`，并新增严格互斥字段 `post_critic_parent_review_wall_seconds`（配合 `post_critic_parent_review_wall_seconds_basis`: `ledger_disjoint` / `mixed_ledger_subset` / `legacy_fallback` / `none`）与 `critic_admission_wall_seconds`（R2 跳过准入计入 `declined_admissions`，不再与父复核重复相加）。
   - `critic_final_candidate_reviewed` 只描述已跟踪范围。任务成功以官方评分为准。详见[验收记录](ACCEPTANCE.md#新周期实施与验收记录2026-12-20-起)。
7. **计价口径（`_estimate_deepseek_cost_usd`）**：按 DeepSeek API 公开标准价折算美元（命中 `$0.006/1M`、未命中 `$0.30/1M`、输出 `$1.20/1M`）；工作日 `18:00–次日 09:00`、`12:00–14:00` 与周末/法定节假日谷期实际账单享受 **50% 折扣**。

### 5. Docker 内存预检、安全启动与离线汇总命令

`fast-agent` 19 题中包含 **7 道 `8192 MB`（`8 GiB`）** 重题（`cad-model`、`hof-topology-interpenetration`、`html-js-filter`、`satb-audio-transcription`、`telecom-entity-resolution`、`vba-userform-port`、`vpp-loss-divergence`），若 Docker VM 内存低于 `8 GiB`（如 Windows WSL2 默认 `7.52 GiB`），直接开跑会在消耗模型费后才在容器或 Verifier 阶段失败。因此 16 GB 物理机建议在 `%USERPROFILE%\.wslconfig` 配置 `memory=10GB`（实测容器可用上限约 `9.48 GB` / `9.71 GiB`）并保持 `n_concurrent_trials: 1`，开跑前统一走内置预检入口：

```powershell
# 1. 单独执行 Docker 内存预检（校验本地 Harbor 缓存或摘要锁定清单中的 Agent + Verifier memory_mb）
uv run --locked --offline python -m stellarweaver.evals.terminal_bench preflight --config deploy/harbor-tb41-fast19.yaml

# 2. 带预检启动 Harbor（若任意单容器超 Docker VM 容量，直接退出码 2 拦截，不消耗模型费用；通过后自动注入 PYTHONUTF8 与 LITELLM_LOCAL_MODEL_COST_MAP）
uv run --locked --offline python -m stellarweaver.evals.terminal_bench run --config deploy/harbor-tb41-fast19.yaml --env-file .env

# 3. 离线统一汇总作业目录（根锁分母检查 + ctrf.json + v2 实报用量；支持 --json 输出与 Markdown 共用对象）
uv run --locked --offline python -m stellarweaver.evals.terminal_bench summarize .validation/tb41-fast19/<job_timestamp>
```

---

## SWE-bench Lite 批量评测体系（已归档参考）

> **状态说明**：SWE-bench Lite 已完成全量 `dev` 23 题验证并正式收官归档（见 [SWEBENCH_EVAL.md](SWEBENCH_EVAL.md)），后续不再推进 `test` 300 题或消融实验。以下保留其批量评测器与契约校验架构说明，作为工程资产与离线复算参考。

### 统一评测协议

统一契约（[swebench_contract.py](../src/stellarweaver/evals/swebench_contract.py)）约束所有 SWE-bench Lite 离线汇总、配对对照与工作台实验看板发布。

#### 离线报告、看板发布与配对命令

```powershell
# 1. 将实验目录汇总为标准契约报告，并发布到工作台「实验记录」目录（无需重启容器）
uv run --locked --offline python -m stellarweaver.evals.swebench_contract report `
  .validation/<实验目录> `
  --output .validation/workbench-experiment/reports/<报告名>.json

# 2. 两份报告按题号做严格配对对照（须显式声明允许差异的控制项）
uv run --locked --offline python -m stellarweaver.evals.swebench_contract compare `
  .validation/workbench-experiment/reports/<基线报告>.json `
  .validation/workbench-experiment/reports/<实验报告>.json `
  --vary config_sha256 --vary prompt_sha256 --vary tools_sha256
```

#### 数据契约与身份绑定

- 任何已发布报告由四层对象构成：**Manifest**（数据集修订/SHA-256、题目顺序、模型、预算、窗口、代码指纹）、**Attempt**（候选补丁、状态、用量与耗时）、**Score**（独立官方评分器在断网容器中的裁决）与 **Evidence**（摘要哈希、日志与验证制品）。
- 评分记录强绑定 `instance_id`、`attempt_id`、`patch_sha256`、`scorer_sha256`、`image`、`grader_version` 与 `raw_report_sha256`，任一哈希不匹配即拒绝复用或汇总。
- 公开输入（`task.json`）与隐藏评分字段（`scorer.json`）在 `prepare` 阶段物理隔离；Agent 仅读取公开题面与基线仓库。

#### 分母、计量与配对规则

- **计划题数即分母**：`resolved_rate = resolved / planned`；未运行、超时、超预算、空补丁、环境错误与评分失败全部保留在分母中，禁止剔除后重算。
- **配对对照**：仅比较双方在相同数据集修订、模型、窗口、预算与评分条件下**同时具有独立判定**的题号，其余题号记录排除原因；允许变化的自变量必须通过 `--vary` 显式声明。
- **成本与缓存计量**：总输入 token 包含缓存命中与未命中；报告单独记录 `cached_input_tokens` 以便核算真实 Prefix Cache 命中率与谷期成本。

### SWE-bench Lite 批量评测与单题试跑

#### 批量评测入口（`stellarweaver.evals.swebench`）

批量入口固定 SWE-bench Lite 上游修订 `b0dde1093fe417d83b7184254edf8199c1f0dff5`，校验 `dev`（23 题）和 `test`（300 题）的 Parquet SHA-256 与题号。

- **五阶段流水线**：`prepare`（冻结题面与预算）→ `run`（运行 Agent 产出候选）→ `export`（生成标准 `predictions.jsonl`）→ `evaluate`（调用官方 `swebench` 评分器在断网容器中裁决）→ `report`（汇总单批结果）。
- **冻结窗口与预算**：`prepare` 默认冻结 `200,000` token 窗口（兼容旧清单回退 `100,000`），默认不限模型调用次数，每题默认 `max_tool_calls=50`、`max_wall_seconds=360`、`max_input_tokens_total=320,000`、`max_output_tokens_total=16,000`，均可在 `prepare` 阶段通过 CLI 覆盖冻结（DeepSeek Thinking 推荐 `--max-tool-calls 80 --max-wall-seconds 600 --max-input-tokens-total 3000000 --max-output-tokens-total 64000`，并支持 `--reasoning-effort low|high|max`）。
- **执行配方（`--recipes`）**：按题号或 `owner/repo` 指定 `image`（本地镜像 `sha256:...`）、`pytest_args`、可选 `dependencies`（`--assets` 下的只读依赖目录，容器内通过 `site.addsitedir("/deps")` 加载含 `.pth` 在内的依赖）和 `grader_image`（官方评分镜像 `repo@sha256:...`）。
- **一键预设与单因素消融**：`run` 支持 `--harness-profile baseline|full`（默认 `baseline` 全关；`full` 开启全部已交付 Harness 能力与 14 项流水线开关，含 `run_tests` 细粒度过滤、`run_python_snippet`、`git_log`/`git_show`、`apply_patch`、只读并发、上下文三项优化与子 Agent 探索），并支持在预设上用 `--no-<开关>` 或显式开关覆盖。展开后的完整配置与 `config_sha256` 冻结写入 `run-settings.json` 防漂移。
- **Windows 兼容与官方镜像复用**：基线检出统一传 `-c core.longpaths=true -c core.autocrlf=false` 避免深层路径与 CRLF 污染；补丁校验临时目录使用短路径系统 temp 并开启容错清理避免 `MAX_PATH` 异常；评分器以 `python -I -X utf8` 启动修复中文 Windows 下非 ASCII 测试补丁编码问题，并支持 `evaluate --instance-id` 定向重评。
- **按仓库分批评测助手（[swebench_eval_helper.py](../scripts/swebench_eval_helper.py)）**：支持直接复用 Docker Hub 官方预构建 SWE-bench 镜像，评测数据与产物统一存放在已 `.gitignore` 忽略的 `SWEBenchLite_Eval/` 目录中：
  - `prepare-recipes --repo <owner/repo>`：按仓库拉取官方镜像（带 180s 超时 4 次重试）并生成 `recipes.json`；
  - `prefetch-assets`：带 5 次重试与 `HEAD` 完整性校验预拉取基线提交；
  - `prune-images --report <合同报告>`：带防误删守卫（仅在 `not_evaluated=0` 且 `evaluation_error=0` 时清理本批镜像，避免本地磁盘膨胀）。

#### 完整批处理参考命令

```powershell
$swRun = 'SWEBenchLite_Eval/runs/dev-full-marshmallow'
$swData = 'SWEBenchLite_Eval/datasets/dev.parquet'
$swSha = (Get-FileHash -LiteralPath $swData).Hash.ToLowerInvariant()
$swGrader = '.validation/swebench-lite-pilot/grader-venv/Scripts/python.exe'
$swAssets = 'SWEBenchLite_Eval/assets'
$swRecipes = 'SWEBenchLite_Eval/recipes/dev-marshmallow.json'

# 1. 按仓库拉取官方镜像并生成配方
uv run --locked python scripts/swebench_eval_helper.py prepare-recipes `
  --dataset $swData --grader-python $swGrader --repo marshmallow-code/marshmallow --output $swRecipes

# 2. 冻结清单与预算，并预拉取基线提交
uv run --locked python -m stellarweaver.evals.swebench prepare `
  --dataset $swData --dataset-sha256 $swSha --split dev `
  --grader-python $swGrader --recipes $swRecipes --output $swRun `
  --context-window-tokens 200000 --max-tool-calls 80 --max-wall-seconds 600 `
  --max-input-tokens-total 3000000 --max-output-tokens-total 64000
uv run --locked python scripts/swebench_eval_helper.py prefetch-assets `
  --experiment-dir $swRun --assets $swAssets

# 3. 运行（baseline / full / 单因素覆盖，支持 --fake-scripts 与 --retry-interrupted）
uv run --locked python -m stellarweaver.evals.swebench run `
  --output $swRun --assets $swAssets --env-file .env --harness-profile full --live

# 4. 导出、官方独立评分（支持 --instance-id 定向重评）、汇总、发布看板并清理本批镜像
uv run --locked python -m stellarweaver.evals.swebench export --output $swRun
uv run --locked python -m stellarweaver.evals.swebench evaluate --output $swRun --grader-python $swGrader
uv run --locked python -m stellarweaver.evals.swebench report --output $swRun
uv run --locked python -m stellarweaver.evals.swebench_contract report $swRun `
  --output .validation/workbench-experiment/reports/dev-full-marshmallow.json
uv run --locked python scripts/swebench_eval_helper.py prune-images `
  --recipes $swRecipes --report .validation/workbench-experiment/reports/dev-full-marshmallow.json
```

> 单题复现闸门脚本 `stellarweaver.evals.swebench_pilot` 保留用于历史 `marshmallow-1359` 复现对照；23 题 `dev` 实测汇总、3 题冒烟及 Phase 2 历史基线均已完整归档至 [SWEBENCH_EVAL.md](SWEBENCH_EVAL.md#附录历史试跑与阶段基线归档迁移自-evaluationmd)。
