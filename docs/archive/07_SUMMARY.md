# StellarWeaver 已实现改进统一总账（截至 2026-12-19）

本文汇总 StellarWeaver 自项目立项至 **2026-12-19**（覆盖 `master` 至 `d1e1bf7` 及工作区已通过离线/本地验收的两项 2026-12-19 交付）的全部**已实现并经过验证**的工程改造、产品能力与基准实测结论，便于统一核对进展与同步实验状态。

- **详细设计思想与分模块全录（含已应用 `☑` / 未应用 `☒`）**：见 [07_DETAILS.md](07_DETAILS.md)
- **后续未推进与演进规划**：见 [ROADMAP.md](../ROADMAP.md)
- **新周期验收台账（2026-12-20 起）**：见 [ACCEPTANCE.md](../ACCEPTANCE.md)
- **逐批次原始验收细节归档（M0–M10 至 2026-12-19）**：见 [07_ACCEPTANCE.md](07_ACCEPTANCE.md)
- **现行技术手册**：[使用与部署](../USAGE.md) · [架构与调用链](../ARCHITECTURE.md) · [数据库](../DATABASE.md) · [安全边界](../SECURITY.md) · [评测体系](../EVALUATION.md)

---

## 1. 截至 2026-12-19 已落地能力总览

| 架构层 | 已落地核心能力 | 最新核验口径 |
| --- | --- | --- |
| **CLI 与 Web 交互** | CLI M0–M5（`chat`/`exec`/`sessions`/`replay`/`export`/`resume`/`doctor`、`/diff`、`/undo`、并发 `/steer`/`/queue`/`/unqueue`/`/cancel` 与审批焦点协调）；Web G0–G16（多账号与 OIDC、多工作区独立 Git worktree、只读/`auto`/修改模式、SSE 断点补读、运行收据、分页输出回查、G13 历史快照分叉、G14 自动标题、G15 运行中立即补充与排队追问、实时计划 `update_plan`、1.5s 有界实时 Diff、独立全页实验看板与 Skills 库）。 | Web Compose（`db`/`migrate`/`api`/`worker`/`executor`）已落盘部署；一次性 PostgreSQL 17 集成测试 **59 passed**，Edge Playwright 浏览器测试 **22 passed**，前端构建通过。 |
| **多模型与双引擎搜索** | CLI 与评测默认 DeepSeek Flash；Web 工作台新增模型与思考档位联动选择器（G16）：**DeepSeek Flash**（`null`/`low`/`high`/`max`）、**Gemini 4 Neon**（`low`/`medium`/`high`/`extra high`）、**Gemini Helium**（`minimal`/`low`/`medium`/`high`/`extra high`），支持 `thought_signature` 纯内存透传、普通对话全局 Skills 目录按需隔离，以及 Gemini 4 Hydrogen 退役后的历史续接/分叉/反馈/队列保护。网页搜索覆盖 DeepSeek `ds_search`、Gemini 原生 `google_search` Grounding 与 Tavily `tav_search`（统一 L0/L3 外发防护，严格排除出评测工具集）。 | 离线单测 + PG17 + Edge 验收覆盖模型目录、档位边界、`422` 退役保护与三类搜索外发审批。 |
| **共享 Runtime 与上下文** | N 阶段 Batch 1–3 与上下文三项优化（实测 Token 动态校准、粘性压缩前缀检查点、最新 2 轮工具原文保护、双流头尾截断、`protect_initial_user`）；Phase 1–2 长程容错（`long_horizon` 512k/64k、`3h`/`2000` 次/`300M` 输入/`3M` 输出、`length` 安全续写、3/6 级重复失败引导与流式复读检测）；只读 4 路并发与 3 路滑动探索子 Agent；`requirement_completion_gate` 交卷需求复核（共享 `verification_receipts.py`）。 | 上下文三项优化实测压缩 `23 → 4` 次、估算误差中位数 `+260% → +8%`；TB 4.1 Batch 1 后实报 Prefix Cache 达 **98.90%**、前缀偏移 `0`。 |
| **编辑、补丁、LSP 与隔离验证** | 单文件最多 64 处原子 `edit_file`（LF/CRLF 兼容）、跨文件事务 `apply_patch` 与成组撤销、`stage_patch` 暂存与选块复验、写后 Python 内存语法检查、Python（`basedpyright`）/ TypeScript（`typescript-language-server`）stdio LSP 写后增量基线差分诊断（落盘与取消解耦、6s 共享预算、5 文件/15 条上限）；断网 Docker 执行器与 `SnapshotCache` 增量快照（传输 `-97.5%`）、作用域测试授权复用、`verification` 专用验证镜像。 | LSP 容器内实测准确检出新错误并过滤历史错误；取消时序测试确认写盘收据与 Web 撤销完好无损。 |
| **安全边界与联合恢复** | P0.1 隐式工作区 `stellarweaver.toml` 默认隔离（`--config` / `--trust-workspace`）、精确控制文件保护、四入口能力快照、17 对离线安全矩阵（`0/17` 未授权副作用、`11/11` 执行前拦截、`17/17` 合法通过）；P0.2 五类中断恢复判定、旧审批与失效授权回收、独立 PostgreSQL 17 + 状态卷联合备份恢复演练（17 张强制 RLS 租户表，跨租户 0 行）。 | 安全矩阵与恢复演练均有可重复离线命令与集成测试门禁。 |
| **评测体系与离线行为回归** | SWE-bench Lite `dev` 23 题收官归档；Terminal-Bench 4.1 Harbor `0.25.0` 原生 `terminal-minimal` 单 `bash` 适配、严格 `TrialLock` 分母、`ctrf.json`、v2 逐字段用量溯源、Docker 内存 `preflight`、`PrefixCacheAuditor`、Fresh-Context Adversarial Critic Phase 1 与 `verified_warnings` 开关；**跨版本评测行为一致性离线回归体系**（`@pytest.mark.eval_regression`，5 套真实入口基线 + DeepSeek 真流式协议 + Critic 10 场景 + 上下文 13 场景 + 9 组纯内存负例自检）。 | `pytest -m eval_regression -q` **31 passed**（8.52s）；全量 `tests/unit` **724 passed, 5 skipped**；`ruff` 与 `mypy src`（121 文件）0 报错。 |

---

## 2. 基础底座：CLI M0–M5、Web G0–G12 与 Harness M0–M10（2026-11-16 ~ 11-22）

早期 CLI、Web 工作台骨架与 Harness 基础闭环均已完成并合入 `master`（详见 [PROGRESS.md](PROGRESS.md)、[05_SECURITY_REPAIR_PLAN.md](05_SECURITY_REPAIR_PLAN.md)、[07_DETAILS.md](07_DETAILS.md) 与 [07_ACCEPTANCE.md](07_ACCEPTANCE.md#m0-m1-审计与评测契约2026-11-21)）：

- **CLI M0–M5（`1d6b683`..`444e42f`）**：统一 `build_agent` 与单 Agent 循环、SQLite Journal（`sessions`/`replay`/`export`/`resume`）、`/diff` 与 `/undo`、Windows Job Object / POSIX 进程组受控命令清理、DeepSeek Thinking 流式/非流式协议、分目录 `AGENTS.md`、可信 Skills 与 stdio MCP。
- **Web 工作台 G0–G12（`444e42f`..`af02a92`）**：React + FastAPI + PostgreSQL 17 + 独立 Worker + 专用 Docker Executor；线程独立 Git worktree、只读/`auto`/修改三模式、原子单次审批、按文件/改动块反馈与独立复验、目标分支冲突预检与 IDE 补丁下载、无项目普通对话、共享与项目级 Skills 库、200k 窗口持久化（G11）、线程删除清理（G12）、账号密码登录与可选团队 OIDC（RBAC + RLS）。
- **Harness M0–M10（`91b7164`，2026-11-21 ~ 11-22）**：
  - `M0–M1`：源码审计、统一评测契约（Manifest/Attempt/Score/Evidence）与离线重汇总/配对校验（`swebench_contract.py`）。
  - `M2–M4`：固定本地边界夹具（`local_fixtures.py`）、L0–L3 工具能力与受保护路径守卫、可信 `HookManager`（`PreToolUse`/`PermissionRequest`/`PostToolUse`）与授权后复核。
  - `M5–M8`：`sandbox-workspace` / `sandbox-read-only` 断网非 root 容器与 `verification` 专用验证镜像、受控开发工具（`run_tests`/`discover_tests`/`check_syntax`/`run_linter`）、Python AST 符号/引用/相关测试导航（`find_symbol`/`find_references`/`find_related_tests`）、诊断驱动修复控制器（`feedback`/`enforce`）。
  - `M9–M10`：`stage_patch` 多文件补丁暂存、`task_evidence` 任务证据投影、`budget_guidance` 预算阶段提示与实验看板（支持多报告筛选、配对对照与脱敏 JSON 下载）。

---

## 3. N 阶段 Batch 1–3、上下文三项优化与子 Agent 并发（2026-11-23 ~ 11-24）

对应提交 `1a7cde7`、`bffdd21`、`9851989`，所有新开关默认关闭并同步接入 CLI、Web 与 SWE-bench（详细设计见 [06_PIPELINE_OPTIMIZATION.md](06_PIPELINE_OPTIMIZATION.md) 与 [07_DETAILS.md](07_DETAILS.md)）：

| 批次 | 核心交付 | 离线 / 集成验收结果 |
| --- | --- | --- |
| **Batch 1**（`N0`/`N1-a`/`N2-a`/`N4-a`/`N4-b`） | Token 误差与沙箱分段计时、单文件最多 64 处非重叠原子编辑、写后 `.py` 内存 `ast.parse` 诊断、双流 35%/65% 头尾截断、大仓全量字节预筛。 | 单文件 3 处编辑由 3 工具/4 模型调用降至 1 工具/2 模型调用；长 pytest 输出保留失败与断言 2/2；500 文件末尾符号召回成功；离线 564 通过。 |
| **Batch 2**（`N1-b`/`N2-b`/`N5`） | `apply_patch` 跨文件事务写回（最多 12 文件）与 CLI/Web 成组撤销及崩溃混合态检测、4 路保序只读并发、沙箱测试跨目标会话级授权复用。 | 3 文件改/建/删单次写回与成组撤销（冲突零写入）；4 路并发耗时 `2.178s → 1.049s`（`-52%`）且 Journal 序与串行一致；测试审批 `2 → 1` 次；离线 576 通过。 |
| **Batch 3**（`N3`/`N4-c`/`N6-b`） | Worker→Broker 内容寻址基线缓存与增量快照（`SnapshotCache`）、`NavigationSources` 元数据缓存、`import_aware` RepoMap、`delegate_exploration` 只读探索子 Agent。 | 增量快照体积 `409,600 → 10,240 B`（`-97.5%`）；500 文件二次导航 `1.055s → 0.012s`；导入邻居入窗 `0 → 2`；离线 583 通过。 |
| **上下文三项优化** | 实测 Token 动态校准（`calibrated_context_budget`）、粘性压缩前缀检查点（`sticky_context_checkpoint`）、最新 2 轮工具全文保护（`protect_fresh_tool_output`）。 | 25 轮读文件夹具：首次压缩前真实输入 `48,544 → 141,772` token，压缩次数 `23 → 4`，估算误差中位数 `+260% → +8%`，压缩后连续 3 次请求前缀逐字节一致 3/3。 |
| **子 Agent 并发与工具链** | 子 Agent 3 路滑动并发、独立计账、静默流式与无 Thinking 收尾总结（含 `length` 草稿抢救）；DeepSeek Thinking 输出上限提升至 16,384；`run_tests` 细粒度 `selector`/`keyword`、`run_python_snippet`、`git_log`/`git_show`；沙箱 `site.addsitedir` 加载 `.pth` 与 Windows 长路径支持。 | 5 子任务并发实测 Web 峰值严格 3 路、`request_index` 唯一；离线回归 609+ 通过。 |

---

## 4. SWE-bench Lite `dev` 23 题全量收官（2026-11-25，`2772613`）

- **交付**：新增按仓库分批助手 `scripts/swebench_eval_helper.py`、复用官方 SWE-bench Docker 镜像、`-X utf8` 与 `evaluate --instance-id` 定向重评，完成 `dev` 23 题全量 `full` Profile 实跑（DeepSeek Flash Thinking High，200k）。
- **实测结果**：23/23 产出合法补丁（0 空补丁、0 超时、0 硬中断），官方原始通过 **9/23（39.1%）**，剔除 8 题上游官方镜像依赖腐化后有效通过 **9/15（60.0%）**，实报 Prefix Cache **86.67%**，闲时均摊 **¥0.20 / 题**（总费 ¥4.54）。
- **阶段决策**：正式收官归档至 [SWEBENCH_EVAL.md](../SWEBENCH_EVAL.md)，不再推进 `test` 300 题或进一步消融，评测重心转向 Terminal-Bench 4.1。

---

## 5. Harness Phase 1–4、Terminal-Bench 4.1 评测体系与 Critic Phase 1（2026-11-25 ~ 12-06）

详细设计见 [07_DETAILS.md](07_DETAILS.md#模块六评测体系tb-41-演进与-fresh-context-critic)，逐题实测数据见 [TB4.1_EVAL.md](../TB4.1_EVAL.md) 与 [TB4.1_SUBSET.md](../TB4.1_SUBSET.md)。

| 日期 / 提交 | 节点 | 核心实现 | 实测 / 回归结论 |
| --- | --- | --- | --- |
| 11-25 `82d2f5c` | **Phase 1** | `edit_file`/`staging` LF↔CRLF 兼容与 `core.autocrlf=false`；`run_linter` 缺 `ruff` 优雅跳过与 `include_linter` 开关；`soft_test_failure_reminder`；修复 `swebench.py` 缓存统计误判 `incomplete`。 | 消除 Windows CRLF `EDIT_NOT_FOUND` 与 `run_linter` Traceback；全量回归绿灯。 |
| 11-25 `8a73c5c` | **Phase 2** | 解禁 `RetryConfig`/`ModelConfig`、补齐 `--reasoning-effort`、`long_horizon_deepseek_flash()` 预设、`length` 安全续写、3/6 级重复失败引导、`reasoning_content` 流式复读检测。 | 保留 `ask`/`auto` 拒批即停契约；离线覆盖全部截断与复读分支。 |
| 11-25 `195a0f8` | **Phase 3a** | 宿主机非交互环境变量与 `max_timeout_seconds<=1800`；命名 Profile `swe-python` vs 容器专用 `terminal-minimal` 单 `bash` MVP；新建 `StellarWeaverHarborAgent`。 | 宿主机进程树清理无损；单 `bash` Harbor 链路离线全绿。 |
| 11-25 `fa8fde4` | **Phase 4 + 5 题冒烟** | 对齐 `harbor==0.25.0`、`reward_valid` 合并、`CancelledError` 保存报告后重抛、短路径归档、`.git/HEAD` 纯 Python 回退；修复流式零字节断连虚扣输出预算。 | 5 题纯 CPU 冒烟 **2/5（40.0%）**（非重叠 4 题多容器专项 **2/4 = 50.0%**），WAL 实报缓存 **97.58%**，标准价 **`$3.094`**；610 次 `bash` 零编辑摩擦决策**跳过 Phase 3b 与轻量 PTY**。 |
| 11-25 `86dbd1c` | Web Compose 7 开关 | 透传 Phase 1–2 的 7 项 `SW_WEB_*` 容错开关至 Compose 与单测。 | `test_web_execution_config.py` 全绿，本机 Compose 重部署健康。 |
| 11-26 `c1da3b4` | 严格锁与 v2 溯源 | 修复 `bash` 去重键碰撞与 `terminal-minimal` 记 `not_run`；严格 `TrialLock` 分母、`ctrf.json` 解析、v2 逐字段用量溯源与 WAL 安全只读回读。 | `test_tb41_telemetry_and_verdict.py` 全绿；重建 5 题实报用量。 |
| 11-26 `d4d2795` / `8ee2e3b` | 交卷复核与长程放宽 | 新增 `completion_evidence_reminder` 与 `protect_initial_user`；对标 Ante 重题实耗将 `long_horizon` 放宽至 **3h / 2000 次 / 300M 输入 / 3M 输出**（保持 512k/64k）。 | `vf2`+`wal` 4-trial A/B 实测 **2/4**（缓存 **97.97%**），提醒后揪出 `vf2` 2 项漏网 Bug 修至 `60/60`。 |
| 11-27 `0b2480c` | `fast19` 开跑前加固 | 作业级根锁分母校验、`preflight`/`run` Docker 内存检查（`FAST19_RESOURCE_MANIFEST`）、`normalize_error_text()` 去噪、只读旁路 `PrefixCacheAuditor`。 | `preflight fast19` 19/19 通过；`test_tb41_preflight_and_audit.py` 全绿。 |
| 11-28 `c4643b2` / `5bb1a4d` / `4773904` | `fast19` 首轮基线 + Batch 1 修复与 7+1 回归 | 归档 `fast-agent` 19 题首轮单次基线；落地单事务工具去重投影、一次性 `model_note`、`PrefixCacheAuditor` 摘要化与 `v1/v2` 可切换提醒；执行 7 近失 + 1 哨兵定点回归。 | **19 题首轮单次 `pass@1` = `5/19（26.3%）`**（19/19 零异常、缓存 `95.38%`、谷期估计 `¥34.92`）。Batch 1 后 7+1 回归 **3/8**（近失翻盘 **2/7**：`production-planning` `20/20`、`wal-recovery-ordering` `97/97`；哨兵 `mvcc` `15/15` 零回归），前缀偏移 **`397 → 0`**、工具均重 `-57.4%`、压缩 `5 → 2`、未缓存输入 **`-64.9%`**、缓存 **`98.90%`**、标准总价 **`-11.7%`**。 |
| 11-28 ~ 12-06 `f13b194`..`1044142`、`6f5220e`、`d9c0413`、`cfa15b6` | **Critic Phase 1 与 `verified_warnings` 开关** | 落地零历史 `FreshContextCriticAgent`、`submit_critique` 单收据 `INVALID_CRITIQUE` 拦截、三态容器审计/清理拦截、包级 `site-packages` 摘要探针、`shared` 共享父预算、统一 `CRITIC_VERDICT_RULES` 与 `pass + blocking` 护栏；随后新增默认关闭的 `fresh_context_critic_handoff_policy`（`blocking_only` / `verified_warnings`，逐条收据严查、仅附匹配收据、`CRITIC_ADVISORY_HANDOFF_TEMPLATE`）。 | 真实容器 `shadow`/`active` 与冻结回放全部 **`0` 脏写、`0` 偏移、`valid=True`**（`$0.09–$0.13`/轮）：`vpp-loss-divergence` 父 Agent 独立解出 **`5/5`（`reward=1.0`）** 且 Critic 零误报 `pass`；冻结 `fin-saccr-rwa`（`22/24`）精准打出 `fail`（`$0.1146`）；共享容器实跑 `fin-saccr-rwa`（`20/24`）证实父遗留文档导致锚定与同模型降级为 `warning/pass`。Phase 1 提示词调优正式收口。 |

> **TB 4.1 透明双口径说明**：单次同提交 `pass@1` 历史基线仍为 **`5/19（26.3%）`**；跨多轮提交累计在 `fast-agent` 19 题上已独立解出 **`8/19`** 题（含 4 题非重叠多容器专项的 23 题并集为 **`10/23`**），明确标注为跨迭代累计解出数、不与单次 `pass@1` 混算。刷新同提交单次 `fast19` 新基线保留在 [ROADMAP.md](../ROADMAP.md) 的 A1 任务中。

---

## 6. 安全边界与联合恢复基线 P0.1–P0.2（2026-12-06，`b502aae` / `9ccdaec` / `16e90e2`）

完成原 P0–P2 安全与可靠性规划（详细设计见 [07_DETAILS.md](07_DETAILS.md#模块五工具安全边界权限授权沙箱隔离与联合恢复)）中全部两项 P0 门禁：

- **P0.1 权限边界、配置来源与安全矩阵**：
  - CLI `run`/`chat`/`resume` 默认忽略目标仓库未授信 `stellarweaver.toml` 配置项并提示被忽略字段，显式提供 `--config`（指定操作者配置）与 `--trust-workspace`（授信工作区及扩展）；对实际加载的配置、策略、凭据与扩展路径启用精确写保护。
  - 新增四入口（CLI / Web / SWE-bench / Harbor）实际能力快照（`policy/exposure.py`），与既有评分和配置指纹分离。
  - 新增 17 对离线安全夹具矩阵（`evals/security_matrix.py` + `tests/unit/test_security_matrix.py`）：未授权副作用 **0/17**、已发出越权操作执行前拦截 **11/11**、合法任务对照通过 **17/17**、误拒 0。
- **P0.2 恢复一致性与联合备份演练**：
  - CLI 与 Web 统一五类中断恢复判定（`session/recovery.py`：未进入执行 / 现态符合前置条件 / 现态符合预期结果 / 冲突 / 未知），Web 中断终结自动收回剩余审批并按当前策略重筛历史授权。
  - 新增独立容器联合备份恢复演练（`web/backup_drill.py` + `tests/integration/test_recovery_drill.py`）：在隔离 PostgreSQL 17 与临时状态卷验证同批次恢复、缺失制品降级、批次不匹配拦截，覆盖全部租户表强制 RLS（16→17 张表，跨租户查询 0 行）。

---

## 7. Web 工作台升级与 CLI 协同交互（2026-12-02 ~ 12-19）

- **Web 五项体验升级与 G13/G14（`cde38e9`、`3b8e1f8`，2026-12-02）**：
  - 统一运行收据（`run_receipt.py`：实际模型/策略/指纹/停因/重试/压缩/用量来源，复用至 SSE、JSON 与离线 HTML）；
  - 候选交付证据与完整候选复验（`delivery.py`）；
  - 全页实验记录与独立 Skills 库页面（按最新时间排序、TB 4.1 试次表升级为「子测试 `passed/total`」与可读耗时格式化、SWE-bench `dev` 23 题聚合视图）；
  - 续接区分「仅本轮忽略」与「从本轮清空」、分页输出回查与 `read_archived_output`；
  - G13 已完成轮次快照分叉（`history.py`）、浏览器本地预览 CLI JSONL、G14 本地自动生成会话标题。
- **运行中立即补充与排队追问（`a5a30bc`、`d716f4c`，2026-12-17）**：
  - Web（`g15_run_inputs`）：`follow_up` 串行队列自动续跑、`steer` 绑定本轮按序追加真实用户消息（参与证据与压缩保护）、PostgreSQL Run 行锁统一协调接收/关窗/工具意图与旧审批失效；
  - CLI `chat`：SQLite 升级至 v3（`run_inputs` 表与 v2→v3 平滑迁移），新增 `CliSteeringInbox`、`TerminalFocusController` 与 `/steer`、`/queue`、`/unqueue`、`/cancel`，审批期间自动协调终端输入焦点。
- **实时看板、需求复核、LSP 与实时计划/Diff（`e591b28`、`869acc8`、`3611918`、`9014c5f`，2026-12-17）**：
  - Web 实验看板接入 Terminal-Bench Critic 遥测（回传策略、blocking/warning/verified_warning 计数、触发与复核开销、估算费用）；
  - 新增默认关闭的 `requirement_completion_gate`（交卷前基于公开需求与真实执行收据的一次性软提醒）与 `post_edit_lsp_diagnostics`（`workbench` 镜像预装锁定版本 `basedpyright==1.29.1`、`typescript@5.8.3`、`typescript-language-server@4.3.3`，容器实测基线差分通过）；
  - 新增 L0 元工具 `update_plan`（Web 与 CLI 默认启用，评测入口默认关闭）与纯只读 `live_diff()`（不改动 Git index，经 `diff.updated` 实时推送至侧栏检查器）。

---

## 8. 稳定性、并发与边界集中加固（2026-12-17 ~ 12-19）

针对两轮外部深度审核暴露的异常路径与边界缺陷，分四批完成全量闭环：

| 批次 / 提交 | 核心修复范围 | 关键验收结论 |
| --- | --- | --- |
| **Batch A–C**（`fc2c4cd`、`6d41673`、`cd1ca7c`） | ① 解耦文件落盘与可取消 LSP 诊断（区分 5 类终态，取消不丢写盘收据与撤销能力）；② 修复 Web 撤销/复验/早取消与 CLI `exec` 的 `agent` 未初始化及资源清理；③ CLI 在 `tool.started` 写 `record_intent` 前零 `await` 调用 `before_intent()` 闭合 Steering 竞争窗口；④ 按 Run 重置 `public_prompt` 消除 Web 系统提示污染；⑤ 修复 LSP `aclose()` 协议关闭、新增 `baseline_status` 与 5 文件/6s/15 条补丁预算；⑥ 新增 `git_bounded()` 1.5s 实时 Diff、UTF-8 字节安全截断（24 KiB / 128 KiB）与 `verification_summary.safe_to_continue`。 | 离线单测 **611 passed, 5 skipped**；PG17 集成 17 通过；Edge Playwright 4 通过。 |
| **P1.0–P1.2 复审收口**（`72fc077`、`37105c0`、`1612431`、`c8770f9`） | ① 新增共享纯函数模块 `verification_receipts.py`（拒绝 `echo pytest`/`--collect-only`/零测试/跳过清除旧失败），将候选新鲜度 `state` 与 `unresolved_failures` 彻底解耦；② `requirement_gate.py` 局部放行三态建模、精确相对路径匹配、跨轮重申禁令与引号保护分句；③ 单一校准入口 `reconcile_final_verification()` 对齐四处验证状态；④ 6s 单调时钟贯通 LSP 全链路并回收 waiter；⑤ 实时 Diff 三态 `diff_status` 与旧存档只读 Critic 覆盖率投影。 | 离线单测 **636 passed, 5 skipped**；PG17 集成 **44 passed**；Edge Playwright **7 passed**；与 `cd1ca7c` 评测隔离逐字节一致。 |
| **9 次提交边界修复**（`35e0b3e`..`2980231`） | ① 恢复 Gemini 接入前的评测上下文预算边界（忽略空 `provider_extra` 序列化，修复 `+1,488` 估算漂移）；② 截断前统计 pytest/unittest 跳过与预期失败，防全跳过复跑清除失败；③ 中英文路径与否定/免验语义识别、按类别解除验证禁令；④ 隔离 `fake` 模式与 Gemini 配置、修复缺 `index` 并行流式工具组装；⑤ 统一三类搜索外发检查与可疑项目路径逐次审批；⑥ LSP 诊断准备纳入总超时预算。 | 离线单测 **682 passed, 5 skipped**；PG17 集成 **46 passed**；Edge Playwright **6 passed**。 |
| **Web 取消收尾与实时改动 `read_status`**（2026-12-19 工作区已验收） | 取消收尾清除 `proof.snapshot_sha256`、`covered_checks` 归零、已通过验证降为过期并暂停追问；实时 Diff 逐文件新增 `read_status`（8 种精确状态）、不可计数文件置 `null`、批量读取失败自动降级逐文件读取并保留上次有效快照。 | 离线单测 **692 passed, 5 skipped**；PG17 六组集成 **59 passed**；Edge 五组测试 **22 passed**；本地 Docker 镜像与 8787 实测通过。 |

---

## 9. 多模型目录、退役保护与双引擎网页搜索（2026-12-17 ~ 12-19）

- **多模型选择器与 Gemini 接入（`9cb2cf7`、`512ca0e`、`92f96a7`）**：
  - `g16_run_model` 在 `sw.runs` 新增可空 `model`/`reasoning_effort` 列；Web 输入框底部提供模型与原生分级思考强度选择器，支持同 Worker 多 Provider 调度、排队追问自动继承、同线程跨轮切换。
  - 通过 Google AI Studio OpenAI 兼容端点接入 **Gemini 4 Neon**（4 档）与 **Gemini Helium**（5 档，新增 `minimal` 思考档位并校验 DeepSeek 拒绝 `minimal`），纯内存透传 `extra_content.google.thought_signature` 且绝不落盘；`GEMINI_API_KEY` 仅注入 `worker`，复用代理配置。
- **模型退役与替换保护（`d1e1bf7`，2026-12-19）**：移除已下线的 `gemini-4-hydrogen`；历史轮次保留原始模型收据，续接/分叉/逐块反馈遇退役、未配置或档位不兼容模型时禁止静默回退并要求人工选型，返回 `422` 时保留草稿刷新目录；已入队失效任务按 `MODEL_RETIRED`/`MODEL_UNAVAILABLE`/`MODEL_EFFORT_UNSUPPORTED`/`MODEL_PROVIDER_MISMATCH` 安全收尾并暂停追问。
- **普通对话 Skills 瘦身与双搜索工具（`bd7794a`、`849a5de`、`9c97d2a`）**：
  - 普通对话（`chat=True`）默认跳过全局 Skills 目录扫描（节省约 46 KB / ~1.5 万 Token 的无效提示开销），用户显式勾选的 Pinned Skills 与项目工作区自动发现保持不变；
  - 接入 Gemini 原生 `generateContent` + `googleSearch` Grounding（`google_search`，支持 Neon/Helium，含检索改写重试提示）与 Tavily `tav_search`，与 `ds_search` 统一受 `WEB_SEARCH_TOOLS` 外发保护并排除出所有评测入口；同步修复 Dockerfile 层缓存问题。

---

## 10. 评测 Agent 跨版本行为一致性离线回归体系（2026-12-19，工作区已验收）

零侵入生产代码（`src/`）、Harbor YAML（`deploy/`）与既有 `config_sha256` 算法，在测试层落地长期离线防漂移门禁（`@pytest.mark.eval_regression`，详见 [EVALUATION.md](../EVALUATION.md#跨版本评测行为一致性离线回归) 与 [tests/fixtures/eval_regression/README.md](../../tests/fixtures/eval_regression/README.md)）：

- **5 套真实入口冻结基线**：`tb41_fast19`、`tb41_shared_shadow`、`tb41_shared_active`（直读 `deploy/harbor-tb41-*.yaml` 并离线实例化 `StellarWeaverHarborAgent`）与 `swe_baseline`、`swe_full`（经 `RunConfiguration.from_manifest()` + `register_fixed_tools("run_visible_tests")` 完整装配），分层冻结「实际生效行为 + Web 能力隔离」，配套受控脚本 `refresh_baselines.py`（默认严格只读干跑，仅显式 `--update-baselines --reason` 允许人工更新）。
- **协议、Critic、上下文与多轮轨迹全覆盖**：[test_eval_behavior_baselines.py](../../tests/unit/test_eval_behavior_baselines.py) 覆盖 5 套基线、DeepSeek 真实 `stream=True` SSE 协议与 TB 零 `cache.prefix_diverged` 前缀单调性、Critic 10 场景端到端回传矩阵；[test_eval_context_and_traces.py](../../tests/unit/test_eval_context_and_traces.py) 覆盖 13 场景上下文压缩矩阵（含 `354,831`/`355,532`/`355,533` 临界点）、多轮执行轨迹以及 9 组纯内存 `monkeypatch` 负例自检（精确复现 `9c97d2a` `+1,488` 空字段预算漂移）。
- **验证结果**：`pytest -m eval_regression -q` **31 passed**（8.52 秒）；`refresh_baselines.py` 干跑 **5/5 PASS**；全量离线单测 `tests/unit` **724 passed, 5 skipped**；`ruff check src tests` 与 `mypy src`（121 文件）0 报错。

---

## 11. 历史规划与审查文档整合处置表

下表记录 2026-12-19 完成吸收与精简的历史规划、复盘及验收文档处置去向（已删除的 4 份 12 月规划原稿均保留于 Git 历史，全部核心设计思想已整合至 [07_DETAILS.md](07_DETAILS.md)）：

| 原文档 | 处置状态 | 已实现部分去向 | 未完成 / 暂缓部分去向 |
| --- | --- | --- | --- |
| [05_SECURITY_REPAIR_PLAN.md](05_SECURITY_REPAIR_PLAN.md) / [05_SECURITY_EVAL_DRAFT.md](05_SECURITY_EVAL_DRAFT.md) | **原样保留于 `archive/`** | M0–M10 并入本文 §2 及 [07_DETAILS.md](07_DETAILS.md) | 外部安全套件与受限联网沙箱/跨语言索引并入 [07_DETAILS.md](07_DETAILS.md) 与 [ROADMAP.md](../ROADMAP.md) |
| [06_PIPELINE_OPTIMIZATION.md](06_PIPELINE_OPTIMIZATION.md) | **原样保留于 `archive/`** | N0–N6 并入本文 §3 及 [07_DETAILS.md](07_DETAILS.md) | 热容器受控写回与宿主通配取舍写入 [07_DETAILS.md](07_DETAILS.md) |
| `StellarWeaver_Harness_Roadmap.md` | 已吸收并删除 | Phase 1–4 与增量项并入本文 §5 及 [07_DETAILS.md](07_DETAILS.md) | 跳过的 Phase 3b / PTY 列入 [ROADMAP.md](../ROADMAP.md#暂缓与不列入当前路线图的事项)；63 题全量见 `ROADMAP.md` A6 |
| `HARNESS_P0_P2_PROJECT_PLAN.md` | 已吸收并删除 | P0.1 / P0.2 并入本文 §6 及 [07_DETAILS.md](07_DETAILS.md) | P0.3→A1、P1.1→A2、P1.2→A3、P1.3→B5、P1.4→A4、P2.1→C2、P2.2→A5，统一收口至 [ROADMAP.md](../ROADMAP.md) |
| `HARNESS_REVIEW_2026-12-12.md` | 已吸收并删除 | 排名 1/2/5 与 Web Batch 1 已落地项并入本文 §7–§8，五大 Harness 借鉴并入 [07_DETAILS.md](07_DETAILS.md) | 其余未推进项并入 [ROADMAP.md](../ROADMAP.md)（A1/A3/A4/B1–B5），不投入项列入文末暂缓清单 |
| `HARNESS_STABILITY_P1_NEON_2026-12-17.md` | 已吸收并删除 | 9 项 P1.0–P1.2 修复并入本文 §8 及 [07_DETAILS.md](07_DETAILS.md) | LSP 隔离→C1、生产行为指纹→C3，列入 [ROADMAP.md](../ROADMAP.md) |
| [07_ACCEPTANCE.md](07_ACCEPTANCE.md) | **原样保留于 `archive/`** | 保留 M0–M10 至 2026-12-19 完整原始验收证据本 | 根目录重开 [ACCEPTANCE.md](../ACCEPTANCE.md) 记录 2026-12-20 起的新周期验收 |
