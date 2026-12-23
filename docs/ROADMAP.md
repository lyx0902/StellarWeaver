# StellarWeaver 演进路线图

> **当前基线（截至 2026-12-23）**：
> - **日常产品与工程基座**：CLI M0–M5、Web 工作台 G0–G16（多模型切换 DeepSeek Flash / Gemini 4 Neon / Gemini Helium、退役模型保护、双引擎网页搜索、运行中补充与排队追问、LSP 写后诊断、实时计划与 1.5s 有界实时 Diff、个人与项目级设置、直接编辑与写回保护）、安全与联合恢复 P0.1–P0.2、全仓四域工程加固（`Retry-After` 防卡死、审批后写锁、SQLite 并发与中断恢复、SSRF/HTTPS 校验、SSE 自适应退避与 `rAF` 节流、路由懒加载、`/readyz`/`/metrics`、GitHub Actions CI）均已落地。
> - **近期新增已销项交付（2026-12-22 – 2026-12-23）**：[Web/CLI 交付与连续性设计](archive/WEB_DELIVERY_AND_CONTINUITY_DESIGN.md) 中的交付 P0.1–P0.5（统一有效验证、终态验收面板与 CLI 摘要、运行收据增强、**单任务软预算与收敛提醒**）、主回答连续性 P0.1–P0.4 & P1.1–P1.5（共享隔离、统一主回答解析与历史只读恢复、保守中文路径与意图解析、单一四档需求完成检查、连续动态尾部缓存审计、跳过验证不清除失败、隔离容器 `PATH` 与 `run_python_snippet` 前置超长提示、真实能力交付引导）以及 12-23 稳定性收尾（模型等待计时、累计重试保护、失败本地执行摘要、Markdown 导出）均已完成验收并冻结本地稳定基线 `stable-e1fcc11be4fe`。
> - **评测体系收官归档**：SWE-bench Lite `dev` 23 题与 Terminal-Bench 4.1（`DeepSeek-V4.1-Flash-1214` Fullpower + `evidence_v2` 全量 19 题 `13 / 19 = 68.4%`，详见 [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md)）已收官归档；跨版本离线回归门禁（`@pytest.mark.eval_regression`）作为静态防退化底线长期保留。全周期开发历史见 [HISTORY.md](archive/HISTORY.md)，第二周期验收记录见 [ACCEPTANCE_2026-12-23.md](archive/ACCEPTANCE_2026-12-23.md)。

本文只维护**当前仍在推进序列中的主线事项**。原评测基准扩展与重型独立架构专项已收官或暂缓，统一收录于文末。

---

## 主线

> **隔离原则**：主线聚焦 Web 工作台与交互式 CLI 的日常开发体验与工程可观测性；所有新增日常能力均按入口显式装配，不泄漏至既有评测入口，继续由 `@pytest.mark.eval_regression` 离线门禁保障零回归。

| 编号 | 优先级 | 任务内容 | 实施重点与验收边界 |
| --- | --- | --- | --- |
| **1** | **P1** | **模型等待态可观测性与前端收尾（含会话树与跨模型对比）** | **等待态与重试可视化**：针对高思考档工具轮静默思考或上游偶发断连，在运行态直接展示当前模型请求已等待计时、思考/工具阶段状态以及 `model.retry_scheduled` 重试原因与倒计时，消除“假卡顿”体感。<br>**前端架构与性能收尾**：延续已落地的 SSE `rAF` 合并渲染与 4 页 `React.lazy` 分包，将 `frontend/src/main.tsx` 根状态拆分为独立 Hook、配置 Vite `manualChunks` 消除 >500 kB 主包告警、补齐大补丁与探索过程折叠，并清理既有 `settings.spec.ts` 的 `visibilitychange` 竞态。<br>**交互演进（按需）**：将 G13 历史分叉升级为可视会话分支树与分支摘要，支持同任务跨模型方案对比（DeepSeek Flash / Gemini 4 Neon / Gemini Helium），不自动并发启动付费多模型任务。 |
| **2** | **P1** | **无新信息重复行为识别与轻提醒** | 在现有连续相同工具失败（`loop.py`）与流式文本复读（`streaming.py`）之上，对相同参数、相同候选版本、相同结果且无新信息的重复只读、重复验证和重复工具拒绝建立滑动窗口判定（初值参考最近 6 次中 ≥4 次相同，每组最多一次轻提示）。<br>文件或环境变化、不同测试选择器、新用户指令、明确轮询与等待构建必须打断或豁免判定；仅记录安全摘要，先离线统计命中与误报再启用提醒，不强杀任务、不额外调模型，也不将正常审批拒绝改写为工具故障。 |
| **3** | **P1** | **基于证据重要性的混合上下文管理与跨轮召回闭环** | **已落地基础**：日常入口已接入 `evidence_priority` 压缩摘要（覆盖补丁、多文件编辑、测试、语法与静态检查）、确定性召回工具 `recall_evidence`（[recall.py](../src/stellarweaver/context/recall.py)）以及 Web 项目只读授权（[command_policy.py](../src/stellarweaver/web/command_policy.py)）。<br>**待补闭环**：① 扩展 Web 侧 `recall_evidence` 覆盖同会话受控历史工具证据（区分已注入消息与未载入的历史工具记录，不将运行时提醒误标为用户约束）；② 接入 CLI `exec`/`chat`/`resume` 三入口受限历史源，严格遵守忽略历史、清空、撤权与删除边界，旧证据不匹配当前版本时仅作历史观察、不得充当验证通过依据；③ 建立结构化有界 `TaskState`（永久目标/约束 → 未解决失败/反例 → 当前补丁/有效检查 → 可归档普通输出），并在 32k/64k 紧窗口下完成同轨迹回放对照与异常确定性回退验证（不引入向量库与额外模型）。 |
| **4** | **P1** | **分阶段耗时与分发起方费用账本（含 CLI 恢复统计对齐）** | **互斥阶段计时**：在现有运行收据与软预算主动耗时之上，以运行时间线为主在任一时刻只向一个互斥阶段归账（主模型、工具执行、探索等待、验证与补修、人工审批等待、其他与未归属差额），并行工作量单列不重复叠加。<br>**分发起方计价与对账**：主 Agent、探索子 Agent 与标题等辅助服务分别归账，缺价或缺失起止事件时如实标为未知/部分数据，不改变原有周额度扣减逻辑。<br>**CLI 与看板收口**：核对 CLI `exec`/`chat`/`resume` 有效工具清单与禁用计划行为，统一 `/status`、终端摘要、Markdown 与 JSONL 的验收及软预算统计；按需在工作台实验看板补齐 Evidence v2 五组历史归档指标（只读复算，不重跑评测）。 |
| **5** | **P1** | **受控项目/用户记忆与跨会话全文检索** | 在 Web PostgreSQL（强制租户 RLS）与 CLI SQLite 中保存可人工审核、可编辑删除的项目约定、架构决策与用户偏好；仅在会话启动时注入**冻结快照**以保护 Prefix Cache，并在关联源文件指纹变化后标记需复核。<br>配套 `search_session_history` 跨会话全文检索（不引入向量数据库），严格遵守租户权限、历史清空与删除语义；评测入口强制禁用。 |
| **6** | **P2** | **托管后台进程工具与 Web 后台面板** | 新增 `start_process`、`read_process_output`、`wait_process`、`stop_process`、`list_processes`，面向长耗时构建、测试监视器与本地服务；先行设计权限边界、进程组 / Windows Job Object 强清理、输出字节上限、中断恢复与终态收据，Web 侧配套后台任务状态面板与停止控制。 |
| **7** | **P2** | **共享 Runtime 生命周期 Hook 扩展** | 在现有 `PreToolUse` / `PermissionRequest` / `PostToolUse` 之上分阶段扩展：① 先以只读观察收据接入 `SessionStart`、`TaskStart`、`PreCompact`/`PostCompact`、`TaskCompleted`、`TaskFailed`；② 试点服务端 `PreResume` 恢复前授权与配置核对；③ 最后在具备安全预览的动作上按需试点受限 `ask`/`deny`，保障异常前置回调零副作用且可按配置独立停用。 |

相关产品与历史参考：[USAGE.md](USAGE.md) · [HISTORY.md](archive/HISTORY.md) · [ACCEPTANCE_2026-12-23.md](archive/ACCEPTANCE_2026-12-23.md) · [WEB_DELIVERY_AND_CONTINUITY_DESIGN.md](archive/WEB_DELIVERY_AND_CONTINUITY_DESIGN.md)。

---

## 暂缓与不列入当前路线图的事项

以下方向已收官归档、按实测数据明确跳过，或当前投入产出比不足而**不再列入主线推进计划**（后续若实际瓶颈或需求变化再单独评估）：

- **已收官归档或停止推进的评测与重型架构方向**：
  - Terminal-Bench 4.1 后续评测扩展（原纯主线无 Critic 补跑、独立留出集、Harbor 历史制品重评分、Critic Phase 2 降本/异构审查、轨迹驱动闭环优化及 63 题无 GPU 全量复核；既有 `13/19` 成果归档于 [TB4.1_EVAL-V2.md](TB4.1_EVAL-V2.md)，离线防漂移门禁继续维护）。
  - 独立安全与架构重型专项（LSP 独立受限隔离容器、`fork_agent` 父前缀共享与活容器克隆、生产级 `effective_behavior_sha256` 契约、外部安全套件 `CodeIPI`/`RepoGuardBench` 准入评估）。
  - `terminal-minimal` Phase 3b 四工具扩展与轻量容器 PTY（维持单 `bash`）。
  - SWE-bench Lite `test` 300 题全量与进一步消融（已在 `dev` 23 题收官归档，见 [SWEBENCH_EVAL.md](archive/SWEBENCH_EVAL.md)）。
  - Web 原生 Critic（暂缓，实验看板继续只读展示历史评测报告）。
- **暂缓推进的产品与扩展设想**：
  - `SkillWeave` 技能图谱瘦身与 DAG 工作流编排移植（普通对话全局 Skills 目录隔离已先行落地，项目模式轻量目录瘦身按需再议）。
  - 从成功任务自动提炼 Skills 草稿与 Curator 生命周期维护。
  - Web 运行时 MCP 接入、IDE 应用补丁后验证回传、持久工作台开发容器、跨组织生产级 OIDC/HTTPS 正式上线验收。
- **当前明确不投入的方向**：
  - 大规模多 Agent 自主协作群（Swarm）、全自动自我修改 Harness、全入口默认开启 Critic、一次性重构为重型外部插件平台，以及早期引入独立向量数据库或知识图谱。
