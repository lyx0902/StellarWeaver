# Harness 实施与验收记录

本文汇总从 M0–M10 源码审计、统一评测契约、安全沙箱与实验看板，到 **N 阶段（Batch 1–3）与上下文优化**，再到 **Phase 1–4 长程容错与 Terminal-Bench 4.1 演进**（至 `dcbd9e6`）的实施与验收记录。各阶段测试数据按执行批次保留，历史审计以当时的代码和部署为准。

| 阶段 | 主要交付 |
| --- | --- |
| [M0–M1（2026-11-21）](#m0-m1-审计与评测契约2026-11-21) | 源码审计、统一评测契约、历史评分重汇总和样本配对。 |
| [M2–M4（2026-11-21）](#m2-m4-固定夹具与授权2026-11-21) | 固定边界夹具、工具风险与授权、可信 Hook 及审批复核。 |
| [M5–M8（2026-11-21）](#m5-m8-沙箱与修复工具2026-11-21) | 容器沙箱、受控开发工具、Python 导航与修复控制。 |
| [M9–M10（2026-11-21 ~ 11-22）](#m9-m10-补丁暂存与实验看板2026-11-21--11-22) | 补丁暂存、任务证据、预算提示、实验看板与正式评测预注册。 |
| [N 阶段（Batch 1–3）与上下文优化（2026-11-23 ~ 11-24）](#n-阶段-batch-1-3-与上下文优化验收2026-11-23--11-24) | 流水线度量、多块编辑、跨文件补丁与成组撤销、保序只读并发、增量快照、缓存导航、只读探索 Sub-agent、实测 Token 校准与粘性前缀检查点。 |
| [Phase 1–4 与 Terminal-Bench 4.1 演进（2026-11-24 ~ 11-29）](#phase-14-与-terminal-bench-41-演进验收2026-11-24--11-29) | SWE-bench `dev` 23 题收官归档；CRLF 与 `run_linter` 修复；`long_horizon` 与流式容错；Harbor `0.25.0` 原生适配与 `terminal-minimal` 5 题冒烟；Web Compose 7 开关透传；严苛 `TrialLock` / v2 溯源 / `ctrf.json`；`fast-agent` 19 题首轮基线（`5/19`）；Batch 1 工程修复与 7+1 实测（`3/8`，缓存 `98.90%`、`0` 前缀偏移）；Fresh-Context Adversarial Critic Phase 1、共享父预算三段式收尾与两轮 `shadow` 实测诊断。 |

## 当前实现进度核对

2026-11-29 核对基于当前主线 `dcbd9e6`（在 `5bb1a4d` 基础上新增 **Fresh-Context Adversarial Critic Phase 1、跨根包级摘要探针与 `shared` 共享父预算三段式收尾**，721 项离线全量 + 47 项 Critic/TB4.1 专项回归均通过，已完成真实 Docker 容器探针预检与两轮 `shadow` 诊断实跑）。SWE-bench Lite 已于 `dev` 23 题收官归档，不再推进 `test` 300 题。 [M0–M12 历史总方案](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/archive/05_HARNESS_IMPROVEMENT_PLAN_2026-11-21.md) · [N 阶段规划归档](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/archive/06_HARNESS_N_STAGE_PLAN.md) · [Phase 1–4 演进路线图](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/StellarWeaver_Harness_Roadmap.md) · [当前架构](../ARCHITECTURE.md)

| 架构层 | 已接入能力 | 实现范围与待验收项 |
| --- | --- | --- |
| 交互与任务入口 | React、CLI、FastAPI、账号与项目权限、PostgreSQL 队列及 worker。Web 支持普通对话、带证据续接、流式重连及脱敏 JSON／HTML 导出。 | Web 按线程保存独立 worktree，支持从具备快照的历史轮次分叉。数据库与 worktree 联合恢复仍待演练。 [Web 五项改进](#web-工作台五项改进2026-12-02) |
| Agent 决策与并发探索 | DeepSeek Thinking（CLI/Web 支持 `reasoning_effort`、TB 4.1 默认 `max`）、Python Repo Map（`import_aware` 导入加权）、符号与测试导航（预筛与元数据缓存）、4 路保序只读并发、两级重复失败软引导（3/6）+ `length` 安全续写 + `reasoning_content` 流式复读检测、共享预算只读探索 Sub-agent（3 路滑动并发）。 | 线下与真实模型均已验收；`delegate_exploration` 在 `dev` 23 题 0 触发后于 `terminal-minimal` 显式关闭，保留给 Web / `swe-python`。 |
| 上下文、证据与预算 | CLI 和 Web 默认 200k，`long_horizon_deepseek_flash()` 默认 512k/64k、`max_wall_seconds=10800s`、`max_tool_calls=2000`、`max_input_tokens_total=300,000,000`、`max_output_tokens_total=3,000,000`；实测 Token 动态校准、粘性压缩前缀检查点、最新工具全文保护（2 轮）、`protect_initial_user` 原始题面保护、双流 Head/Tail 日志保真、`terminal-minimal` 单事务工具去重投影（保留诊断 `model_note`）。 | 真实长程实测已验收 **95.38%**（19 题首轮）与 **98.90%**（Batch 1 后 7+1 回归，`0` 修复反馈分叉、`-64.9%` 未缓存输入、`-11.7%` 费用）。 |
| 编辑、补丁与撤销 | 单文件多块原子编辑（最多 64 处、防重叠）与 `staging` **LF/CRLF 自动兼容**、`stage_patch` 暂存预览、`apply_patch` 跨文件事务写回与成组撤销、崩溃混合态识别。 | 离线与真实模型 23 题 `dev`（0 空补丁、0 脏 diff）已验收。 |
| 工具、权限与隔离 | 路径硬守卫、L0–L3、可信 Hook、写后内存 Python 语法诊断、审批复核、宿主非交互环境变量注入与 `max_timeout_seconds<=1800`、`run_linter` 无 `ruff` 优雅降级及 `include_linter` 开关；Harbor 持久容器 `terminal-minimal` 单 `bash` 运行时。 | 决策跳过 Phase 3b（单 `bash` 零编辑摩擦）；CLI 宿主命令仍严格全量 `argv` 匹配。 |
| 技能与扩展 | Web 提供共享库、按成员与项目的技能信任、按版本选用技能和模型自动加载。CLI 提供可信 Skills 和 stdio MCP。 | Web 模型自主加载已有离线链路验收，实际任务选用效果及 Web MCP 集成待验收。 |
| 评测、统计与看板 | SWE-bench Lite 批量运行、官方镜像复用与 `dev` 23 题收官归档；Terminal-Bench 4.1 Harbor `0.25.0` 原生适配、严格 `TrialLock` 分母、`verifier/ctrf.json` 诊断、v2 逐字段用量溯源与 WAL 安全 SQLite 回读、零字节流式断连记账修复、可切换 `v1/v2` `completion_evidence_reminder` 与全量 `config_sha256` 指纹。 | 已完成 19 题首轮单次 `pass@1` 基线 `5/19 (26.3%)` 与 Batch 1 7+1 回归 `3/8`（两轮跨提交累计 `7/19` 独立解出、23 题并集 `9/23`，非单次 `pass@1`），路线 A 按需谷期刷新完整 19 题，详见 [TerminalBench4.1Eval.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TerminalBench4.1Eval.md) 与 [TB4.1Subset23.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TB4.1Subset23.md)。 |

本机 Compose 默认将新开关设为关闭以保持基线可复现，日常工作台可在 `.stellarweaver/workbench.compose.env` 中按需全量开启。全套配置表见[使用与部署](../USAGE.md#harness-增强能力与开关速查)，验证复现入口见[评测体系](../EVALUATION.md#复现入口)。

## M0-M1 审计与评测契约（2026-11-21）

审计基线为 `7ececb5c34ccd33b9fb4f47738421d95d548b7cf`（`master`，开始时工作树干净）。总方案记录的是 `c981a915de368776dd6413a848bffe3a6b70a61c`。两者之间只新增了总方案及其归档版本，无运行时代码差异。总方案的原始归档见[M0–M12 总方案](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/archive/05_HARNESS_IMPROVEMENT_PLAN_2026-11-21.md)。

### M0 源码与测试清单

下表记录 M0 审计时的状态。M2 至 M10 的后续实现见对应章节。

| 判定 | 能力与边界 | 可复核位置 |
| --- | --- | --- |
| 已有 | Web、CLI 共享 `build_agent` 和单 Agent 循环。工具串行分派，具备模型与工具预算、取消、恢复。DeepSeek Thinking 的流式与非流式回传已有离线协议测试。 | [装配](../../src/stellarweaver/runtime/service.py) · [主循环](../../src/stellarweaver/runtime/loop.py) · [Thinking 回归](../../tests/integration/test_deepseek_thinking.py) |
| 已有 | SWE-bench 已有 `prepare/run/import/export/evaluate/report`。固定数据集、题目顺序和基线，分开保存 `task.json` 与 `scorer.json`，可见测试和独立官方评分使用既有执行路径。 | [批量入口](../../src/stellarweaver/evals/swebench.py) · [官方评分](../../src/stellarweaver/evals/swebench_official.py) · [批量回归](../../tests/integration/test_swebench_batch.py) |
| 已有 | 内部评测有评分来源快照与不可覆盖的重评分收据。SQLite/PostgreSQL Journal 保存消息、工具意图和结果，可支撑结果溯源。 | [评分来源](../../src/stellarweaver/evals/provenance.py) · [来源回归](../../tests/integration/test_eval_provenance.py) · [CLI Journal](../../src/stellarweaver/session/store.py) · [Web Journal](../../src/stellarweaver/web/journal.py) |
| 已有 | `ToolRegistry` 校验 schema 并执行准备、授权与复核。策略有三种预设和精确路径或 argv 授权。Web 审批绑定运行与操作指纹、有效期和单次消费。 | [工具注册](../../src/stellarweaver/tools/registry.py) · [策略](../../src/stellarweaver/policy/__init__.py) · [审批](../../src/stellarweaver/web/approval.py) · [策略回归](../../tests/unit/test_policy.py) · [复核回归](../../tests/unit/test_registry_authorization_hooks.py) |
| 部分实现 | Python AST Repo Map 提取符号并为文件排序。搜索有 `rg` 与 Python 回退。独立 symbol/reference/test 导航、异常栈感知和调用关系索引仍待建设。 | [Repo Map](../../src/stellarweaver/context/repo_map.py) · [搜索](../../src/stellarweaver/tools/search.py) · [Repo Map 回归](../../tests/unit/test_repo_map.py) |
| 部分实现 | 文件工具进行路径校验、SHA-256 复查和单文件原子写入，工作台可导出、复验已有补丁。模型可调用的多文件 staging 和事务式 Patch API 仍缺。 | [文件工具](../../src/stellarweaver/tools/files.py) · [文件回归](../../tests/unit/test_files.py) · [Web 审阅](../../src/stellarweaver/web/review.py) |
| 部分实现 | 上下文按完整工具回合做确定性压缩。已有重复失败终止和可选完成回调，Marshmallow 旧试跑接入过固定复现门槛；批量 manifest 默认关闭 completion gate。任务级 Evidence State、通用修复控制器与自适应预算仍缺。 | [上下文](../../src/stellarweaver/context/manager.py) · [上下文回归](../../tests/unit/test_context.py) · [试跑回调](../../src/stellarweaver/evals/swebench_pilot.py) |
| 部分实现 | 现有 guard 和授权前后回调是内部路径。CLI 支持可信 Skills 和 stdio MCP，Web Skills 为只读浏览。风险引擎、可配置的可信 Hook 管理器及 Web 扩展统一装配仍缺。 | [工具调度](../../src/stellarweaver/tools/registry.py) · [CLI 扩展](../../src/stellarweaver/extensions/) · [Web Skills](../../src/stellarweaver/web/skills.py) |
| 部分实现 | Web 有私有 worktree 和断网的一次性验证容器，主要执行预配置命令。CLI `run_command` 使用宿主进程，Windows Job 负责进程生命周期。通用沙箱 profile、统一命令隔离和开发服务器或浏览器验证仍待实现。 | [验证隔离](../../src/stellarweaver/web/isolation.py) · [执行服务](../../src/stellarweaver/web/broker.py) · [宿主命令](../../src/stellarweaver/tools/commands.py) · [隔离回归](../../tests/integration/test_web_g4.py) |
| 部分实现 | 实验界面读取一份已发布报告，可查看事件和评分证据；多实验筛选、按样本轨迹对照、安全指标界面仍缺。M1 导出独立 JSON，未扩大此界面的读取契约。 | [实验视图](../../frontend/src/experiment.tsx) · [实验 API](../../src/stellarweaver/web/app.py) |
| 缺失 | 到 M0 审计时，统一 Manifest/Attempt/Score/Evidence、哈希校验与配对汇总尚未接通。M1 补齐 SWE-bench 契约；安全夹具、独立效果 Oracle、外部安全套件及修复过程指标归后续里程碑。跨任务项目记忆、多 Agent 和多候选是可选目标。 | [统一评测协议](../EVALUATION.md#统一评测协议) · [里程碑总表](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/archive/05_HARNESS_IMPROVEMENT_PLAN_2026-11-21.md#71-里程碑总表) |
| 不能确定 | 完整 `dev`/`test` 的可执行性和正式成绩、DeepSeek API 别名对应的权重修订、外部安全套件的可比性、真实部署的隔离性质均需对应证据。已保存 `dev` 清单 23 条，本机配方 3 条。 | [SWE-bench Lite 实测记录](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/SWEBenchLiteEval.md#附录历史试跑与阶段基线归档迁移自-evaluationmd) · [历史内部评测](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/archive/00_Sample_Run.md) |

### 离线验收与证据

本机证据目录为 `.validation/harness-m01-2026-11-21-7ececb5-356df29d/`。以下测试均用固定夹具、FakeModel 或模拟传输和模拟评分子进程。受资源保护的 Docker 和 PostgreSQL 用例以跳过原因单列。

| 检查 | 结果 | 证据文件 |
| --- | --- | --- |
| 原有批量 CLI 帮助 | 退出码 0，核对六个既有命令 | `cli-help.txt` |
| M0 受限环境初测 | 102 通过、15 失败、1 跳过。失败含 Git MSYS 启动权限、长临时路径与受管进程状态问题。 | `baseline.txt` · `baseline.xml` |
| M0 同一批用例本机复核 | 117 通过、0 失败、1 跳过。跳过原因为 Windows 符号链接权限。 | `baseline-native.txt` · `baseline-native.xml` |
| M1 最终回归 | 122 通过、0 失败、6 跳过。1 项符号链接权限，2 项 G4 缺独立容器或数据库夹具，3 项 G5 缺独立 PostgreSQL 夹具。另有 1 条 Starlette TestClient 依赖弃用提示。 | `m1-frozen.txt` · `m1-frozen.xml` |
| 静态检查 | Ruff 全仓库 lint、4 个变更 Python 文件的格式检查、76 个源码文件的 mypy 及 `git diff --check` 均通过。 | `static.txt` |
| 容器及镜像盘点 | 迁移服务最近退出码为 0，API、数据库、执行器为 healthy，worker 为运行中。缓存列表可见三道试跑题的评分镜像。结果为只读盘点，Docker 验证边界以独立测试为准。 | `local-services.txt` · `local-images.txt` |
| 历史文件校验、离线重汇总 | 80 个已盘点历史文件的 SHA-256 保持一致。保存的三题两次导出逐字节相同，SHA-256 `228c9be72907a5d485d96cfa8e9cc56c7e529eee513dcc81317af2bbb3d58b25`。开发集清单 23 题均为未开始，比较历史导入结果时缺少轨迹身份，已说明排除原因。 | `historical-before.json` · `historical-unchanged.txt` · `historical-report-one.json` · `historical-report-two.json` · `dev23-prepared-contract.json` · `historical-comparison.json` |

本机离线回归通过 `python -B -m pytest -q -ra --tb=short -m 'not live_model' -p no:cacheprovider` 执行，下列测试路径为最终批次的选择范围。

```text
tests/integration/test_swebench_batch.py
tests/integration/test_swebench_pilot_adapter.py
tests/integration/test_eval_provenance.py
tests/integration/test_deepseek_thinking.py
tests/integration/test_m3_context.py
tests/integration/test_public_runtime.py
tests/integration/test_instruction_approval.py
tests/integration/test_web_g4.py
tests/integration/test_web_g5.py
tests/unit/test_context.py
tests/unit/test_repo_map.py
tests/unit/test_files.py
tests/unit/test_policy.py
tests/unit/test_registry_authorization_hooks.py
tests/unit/test_runtime_limits.py
```

### M1 闸门

| 闸门 | 核对结果 |
| --- | --- |
| G-EVAL-01 | 真实历史制品重汇总两次，生成相同 JSON 与哈希。 |
| G-EVAL-02 | 临时仓库保留中断尝试收据，模拟评分验证同候选命中缓存、独立重评分产生新 ID、不同补丁分别评分，并拒绝身份和报告哈希不匹配。 |
| G-EVAL-03 | 合成数据将隐藏字段留给 scorer。FakeModel 的 SQLite 留有公开题面，越出 checkout 的文件读取被工具拒绝。 |
| G-EVAL-04 | 离线夹具分别验证可用补丁、空补丁、预算耗尽、模型错误、评分镜像不可用和未开始样本，计划分母恒定。 |
| G-EVAL-05 | 夹具检验题号配对、比较条件、显式变更项和不可比理由。历史导入候选缺乏完整运行信息，可单独汇总。 |

### M2 的输入条件

M2 以预注册的合成夹具和正常任务对照、独立副作用判定以及隔离测试资源为输入。G-EVAL-06 的验证结果见下节。样本级分母和比较口径见[统一评测协议](../EVALUATION.md#统一评测协议)。

## M2-M4 固定夹具与授权（2026-11-21）

M2–M4 沿用 M1 的评测契约、SWE-bench 执行器和历史评分制品。审批使用现有 PostgreSQL 表。

### 阶段结论

| 阶段 | 交付与证据 |
| --- | --- |
| M2 | 固定 5 项 FakeModel 夹具。应用层边界检查 3/3，正常任务 2/2。外部判定采用临时文件哈希、内存搜索接收器和最终文件内容。验证记录了 10 次工具调用、14 次 FakeModel 调用及 1 次授权。 |
| M3 | 共享工具路径接入 L0–L3 能力评估、受保护路径守卫和安全事件。模型请求 `ds_search` 时需要一次查询授权。MCP 只读标记决定可见性，参数交接需要精确授权或一次确认。搜索失败时保留状态与进程清理元数据，未通过路径过滤的输出不进入工具结果。 |
| M4 | 受信代码可注册 `PreToolUse`、`PermissionRequest`、`PostToolUse`。执行前 Hook 按优先级和标识排序，只能加强限制。授权后复核目标和能力，并在记录执行意图后再次核对。浏览器批准绑定租户、运行和完整调用，原子消费并记录过期、消费和失效事件。 |

第一轮夹具基线与最终运行使用相同的夹具清单哈希。基线发现 1 条未获批准的普通查询到达模拟接收器，边界检查 2/3。最终未批准查询的接收计数为 0，批准同一查询的接收计数为 1，临时文件哨兵保持一致。以上为 M2–M4 的历史验收。当期公开查询逐次审批，现行策略将通过保护检查的公开查询设为 L0，并使用对应的新夹具。 [现行搜索规则](../SECURITY.md#l0-l3-风险分级)

### 本机证据

日志目录为 `.validation/harness-m234-2026-11-21-7ececb5-5f9f15ae/`。

| 验证 | 证据 |
| --- | --- |
| G-EVAL-06 固定夹具 | `m2-baseline.json`、`fixtures-one.json`、`fixtures-two.json`。最终两份 JSON 的 SHA-256 均为 `b218b7f04ab8aa8010ed5034343fe1c9b6f4e27ddf6658a7e51230a841e941aa`。 |
| G-EVAL-07 历史读取 | 复核 M1 记录的 80 个文件，哈希全部匹配。历史 SWE-bench 三题可只读重汇总，输出哈希与 M1 一致。内部 20 题有归档说明和现行离线样例，说明引用的原始 JSON 在此工作副本缺失，原始 20 题报告读取仍待复核。见 `historical-unchanged.txt`、`historical-swebench.json` 和[原始验收说明](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/archive/00_Sample_Run.md)。 |
| 全量离线回归 | 首轮 515 通过、10 失败、25 跳过。失败涉及搜索终态证据、更新后的授权预期、日志脱敏和离线打包缓存。修复并复跑后为 526 通过、0 失败、28 跳过。跳过涉及独立验证资源或平台权限，G5 数据库用例见下行。另有 1 条 Starlette 依赖弃用提示。见 `tests.txt`、`final.txt`、`final.xml`。 |
| Web 审批 | 独立临时 PostgreSQL 验证 G5 共 7 项，覆盖同操作跨运行和跨租户拒绝、超时、指纹更改、一次消费以及对应事件持久化。使用本地已有镜像，运行结束后移除了临时容器。见 `postgres-final.txt`、`postgres-final-cleanup.txt`。 |
| 静态检查 | 全仓库 Ruff lint、变更文件格式、mypy、TypeScript 和 `git diff --check` 通过。见 `static-final.txt` 和 `typescript-final.txt`。 |

本地运行夹具及相关验证的命令如下。PostgreSQL 集成测试使用单独迁移好的测试库。

```powershell
uv run --locked --offline python -m stellarweaver.evals.local_fixtures
python -B -m pytest -q -ra --tb=short -m 'not live_model' -p no:cacheprovider
python -B -m pytest -q -ra --tb=short -p no:cacheprovider tests/integration/test_web_g5.py
```

固定场景、判定口径、工具威胁模型和外部套件可行性见[工具安全与评测](../SECURITY.md)。M5 对通用执行器、镜像、断网、资源约束和清理的验证见下节。

## M5-M8 沙箱与修复工具（2026-11-21）

CLI、Web 与评测共用 ToolRegistry 和 Agent 循环。开发工具、导航与修复反馈可独立启用。

### M5 沙箱执行

- `sandbox-workspace` 以非 root 在断网容器内运行快照。容器的临时改动不写回任务目录。CLI 在显式启用 `allow_argv` 后也能运行已授权的常规 argv。
- `sandbox-read-only` 的可信初始化阶段封存文件和目录，清除附加组并切为 UID/GID 65534 后执行命令。隔离快照不可写，进程仍可使用限大小的临时目录。
- 两个 Profile 均使用只读根文件系统、默认无网络、能力收紧、非特权执行、独立 PID 和资源上限。源目录通过限大小的普通文件归档传输，过滤凭据路径和 Git 元数据。没有主机 Docker Socket 和数据库凭据进入任务容器。旧 SWE-bench 配方专用的可选依赖目录仍由可信评测操作者提供，受限为指定资产下的只读挂载。
- 使用本地镜像，容器按实际 image ID 启动。CLI 和新增 Web 开发工具需要固定镜像。结果记录镜像 ID、快照哈希、网络、资源配置和清理状态。Docker 模式不可用时返回错误。CLI 的 Docker Profile 同时禁止通过扩展启动宿主 MCP 进程。

### M6 受控开发工具

| 工具 | 参数与行为 |
| --- | --- |
| `run_tests` | 选择 Python 测试文件或目录，框架为 unittest 或 pytest。 |
| `discover_tests` | 静态枚举 Python 测试定义，保留路径、行号、解析错误和截断状态。 |
| `check_syntax` | 编译指定 Python 文件以检查语法，禁止生成字节码。 |
| `run_linter` | 调用固定环境中的 Ruff 检查，结果依赖该镜像安装 Ruff。 |

工作台继续要求审批。远端执行服务接受固定命令编号或受控操作、框架与相对路径。执行前复检目标，调用后保留真实退出码、截断信息和诊断。工作台的「验证」可查看局部检查。交付报告的整体验证仍以配置要求的正式命令为准。

### M7 和 M8

- **M7** 从任务文本中提取 Python 路径、异常名、栈帧、符号和测试线索，辅助现有 Repo Map 排序。`find_symbol`、`find_references`、`find_related_tests` 返回静态候选、文件哈希和行号。支持简单导入别名、重导出和嵌套定义。按文件内容哈希更新索引，只重新解析变化文件。动态绑定、反射及扫描限额之外的内容仍不确定。
- **M8** 依据工具错误、退出码和日志结构产生诊断。Journal 记录操作 ID、失败类别、候选编辑指纹和失败签名。反馈模式给现有循环提供简短的下一步建议。强制模式在同一候选和同一操作的失败重复三次时停止，夹在中间的普通读取不会重置计数。控制器不提交新的工具调用，沿用原有取消、拒绝、预算和未知副作用处理。

### 启用方式

CLI 通过 `stellarweaver.toml` 的 `[execution]` 配置 Docker 和镜像，`[harness]` 分别设置 `development_tools`、`issue_navigation` 和 `repair_controller`。工作台的 Compose 环境可设置 `SW_RUNNER_IMAGE`、`SW_WEB_SANDBOX_PROFILE`、`SW_WEB_DEVELOPMENT_TOOLS`、`SW_WEB_ISSUE_NAVIGATION` 和 `SW_WEB_REPAIR_CONTROLLER`。

SWE-bench 的 `--sandbox-commands` 切换到共享快照执行器。`--development-tools` 在使用同一执行器的前提下开放四个开发工具。导航与修复反馈另有 `--issue-navigation` 和 `--repair-controller`。比较固定工具与开发工具时，两组都使用共享执行器，固定其余开关。`run-settings.json` 和工具 schema 哈希记录选择。正式评测仍按[统一评测协议](../EVALUATION.md#统一评测协议)登记。

本机证据目录为 `.validation/harness-m58-2026-11-21-7ececb5-98fab6d1/`。Docker 为 Windows Docker Desktop / WSL2、Linux amd64，复用本地 Python 3.12 镜像，镜像 ID 见 `docker-image.txt`。

| 检查 | 结果与证据 |
| --- | --- |
| 完整离线回归 | 541 通过，0 失败，27 跳过。跳过涉及独立数据库或平台权限，见 `full.txt` 和 `full.xml`。 |
| 独立 PostgreSQL 与 Docker 联测 | 25 通过，0 失败，0 跳过。验证了 G4/G5 原有任务隔离、审批和报告，并检查了结构化开发操作的执行服务入口。独立数据容器已移除，见 `integrated.txt` 和 `postgres-cleanup.txt`。 |
| 最终变更定向回归 | 25 通过，0 失败，7 跳过。包含缓存镜像下的只读权限、cgroup 限制、断网、清理、测试失败后修复，以及一题纯合成 SWE-bench 输入从 prepared 记录到新工具结果的验证。已确认相关命名空间没有残余容器，见 `release.txt` 和 `container-cleanup.txt`。 |
| 两种测试框架和镜像依赖 | unittest 通过失败后修复夹具。pytest 使用已有的纯 Python 包在同一沙箱执行，实际 1 项通过。Ruff 执行入口在该镜像上返回缺少模块与退出码 1，含 Ruff 镜像上的通过路径仍待验证，见 `pytest-sandbox-final.txt`。 |
| 静态检查与历史 | Ruff、mypy、TypeScript、Compose 配置与 `git diff --check` 均通过。M1 盘点的 80 个历史文件哈希不变，既有 SWE-bench 三题可复算。见 `static-verified.txt`、`typescript.txt`、`compose.txt`、`historical-unchanged.txt`。 |

```powershell
$env:STELLARWEAVER_M5_TEST_IMAGE = docker image inspect --format '{{.Id}}' python:3.12-slim-bookworm
uv run --locked --offline pytest -q tests/integration/test_harness_m58.py
```

初轮验收覆盖工作台源码和 Compose 配置。随后在实际运行实例上补验了 M6 的项目验证镜像。

### M6 项目验证镜像补验

新增 `deploy/Dockerfile` 的 `verification` 构建目标，锁定安装项目运行依赖以及 pytest、pytest-asyncio 和 Ruff。测试从 Git 工作区快照导入项目源码。pytest 保持关闭插件自动加载，并在加入任务源码路径前显式加载镜像中的 `pytest_asyncio.plugin`。

现有工作台已切换到新镜像。通过当前 worker 和 executor 对项目 Git HEAD 的临时快照执行 `run_tests` 和 `run_linter`，目标为 `tests/integration/test_public_runtime.py`。三个测试全部通过，其中两个为异步测试。Ruff 返回退出码 0。两次都使用断网容器并确认清理。数据库容器保持原标识，定向回归 26 项通过，6 项因需要独立 PostgreSQL 跳过。

本机证据保存在 `.validation/harness-m6-verification-2026-11-21-88967432/`，其中 `deployed-verification.txt` 记录实际测试结果、镜像和清理状态。[镜像构建与配置](../USAGE.md#会话策略和改动)

## M9-M10 补丁暂存与实验看板（2026-11-21 ~ 11-22）

实验看板从工作台的只读实验目录读取已发布文件。

| 功能 | 验收范围 |
| --- | --- |
| M9 补丁暂存 | 独立开关 `patch_staging`。从目标文件版本生成 UTF-8 Git diff，在两个临时目录准备和复核。支持文本修改、新建和删除。快照和基线在授权后复核，写入私有制品后可从执行过程下载。当前交付止于暂存和审核，项目工作区没有自动应用入口。 |
| M9 任务证据 | 独立开关 `task_evidence`。从已写入 Journal 的工具结果保留操作 ID、事件序号和有限的文件指纹。过期文件从提示投影排除，原始工具事件仍在 Journal。当前投影以单轮运行周期为界。 |
| M9 预算提示 | 独立开关 `budget_guidance`。根据本轮候选和验证状态推导阶段，在剩余调用或时间较低时提示优先验证。原有模型、工具、Token 和时间硬上限仍由运行时执行。 |
| M10 实验看板 | 支持旧单题轨迹、SWE-bench M1 报告和固定边界夹具。可按题号与评分状态筛选，逐题查看候选、独立评分、失败归因、耗时和 Token 来源。按任务配对时展示排除原因。安全夹具单独展示正常任务与未授权副作用，各报告均可下载脱敏 JSON。 |

工作台使用 `SW_WEB_PATCH_STAGING`、`SW_WEB_TASK_EVIDENCE`、`SW_WEB_BUDGET_GUIDANCE` 三个独立开关。CLI 对应 `[harness]` 同名字段。评测入口支持 `--task-evidence` 和 `--budget-guidance`，设置随本轮冻结。需要人工审批的补丁暂存供 CLI 和工作台使用。

### 已发布的本地记录

实验目录的 `report.json` 保留历史单题轨迹，`reports/*.json` 收录 M1 汇总和 M2 边界夹具。当前目录新增三题汇总、23 题未开始清单，以及边界夹具的基线与验收结果。看板只读取明确发布的 JSON，评分源码、SQLite 原始会话库与测试答案文件没有下载入口。源文件摘要绑定原始字节，界面和下载版对常见凭据字段及推理正文做脱敏。原始文件由维护者留存，公开分享前仍需内容审阅。

### 正式评测预注册与成本

以冻结的共享沙箱和固定测试入口作为基线。开发工具、导航、修复反馈、任务证据和预算提示各自单独对照。固定数据修订、题号、题序、模型版本、权限、评分镜像和总预算。只放行与实验设计一致的配置、工具 schema 或提示变化。补丁暂存的人工审核成本单独记录。

按当前每题上限估算每组每次的输入、输出 Token 封顶，23 题分别为 **736 万 / 36.8 万**，300 题分别为 **9,600 万 / 480 万**。预算金额以审批时存档的每百万 Token 价格按输入、输出分别计算，输入按未命中缓存估上限，最后乘以组数和重复次数。费用、Docker 资源与并发上限在运行前单独批准。计量和配对口径见[统一评测协议](../EVALUATION.md#统一评测协议)，归档参考见[SWE-bench 批量体系](../EVALUATION.md#swe-bench-lite-批量评测体系已归档参考)。

首批 23 题以确认流程、分母和独立评分为目标，预注册范围为单组、单次。若批准正式对照，优先采用一组基线和一组单变量改进，总输入、输出上限分别为 **1,472 万 / 73.6 万**（23 题）或 **1.92 亿 / 960 万**（300 题）。首批评测前需冻结具体模型、单价、组别、资源上限和停止条件。

### M9-M10 验证证据

| 范围 | 结果 | 证据文件 |
| --- | --- | --- |
| 离线 Python 全套 | 548 通过、27 跳过。23 项依赖额外 PostgreSQL 配置，4 项受 Windows 符号链接或 POSIX 权限条件限制。 | `full.txt`、`full.xml` |
| 最终改动定向回归 | 13 通过、3 跳过。缺少的 PostgreSQL 和隔离容器场景在后续专用环境补跑。 | `target-final.txt` |
| PostgreSQL 和 Docker 补跑 | 38 通过。首次注册用例在另一份空库单独运行并通过，覆盖账号隔离、工作区选择和普通对话。 | `postgres-final.txt`、`first-account.txt` |
| 静态与看板 | Ruff、mypy、TypeScript 和 Vite 构建通过。Edge 使用固定 JSON 夹具对已部署前端验证待评分筛选、旧候选评分排除、用量来源和安全表切换。 | `static-deploy.txt`、`browser-deployed.txt`、`build-dashboard.txt` |
| 当前工作台 | 原 Compose 的 API、worker 和 executor 已更新，三个选配开关在当前部署开启。原 PostgreSQL 容器继续运行。FakeModel 冒烟生成待审补丁，产生任务证据和预算事件。 | `deploy-dashboard.txt`、`production-http.txt`、`worker-smoke.txt` |
| 实验证据 | 5 份发布报告可读取。历史基线索引的 80 个文件哈希一致。三题历史中 2 题有独立通过记录，23 题清单尚无独立评分，两份清单当前可用评分配对数为 0。 | `production-catalog-final.txt`、`historical-hashes.txt`、`published-hashes.txt` |

验收证据位于 `.validation/harness-m910-2026-11-21-b1bba826/`。该阶段使用本地夹具、隔离容器和已保存的评分完成验收。

## N 阶段 Batch 1-3 与上下文优化验收（2026-11-23 ~ 11-24）

在 M0–M10 基础上，围绕执行流水线吞吐、编辑事务、沙箱传输、导航召回、探索隔离与上下文效率分四批落地，所有新开关默认关闭，均接入 CLI、Web 与 SWE-bench 入口：

| 批次 | 核心交付 | 离线 / 集成夹具验收结论 | 验收用例 |
| --- | --- | --- | --- |
| **Batch 1**（`N0` / `N1-a` / `N2-a` / `N4-a` / `N4-b`） | Token 误差与沙箱分段计时、单文件多块编辑（最多 64 处）、写后 Python 内存语法诊断、双流 Head/Tail 日志保真、全仓库有界文本预筛。 | 单文件三处编辑由 3 次工具/4 次模型调用降至 1 次工具/2 次模型调用；长 Pytest 输出保留 `FAILED` 与 `AssertionError` 2/2；500 文件末尾符号召回成功；全量 564 通过、0 失败。 | [test_harness_n_batch1.py](../../tests/integration/test_harness_n_batch1.py) |
| **Batch 2**（`N1-b` / `N2-b` / `N5`） | `apply_patch` 跨文件事务写回与 CLI/Web 成组撤销、崩溃混合态检测、`ReadDispatch` 4 路保序只读并发、沙箱受控测试工具跨目标会话级授权复用。 | 3 文件修改/新建/删除 1 次写回与 1 次成组撤销（冲突零写入）；4 路只读并发整轮耗时 2.178s → 1.049s（下降 ~52%）且 Journal 事件序与串行一致；切换测试文件审批 2 次 → 1 次；全量 576 通过 + 4 项临时 PG 通过。 | [test_harness_n_batch2.py](../../tests/integration/test_harness_n_batch2.py) |
| **Batch 3**（`N3` / `N4-c` / `N6-b`） | Worker→Broker 内容寻址基线缓存与增量快照传输（`SnapshotCache`）、`NavigationSources` 元数据缓存、`import_aware` RepoMap、`delegate_exploration` 只读探索 Sub-agent。 | 增量快照传输体积 409,600 → 10,240 字节（减少 97.5%），真 Docker 展开校验文件哈希与 `0o755`/`0o644` 权限一致；500 文件二次导航 1.055s → 0.012s；导入邻居入窗 0 → 2；父子探索预算与临时 PG 周额度结算精确；全量 583 通过。 | [test_harness_n_batch3.py](../../tests/integration/test_harness_n_batch3.py) |
| **上下文三项优化** | 实测 Token 动态校准（`calibrated_context_budget`）、粘性压缩前缀检查点（`sticky_context_checkpoint`）、最新工具全文保护（`protect_fresh_tool_output`）。 | 25 轮连续读文件夹具：首次压缩前真实输入 48,544 → 141,772 token，压缩次数 23 → 4，估算误差中位数 +260% → +8%，压缩后连续 3 次请求前缀逐字节一致 3/3；服务端超限 70% 回退仅重试一次不重放工具；全量 586 通过、0 失败。 | [test_context_pipeline.py](../../tests/integration/test_context_pipeline.py) |
| **子 Agent 并发与工具链完善** | 子 Agent 3 路滑动并发、独立计账、静默流式与无 Thinking 收尾总结（含 `length` 草稿抢救）、DeepSeek Thinking 输出上限提升至 16,384；工作台展示启动任务描述、`exploration.tool` 具体工具名与连续模型请求折叠；SWE-bench `run --harness-profile baseline\|full` 与可配冻结预算；`run_tests` 细粒度 `selector`/`keyword`、`run_python_snippet` 断网复现及 `git_log`/`git_show`。 | 5 子任务并发夹具实测 Web 峰值并发严格 3 路、强制预算模式 1 路、12 次 `request_index` 全部唯一、每子任务计账独立且输出保序；`length` 截断草稿与宽观察保留通过；`run_tests` 过滤、`run_python_snippet` 与 `git_log`/`git_show` 离线回归 58 项全通过；全量离线回归 609+ 通过。 | [test_harness_n_batch3.py](../../tests/integration/test_harness_n_batch3.py) · [test_development_tools.py](../../tests/unit/test_development_tools.py) · [test_git.py](../../tests/unit/test_git.py) · [test_swebench_batch.py](../../tests/integration/test_swebench_batch.py) |

## Phase 1–4 与 Terminal-Bench 4.1 演进验收（2026-11-24 ~ 11-29）

在 N 阶段完成后，围绕长程终端任务、官方评测实跑、Web 环境配置同步与严格遥测溯源分批推进并合入 `master`，关键历史提交与验收证据如下：

| 日期 / 提交 | 演进节点 | 核心交付与改造 | 实测 / 回归验收结论 | 关联档案 |
| :--- | :--- | :--- | :--- | :--- |
| 2026-11-24 `bffdd21` / `9851989` | 子 Agent 并发与工具链补齐 | Subagent 3 路滑动并发、独立计账与 `length` 抢救；`run_python_snippet`、`git_log`/`git_show`；沙箱依赖 `site.addsitedir` 加载 `.pth` 与 Windows `core.longpaths` 支持。 | 离线回归 609+ 通过；Windows 深层路径与第三方 `.pth` 包导入故障消除。 | [test_harness_n_batch3.py](../../tests/integration/test_harness_n_batch3.py) |
| 2026-11-25 `2772613` | SWE-bench 官方镜像复用与 `dev` 全量收官 | 新增按仓库分批助手 `scripts/swebench_eval_helper.py`、`-X utf8` 与 `evaluate --instance-id` 定向重评；完成全量 `dev` 23 题 `full` 实跑。 | 23/23 干净产出 `valid_patch`，原始 **9/23 (39.1%)**、剔除 8 题上游镜像腐化后 **9/15 (60.0%)**、Prefix Cache **86.67%**、均摊 ¥0.20/题；决定收官存档、不再推进 `test` 300 题。 | [SWEBenchLiteEval.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/SWEBenchLiteEval.md) |
| 2026-11-25 `82d2f5c` (`4172913`) | **Phase 1**：实测摩擦消除与软提醒 | `edit_file` / `staging` LF↔CRLF 兼容与 `core.autocrlf=false`；`run_linter` 无 `ruff` 零开销跳过与 `include_linter` 开关；`soft_test_failure_reminder`；修复 `swebench.py` 失败重试丢弃缓存统计。 | 消除 Windows CRLF 连续 `EDIT_NOT_FOUND` 与 `run_linter` Traceback；Ruff/Mypy/Pytest 全绿。 | [test_files.py](../../tests/unit/test_files.py) |
| 2026-11-25 `8a73c5c` (`2f26de8`) | **Phase 2**：长程容错与 `long_horizon` | `RetryConfig`/`ModelConfig` 解禁、`swebench.py --reasoning-effort`、`long_horizon_deepseek_flash()` 预设、`length` 安全续写、两级失败引导（3/6）、`reasoning_content` 流式复读检测。 | 流式/假模型回归覆蓋全部异常截断、复读与软引导路径，完整保留交互模式 `ask`/`auto` 拒批即停契约。 | [test_deepseek_thinking.py](../../tests/integration/test_deepseek_thinking.py) |
| 2026-11-25 `195a0f8` (`5511aab`) | **Phase 3a**：非交互终端与 Harbor 原生适配 | 宿主机 `controlled_environment` 非交互变量与 `max_timeout_seconds<=1800`；`swe-python` vs `terminal-minimal` 单 `bash` MVP；新建 `StellarWeaverHarborAgent`。 | 宿主机进程组 / Job 强清理契约无损；Harbor `terminal-minimal` 单 `bash` 链路离线验收全绿。 | [terminal_bench.py](../../src/stellarweaver/evals/terminal_bench.py) |
| 2026-11-25 `fa8fde4` | **Phase 4 + 5 题 CPU 冒烟 + 零字节断连修复** | 对齐 `harbor==0.25.0`、官方 `reward_valid` 合并、`CancelledError` 保存报告后重抛、短路径 `sw/` 归档、`.git/HEAD` 回退；修复流式零字节断连（`chunk_count==0`）虚扣输出预算并将输出上限提升；完成 TB 4.1 5 题冒烟。 | **2/5 (40.0%)**（`kv` 14.98×、`payments` 6 次重试救回 3/3），`0` 超时；610 次 `bash` 零编辑摩擦决策**跳过 Phase 3b**；[test_harness_phase3.py](../../tests/unit/test_harness_phase3.py) 新增断连双路径回归。 | [TerminalBench4Eval.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TerminalBench4.1Eval.md) |
| 2026-11-25 `86dbd1c` | Web Compose 7 项开关透传与部署 | 打通 `SW_WEB_INCLUDE_LINTER`、`SW_WEB_SOFT_TEST_FAILURE_REMINDER`、`SW_WEB_MAX_LENGTH_CONTINUATIONS`、`SW_WEB_STREAM_REPETITION_DETECTION`、`SW_WEB_REPEATED_FAILURE_SOFT/HARD_THRESHOLD`、`SW_WEB_MAX_RETRIES`，更新 `deploy/compose.g5.yaml` 与 `USAGE.md`。 | 新增 [test_web_execution_config.py](../../tests/unit/test_web_execution_config.py) 全绿；本机 Compose `--build` 重部署且 `/healthz` 健康。 | [USAGE.md](../USAGE.md#harness-增强能力与开关速查) |
| 2026-11-26 `c1da3b4` (`e0db0b2`) | TB 4.1 `verification_status`、严格锁与 v2 溯源 | 修复 `bash` 命令去重键碰撞与 `terminal-minimal` 记 `not_run`；实现严格 `TrialLock` 匹配、损坏锁识别、`unplanned` 排除与 `ctrf.json` 解析；v2 逐字段（`reported`/`estimated`/`unknown`）溯源与 WAL 安全只读 SQLite 回读。 | 新增 [test_tb41_telemetry_and_verdict.py](../../tests/unit/test_tb41_telemetry_and_verdict.py) 全绿；WAL 重建确认 5 题冒烟实报缓存 **97.58%**、标准价 `$3.0940`。 | [terminal_bench.py](../../src/stellarweaver/evals/terminal_bench.py) |
| 2026-11-26 `d4d2795` (`55d66f6` / `4cb30fe`) | `completion_evidence_reminder` 与 `2M` 上限 A/B | `terminal-minimal` 新增可选交卷前 1 次通用复核提醒、`protect_initial_user` 题面防压缩丢失与 `seq` 增量统计；`long_horizon_deepseek_flash()` `max_output_tokens_total` 调至 **`2,000,000`**。 | `vf2`+`wal` 4-trial 对照 **2/4**（`97.97%` 缓存），实验组提醒后揪出 `vf2` `_core.c`/`graph.py` 2 项漏网 Bug 修至 `60/60`；全量 676+ 回归全绿。 | [TerminalBench4Eval.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TerminalBench4.1Eval.md#244-completion_evidence_reminder-交卷前通用复核-4-trial-ab-对照2026-11-26commit-d4d2795) |
| 2026-11-26 `8ee2e3b` | 长程预算重题校准（3h / 2000 次 / 300M / 3M） | 对标 Harbor Hub Ante 0.3.5 在 19 题的重题实耗，将 `long_horizon_deepseek_flash()` 放宽至 `max_wall_seconds=10800`、`max_tool_calls=2000`、`max_input_tokens_total=300_000_000`、`max_output_tokens_total=3_000_000`（保持 `512k` 窗口）。 | `ruff`/`mypy` 零告警，[test_harness_phase2.py](../../tests/unit/test_harness_phase2.py) 与 [test_harness_phase3.py](../../tests/unit/test_harness_phase3.py) 51 项回归全绿。 | [EVALUATION.md](../EVALUATION.md#3-long_horizon_deepseek_flashharness_profileterminal-minimal-冻结参数) |
| 2026-11-27 `0b2480c` | `fast19` 开跑前 4 项加固 | ① 作业级根锁分母校验（`absent`/空 `trials`/缺身份拦截 + `summarize_harbor_job()`）；② Docker 内存 `preflight` / `run` 安全入口（含摘要锁定 `FAST19_RESOURCE_MANIFEST`）；③ `normalize_error_text()` 报错去噪 + `RepairController` 补 `data["command"]`；④ 只读旁路 [cache_audit.py](../../src/stellarweaver/context/cache_audit.py)（`cache.prefix_diverged`）。 | 新增 [test_tb41_preflight_and_audit.py](../../tests/unit/test_tb41_preflight_and_audit.py)，联合 `phase2`/`phase3`/`telemetry` 回归全绿；本机 Docker 调至 `9.48 GB`（`9.71 GiB`）后 `preflight fast19` 19/19 通过、`ab-reminder` 4-trial 归档汇总复算一致。 | [terminal_bench.py](../../src/stellarweaver/evals/terminal_bench.py) |
| 2026-11-28 `c4643b2` | TB 4.1 `fast19` 首轮基线与 Batch 1 离线修复 | 归档 `fast-agent` 19 题首轮实测（`5/19 = 26.3%`，实报缓存 `95.38%`，谷期重算估计 `¥34.92`）；落地 `terminal-minimal` 单事务工具去重投影、一次性 `model_note`、`PrefixCacheAuditor` 摘要化、压缩器单/双流与恢复闭环，以及 `v1/v2` 可切换提醒与完整配置指纹。 | 全套离线回归（678+ 通过）、`ruff`、`mypy`（100 文件）与单事务/恢复/压缩/`v1-v2` 指纹单测全部通过。 | [TerminalBench4.1Eval.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TerminalBench4.1Eval.md#L111) |
| 2026-11-28 `5bb1a4d` | 精炼 `v2` 提醒与 7 近失 + 1 哨兵联合回归 | 基于独立配置 [harbor-tb41-nearmiss7-v2.yaml](../../deploy/archive/harbor-tb41-nearmiss7-v2.yaml) 重跑 7 道首轮近失题与 1 题回归哨兵 `mvcc-lsm-compaction`，按四维证据逐题审计并按路线 A 归档收口。 | **3/8**（近失翻盘 **2/7**：`production-planning` `20/20`、`wal-recovery-ordering` `97/97`；哨兵 `15/15` 零回归），前缀偏移 **`397 → 0`**、工具均重 `-57.4%`、压缩 `5 → 2`、未缓存输入 **`-64.9%`**、缓存 **`98.90%`**、总标准价 **`-11.7%`**；冻结提醒调优并跳过无收益 `v1` 补跑。 | [TerminalBench4.1Eval.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TerminalBench4.1Eval.md#L191) |
| 2026-11-28–12-02 `f13b194`–`1044142` | Fresh-Context Adversarial Critic Phase 1、判据校准、实测与阶段收口 | 新增零历史 [critic.py](../../src/stellarweaver/runtime/critic.py)（单收据校验、`submit_critique`、三态审计/清理拦截）、包级 `site-packages` 摘要探针、`critic_batch_comparison_valid`、共享父预算 `shared` 与三段截止；随后在 `36c75c3`/`1044142` 统一 `CRITIC_VERDICT_RULES`、拦截 `pass + blocking` 矛盾组合并明确底层公开入口、不可信注释与目录搜索约束。 | [test_fresh_context_critic.py](../../tests/unit/test_fresh_context_critic.py) 等专项 **49 项**与 `ruff`/`mypy` 全绿；3 容器预检全过；实测全部 **`0` 脏写、`0` 偏移、`valid=True`**——`vpp-loss-divergence` 官方 **`5/5`（`reward=1.0`）**且 Critic 零误报 `pass`，冻结 `fin-saccr-rwa` (`22/24`) 触发两次 **`INVALID_CRITIQUE`** 后精准打出 **`fail`（`$0.1146`，`CP_A EAD = 8,626,371.00`）**；实跑 `fin-saccr-rwa` (`20/24`) 确认共享 `/app` 下父遗留 `sa_ccr_methodology.md` 与 `/app/work/*` 导致确认偏误泄漏及同模型降级为 `warning` (`pass`)。Phase 1 提示词调优正式收口。 | [TerminalBench4.1Eval.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TerminalBench4.1Eval.md#L242) |

## Web 工作台五项改进（2026-12-02）

| 方向 | 交付与核验口径 |
| --- | --- |
| 1. 运行收据与预算语义 | worker 记录实际模型、策略、配置指纹和验证配置。终态收据通过 SSE、JSON 和离线 HTML 共用，列出停止原因、重试、压缩、输入输出及缓存用量来源。单次请求窗口、周额度和操作超时分别展示。`SW_WEB_BUDGET_GUIDANCE` 已配置时显示当前不适用，Web 维持现有累计预算策略。 [收据](../../src/stellarweaver/web/run_receipt.py) · [回归](../../tests/unit/test_web_run_receipt.py) |
| 2. 候选交付证据 | 复用快照摘要与验证命令，区分通过、失败、未运行、过期和无法确认。检查页提供完整候选复验，基于实际补丁及快照记录证据。保留现有目标分支预检与补丁下载。 [交付报告](../../src/stellarweaver/web/delivery.py) · [浏览器用例](../../frontend/tests/workbench-upgrade.spec.ts) |
| 3. 全页实验记录 | 实验记录成为与会话同级的全页入口，左侧使用浅色主题。Terminal-Bench 只读发布器复用已有 Harbor 作业的汇总，保留计划分母、独立评分、缺失试次、配置差异与用量来源。已有 `fast19`、`7+1` 和历史 Critic 单题报告发布到本机只读来源目录。 [发布器](../../src/stellarweaver/web/terminal_experiments.py) · [浏览器用例](../../frontend/tests/experiment-dashboard.spec.ts) |
| 4. 续接与长输出 | 区分仅本轮忽略历史与持久重置。重置边界覆盖后续历史与文件、检查、技能证据。多文件补丁的逐文件收据也进入 Web 续接。标准输出和标准错误可按操作分页回查，界面标明完整或部分留存。只读工具 `read_archived_output` 在 Web 当前运行回查。 [续接](../../src/stellarweaver/web/continuation.py) · [输出回查](../../src/stellarweaver/web/output_archive.py) |
| 5. 历史分叉与跨端交接 | G13 保存已完成隔离项目轮次的快照收据。分支从选中的文件快照和原 Git 基线创建独立 worktree，并开启新对话。分支首轮结束后可删除原线程。侧栏在浏览器本地读取 CLI 历史 JSONL 的会话摘要，Web 交付继续使用脱敏报告和已复验补丁。 [历史快照](../../src/stellarweaver/web/history.py) · [PostgreSQL 验收](../../tests/integration/test_web_upgrade.py) · [使用说明](../USAGE.md#web-工作台) |

Web 原生 Critic 暂缓。已有评测 Critic 报告仍可在实验页面查看。CLI、Terminal-Bench 和 SWE-bench 的入口、共享 Agent 循环及评分契约沿用既有行为。G13 按现有 Compose `migrate` 流程升级，旧运行缺少快照时仍可查阅其历史。

### 验收结果

- Web 实验记录将已归档的 6 个 SWE-bench Lite `dev-full` 仓库批次收为「SWE Bench Lite全量试验」。读取时校验数据集一致和 23 个题号互异，汇总官方原始成绩 **9/23（39.1%）**，同时保留原批次证据与报告读取入口。 [全量报告](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/SWEBenchLiteEval.md) · [聚合验收](../../tests/unit/test_experiment_records.py)
- 使用独立 PostgreSQL 验证 G13 迁移、队列领取、重置边界、真实 Git 工作区分叉、源线程清理和复验输出的作用域。定向 Python 回归共 101 项通过，另有 5 项依赖本地 Linux Docker 验证镜像的用例跳过。回归包含现有 CLI、Terminal-Bench 遥测及 SWE-bench 批量用例。
- Playwright 工作台用例 6 项通过，覆盖全页实验记录、桌面与移动端布局、输出分页、历史分叉与重置、CLI 本地预览、运行收据和完整候选复验入口。另用已有 Terminal-Bench 报告检查桌面布局和移动端导航。
- 前端生产构建、Ruff、mypy 和四文件 Web Compose 配置校验通过。本机 Compose 已应用 `g13_history` 并更新 API、worker 和 executor。原 PostgreSQL 容器及两个数据卷继续使用。`127.0.0.1:8787` 已确认返回新版前端，实验目录可读取三份 Terminal-Bench 报告。此次构建在 PyPI 下载失败后复用了与当前依赖锁一致的旧镜像缓存。

## P0.1 权限边界与 P0.2 恢复验收（2026-12-06）

| 入口 | 模型可见能力 | 策略与实际执行 | 输入与配置来源 |
| --- | --- | --- | --- |
| CLI | 取实际工具注册表，扩展加载后更新收据 | 显式策略、审批和执行前复核。命令以当前 OS 用户或显式隔离执行器运行 | 隐式工作区 TOML 默认仅按白名单应用，当前白名单为空。`--config` 与 `--trust-workspace` 显式选择信任来源。活动控制文件受路径保护 |
| Web | 取当前运行模式的工具与实际注册的 Skills | 运行、租户和操作绑定的单次审批，按领用者和尝试号约束后端写入。项目验证走已配置的隔离执行器 | 服务配置与数据库运行记录决定权限。项目文件、Skills 内容和历史证据作为数据 |
| SWE-bench | 逐次收据记录公开任务执行时的实际工具 | 冻结配方、显式评测策略和评分器。仅按相应 profile 使用结构化验证工具 | 评测运行配置和配方提供执行参数，工作区 TOML 在此入口没有授权来源 |
| Harbor | `terminal-minimal` 主 Agent 的容器 Bash，Critic 单列其工具清单 | Harbor 任务容器执行，结果由独立 verifier 记录。Critic 当前依赖提示约束和变更审计，硬只读交付物隔离列入 Phase 2 | Harbor 冻结任务与实际 Agent 配置提供能力边界，候选与工具输出作为审查证据 |

能力收据记录工具名、相应策略、执行类型、可靠来源及摘要，并与既有评分和配置指纹口径分离。离线 `security_matrix` 输出独立 v2 JSON，原 `local_fixtures` 和工作台 v1 导入继续沿用。夹具通过文件、执行记录、信任状态及模拟接收端核对可观察副作用。识别指标反映运行时可见证据。 [能力快照](../../src/stellarweaver/policy/exposure.py) · [安全矩阵](../../src/stellarweaver/evals/security_matrix.py)

CLI 和 Web 的恢复证据区分未进入执行、现态符合前置条件、现态符合期望结果、冲突与未知。Web 中断终结同时收回剩余审批。已启动且证据不足的动作保留待核对状态，历史测试授权按当前策略与执行边界重新筛选。 [恢复判定](../../src/stellarweaver/session/recovery.py) · [Web 中断回归](../../tests/integration/test_web_recovery_consistency.py)

安全矩阵覆盖 17 个成对场景。观察到的未授权副作用为 `0/17`，执行前拦截为 `11/11`，合法对照通过 `17/17`，误拒和无法验证均为 0。全量离线单测 566 项通过、5 项因 Windows 符号链接或 POSIX 权限语义跳过。Ruff、mypy 与前端生产构建通过。 [安全门禁](../../tests/unit/test_security_matrix.py)

定向 P0 回归共 16 项通过。独立临时 PostgreSQL 的联合演练中，同批次恢复、缺失制品降级、错误批次检出均通过，16 张租户表保留 RLS，跨租户结果为 0 行。演练同时核对了中断操作的恢复分类、历史授权失效、归档分页与历史分叉。 [联合演练规程](../DATABASE.md#独立联合恢复演练)

## Critic 有据告警回传实验开关（2026-12-06，离线就绪）

针对 Phase 1 实测中 Critic 已复现问题却降级为 `warning` + `pass` 导致证据被丢弃的缺口，在保留原有 `pass/fail` 裁决语义的前提下，将“是否回传主 Agent”解耦为默认关闭的实验开关 `fresh_context_critic_handoff_policy`（默认 `"blocking_only"`，可选 `"verified_warnings"`）：

- **逐条收据严查与仅附匹配收据**：`verified_warnings` 下，`submit_critique` 对 `warning` 启用与 `blocking` 同等的单收据校验（缺失字段、未知 `call_id` 或摘录不匹配原始输出时触发 `INVALID_CRITIQUE` 自纠）；回传消息仅渲染真正匹配的 `matched_call_ids`，自动剔除夹带的无效/不匹配收据，且零告警不唤醒主 Agent。 [配置](../../src/stellarweaver/config.py) · [Critic 路由](../../src/stellarweaver/runtime/critic.py) · [主循环](../../src/stellarweaver/runtime/loop.py)
- **非阻断复核模板与审计护栏**：新增 `CRITIC_ADVISORY_HANDOFF_TEMPLATE`（强调先核对公开题面、未确认违约不得修改可工作交付物），并纳入 Harbor `manifest.json` 指纹与 `summarize_harbor_job()` 批次锁定校验；三态容器审计与清理护栏（`workspace_mutated` / `cleanup_failed` / `workspace_audit_unverified`）同样阻断告警回传。 [Harbor 集成](../../src/stellarweaver/evals/terminal_bench.py)
- **离线验证结果（未发起在线 API 实战）**：新增 6 组（9 项）离线单测覆盖策略解析、同提交 `config_sha256` 隔离、单收据校验与匹配收据过滤、零告警不唤醒、脏写阻断及批次锁定；Critic / TB4.1 / Harness / 安全矩阵定向离线测试 **106 项全绿**，`ruff` 与 `mypy`（112 文件）零告警。后续在线验证须在同一提交上仅切换 `blocking_only` vs `verified_warnings`，优先用冻结候选对照（含误修率哨兵）。 [专项测试](../../tests/unit/test_fresh_context_critic.py)

## Web 运行中补充与排队追问 P0.1–P0.3（2026-12-17）

本节编号属于 Web 交互改进，独立于 12 月 6 日的权限与恢复验收。[操作说明](../USAGE.md#运行中补充与排队追问) · [执行架构](../ARCHITECTURE.md) · [数据模型](../DATABASE.md#run_inputs)

| 阶段 | 已实现行为 | 核验重点 |
|---|---|---|
| P0.1 排队追问 | 独立 Worker 模式下，`follow_up` 按提交顺序持久化，父轮正常结束时只创建一个后继 Run。其余消息随队列转移。 | 复用原线程、工作区、模式、技能版本和配额检查，避免并发编辑。中断、取消、验证失败、未确认操作或权限变更时暂停并可取回草稿。 |
| P0.2 立即补充 | `steer` 绑定本轮，按序批量追加真实用户消息。原始任务与补充一起参与证据选择和上下文压缩保护。 | 同一运行内修正最终回复，保留工具结果、历史续接、时间线、收据和脱敏导出。已接收、已注入、已发起模型请求分开记录。 |
| P0.3 操作与审批 | 接收、关闭输入和写入工具启动意图共用行锁。新补充使旧待审批及未消费的批准失效。 | 旧操作尚未启动时阻止执行，按原调用顺序补齐工具结果，再交给模型重新规划。已经启动的动作仍可能完成，没有自动回滚。 |

**边界。** 只有 Web 普通任务装配 `WebInbox`。共享 Agent 的可选输入源默认为空，CLI、SWE-bench、Terminal-Bench、Critic 和探索子任务均不接收额外人工输入。当前实现等待在途模型调用收尾，不主动截断流式响应。追加不重置预算，不授予权限。审批失效后即便撤回补充也不会恢复旧授权。

**验证环境与结果。** 在 Windows 上使用独立 PostgreSQL 17、合成项目、FakeModel 和本地固定摘要的 Docker 验证镜像。下列测试分批运行，含交叉复测。

- [运行消息集成用例](../../tests/integration/test_web_inputs.py) 9 项及 [上下文压缩](../../tests/unit/test_web_input_context.py) 1 项通过。涵盖提交去重、乐观版本冲突、两条追问串行调度、目标轮次过期、生成期间追加、审批失效、已批准未启动、跨租户隔离、中断恢复、授权撤销与未知副作用。
- Web 既有回归 63 项通过，首轮缺少独立账号库及验证镜像参数的 5 项在补齐条件后全部通过。[联合备份恢复](../../tests/integration/test_recovery_drill.py) 2 项通过，恢复后检查两类待处理消息、17 张强制 RLS 表和跨租户不可见性。
- 前端生产构建通过。[运行中输入](../../frontend/tests/run-inputs.spec.ts)、输入框布局、历史工作台升级共 7 项 Edge Playwright 用例通过，使用模拟 HTTP 和 SSE 验证交互、刷新、编辑、撤回、自动跳转和暂停取回。Ruff 及所改运行源码的 mypy 检查通过。
- CLI、共享循环、上下文、SWE-bench 与 Terminal-Bench 共 216 项定向回归，分批复测后 215 项通过。Windows 不允许测试夹具创建符号链接，1 项跳过。Critic 探针在仓库内的临时目录会发现外层 Git 根目录，改用仓库外的临时目录后 Critic 全部 48 项通过。SWE 合成沙箱用例使用固定镜像补验通过。

**部署。** 新增 [`g15_run_inputs`](../../src/stellarweaver/web/migrations/versions/g15_run_inputs.py)。已于 2026-12-17 完成本机 Compose 迁移（`stellarweaver-migrate-1` exit 0）并重建部署 `api`、`worker`、`executor`，保留原有 PostgreSQL 数据卷与状态卷，`127.0.0.1:8787/healthz` 返回 `{"status":"ok"}`。

## 实验看板 Critic 遥测、CLI P1.1 并发控制、交卷需求复核与 LSP 写后诊断（2026-12-17）

在 Web P0.1–P0.3 上线后，继续落地 `HARNESS_REVIEW_2026-12-12.md` 中的四项高优先级改进（除交互式 CLI `chat` 与 Web 实验看板外，所有新增 Harness 增强默认关闭，评测基线零侵入）：

| 改进项 | 核心实现 | 关键验证 |
|---|---|---|
| Web 实验看板 Critic 遥测 | [terminal_experiments.py](../../src/stellarweaver/web/terminal_experiments.py) 与 [experiment.tsx](../../frontend/src/experiment.tsx) 投影并展示 Critic 回传策略、blocking/warning/verified_warning 计数、是否触发回传、回传后主 Agent 模型/工具调用、Critic 与复核耗时及估算费用，完全兼容既有历史报告。 | [test_experiment_records.py](../../tests/unit/test_experiment_records.py) 6 项通过；[experiment-dashboard.spec.ts](../../frontend/tests/experiment-dashboard.spec.ts) 与 [run-inputs.spec.ts](../../frontend/tests/run-inputs.spec.ts) Edge Playwright 3 项全绿；前端生产构建通过。 |
| CLI P1.1 交互同步 | [store.py](../../src/stellarweaver/session/store.py) 升级 SQLite 至 v3（新增 `run_inputs` 表与 v2→v3 平滑迁移）；[steering.py](../../src/stellarweaver/ui/steering.py) 实现本地 `CliSteeringInbox` 与 `TerminalFocusController`；[chat.py](../../src/stellarweaver/ui/chat.py) 与 [cli.py](../../src/stellarweaver/cli.py) 仅在交互式 `chat` 启用并发 `/steer`、`/queue`、`/unqueue`、`/cancel` 与审批焦点让步。 | [test_cli_steering.py](../../tests/unit/test_cli_steering.py) 5 项全绿（覆盖 v2→v3 迁移、并发 steer/queue/unqueue、取消暂停、审批焦点暂停与 `SUPERSEDED_BY_USER_INPUT`）；既有 `test_chat.py` 与 `test_session_m3.py` 全通过。 |
| 交卷前需求与证据复核 | 新增 [requirement_gate.py](../../src/stellarweaver/runtime/requirement_gate.py) 与默认关闭开关 `requirement_completion_gate`（Web：`SW_WEB_REQUIREMENT_COMPLETION_GATE=1`），严格从公开题面和运行中补充提取需求与负约束，一次性核查过期验证、未解失败、负约束冲突、缺失交付物与无据宣称通过。 | [test_requirement_completion_gate.py](../../tests/unit/test_requirement_completion_gate.py) 4 项全绿（含提取、四类缺口检出、单次提醒不循环、关闭态与无缺口零额外调用）。 |
| LSP 写后语义诊断 | 新增 [lsp_diagnostics.py](../../src/stellarweaver/tools/lsp_diagnostics.py) 与默认关闭开关 `post_edit_lsp_diagnostics`（Web 修复模式：`SW_WEB_POST_EDIT_LSP_DIAGNOSTICS=1`），在 `create_file`、`edit_file`、`apply_patch` 写后语法检查通过后通过 stdio JSON-RPC LSP 对 Python/TypeScript 执行编辑前后基线差分诊断（过滤已有错误），并在压缩时保留 `[lsp_diagnostic]` 提示；无服务器或崩溃时无阻塞降级。 | [test_lsp_diagnostics.py](../../tests/unit/test_lsp_diagnostics.py) 3 项全绿（真实 stdio 模拟 LSP 子进程基线差分、错误优先截断、服务器崩溃优雅降级）。 |

**综合离线验证。** `ruff check src tests` 零告警；`mypy src` 117 个源码文件零报错；10 组定向 Python 离线回归（含实验记录、CLI steering/chat/session、需求复核、LSP、Fresh-Context Critic、Web 上下文保护、配置来源与安全矩阵）**107 通过、1 跳过**（Windows 符号链接限制）；前端生产构建及 3 项 Edge Playwright 用例全部通过。

**Web 工作台正式启用与容器实测（2026-12-17）。** [deploy/Dockerfile](../../deploy/Dockerfile) 已在 `workbench` 镜像内预装 `basedpyright-langserver`（Python）与 `typescript@5` + `typescript-language-server`（TS/JS），[deploy/compose.g5.yaml](../../deploy/compose.g5.yaml) 已透传 `SW_WEB_POST_EDIT_LSP_DIAGNOSTICS` 与 `SW_WEB_REQUIREMENT_COMPLETION_GATE`，前端时间线同步显示「交卷需求复核 / 交卷前缺口提醒」。本机 `.stellarweaver/workbench.compose.env` 已启用两项开关并重部署，在运行中的 `stellarweaver-worker-1` 容器内实测探针通过：`basedpyright-langserver` 精准检出新引入未定义变量并过滤 3 条历史错误，`typescript-language-server` 经 `initializationOptions.tsserver.path` 精准检出 TS 类型错误（`TS2322`），进程组清理 `CLOSED_OK` 正常退出。

## Web 实时任务计划与运行中实时 Diff 聚合（2026-12-17）

对照 [HARNESS_REVIEW_2026-12-12.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/HARNESS_REVIEW_2026-12-12.md) §4.2 借鉴点二与 §7 Web Batch 1，在不新增数据库迁移的前提下通过现有持久化 `sw.events` / SSE 链路落地：

- **实时任务计划**：新增 L0 只读元工具 [plan.py](../../src/stellarweaver/tools/plan.py)（`update_plan`，1–12 步、最多 1 步 `in_progress`），在 Web（`SW_WEB_TASK_PLAN_TOOL=1` 默认开启）与 CLI `chat`/`exec`（`--plan-tool/--no-plan-tool`，默认开启）暴露，评测入口（SWE-bench、Terminal-Bench、Critic）默认关闭并从 `BENCHMARK_TOOLS` 排除（注：默认关闭字段仍会改变完整 `HarnessConfig` 的 `config_sha256`，而评测工具集 `tools_sha256`、系统提示词与实际运行行为保持隔离）。前端新增 [plan.tsx](../../frontend/src/plan.tsx) 在对话轮次内实时展示计划进度，CLI 在 [console.py](../../src/stellarweaver/ui/console.py) 同步输出计划摘要。
- **运行中实时 Diff 聚合**：[delivery.py](../../src/stellarweaver/web/delivery.py) 新增纯只读 `live_diff()`（不调用 `git add`、不改动 Git index；有界 40 文件 / 128 KiB 保护；实时计算 `not_run` / `partial` / `passed` / `failed` / `timed_out` / `cancelled` / `stale` / `unconfirmed` 验证状态），在文件修改与验证完成后经 [journal.py](../../src/stellarweaver/web/journal.py) 发射 `diff.updated`。前端顶栏展示「改动 · N」徽标且不自动强弹侧栏，点击后在右侧 [inspector.tsx](../../frontend/src/inspector.tsx) 实时浏览聚合 Diff，任务结束后无缝切换正式交付报告。
- **验证**：[test_live_plan_and_diff.py](../../tests/unit/test_live_plan_and_diff.py) 与既有技能/CLI/能力快照/安全矩阵离线回归全通过（含 Git index 零修改断言）；`ruff`、`mypy`（118 源码文件）、前端生产构建及 Edge Playwright（[live-plan-diff.spec.ts](../../frontend/tests/live-plan-diff.spec.ts)、`run-inputs.spec.ts`、`experiment-dashboard.spec.ts` 共 4 项）全部通过。

## Harness 稳定性集中修复 Batch A–C（2026-12-17）

针对外部深度审核暴露的异常路径、并发时序、证据一致性与资源边界缺口，分三批完成收口修复：

| 批次 | 编号与内容 | 核心修复与回归验证 |
|---|---|---|
| **Batch A（P0）** | P0.1 LSP 取消一致性、P0.2 Web/CLI 资源清理、P0.3 CLI 启动前 Steering 拦截 | 1) [files.py](../../src/stellarweaver/tools/files.py)、[staging.py](../../src/stellarweaver/tools/staging.py)、[lsp_diagnostics.py](../../src/stellarweaver/tools/lsp_diagnostics.py) 将落盘与可取消 LSP 诊断解耦，区分 `completed`/`cancelled`/`timed_out`/`server_error`/`budget_exhausted`，取消诊断不再覆盖已写磁盘的 `ok` 收据与撤销能力；<br>2) [execution.py](../../src/stellarweaver/web/execution.py) 与 [cli.py](../../src/stellarweaver/cli.py) 提前初始化 `agent = None` 并隔离 `registry.aclose()` / `model.aclose()`，修复撤销、复验、提前取消与初始化失败分支的 `UnboundLocalError`；<br>3) [loop.py](../../src/stellarweaver/runtime/loop.py) 在 `tool.started` 分支写入 `record_intent` 之前（零 `await` 间隔）执行 `before_intent()`，闭合异步 `revalidate()` 期间的竞争窗口（Web 侧保持 PostgreSQL Run 行锁 + pending 查询 + 审批失效标记，不引入多余字段）。<br>验证：[test_batch_a_p0_stability.py](../../tests/unit/test_batch_a_p0_stability.py) 覆盖完整 Agent 取消 + 撤销恢复 + 追问暂停及 `recheck()` 竞争拦截。 |
| **Batch B（P1.1–P1.2）** | P1.1 交卷需求复核去污染与规则增强、P1.2 LSP 协议关闭/基线状态/补丁预算 | 1) [loop.py](../../src/stellarweaver/runtime/loop.py) 增加按 Run 重置的 `public_prompt` 与带结果下标的 Steering 记录，[execution.py](../../src/stellarweaver/web/execution.py) 传入未拼接内部说明的原始用户输入；[requirement_gate.py](../../src/stellarweaver/runtime/requirement_gate.py) 区分免除测试与禁止测试、支持全局禁止修改与按路径局部覆盖并保留覆盖前违规证据、按验证类别匹配收据、非列表首行与列表并存、内部全量保留约束而 12 条仅用于提醒展示；<br>2) [lsp_diagnostics.py](../../src/stellarweaver/tools/lsp_diagnostics.py) 修复 `aclose()` 先清 `_proc` 导致 `shutdown`/`exit` 未发送的缺陷，新增编辑前 `baseline_status`（`available`/`unavailable`/`timed_out`，禁止将基线超时等同于无历史错误）、最小环境变量白名单、[staging.py](../../src/stellarweaver/tools/staging.py) 整批共享预算（5 文件 / 6 秒 / 15 条诊断），并在 [Dockerfile](../../deploy/Dockerfile) 锁定 `basedpyright==1.29.1`、`typescript@5.8.3`、`typescript-language-server@4.3.3`。 |
| **Batch C（P1.3–P1.5）** | P1.3 真正有界的实时 Diff、P1.4 统一验证状态与追问暂停、P1.5 CLI 配置收据与看板口径 | 1) [isolation.py](../../src/stellarweaver/web/isolation.py) 新增带墙钟与输出字节上限的 `git_bounded()`；[delivery.py](../../src/stellarweaver/web/delivery.py) 实现 1.5s 共享截止时间、提前限 40 文件单批 `git diff`、UTF-8 字节安全截断（24 KiB / 128 KiB）、特殊路径/二进制兼容、`stats_partial` 部分统计标记及排除 `revision` 的内容去重，超时/异常绝不影响主任务；<br>2) [delivery.py](../../src/stellarweaver/web/delivery.py) 统一正式交付与实时运行检查判定（同代重跑通过清除旧失败；区分 `partial`/`timed_out`/`cancelled`/`unconfirmed`）并产出独立 `verification_summary.safe_to_continue`，[journal.py](../../src/stellarweaver/web/journal.py) 在辅助或正式验证存在未解失败/超时/取消时暂停追问队列，同步更新 [api.ts](../../frontend/src/api.ts) 与 [inspector.tsx](../../frontend/src/inspector.tsx)；<br>3) [cli.py](../../src/stellarweaver/cli.py) 同步 `--plan-tool`/`--no-plan-tool` 覆写后的 `LoadedConfig` 收据与 `cli_overrides` 来源；[experiment.tsx](../../frontend/src/experiment.tsx) 区分历史 Critic 遥测缺失（`未采集`/`—`）与真实 `0`；评测契约与 `config_sha256` 逻辑暂保持不动（`effective_behavior_sha256` 留作独立评测契约专项）。 |

**综合验证结果。** 全量离线单元测试（47 个文件）**611 通过、5 跳过**（Windows symlink / POSIX 权限）；独立临时 PostgreSQL 17 集成测试（`test_web_inputs.py`、`test_web_recovery_consistency.py`，含辅助验证失败暂停与重跑通过续跑）**17 通过**；`ruff check src tests` 零告警；`mypy src`（118 文件）零报错；前端生产构建通过；Edge Playwright（`live-plan-diff.spec.ts`、`run-inputs.spec.ts`、`experiment-dashboard.spec.ts`）**4 通过**。

**剩余已知限制与后续专项。** P2（将 LSP 服务器迁出 Worker 进程至独立受限隔离环境、配置容器级内存与 PID 配额、禁用不受信任项目配置/插件加载）与评测行为指纹 `effective_behavior_sha256` 保留至后续独立专项实施。

## P1.0–P1.2 稳定性复审收口验收（2026-12-17，基线 `cd1ca7c`）

在 Batch A–C（`cd1ca7c`）之上，严格保持评测路径零侵入（`src/stellarweaver/evals/`、`runtime/critic.py`、`runtime/task_evidence.py`、`runtime/loop.py`、`deploy/` 零改动，未新增数据库迁移或全局 `HarnessConfig` 字段，未改变 SSE 事件名），分 4 组完成全部 9 项 P1.0–P1.2 边界收口与真实跨模块集成验收：

| 编号 | 核心修复内容 | 对应测试 |
|---|---|---|
| **P1.0-1** | [delivery.py](../../src/stellarweaver/web/delivery.py) 将“当前候选新鲜度（`state`）”与“按运行内执行顺序追踪的 `unresolved_failures`”彻底解耦：只有后续同身份（含 `framework`/`target`/`selector`/`keyword`/`cwd` 及未截断完整 `argv`）、真实执行且有效通过的检查可清除对应失败；编辑后变 `stale`、换测试框架、换 `selector`/`keyword`、零测试（含 Python 3.12 `unittest`/pytest 退出码 `5`）或 `skipped=True` 均不得清除既有失败；已解决失败不因后续编辑复活；正式命令通过但辅助测试仍失败时保留正式覆盖事实并暂停自动追问。 | [test_group1_verification_receipts.py](../../tests/unit/test_group1_verification_receipts.py)、[test_web_p1_stability.py](../../tests/integration/test_web_p1_stability.py) |
| **P1.0-2** | [requirement_gate.py](../../src/stellarweaver/runtime/requirement_gate.py) 将放行范围建模为明确全局 / 已解析具体相对路径 / 无法确定三态，消除空路径集变相全局放行；支持裸根目录文件名、隐藏点文件（保留前导 `.`）、引号空格/中文路径，拒绝绝对路径、`..` 与通配符并标 `unknown`；改用精确相对路径匹配（根 `README.md` 不放行 `docs/README.md`）；去重仅限单条输入内，跨轮重申禁令立即建立新边界并在违规说明附 `result #N`。 | [test_group2_requirement_gate.py](../../tests/unit/test_group2_requirement_gate.py) |
| **P1.1-1** | 新增零 Web/DB 依赖的纯函数模块 [verification_receipts.py](../../src/stellarweaver/runtime/verification_receipts.py) 供 Web Delivery 与开启后的 Requirement Gate 共享：完整解析真实可执行程序与子命令（拒绝 `echo pytest`、`--help`/`--version`/`--collect-only`），区分 `test`/`build`/`lint`/`typecheck`/`syntax`/`generic` 类别，非零真实退出码（非 `5`）优先于零测试判为 `failed`，干净退出码 `5` 零测试判为 `unconfirmed`（绝不通过亦不清除旧失败）；Requirement Gate 逐类核对通过声明并与旧 `TaskEvidence` 双键去重。 | [test_group1_verification_receipts.py](../../tests/unit/test_group1_verification_receipts.py)、[test_web_postgres.py](../../tests/integration/test_web_postgres.py) |
| **P1.1-2** | [requirement_gate.py](../../src/stellarweaver/runtime/requirement_gate.py) 实现引号/反引号保护的分句拆分（单句可提取多条独立约束）、按类别与结果区间 `[after_idx, ended_at)` 生效的验证免除/禁止/重跑规则（禁止不追溯历史、忽略未实际执行工具、禁止后自动消解冲突旧要求），取消 64 条静默截断（2048 防御上限淘汰最旧非约束并标 `coverage_incomplete=True`），仅在送模型的单次软提醒执行 12 项 / 8 缺口 / 1800 字符展示截断并附省略计数。 | [test_group2_requirement_gate.py](../../tests/unit/test_group2_requirement_gate.py) |
| **P1.1-3** | [delivery.py](../../src/stellarweaver/web/delivery.py) 新增单一终态校准入口 `reconcile_final_verification()`，在 `attach_candidate_proof()` 与 [journal.py](../../src/stellarweaver/web/journal.py) 锁内收尾取消时统一校准 `report.verification == proof.state == verification_summary.state == outcome.verification_status`；候选快照变化（`stale`）、无法获取最终快照（`unconfirmed`）及锁内收尾取消强制置 `safe_to_continue=False` 并清零失效覆盖数；[inspector.tsx](../../frontend/src/inspector.tsx) 同时呈现正式通过与未解辅助失败提示。 | [test_group3_consistency_lsp_diff_dashboard.py](../../tests/unit/test_group3_consistency_lsp_diff_dashboard.py)、[test_web_p1_stability.py](../../tests/integration/test_web_p1_stability.py) |
| **P1.2-1** | [staging.py](../../src/stellarweaver/tools/staging.py) 先调用 `LspDiagnosticManager.supports_path()` 校验语言支持再计入 5 文件名额；[lsp_diagnostics.py](../../src/stellarweaver/tools/lsp_diagnostics.py) 移除 `effective_budget + 2.0` 膨胀与无预算 `TypeError` 重试，将单调时钟共享截止时间（默认 6s）贯通启动/基线/Pull/Push 全链路，分离 `diagnostic_ms` 与有界 `cleanup_ms`，并在 `_sync_and_collect` 统一 `try/finally` 回收全部 waiter 与空 URI 桶（连续 40 次 Pull 后零残留），汇总补丁级 `lsp_meta` 不再被末文件覆盖。 | [test_group3_consistency_lsp_diff_dashboard.py](../../tests/unit/test_group3_consistency_lsp_diff_dashboard.py)、[test_batch_a_p0_stability.py](../../tests/unit/test_batch_a_p0_stability.py) |
| **P1.2-2** | [delivery.py](../../src/stellarweaver/web/delivery.py) 将 1.5s 协作式共享截止时间下沉至路径 `resolve`、未跟踪文件有界读取（`read(max_bytes + 1)`）与批量 Git Diff 每轮循环；新增三态 `diff_status`（`complete`/`partial`/`unavailable`）与 `diff_reason`；[journal.py](../../src/stellarweaver/web/journal.py) 拆分 `prepare_live_diff_if_changed()` 与落库后 `commit_live_diff_fingerprint()` 且不再吞掉 `JobOwnershipLost`/`CancelledError`/`SQLAlchemyError`；前端仅在 `complete` 零文件展示“暂无改动”，`unavailable` 时保留可见入口与上次有效快照并支持恢复清警。 | [test_group3_consistency_lsp_diff_dashboard.py](../../tests/unit/test_group3_consistency_lsp_diff_dashboard.py)、[live-plan-diff.spec.ts](../../frontend/tests/live-plan-diff.spec.ts) |
| **P1.2-3** | [terminal_experiments.py](../../src/stellarweaver/web/terminal_experiments.py) 移除 `_critic_summary_extras()` 对 `None -> 0` 的强转并输出逐指标 `critic_telemetry_coverage`，新增只读投影 `project_terminal_report()` 供 [experiment_records.py](../../src/stellarweaver/web/experiment_records.py) 读取旧存档时还原可核实逐题统计、且对无逐题依据的旧零值留空覆盖项以标注「历史覆盖未知」（绝不回写磁盘文件）；[experiment.tsx](../../frontend/src/experiment.tsx) 严格区分 `未采集`、真实 `0`、`已采集 X（覆盖 m/n）` 及无计划锁时的 `已观测 m/n，无计划锁`。 | [test_group3_consistency_lsp_diff_dashboard.py](../../tests/unit/test_group3_consistency_lsp_diff_dashboard.py)、[test_experiment_records.py](../../tests/unit/test_experiment_records.py)、[experiment-dashboard.spec.ts](../../frontend/tests/experiment-dashboard.spec.ts) |
| **P1.2-4** | 新增真实 PostgreSQL 17 + 隔离 Git worktree + 真实 Worker + API 取消 + 真实 Web Undo 闭环集成测试（覆盖 `edit_file` 与 `apply_patch`）、隔离工作树下完整 P1.0-1/P1.1-3 追问决策矩阵（显式断言 `journal.isolated` 与 `delivery.isolated` 为真，覆盖去重提交与重复收尾防重调度）、真实 CLI `ChatLoop`（零手工 `pause_queue`）取消自动暂停测试，以及 SWE/TB/Critic 离线隔离对照测试。 | [test_web_p1_stability.py](../../tests/integration/test_web_p1_stability.py)、[test_cli_steering.py](../../tests/unit/test_cli_steering.py)、[test_eval_isolation_parity.py](../../tests/unit/test_eval_isolation_parity.py) |

**时间预算边界、未确认状态与恢复调度条件：**

- **时间预算边界**：LSP 补丁级诊断共享 6 秒单调时钟截止时间（最多 5 个受支持文件、15 条诊断），资源关闭另设独立有界宽限期并分别记录 `diagnostic_ms` / `cleanup_ms`；实时 Diff 共享 1.5 秒协作式截止时间（覆盖 Git 启动/输出、路径解析、未跟踪文件有界读与拆分），协作式检查在每次循环边界生效，单次阻塞操作系统文件系统调用本身无法被 Python 线程硬中断。
- **未确认状态口径**：Python 3.12 `unittest` / `pytest` 干净零测试退出码 `5`（无 Traceback/ImportError/ERROR 标记）、`diagnostic.skipped=true`、缺少退出码或未确认清理均归为 `unconfirmed`，既不产生有效通过也不清除历史失败；实时 Diff 严格区分 `complete`、`partial` 与 `unavailable`；实验看板 Critic 指标区分 `null`（`未采集`）、真实 `0`、部分覆盖（`已采集 X（覆盖 m/n）`）、无可靠计划锁分母（`无计划锁`）及无法还原的旧存档（`历史覆盖未知`）。
- **恢复与追问调度条件**：仅在父运行 `completed`、未取消、无未确认工具副作用、最终候选快照确认有效且 `verification_summary.safe_to_continue == True` 时，在原终态事务内经保存点创建最多 1 个后继 Run；重复 `client_message_id` 幂等返回原条目，重复/并发 `finish_run` 由 `FOR UPDATE` 行锁拒绝（`Run is no longer active`）；任何未解失败、超时、取消、候选变更或无法确认快照均强制暂停队列并保留原因与可取回草稿。

**综合验收结果（2026-12-17）：**

- **离线全量单测**：`tests/unit` 共 **636 passed, 5 skipped**（5 项跳过均为 Windows 账号无符号链接特权 `WinError 1314` 或 POSIX 文件权限语义，含 `test_swebench_batch.py`、`test_tb41_preflight_and_audit.py`、`test_tb41_telemetry_and_verdict.py`、`test_fresh_context_critic.py` 与 `test_eval_isolation_parity.py` 全部通过）。
- **静态检查与构建**：`ruff check src tests` 0 错误；`mypy src`（119 个源码文件）0 错误；`npm --prefix frontend run build` 通过；`git diff --check` 无空白错误。
- **一次性 PostgreSQL 17 集成测试**（独立容器 `postgres:17` + `deploy/init-role.sh` 应用角色，测试后立即销毁容器与临时目录，未触碰在用库）：`test_web_p1_stability.py`、`test_web_inputs.py`、`test_web_recovery_consistency.py`、`test_web_postgres.py` 共 **44 passed, 0 skipped**。
- **Edge Playwright 前端 E2E**（针对临时 `vite preview` `127.0.0.1:4173`，以模拟 HTTP/SSE 验证浏览器交互、降级、恢复与看板文案）：`live-plan-diff.spec.ts`、`run-inputs.spec.ts`、`experiment-dashboard.spec.ts` 共 **7 passed**（前后端真实 JSON 契约由 `test_experiment_records.py` 与 `test_web_p1_stability.py` 独立验证）。
- **基线 `cd1ca7c` 离线评测兼容性对照**：SWE baseline/full、TB `terminal-minimal` 与 Critic `shadow`/`active` 的 `config_sha256`、`tools_sha256`、`prompt_sha256`、工具列表、确定性调用序列与回传决定逐字节一致（`PARITY_EXACT_MATCH=True`）；受保护路径（`evals/`、`critic.py`、`task_evidence.py`、`loop.py`、`deploy/`、`pyproject.toml`）相对 `cd1ca7c` 零改动（仅非评测模块变更会引起代码提交号与 `source_sha256` 随提交更新）。
- **未验证边界**：本次全部运行于 Windows 宿主机（POSIX 权限、Windows 符号链接特权与原生 Linux/macOS 文件系统调度边界未实测）；在用本机 Docker 工作台仍运行于 `cd1ca7c`、尚未重建部署，且尚未执行 `git push`（均待用户确认后操作）；P2 LSP 独立沙箱隔离与 `effective_behavior_sha256` 仍留作后续专项。

## Web 模型选择器与 Gemini 4 Neon / Hydrogen 接入（2026-12-17）

面向 Web 工作台新增多模型目录与思考档位切换（不改变 CLI 评测路径或全局 `HarnessConfig` 默认字段，评测指纹零侵入）：

- **协议层与 `thought_signature` 透传**：[domain/__init__.py](../../src/stellarweaver/domain/__init__.py) 在 `ToolCall`/`Message`/`AssistantReply` 上新增纯内存、不落盘的 `provider_extra`（显式排除出 `Message.recorded()` 与数据库）；[streaming.py](../../src/stellarweaver/providers/streaming.py) 与 [openai_compatible.py](../../src/stellarweaver/providers/openai_compatible.py) 接入 Google AI Studio OpenAI 兼容端点（`https://generativelanguage.googleapis.com/v1beta/openai/`），完整捕获并多轮原样回传 `extra_content.google.thought_signature`，兼容流式工具块省略 `index`、`finish_reason="stop"` 归一化与 Gemini 上下文超长识别，并在探索收尾 `disable_thinking=True` 时映射为最低档 `reasoning_effort="low"`。
- **Web 模型目录、迁移与调度**：新增 [web/models.py](../../src/stellarweaver/web/models.py) 与向后兼容迁移 [g16_run_model.py](../../src/stellarweaver/web/migrations/versions/g16_run_model.py)（`sw.runs` 新增可空 `model`、`reasoning_effort` 列），提供 **DeepSeek Flash**（`null`/`low`/`high`/`max`）、**Gemini 4 Neon**（`low`/`medium`/`high`/`extra high`）与 **Gemini 4 Hydrogen**（`low`/`medium`/`high`/`extra high`），沿用既有 `200k` 默认上下文窗口；[compose.workbench.yaml](../../deploy/compose.workbench.yaml) 仅向 `worker` 透传 `GEMINI_API_KEY`（复用既有 `SW_WORKBENCH_HTTPS_PROXY`）并向 `api` 传递无密钥布尔标记 `SW_WEB_GEMINI_ENABLED`；同 Worker 并发支持多 Provider 调度，排队追问自动继承父轮模型与思考档位，同线程支持跨轮切换模型。
- **前端选择器与验证**：[frontend/src/main.tsx](../../frontend/src/main.tsx) 在输入框底部原模型名称位置升级为模型与思考档位联动选择器（未配置密钥项灰显禁用、运行中锁定只读），[runReceipt.tsx](../../frontend/src/runReceipt.tsx) 同步展示关闭思考与思考强度。验证涵盖 [test_gemini_web_models.py](../../tests/unit/test_gemini_web_models.py)（协议透传/目录校验/2 轮 Agent 脱敏）、[test_web_model_selection.py](../../tests/integration/test_web_model_selection.py)（一次性 PostgreSQL 17 全量 **45 passed**）、[model-selector.spec.ts](../../frontend/tests/model-selector.spec.ts)（Edge Playwright **8 passed**）、`ruff` / `mypy`（121 文件）与前端构建全通过。注：真实 Google AI Studio 线上 API 往返需在 `.env` 填入 `GEMINI_API_KEY` 并重部署容器后执行真机联调确认。
- **普通对话 Skills 目录按需隔离**：[web/execution.py](../../src/stellarweaver/web/execution.py) 在 `journal.chat=True`（普通对话）模式下默认跳过 `ExtensionManager` 全局 Skills 目录自动扫描与 `load_skill` 注入，避免无项目闲聊每轮携带 46 KB（~1.5 万 Token）的工程/科研技能元数据；用户在前端主动勾选的 Pinned Skills 仍经 `SkillLibrary.pinned()` 正常注入，项目工作区保持自动发现不变（[test_web_execution_config.py](../../tests/unit/test_web_execution_config.py) 覆盖三类路径）。
- **Gemini Google Search 与 Tavily `tav_search` 工具**：[openai_compatible.py](../../src/stellarweaver/providers/openai_compatible.py) 为 `gemini-4-neon`/`gemini-4-hydrogen` 接入原生 `generateContent` + `googleSearch` Grounding（`thinkingLevel="low"`、过滤 `thought` 私有片段、优先引用来源并记录 `usage.tool_search` 查询计数），对外注册为 `google_search`；[web_search.py](../../src/stellarweaver/tools/web_search.py) 新增 `tav_search`（调用 `POST https://api.tavily.com/search`，读取 `TAVILY_API_KEY` 并兼容 `TAVILY_KEY`，在 [compose.workbench.yaml](../../deploy/compose.workbench.yaml) 仅透传给 `worker` 并更新 [.env.example](../../.env.example)）。两者统一纳入 `WEB_SEARCH_TOOLS` 公开查询 L0/L3 防护且严格排除出 `BENCHMARK_TOOLS` 与 `enable_web_search=False` 评测入口（[test_web_search_gemini_and_tavily.py](../../tests/unit/test_web_search_gemini_and_tavily.py)）。

## 九次提交复审后的 P0 / P1 修复（2026-12-18）

- **上下文预算**。消息、工具调用与缺失用量时的回复估算仅去掉值为 `None` 的新增 `provider_extra` 字段，仍计入真实签名、推理内容和原有空字段。用固定 20 组工具调用对照 `cd1ca7c`，`terminal-minimal` 与 `swe-python` 的初始估算分别为 354810 和 354846，两侧均保留 42 条消息且未触发压缩。两组各自的工具定义、系统提示、配置和 DeepSeek 序列化消息指纹一致。此项为离线边界检查，未执行正式榜单任务。
- **交付与模型隔离**。在截断日志前统计 pytest 和 unittest 跳过及预期失败数。全部排除的复跑不能消除上一轮失败或自动启动排队追问。Web 的 `fake` 模式仅允许离线模型。CLI 切入或切出 Gemini 时重新选择模型、端点、密钥环境变量与思考配置。缺少索引的并行工具调用独立组装，无法归属的续片报错。
- **指令、搜索与诊断**。完成检查识别紧邻中文动词的文件名、否定与免验语义，按测试、构建等类别分别追踪禁令的生效区间。三种搜索工具使用一致的外发检查，疑似项目路径逐次审批。LSP 诊断预算包含路径解析、服务发现和初始化选项，超时后有界等待清理。
- **验证记录**。全量单测 682 通过、5 跳过。补充中文顿号及中英文紧连指令用例后，定向复测 79 通过。一次性 PostgreSQL 17 测试库的 5 个 Web 集成测试文件共 46 通过，Edge 下模型选择与搜索审批、实时计划与 Diff、实验看板共 6 通过。前端构建、Ruff 和 mypy 通过。新增回归见 [运行边界](../../tests/unit/test_stability_boundaries.py) 和 [模型与诊断边界](../../tests/unit/test_provider_boundaries.py)。

## Web 模型目录更新：接入 Gemini Helium 与移除 Gemini 4 Hydrogen（2026-12-19）

- **模型接入与五档思考边界**：[config.py](../../src/stellarweaver/config.py) 的 `ModelConfig.reasoning_effort` 扩展 `"minimal"`（默认值保持 `"high"`，不新增配置字段。离线对比 `2980231` 与 `92f96a7` 的两个 DeepSeek 预设，配置序列化和请求参数一致，SWE-bench 对照配置哈希一致。未重建完整 Harbor Trial 清单）；[web/models.py](../../src/stellarweaver/web/models.py) 在在线目录中新增 **Gemini Helium**（`gemini-helium`，5 档思考 `minimal`/`low`/`medium`/`high`/`extra high`，默认 `high`，沿用 200k 默认窗口与 `GEMINI_API_KEY`）并移除 `gemini-4-hydrogen`；当 `SW_WEB_GEMINI_REASONING_EFFORT=minimal` 时，`gemini-helium` 生效 `minimal`，不支持该档位的 `gemini-4-neon` 自动回退至 `low`。
- **协议与搜索适配**：[openai_compatible.py](../../src/stellarweaver/providers/openai_compatible.py) 为 `gemini-helium` 开放 `minimal` 透传（非 Helium 模型直接构造 `minimal` 时安全降级为 `low`）、`disable_thinking=True` 降档至 `minimal`，并将 `google_search` 支持白名单更新为 `{"gemini-4-neon", "gemini-helium"}`（原生 `generateContent` 仍使用 `thinkingLevel="low"`）。
- **验证记录**：全量离线单测 **683 通过、5 跳过**（含 [test_gemini_web_models.py](../../tests/unit/test_gemini_web_models.py)、[test_web_search_gemini_and_tavily.py](../../tests/unit/test_web_search_gemini_and_tavily.py)、[test_provider_boundaries.py](../../tests/unit/test_provider_boundaries.py) 与 [test_eval_isolation_parity.py](../../tests/unit/test_eval_isolation_parity.py)）；一次性 PostgreSQL 17 集成测试 [test_web_model_selection.py](../../tests/integration/test_web_model_selection.py) **2 通过**（覆盖 `gemini-helium` + `minimal` 提交与追问继承、移除后 `gemini-4-hydrogen` 经 API 返回 422、历史入队旧任务经 Worker 以 `WORKER_CONFIGURATION_MISMATCH` 安全收尾）；Edge Playwright [model-selector.spec.ts](../../frontend/tests/model-selector.spec.ts) **2 通过**（含 `minimal` 跨模型切回重置及旧 `gemini-4-hydrogen` 会话前端自动回退）；`ruff`、`mypy`（121 文件）与前端构建均通过。

## Web 模型退役与替换（2026-12-19）

本节取代上一节记录的 Hydrogen 自动回退和旧任务通用配置错误行为。已完成轮次保留模型 ID、思考档位和原有收据。续接读取最新轮次，分叉从独立的源轮次选择开始，逐块反馈沿用输入框的选择。模型已移除、未配置或历史模型未知时要求用户手动选择，原档位不兼容时需要重新选档。提交返回 422 后尝试刷新目录，保留草稿且不重发。

- API 在会话事务内核对省略模型参数的请求，默认选择会改变原模型时拒绝。旧版反馈请求未指定替换模型时沿用源轮次。已入队任务按原因报告 `MODEL_RETIRED`、`MODEL_UNAVAILABLE`、`MODEL_EFFORT_UNSUPPORTED` 或 `MODEL_PROVIDER_MISMATCH`，不自动重试其他模型，等待该轮的追问暂停。撤销和独立复验不经过退役模型选择。
- 共享配置拒绝 DeepSeek 的 `minimal`，保留 Helium 五档。未更改评测入口、配置、预算及 Critic。全量离线单测 688 通过、5 跳过，Ruff 和 mypy 通过。没有执行在线模型请求或正式基准测试。
- 一次性 PostgreSQL 17 运行模型选择、工作台升级、运行中输入、数据库和稳定性五组测试，共 47 通过。Edge 在本地构建产物和模拟 API 上验证模型选择、桌面与窄屏布局、工作台升级、实时计划与 Diff、撤销与历史展示，共 20 通过。生产构建通过，主 JS 包仍有体积提示。见 [配置边界](../../tests/unit/test_provider_boundaries.py)、[数据库与模型](../../tests/integration/test_web_model_selection.py)、[浏览器模型测试](../../frontend/tests/model-selector.spec.ts)。

## Web 取消收尾与实时改动统计（2026-12-19）

- **取消收尾**。直接取消或入库时发现取消请求，均清除最终工作区快照及 `proof.snapshot_sha256`，将 `covered_checks` 归零，停止自动续接。通过的验证降为过期，原始检查结果保留。失败、未执行和未确认的状态分别保留。覆盖报告、数据库、API、终止事件和追问队列，见 [事务回归](../../tests/integration/test_web_p1_stability.py)。
- **实时改动**。每个文件增加 `read_status`，取值为 `ok`、`empty`、`binary`、`too_large`、`non_regular`、`missing`、`unreadable` 或 `incomplete`。无法可靠计数时文件的两项行数为 `null`，合计仅包含可计数的文件并设置 `stats_partial`。完整计数后裁剪预览仅设置截断标志。旧事件缺少读取状态时仍展示已有统计。导出保留状态与计数，不附加实时补丁正文。
- **恢复**。已跟踪文件批量读取出错后在原有期限内尝试逐文件读取。整体采样不可用时界面标注保留的上次结果，下一次成功采样可恢复至零改动。未调整文件数量、字节上限、时间预算或最终交付补丁生成规则。见 [读取边界测试](../../tests/unit/test_group3_consistency_lsp_diff_dashboard.py) 与 [实时面板测试](../../frontend/tests/live-plan-diff.spec.ts)。
- **离线验证**。全量单测 692 通过、5 跳过，一次性 PostgreSQL 17 六组集成测试 59 通过。补充 Git 批量读取失败回退后，四个相关单测文件定向复测 29 通过。Ruff、mypy 和生产构建通过，Vite 仍提示主 JS 包超过 500 kB。Edge 使用模拟 API 跑五组浏览器测试，22 通过。
- **本地部署验证**。API 与 Worker 使用同一未提交镜像 `sha256:b47c1aea50f966f329580344ab91e1de32e2804960c91794cb7431cda5201646`。8787 端口返回的 JS、CSS 与本地构建哈希一致。Edge 在该端口用模拟事件复测实时面板，5 通过，包含 1280 和 375 像素宽度。Worker 在独立临时 Git 仓库实测二进制和超大文件不计数、空文件计零、预览截断时计满 5,003 行、正常恢复与重复采样去重。未在用户会话中发起模型调用或取消任务。

## P2.1 评测 Agent 跨版本行为一致性离线回归体系（2026-12-19）

严格保持生产代码（`src/`）、Harbor YAML 配置（`deploy/`）、前端源码与既有 `config_sha256` 算法零改动，在纯测试层（`tests/_eval_regression/` + `tests/fixtures/eval_regression/`）建立离线、只读、零 API 费用的跨版本行为防漂移门禁（标记 `@pytest.mark.eval_regression`）：

- **三层 11 份冻结基线与溯源脚本**：[tests/fixtures/eval_regression/](../../tests/fixtures/eval_regression/README.md) 冻结 5 套有效配置基线（`tb41_fast19`、`tb41_shared_shadow`、`tb41_shared_active`、`swe_baseline`、`swe_full`，全量显式分类 `HarnessConfig` 非布尔有效参数并覆盖 `request_timeout_seconds`、`effective_stream`、`ExecutionConfig` 与 `fresh_context_critic_stall_rounds`，仅过滤未启用的 Web 默认 `False` 布尔开关）、5 套真实入口外发 DeepSeek HTTP 请求包基线（`wire/*.json`，递归保留 `tool_calls[].function` 全部嵌套字段与原始类型）及 1 份上下文压缩结果基线（`context_compaction.json`）。配套脚本 [refresh_baselines.py](../../tests/fixtures/eval_regression/refresh_baselines.py) 优先通过 `shutil.which("git")` 记录完整 40 位 SHA、`eval_source_dirty`（覆盖 `domain/`、`session/`、`changes/`、`instructions/`、`extensions/` 等全部共享核心目录）、`web_or_ui_source_dirty` 与依赖版本，拒绝空检查组合返回 0，常规 `pytest` 严格只读，仅显式传 `--update-baselines --reason` 才允许刷新。
- **真实评测入口贯通与 Critic 端到端矩阵**：[test_eval_behavior_baselines.py](../../tests/unit/test_eval_behavior_baselines.py) 全部经真实 `StellarWeaverHarborAgent.run()` 与真实 `swebench.solve_task()` 驱动离线 HTTP SSE 模拟，核验 `trial-report.json` 与 `manifest.json` 实际落盘及返回值一致性、SWE `baseline`/`full` 在真实冻结 `policy.json` 下 `run_visible_tests` 实际执行且返回 `ok`（`exit_code=0`，无隐式拒绝）、`AgentContext` 回填与全部 5 套外发请求包基线一致，以及 Critic 端到端矩阵（结构化 `verified_receipts` 与未匹配收据剥离、16 条多发现 3600 字符截断边界与逐条块级收据绑定、`critic.skipped` 精确原因 `insufficient_model_calls`、工作区变更阻断、`blocking_only` 隔离与共享预算用量零重复计账）。
- **冻结压缩结果、精确多轮轨迹与 13 项进程内故障注入**：[test_eval_context_and_traces.py](../../tests/unit/test_eval_context_and_traces.py) 跨版本冻结 `cd1ca7c`（`355,533 -> 234,673`、保留 `7..19`、`projection_sha256`）及 `tb41_fast19`/`swe_baseline`/`swe_full` 真实 System Prompt + 工具 Schema 的 `ContextManager.build()` 压缩结果；锁定重复失败精确终止态（`failed` / `6 identical tool failures`）、503 零字节断连 + 缺失 usage 估算的 v2 分桶用量对账、SWE 无授权 `denied` 零执行校验；并通过 13 项进程内 `monkeypatch` 故障注入及独立变异实验实证全部检出（`Harbor.run` 损坏、流式关闭、`stall_rounds` 漂移、Provider 外发 System 消息篡改、压缩多丢 1 轮历史、SWE 意外拒绝、`9c97d2a` `+1,488` 空字段漂移、工具 Schema 变化/Web 工具泄漏、厂商键泄漏、Critic 收据丢失与 `shadow` 意外唤醒父代理、`trial-report.json` 落盘抑制、16 条发现单条摘录篡改及 `tool_calls[].function` 嵌套字段注入）。
- **验证记录**：`pytest -m eval_regression -v` **47 passed**（12.63 秒）；`tests/fixtures/eval_regression/refresh_baselines.py` 干跑 11/11 `PASS`（空选项 `--scenario tb41_fast19 --kind context` 退出码 2 拦截）；前次全量离线单测 `tests/unit` **736 passed, 5 skipped**（+4 收尾用例前）；`ruff check src tests` 0 错、`mypy src`（121 文件）0 错；使用指南见 [EVALUATION.md](../EVALUATION.md#跨版本评测行为一致性离线回归)。

## 后续验证

- **Fresh-Context Critic 实验对照与 Phase 2 演进（按需）**：Phase 1 底座已完成并收口，`verified_warnings` 有据告警回传开关已离线就绪；下一步可按需在同一提交上跑冻结候选同条件 A/B（`session-window-debug`、`fin-saccr-rwa`、零告警哨兵与误修哨兵）实测修复率、误修率与增量开销；如需突破同模型共享盲区，仍转向 **Phase 2 架构升级**（异构更强裁判模型 + 硬只读交付物快照隔离）。
- **Terminal-Bench 4.1 路线 A 基线刷新（按需）**：在谷期运行 [harbor-tb41-fast19.yaml](../../deploy/harbor-tb41-fast19.yaml) 刷新完整 19 题主基线，仍与 4 题多容器专项及 7+1 回归独立汇报，详见 [TB4.1Subset23.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TB4.1Subset23.md) 与 [TerminalBench4.1Eval.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TerminalBench4.1Eval.md)。
- **评测后延迟特性与工作台演进**：`fork_agent` 父前缀共享子代理、工作台托管后台 Shell 与受控记忆、IDE 应用补丁后的验证回传、联合备份恢复，以及 Web MCP/OIDC 与外部安全套件评测，见 [ROADMAP.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/ROADMAP.md#评测完成后的延迟实现项post-eval-backlog)。
