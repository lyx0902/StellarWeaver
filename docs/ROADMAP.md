# StellarWeaver 演进路线图

### 2026-12-22 · Web/CLI 交付 P0 与全仓四域工程加固（P0–P2）

[交付任务书](WEB_CLI_DELIVERY_IMPLEMENTATION_PLAN.md) 中的统一验证、终态复核、验收视图、运行收据与软预算已接入日常入口，并补齐了全仓运行时/Critic/Web 后端/前端与 CI 的集中加固（含 `Retry-After` 防卡死、写入锁移至审批后、SQLite 并发与中断工具恢复、Critic `cov_records` 与重试熔断、多模型定价隔离、SSRF/HTTPS 主机校验、SSE 自适应退避与 `/readyz`/`/metrics`、前端 `rAF` 流式节流与路由分包、证据优先上下文摘要 + `recall_evidence` 工具及 GitHub Actions 自动化 CI）。[使用说明](USAGE.md) 记录各入口的操作和配置，[验收记录](ACCEPTANCE.md) 记录完整验证与发布状态。

下一步优先观察实际工作台记录中的误判、范围不清和预算提示频率，按需推进主线 A（`1214` 纯主线基线与独立留出集）与主线 B（受控跨会话记忆、后台进程面板、会话分支树）。Web 原生 Critic 继续暂缓。

> **当前基线（截至 2026-12-21）**：CLI M0–M5、Web 工作台 G0–G16（含多模型切换 DeepSeek Flash / Gemini 4 Neon / Gemini Helium、退役模型保护、双引擎网页搜索、运行中补充与排队追问、LSP 写后诊断、交卷需求复核、实时计划与 1.5s 有界实时 Diff）、安全与联合恢复 P0.1–P0.2、Terminal-Bench 4.1 Harbor 适配与 Critic Phase 1、Fullpower 与 `always_report` 三题小试（`2/3`、`fin-saccr-rwa` 再次达到 `24/24`）及 **`DeepSeek-V4.1-Flash-1214` Fullpower + `evidence_v2` 全量 19 题正式实测（`13 / 19 = 68.4%`，高于同版本官方 Claude Code `1214` 期望 `12.0/19 = 63.2%`，见 [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md)）**、SWE-bench Lite `dev` 23 题收官，以及跨版本评测行为一致性离线回归体系（`@pytest.mark.eval_regression` 158 passed / 11 份旧基线零改动 / 3 份 `always_report` 样本 / 3 份 `eval_regression_v2` 脱敏快照）均已完成。上周期已落地记录见 [07_SUMMARY.md](archive/07_SUMMARY.md)，新周期验收记录见 [ACCEPTANCE.md](ACCEPTANCE.md)。

本文只维护**尚未完成且在当前推进序列中的事项**，采用 `A / B / C` 三条清晰主线编号（不再复用历史文档中的重叠 `P0/P1/P2` 编号）。明确跳过或暂不列入当前路线图的事项收于文末。

---

## 主线 A｜评测基准与 Agent 研究

| 编号 | 优先级 | 任务内容 | 当前起点与验收门槛 |
| --- | --- | --- | --- |
| **A1** | **P0** | **TB 4.1 `1214` 无 Critic 纯主线 `fast19` 基线与独立留出集冻结** | 已完成 `1214` Fullpower + `evidence_v2` 全量 19 题实测 **`13/19 (68.4%)`**（见 [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md)，1017 历史无 Critic 基线为 `5/19`）。<br>**目标**：① 固定当前主线提交、关闭 Critic、在同款 `DeepSeek-V4.1-Flash-1214` 下跑完 [harbor-tb41-fast19.yaml](../deploy/harbor-tb41-fast19.yaml) 得到同基座纯主线 `pass@1` 对照基线；② 在未参与项目调参/回归的题库中预先冻结 **8–12 题独立留出集**（记录选题规则、分层依据、随机种子与清单摘要），供后续单变量改进做防过拟合验证。 |
| **A2** | **P1** | **Harbor 历史制品重评分小试** | Harbor `0.25.0` 已支持原生重评分，SWE-bench 侧已有 `evaluate --rescore`。<br>**目标**：从既有 TB 4.1 归档选取 **1 过 + 1 未过**、制品完整的 2 个试次，先用原 verifier 同版复评核对稳定性，再在遇到兼容新版 verifier 时定位变化原因；严格验证候选摘要一致且新增模型请求为 `0`。 |
| **A3** | **P1** | **Fresh-Context Critic Phase 2（降本增效与异构探索）** | `evidence_v2` 已完成 **`1214` 全量 19 题正式实测（`13/19 = 68.4%`，0 误修，Critic 实锤救活 `hof`/`production-planning`/`vba`，见 [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md)）**，同时暴露出 Critic 占费 48.9%（`$9.09/$18.57`）、无 `python3` 容器探针 `exit 127`、大仓库/大二进制清单截断与 `submit_critique` 高频重试。<br>**2A（降本与覆盖修复）** 为 `shared` 模式单轮 Critic 设软收敛与硬上限、压降 `submit_critique` 重试摩擦、补齐无 `python3` 镜像的 `sh`/`node` 探针兜底及大文件元数据指纹过滤、修复只读验证管道识别与多 blocking 摘要压缩。<br>**2B** 按允许清单挂载只读候选视图，降低父工作区对判断的影响。<br>**2C** 对比同模型与 Gemini 4 Neon / Helium 异构审查（及视觉读图辅助 `cad-model` 等图纸题）。<br>**2D** 在独立留出集与等总预算下比较 active 与关闭 Critic 的官方得分。 |
| **A4** | **P1** | **基于证据重要性的混合上下文管理** | 现有上下文管线已含实报校准、粘性检查点、最新 2 轮保护与 Web `read_archived_output`。<br>**目标**：建立结构化 `TaskState` 与显式证据优先级（永久目标/约束 → 失败测试/反例 → 当前补丁/有效检查 → 可归档普通输出）；先实现确定性归档召回（`recall_evidence` / `search_task_history`），再在 32k/64k 紧窗口下三组对照（基线压缩 vs 确定性召回 vs 召回 + 模型重排），确保选择器异常或超窗时确定性回退。 |
| **A5** | **P2** | **基于运行轨迹的受控 Harness 优化** | 依托现有运行收据、评测归档与离线回归门禁。<br>**目标**：建立标准失败分类账本（提前交卷、无效循环、上下文证据缺失、工具失败、权限不一致、中断、基础设施/verifier 异常），按「同题成败对照 → 可证伪单因素假设 → 可关停小变更 → 离线门禁 + 开发/留出双验证 → 人工合入」闭环运作。 |
| **A6** | **可选** | **Terminal-Bench 4.1 63 题无 GPU 全量复核** | 待 A1 的 19 题新基线稳态且预算批准后再按需执行。 |

相关基准手册与 23 题档案：[EVALUATION.md](EVALUATION.md) · [TB4.1_SUBSET.md](TB4.1_SUBSET.md) · [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md) · [TB4.1_EVAL.md](TB4.1_EVAL.md)。

---

## 主线 B｜Web 工作台与 CLI 产品能力

> **隔离原则**：下列日常开发体验能力默认仅服务于 Web 工作台与交互式 CLI，严禁开启或泄漏至任何基准评测入口（由 `@pytest.mark.eval_regression` 离线门禁强制校验）。

| 编号 | 优先级 | 任务内容 | 实施重点与验收边界 |
| --- | --- | --- | --- |
| **B1** | **P1** | **受控项目/用户记忆与跨会话全文检索** | 在 Web PostgreSQL（强制租户 RLS）与 CLI SQLite 中保存可审核的项目约定、架构决策与用户偏好；仅在会话启动时注入**冻结快照**以保护 Prefix Cache，并在变更源文件指纹后标记需复核；配套 `search_session_history` 全文检索（不引入向量数据库）。评测入口强制禁用。 |
| **B2** | **P1** | **托管后台进程工具与 Web 后台面板** | 新增 `start_process`、`read_process_output`、`wait_process`、`stop_process`、`list_processes`，面向长耗时构建、测试监视器与本地服务，保持进程组 / Windows Job Object 强清理与终态收据；Web 侧配套后台任务状态面板与停止控制。 |
| **B3** | **P1** | **Web 单任务软预算提醒与收敛引导** | 当前 Web 仅受单次 200k 窗口与周额度约束，导致 `SW_WEB_BUDGET_GUIDANCE` 在收据中标为「当前不适用」。新增可选单运行软预算（Token / 费用 / 时长）提醒，在不强杀任务的前提下帮助长程工作台任务及时收敛。 |
| **B4** | **P1** | **会话树、多模型方案对比与前端性能优化** | 将 G13 历史分叉升级为可视会话分支树与分支摘要，支持同任务跨模型对比（如 DeepSeek Flash vs Gemini 4 Neon / Helium）；同步收口前端 SSE `assistant.delta` 合并渲染、根状态拆分为独立 Hook、拆分超 500 kB 主 JS 包及大补丁/探索过程折叠。 |
| **B5** | **P1** | **共享 Runtime 生命周期 Hook 扩展** | 在现有 `PreToolUse`/`PermissionRequest`/`PostToolUse` 之上分阶段扩展：① 先以只读观察收据接入 `SessionStart`、`TaskStart`、`PreCompact`/`PostCompact`、`TaskCompleted`、`TaskFailed`；② 试点服务端 `PreResume` 恢复前授权与配置核对；③ 最后在具备安全预览的动作上按需试点受限 `ask`/`deny`，保障异常前置回调零副作用且可按配置独立停用。 |

---

## 主线 C｜P2 独立安全与架构专项（瓶颈驱动按需立项）

以下专项改动面或运维复杂度较高，遵循「先出现可量化瓶颈、再小范围试点」原则立项：

- **C1｜LSP 独立受限隔离环境**：将 Python / TypeScript 语言服务器迁出 Worker 进程至独立受限隔离容器，配置容器级内存与 PID 配额、禁用不受信任的项目级配置/插件加载，并补齐 Windows 子进程树回收审计。
- **C2｜`fork_agent` 父前缀共享子代理与活容器克隆**：优先验证探索子 Agent 在已闭合工具事务边界复刻父消息前缀（首轮命中 ~99% Prefix Cache、解决冷启动成本）；活容器克隆（类 `TimeTravelContainer`）仅在实测证明服务启动耗时构成主要瓶颈时切入。
- **C3｜生产级评测行为指纹契约 `effective_behavior_sha256`**：将测试层已验证的「有效行为快照」沉淀为独立版本化的生产评测契约（并列维护 `config_sha256`、`effective_behavior_sha256`、`tools_sha256`、`system_prompt_sha256`、`source_sha256`），保证兼容历史 Manifest 与冻结配置校验。
- **C4｜外部安全套件准入评估**：核对 `CodeIPI` 与 `RepoGuardBench` 的许可、数据固定版本、隔离与官方判定语义，评估是否纳入独立外部安全评测（见 [SECURITY.md](SECURITY.md#外部套件可行性)）。

---

## 暂缓与不列入当前路线图的事项

以下方向已基于实测数据明确放弃/收官，或在当前阶段投入产出比不足而**不列入近期开发计划**（后续若需求或瓶颈变化可重新评估）：

- **已按实测证据明确跳过 / 收官**：
  - `terminal-minimal` Phase 3b 四工具扩展与轻量容器 PTY（5 题 610 次 `bash` 零编辑摩擦、实报缓存 97.58%，维持单 `bash`）。
  - SWE-bench Lite `test` 300 题全量与进一步消融（受限于上游官方镜像腐化与白盒测试过拟合，已在 `dev` 23 题收官归档，见 [SWEBENCH_EVAL.md](SWEBENCH_EVAL.md)）。
  - Web 原生 Critic（暂缓，实验看板继续只读展示评测侧 Critic 报告）。
- **暂缓推进的产品与扩展设想**：
  - `SkillWeave` 技能图谱瘦身与 DAG 工作流编排移植（普通对话全局 Skills 目录隔离已先行落地，项目模式轻量目录瘦身按需再议）。
  - 从成功任务自动提炼 Skills 草稿与 Curator 生命周期维护。
  - Web 运行时 MCP 接入、IDE 应用补丁后验证回传、持久工作台开发容器、跨组织生产级 OIDC/HTTPS 正式上线验收。
- **当前明确不投入的方向**：
  - 大规模多 Agent 自主协作群（Swarm）、全自动自我修改 Harness、全入口默认开启 Critic、一次性重构为重型外部插件平台，以及早期引入独立向量数据库或知识图谱。
