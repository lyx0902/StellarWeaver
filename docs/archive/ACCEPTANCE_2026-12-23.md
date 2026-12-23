# Harness 实施与验收记录（2026-12-20 至 12-23）

本文件用于记录 **2026-12-20 起**的新一轮功能实施、安全验证与基准验收。截至 **2026-12-19** 的全部历史交付与逐阶段验收证据已完整归档：

- **截至 2026-12-19 已实现改进统一总账**：[HISTORY.md](HISTORY.md) · **分模块详细设计全录**：[DESIGN_HISTORY.md](DESIGN_HISTORY.md)
- **历史逐阶段原始验收记录（M0–M10、N 阶段、Phase 1–4 至 2026-12-19）**：[archive/ACCEPTANCE_2026-12-19.md](ACCEPTANCE_2026-12-19.md)
- **当前未推进事项与演进规划**：[ROADMAP.md](../ROADMAP.md)

## Web 工作台稳定性收尾（2026-12-23）

基于 `81cf925` 的本地工作区，使用说明见 [模型等待与失败恢复](../USAGE.md#web-工作台的模型等待与失败恢复)。生产改动只涉及前端和 `src/stellarweaver/web/`。未修改共享 Agent、模型供应商、CLI、评测配置或数据库结构。

| 项目 | 实施与边界 |
| --- | --- |
| P0.1 模型失败恢复 | Web 日志在运行结束时将执行摘要写入 `outcome.local_report`。旧模型失败记录有报告时只读补算。保留原状态和主回答，摘要不作为模型回答进入历史。最新可续接轮次只生成可编辑草稿，保留已有草稿和已注入的补充要求。 |
| P0.2 续接更正 | 在每轮 12,000 字符上限内先为重要补充留空间。路径澄清伴随明确更正时保留更正，普通澄清仍单独折叠。原轮次主回答和导出不受该上限影响。 |
| P1.1 重试与等待 | Web 在安排退避前检查主模型累计重试 6 次、连续失败 5 次两道上限。原有较小限额优先。限额拦截记为 `MODEL_RETRY_LIMIT`，不再发出新请求。搜索和委派分开处理。运行收据拆分失败请求的上报及估算输入。界面按事件时间计时，显示限流、预计退避和重新连接。 |
| P1.2 复核判定 | 只有相同检查和候选版本的有效通过才能清除对应失败。按编辑边界和可用摘要区分候选，保留不同命令、不同版本、跳过、零测试和执行期间发生变化等限制。 |
| P1.3 验收显示 | 区分只读分析、已执行修改和验证结果。展示部分通过、过期、未解决失败和仅辅助检查，沿用服务端判定。 |
| P1.4 导出与刷新 | 运行日志可下载 Markdown。沿用权限、活动轮次限制、大小限制和审计。设置页全量刷新期间收到的可见性刷新会合并补取，手动刷新优先。 |

### 本地验收证据

- Windows 首轮全量单测 997 通过、7 跳过。补充回归后复测 36 项专项，含 [模型恢复](../../tests/unit/test_web_model_recovery.py)、主回答、收据和评测隔离。独立离线 `eval_regression` 158 通过、1 跳过。统计有交集。Ruff、mypy、TypeScript 和 Vite 生产构建通过。Vite 保留技能页混合导入和主包超过 500 kB 的提示。
- [Edge 工作台专项](../../frontend/tests/model-recovery.spec.ts) 等 18 项通过，使用模拟 API 与事件流。一次性 PostgreSQL 17 回归 13 项通过，覆盖失败恢复、历史与导出、成员授权、设置和写回。[真实 Agent 循环接入 FakeModel](../../tests/integration/test_web_answer_continuity_pg.py) 连续模拟 HTTP 429，单请求配置允许重试 8 次，实际总计请求 5 次，退避 4 次，终态为失败且摘要单独导出。未发起付费模型请求或新基准试跑。
- 重部署 API、Worker 和 Writer，保留现有 PostgreSQL、状态卷及 Executor。三个应用容器使用同一镜像，`/healthz` 和 `/readyz` 通过，8787 端口已提供新前端。当前本地 Docker 基线为 `stellarweaver-workbench:stable-e1fcc11be4fe`，此前镜像保留为 `stellarweaver-workbench:pre-stability-680bea324483`。两者都是本机镜像标签，不含数据库或卷备份。
- 对已有记录进行只读检查。历史失败轮次可显示本地摘要，主回答仍为空。两轮历史成功回答分别保留 4,083 和 3,381 个字符，前者另有一条补充。

## Web 主回答连续性、共享隔离与 P0/P1 加固验收（2026-12-23）

依据 [WEB_ANSWER_CONTINUITY_P0_P1_PLAN.md](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md#continuity) 对照 `7fa7868` 基线完成全部 **4 项 P0 + 5 项 P1** 实施与复验，将 Web 专用逻辑完整收敛至 `src/stellarweaver/web/`：

- **P0.4 共享隔离与非 Web 对照**：[policy/__init__.py](../../src/stellarweaver/policy/__init__.py)、[cache_audit.py](../../src/stellarweaver/context/cache_audit.py)、[requirement_gate.py](../../src/stellarweaver/runtime/requirement_gate.py)、[repair.py](../../src/stellarweaver/runtime/repair.py) 与 [registry.py](../../src/stellarweaver/tools/registry.py) 均与 `7fa7868` 保持零改动；仅在 [loop.py](../../src/stellarweaver/runtime/loop.py) 与 [acceptance.py](../../src/stellarweaver/runtime/acceptance.py) 保留默认 `None` 的显式依赖插槽（非 Web 入口不创建、不调用、不发新事件、不增字段）。Web 内建 `recall_evidence` 与 `read_archived_output` 授权迁移至 [web/command_policy.py](../../src/stellarweaver/web/command_policy.py)，核验注册状态、只读属性、工作区边界与 `force_approval`。通过 `git archive 7fa7868` 独立副本实测 CLI（`daily_acceptance=True`）与评测集合对比为 **EXACT_MATCH**。
- **P0.2 & P0.3 统一主回答解析与证据驱动裁决**：新增 [web/answer_resolution.py](../../src/stellarweaver/web/answer_resolution.py) 与 [web/runtime_adapters.py](../../src/stellarweaver/web/runtime_adapters.py)（`WebAnswerSelector`），实时写入与旧记录只读恢复共用同一证据判定函数（复用 `verification_receipts.py` 校验真实编辑前后 SHA-256、验证通过/跳过/零测试/失败/过期与空答保护）。统一接入 `db.snapshot`、`db.recent`、`PgJournal.prior_turns`、`run_export`（JSON/Markdown/HTML）、`run_receipt` 与前端 `Turn`（前端移除第二套裁决逻辑，普通补充默认折叠，验证更正/只读纠错/未完成状态突出展示），只读投影绝不回写旧库。
- **P0.1 保守中文路径与意图解析**：新增 [web/requirement_policy.py](../../src/stellarweaver/web/requirement_policy.py)，保留 `报告2026.md`、`中文API.py`、`版本v2.py`、`资料src/app.py` 等真实中文名，仅剥离明确自然语言请求引导词；否定约束采用保守策略，`请不要修改 中文API.py` 实测严格触发 `NEGATIVE_CONSTRAINT_VIOLATION`；支持纯分析降噪与混合子句（`请读取 A.py 并创建 B.md`、`不要修改 A.py，只改 B.py`），主动 gate 与终态 `final_acceptance` 共用同一解析结果。
- **P1.1–P1.5 日常开发体验加固**：
  - **P1.1**：[preferences.py](../../src/stellarweaver/web/preferences.py) 与 [settings.tsx](../../frontend/src/settings.tsx) 合并为单一四档「需求完成检查模式」（`off` / `record_only` / `smart` / `strict`），隐藏旧布尔开关，保守迁移旧 `requirement_completion_gate=false` 为 `off`，显式保存时清理旧冲突覆盖键并在配置诊断与收据明示生效模式；已启用直接编辑项目修改其他配置免重复弹窗且保持 `_direct_revision`。
  - **P1.2**：`WebPrefixCacheAuditor` 识别末尾连续多条动态系统消息区（修复反馈 + 工具证据 + 预算建议），准确区分 `ephemeral_tail_refresh` 与 `unexpected_prefix_divergence`，不再对证据不足的旧事件臆测尾部刷新。
  - **P1.3**：`WebRepairController` 将 `skipped`（`ruff_not_installed`）与零测试归为 `CHECK_SKIPPED` 且不清除已有失败；同步修复 [isolation.py](../../src/stellarweaver/web/isolation.py) 在 `sandbox-workspace` profile 下硬编码 `PATH` 覆盖 `/app/.venv/bin` 导致 `stellarweaver-verification:m6-local` 内置 `ruff` 无法被找到的根因。
  - **P1.4**：[command_policy.py](../../src/stellarweaver/web/command_policy.py) 在 `registry._record("tool.finished", ...)` 落盘之前前置拦截 `run_python_snippet` 的 `code` 超限（按 schema 动态上限 4,096），以同一份安全 `ToolResult`（含实际字符数与上限、不回显脚本正文、不触发审批）同时写入 `tool.completed` / `tool.finished` 与主循环幂等校验，彻底消除 `SessionError("A final tool result cannot be overwritten")` 并补充完整 `Agent` + `SessionStore` 回归测试。
  - **P1.5**：[execution.py](../../src/stellarweaver/web/execution.py)、`command_policy.py` 与 `conversation.tsx` 按本轮真实能力（直接编辑 / 隔离且可写回 / 隔离无写回）分流交付提示，直接编辑模式不再诱导使用「历史文件交付」。
- **本轮离线与集成验证**：
  - 定向单测（[test_web_ergonomics_p0_p2.py](../../tests/unit/test_web_ergonomics_p0_p2.py) 等 6 个套件）：**53 passed**；全量离线单元测试：**996 passed, 7 skipped, 0 failed**（跳过项均为 Windows 非特权符号链接与 POSIX 权限测试）。
  - 评测隔离回归 `pytest -q -m eval_regression`：**158 passed, 1 skipped**；11 份旧基线干跑 **11/11 PASS**；`ruff` 0 错、`mypy src`（144 文件）0 错、`frontend` 生产构建通过。
  - 一次性临时 PostgreSQL 17 集成测试（[test_web_answer_continuity_pg.py](../../tests/integration/test_web_answer_continuity_pg.py)、[test_web_preferences_pg.py](../../tests/integration/test_web_preferences_pg.py)、[test_web_upgrade.py](../../tests/integration/test_web_upgrade.py)）：**7 passed, 0 skipped**，验证样例 A→3 轮 blocked→样例 B 四端一致、跨租户隔离、context reset 与旧库 `outcome` 零改写，临时容器测完已销毁。
  - Edge Playwright 模拟接口回归：[answer-continuity.spec.ts](../../frontend/tests/answer-continuity.spec.ts)、[history-delivery.spec.ts](../../frontend/tests/history-delivery.spec.ts) 与 `model-selector.spec.ts` 通过（既有 `settings.spec.ts` 首例因 `SystemPanel` 刷新后即时 `visibilitychange` 竞态存在偶发抖动，未修改该既有测试断言）。

## Web 自动模式与历史文件交付验收

- [命令测试](../../tests/unit/test_web_command_policy.py)覆盖只读 Git 查询、未登记命令恢复与重复停止、审批原因区分。[写回测试](../../tests/unit/test_web_writeback.py)覆盖分支切换、发布后异常、目标身份和权限变化。未修改 CLI、共享策略或评测入口。
- 全量离线单测首次 966 通过、7 跳过，另有 4 项因测试临时目录位于 Git 仓库内失败。改用仓库外临时目录，复跑这 4 项及评测隔离、Web 命令、写回、直接编辑和升级回归，53 通过、1 跳过。
- 临时 PostgreSQL 17 集成 11 项通过，含[旧会话交付](../../tests/integration/test_web_local_accounts.py)。浏览器模拟接口回归 24 项通过，含[历史交付与直接编辑](../../frontend/tests/history-delivery.spec.ts)。前端构建、Ruff 与 mypy 通过。
- 新镜像在独立 Windows 挂载目录完成直接替换、自动新增和修改验证。部署后只读核对既有被阻止会话，成功找到此前完成的快照及可新增文件。未向用户项目写入，未调用在线模型或重跑基准。

## Web 工作台个人设置验收

- 第一批完成侧栏简化、全页设置、常规偏好、四种能力模式与差异预览。实验记录保留原访问控制和直达链接。CLI 导出继续独立使用。
- 第二批完成 g17 迁移、按成员和版本保存、提交快照、追问继承与收据诊断。普通对话、只读任务、修改任务继续使用原能力约束。自动命名开关独立于追问调度。
- 第三批完成三种个人凭据的加密保存与移除、Worker 连接测试、模型和思考档位偏好、原生搜索与 Tavily 独立控制。测试凭据使用本地夹具，未调用付费模型。工作树、CLI、评测配置和共享 Agent 未改动。
- 回归入口为 [偏好边界](../../tests/unit/test_web_preferences.py)、[成员与密钥](../../tests/integration/test_web_preferences_pg.py)、[本地账户](../../tests/integration/test_web_local_accounts.py)、[队列与追问](../../tests/integration/test_web_inputs.py) 及 [浏览器设置页](../../frontend/tests/settings.spec.ts)。全量离线单元测试 922 项通过、6 项跳过。临时 PostgreSQL 17 专项 23 项通过，含使用本机 Python 镜像补跑的两项隔离修改和复验测试。Edge 设置、模型选择、实验看板和会话专项共 19 项通过。

### 第四批与第五批

- Web 个人设置增加项目继承和重置、上下文窗口及软预算、受部署约束的授权和验证命令、Skills 自动发现与历史证据召回。设置页改为左侧导航与宽屏自适应正文。
- 本机初始管理员可选择同步本地未提交内容、手动写回或验证通过后自动写回。默认策略保持从 HEAD 初始化与仅隔离。新增 [写回模块边界测试](../../tests/unit/test_web_writeback.py)，验证暂存、文件变化、归档篡改、冲突与回滚。CLI、共享运行时、评测代码与评测配置均未修改。
- 全量离线单测 928 通过，6 跳过。收据与自动追问预算调整后复跑组合测试 42 项通过，包含 24 项 PostgreSQL 集成测试及 18 项单元回归，计数存在重叠。Edge 浏览器测试 20 项通过，覆盖 2050 像素宽屏与 390 像素窄屏，以及手动写回的取消和确认。Docker Desktop 临时目录实测文件创建、替换与删除。所有写回试验均使用临时项目或夹具，未对日常项目执行交付。

### 第六批

- 工作台新增「外观与通知」「配置历史」「系统与部署」和项目级「直接编辑原项目」。默认仍隔离，API 与 Worker 继续只读挂载项目。操作与恢复步骤见[使用说明](../USAGE.md#直接编辑原项目)。
- [直接编辑单测](../../tests/unit/test_web_direct.py) 在临时 Git 项目验证原文副本、拒绝重放、IDE 改写、暂存变更、同提交换分支、合并状态、硬链接、受保护路径、摘要不符和多文件预检。全量离线单测 942 通过，6 跳过。Ruff 和 mypy 检查通过。
- PostgreSQL 17 临时库集成 24 项通过。[本机项目测试](../../tests/integration/test_web_local_accounts.py) 使用离线模型和 Docker 测试镜像，覆盖直接创建、隔离命令、项目互斥、方式锁定、项目授权失效后重新启用仍拒绝旧意图，以及手动和自动写回回归。新镜像使用无网络、只读根文件系统的临时容器和独立 Windows 挂载目录，实测编辑、写前副本及 IDE 并发改动保护。未对日常项目发起写入测试。
- 前端生产构建通过。Edge 模拟接口回归共 20 项通过，含设置页、暗色与密度、项目确认、系统端口展示、会话、实验看板和模型选择。浏览器通知由设备权限决定。最后复跑 37 项 Web 与评测隔离单测和 18 项 PostgreSQL 集成，均通过，计数与前述结果有重叠。未运行付费模型或重新评测。

### 设置系统 P0 与 P1 写入安全复验

- **写回清单**。验证忽略规则变化不触发隐式删除、归档缺项被拒、累计修改需要人工确认、原项目基线漂移时暂停自动写回、回滚遇到同内容的 IDE 新版本也保留该版本。见[写回测试](../../tests/unit/test_web_writeback.py)。
- **命令与审批**。用三条命令中的两条逆序构造 Worker 白名单，验证 Executor 实际接收的 argv、未授权命令、失效命令和回执不符时的处理。另覆盖增量上传及执行耗时。见[执行器测试](../../tests/integration/test_web_g5.py)。
- **直接编辑**。覆盖排他创建、临近发布时切换分支、发布后 Git 状态改变、已写入但未收到回执、外部改写、撤权后重新授权。检查启动恢复标记与超时状态互斥，核实恢复使用原项目目录。见[直接编辑测试](../../tests/unit/test_web_direct.py)和[本机账户集成测试](../../tests/integration/test_web_local_accounts.py)。
- **配置和会话**。历史模型失效时读取项目与设置仍可用，保存无效选项会被拒绝。项目撤权独立执行，重复撤权不增加版本。在途写回阻止删除。浏览器回归覆盖撤权取消、确认和提示。
- Windows 全量离线单测 951 通过、6 跳过。最后的发布检查和命令回执收紧后，另复跑 Web、CLI、评测隔离等专项测试 96 通过、1 跳过。两组覆盖有重叠。临时 PostgreSQL 17 集成测试 24 通过，前端生产构建通过，Edge 模拟接口回归 20 通过。Ruff 与 mypy 通过。
- 新版 Docker 镜像在独立的 Windows 绑定挂载上完成真实文件编辑、排他新建、备份和冲突保留。未对日常项目做写入测试，未调用付费模型。未模拟整机断电，跨文件操作仍需保留独立备份。
- 重部署后，健康与就绪探针正常。API 和 Worker 的项目挂载只读，Writer 可写。在 Worker 临时项目通过在线 Executor 启动隔离容器运行一条 unittest，实际 argv 与命令标识均匹配，退出码为 0，清理已确认。本机只登记一条命令，多命令子集通过上述接口集成测试验证。

### 第七批工作台设置与诊断验收

- [x] P2.1　新任务绑定工作区和草稿序号。[浏览器回归](../../frontend/tests/model-selector.spec.ts)验证在两个项目之间往返时保留文字，重新加载模型、思考档位与运行模式。
- [x] P2.5　直接编辑和写回提供操作阶段、冲突分类、文件证据与人工恢复指引。验证版本漂移、同内容文件被替换、撤权、累计清单及冲突详情。临时库模拟迟到的成功回执，确认其他成员看不到恢复详情。
- [x] P2.3　[项目历史集成](../../tests/integration/test_web_preferences_pg.py)验证恢复项目指定值、当前个人设置变化，以及指定值与个人默认恰好相等时的后续行为。旧记录不推断继承关系，直接编辑须重新授权。
- [x] P2.2　[直接编辑诊断测试](../../tests/unit/test_web_settings_and_diagnostics.py)覆盖诊断关闭、不支持、超时、版本漂移、服务不可用、条数及文件预算。最终镜像中使用断网临时项目分别注入 Python 和 TypeScript 类型错误，两个真实语言服务器各报告 1 个新增错误。临时 PostgreSQL 中核验非代码文件的跳过记录和设置页统计。
- [x] P2.4　[本机集成](../../tests/integration/test_web_local_accounts.py)验证过期审批不计入等待、任务等待 Writer、容量接口分级查询。浏览器测试覆盖刷新时保留部署参数草稿。恢复卷统计不返回路径和源码。

Windows 全量离线单测 962 通过、6 跳过。收尾调整后复跑 Web、CLI 和评测隔离专项 105 通过、1 跳过，计数有重叠。临时 PostgreSQL 17 集成 24 通过，前端构建与 20 项 Edge 模拟接口测试通过。Ruff 和 mypy 通过。最终镜像另验证临时 Windows 挂载上的编辑、排他创建、备份与 IDE 冲突保留。没有重跑正式评测或调用付费模型。

部署后验证 API 健康和就绪探针，确认新版前端资源、项目只读挂载、Worker 与 Writer 心跳、恢复卷汇总均已生效。用独立临时用例通过实际 Worker 和 Executor 运行 unittest，命令与回执一致，退出码为 0，清理已确认。

## 当前实现进度核对

截至 **2026-12-21**，Terminal-Bench 4.1 已完成三题小试（`2/3` 通过，`fin-saccr-rwa` 再次达到 `24/24`）、证据化二版（`fresh_context_critic_review_profile=evidence_v2` / `always_report_v2`）离线加固与验收（评测专项回归 **158 passed, 1 skipped**，全量离线单测 **863 passed, 6 skipped**，原有 11 份冻结基线零改动且 **11/11 PASS**），并完成基于 **`DeepSeek-V4.1-Flash-1214`** 的 Fullpower + `evidence_v2` **全量 19 题正式实测（`13 / 19 = 68.4%`、`0` 异常、`0` 前缀偏移、`98.05%` 缓存命中、`19/19` 账本全量对账，高出同版本官方 Claude Code `1214 (5×)` 期望 `12.0/19 = 63.2%`，详见 [TB4.1_EVAL-V2.md](../TB4.1_EVAL-V2.md)）**。详细验证结果与限制见[本期验收](#新周期实施与验收记录2026-12-20-起)。

| 架构层 | 当前已落地能力 | 当前边界与后续入口 |
| --- | --- | --- |
| 交互与工作台 | CLI M0–M5（含并发 `/steer`/`/queue`/`/unqueue`/`/cancel` 与审批焦点协调）；Web G0–G16（账号与 OIDC、独立 Git worktree、运行收据、分页输出与 `read_archived_output`、G13 快照分叉、G14 自动标题、G15 运行中立即补充与排队追问、实时计划 `update_plan`、1.5s 有界实时 Diff 与 8 态 `read_status`、全页实验看板与 Skills 库）。 | 会话树与多模型方案对比、后台进程面板、单任务软预算与受控记忆见 [ROADMAP.md](../ROADMAP.md#主线)。 |
| 模型、搜索与扩展 | CLI/评测默认 DeepSeek Flash；Web 模型与思考档位选择器支持 **DeepSeek Flash**（`null`/`low`/`high`/`max`）、**Gemini 4 Neon**（4 档）与 **Gemini Helium**（5 档，含 `minimal`），纯内存透传 `thought_signature`，已移除 `gemini-4-hydrogen` 并完善退役模型续接/分叉/反馈/队列保护；支持 `ds_search`、`google_search`、`tav_search` 统一外发防护；普通对话默认跳过全局 Skills 扫描，CLI 支持可信 Skills 与 stdio MCP。 | Web 运行时 MCP 接入与项目模式 Skills 进一步瘦身暂缓；真实线上模型 API 联调按需单独核验。 |
| 共享 Runtime 与上下文 | 实测 Token 动态校准、粘性压缩前缀检查点、最新 2 轮工具原文保护、双流头尾截断、`protect_initial_user`；`long_horizon`（512k/64k、3h/2000 次/300M/3M）、`length` 安全续写、3/6 级重复失败引导、流式复读检测；4 路保序只读并发、3 路滑动探索子 Agent；`requirement_completion_gate` 交卷需求复核（共享 `verification_receipts.py`）。 | 基于证据重要性的混合上下文召回（A4）与生命周期 Hook 扩展（B5）见 [ROADMAP.md](../ROADMAP.md)。 |
| 编辑、LSP 与隔离验证 | 多处原子 `edit_file`（LF/CRLF 兼容）、跨文件事务 `apply_patch` 与成组撤销、`stage_patch` 与选块复验、写后 Python 语法检查；Python（`basedpyright`）/ TS（`typescript-language-server`）stdio LSP 写后增量基线差分诊断（落盘与取消解耦、6s 共享预算、5 文件/15 条上限）；断网 Docker 执行器与 `SnapshotCache` 增量快照、作用域测试授权复用、统一终态交付校准 `reconcile_final_verification()`。 | LSP 独立受限隔离容器（C1）留作 P2 独立专项；全套配置开关见 [USAGE.md](../USAGE.md#harness-增强能力与开关速查)。 |
| 安全边界与联合恢复 | P0.1 隐式工作区 `stellarweaver.toml` 默认隔离（`--config`/`--trust-workspace`）、精确控制路径保护、四入口能力快照、17 对离线安全矩阵（`0/17` 未授权副作用、`11/11` 拦截、`17/17` 合法通过）；P0.2 五类中断恢复判定、旧审批与失效授权回收、独立 PG17 + 状态卷联合备份演练（17 表强制 RLS，跨租户 0 行）。 | 外部安全套件（`CodeIPI`/`RepoGuardBench`）处于准入评估阶段（C4）；联合演练规程见 [DATABASE.md](../DATABASE.md#独立联合恢复演练)。 |
| 评测体系与防漂移门禁 | SWE-bench Lite `dev` 23 题收官归档（原始 `9/23`，有效 `9/15 = 60.0%`）；TB 4.1 Harbor `0.25.0` 原生 `terminal-minimal` 单 `bash` 适配、严格 `TrialLock`、`ctrf.json`、v2 用量溯源、`PrefixCacheAuditor`、Critic Phase 1、`verified_warnings`、`always_report`（含三题小试 `2/3`、`fin-saccr-rwa` 再次达到 `24/24`）与 `evidence_v2`（1017 首轮单次 `5/19`，**2026-12-20–21 `1214` Fullpower + `evidence_v2` 全量 19 题单次 `13/19 = 68.4%`**，详见 [TB4.1_EVAL-V2.md](../TB4.1_EVAL-V2.md)）；跨版本离线回归 `@pytest.mark.eval_regression` 经真实 `Harbor.run()` 与 `swebench.solve_task()` 冻结 11 份三层旧基线（零改写）+ 3 份独立 `eval_regression_v2` 脱敏快照，累计覆盖 C01–C20、G01–G10、独立冻结合成变体及 F01–F15 故障注入。 | `1214` 无 Critic 纯主线基线与留出集（A1）、Harbor 重评小试（A2）及 Critic 降本与探针修复（A3）见 [ROADMAP.md](../ROADMAP.md#暂缓与不列入当前路线图的事项)；复现命令见 [EVALUATION.md](../EVALUATION.md#复现入口)。 |

---

## 对代码评测体系整体提升任务的两轮审查缺陷修复与收官（2026-12-19）

> 归档总账 [HISTORY.md](HISTORY.md)（§10）与 [DESIGN_HISTORY.md](DESIGN_HISTORY.md)（§6.6）记录于 P2.1 初版节点（`31 passed`、`5/5` 配置基线、`724 passed, 5 skipped`）。此后针对两轮独立外部代码审核与进程内故障注入（Mutation Testing）暴露的测试盲区、假阳性与边界缺陷，在**保持 `src/` 评测核心代码、`deploy/` Harbor YAML 与既有 `config_sha256` 零改动**的前提下完成了全部修复并正式收官。

### 第一轮审查修复：消除入口旁路、SWE 隐式拒停与跨版本假阳性（3 P0 + 5 P1 + 4 P2）

针对初版存在的 6 类变异漏报（`Harbor.run` 失效、流式关闭、Critic `stall_rounds` 漂移、Provider 外发 System 消息被改写、压缩多丢 1 轮历史、SWE 正常用例静默 `denied`）逐项根治：

- **P0.1 贯通真实评测入口，消除手动重装旁路**：TB 4.1（`fast19` / `shared-shadow` / `shared-active`）全部改走真实 `StellarWeaverHarborAgent.run(instruction, env, ctx)`，并验证 `manifest.json`、`AgentContext` 回填与 `SessionStore.open(session_id)` 真实事件回读；SWE `baseline` / `full` 全部改走真实 `swebench.solve_task(...)`（不再绕过真实 Adapter 手动拼接 `completion_critic` 或 `build_terminal_agent`）。
- **P0.2 修复 SWE 正常用例隐式权限拒绝缺陷**：初版测试遗漏 `policy_file`，导致 `swe_full` 正常用例里 `run_visible_tests` 实际返回 `denied`（`Operation is outside the frozen benchmark policy`），却因 `benchmark_allow_denied_tool_continue=True` 仍以 `completed` 假绿通过。现经真实 `swebench.solve_task()` 生成冻结 `policy.json` 授权，`RecordingCommandRunner` 返回与 `execute_command()` 匹配的完整契约结构，强断言 `runner.call_count == 1`、精确 `argv`/`cwd`、`status == "ok"`、`exit_code == 0`、无意外 `denied` 及第 3 次外发请求与 `Derived tool evidence` 均携带通过结果；独立拒停回归显式构造空授权 `grants: []` 并断言 `status == "denied"` 且 `runner.call_count == 0`。
- **P0.3 冻结完整 DeepSeek 外发 HTTP 请求包（新增 Wire 基线层）**：新增 `tests/fixtures/eval_regression/wire/` 下 5 份规范化请求包基线（`tb41_fast19`、`tb41_shared_shadow`、`tb41_shared_active`、`swe_baseline`、`swe_full`），仅归一化随机 `operation_id`/`duration_ms`/`wall_seconds_remaining`/临时路径与 scratch ID，跨版本冻结全部顶层键、System Prompt SHA-256、动态 `task_evidence`/`budget_guidance`、`reasoning_content`、工具调用与返回、完成提醒与 Critic 回传正文。
- **P1.1 冻结压缩历史保留结果与真实 Profile 压缩（新增 Compaction 基线层）**：新增 [context_compaction.json](../../tests/fixtures/eval_regression/context_compaction.json)，取代初版同版本重复自比，跨版本冻结 `cd1ca7c` 临界压缩结果（`355,533 -> 234,673`、保留工具 ID `7..19`、丢弃 `0..6`、`projection_sha256`）及 `tb41_fast19` / `swe_baseline` / `swe_full` 携带真实 System Prompt 与工具 Schema 调用 `ContextManager.build()` 的跨阈值压缩结果。
- **P1.2 补齐全部有效参数冻结（配置基线升至 `schema_version=2`）**：移除“与当前默认值一致即过滤”的漏检逻辑；显式分类 `HarnessConfig` 全部非布尔字段（配完备性单测防新增未分类字段漏网），无条件冻结 `fresh_context_critic_stall_rounds`、`stream_repetition_max_retries`、SWE 探索预算、Critic 分模式上限、`request_timeout_seconds`、`model.effective_stream` 与 `ExecutionConfig`，同时保持对未来默认 `False` Web 布尔开关的免误报兼容。
- **P1.3 用真实进程内故障注入替换形式化负例**：剥离 `diff_snapshots()` 独立单测，新增 10 项真实 `monkeypatch` 故障注入直接作用于生产调用路径并经正常基线断言验证失败；独立外挂脚本复测上述 6 类变异在排除 `test_mutation_*` 后被正常回归用例 **6/6 全部检出**。
- **P1.4 强化 Critic 收据结构、16 条截断与共享预算对账**：在真实 HTTP 外发请求中核验 `verified_receipts:`、`- receipt [call_id] exit_code=... cmd=...`、`output_excerpt:`、未匹配收据（`critic_b2`/`critic_noise`）彻底剥离与单次注入；补齐 16 条阻塞发现跨双探针 `<= 3600` 字符截断端到端测试；明确断言 `critic.skipped` 精确原因 `insufficient_model_calls`；全量核对 Parent / Critic / Post-Critic 模型调用、工具调用（含 `submit_critique`）及 Token 归集（与 `AgentContext` 一致、零重复计账）。
- **P1.5 收紧多轮轨迹、重试与 v2 估算断言**：锁定重复失败精确终止态（`run_status == "failed"`、`reason == "6 identical tool failures"`、3 次 `repair.soft_guidance`）；锁定 503 零字节断连（`failed_estimated_input_tokens=1648`、`failed_estimated_output_tokens=0`）、缺失 usage 轮次估算标记与正常轮次实报 `520 / 25` 的 v2 分桶口径。
- **P2.1–P2.4 工程隔离与溯源**：[refresh_baselines.py](../../tests/fixtures/eval_regression/refresh_baselines.py) 优先通过 `shutil.which("git")` 查找 Git，记录 40 位完整 SHA、`eval_source_dirty` 与依赖版本并覆盖三层 11 份基线；Harbor YAML 校验单 Agent 与类名、缺 PyYAML 显式 `skip` 对照；移除 `sys.path` 注入与通用名 `harness.py`，迁入规范包 [tests/_eval_regression/support.py](../../tests/_eval_regression/support.py)（[pyproject.toml](../../pyproject.toml) 新增 `pythonpath = ["tests"]`）并以 `offline_litellm_env()` 作用域恢复环境变量不泄漏全局；同步修正 [EVALUATION.md](../EVALUATION.md#跨版本评测行为一致性离线回归) 与归档验收锚点。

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

### 全仓四域 P0–P2 工程加固、GPT 可采纳项与本地 G5 重部署（2026-12-22）

在 `7f03ff2` + Web/CLI 交付 P0 基础上完成全仓四域（Runtime 核心、Critic 与评测计费、Web 后端与安全、前端/CI/文档）集中加固，并同步落地上下文证据优先摘要与确定性历史召回工具 `recall_evidence`、CLI 资源清理一致性，严格保持冻结评测配置与 11 份三层基线零改动：

| 验收维度 | 已验证行为与改动 |
| --- | --- |
| Runtime、工具与 CLI | 修复无运行预算模式下 `Retry-After` 无限等待、`complete()` 关思考时误报 DeepSeek `reasoning_content`、Gemini 网页搜索移除对 `openai` 私有 `_client` 依赖并统一关闭自建 `httpx.AsyncClient`；写入锁延后至审批通过后获取；`SessionStore` 开启 `busy_timeout=5000` / `synchronous=NORMAL`、新增 `latest_event_seq()` 并修正 `bash`/`run_tests`/非只读远程 MCP 中断恢复为 `unknown`；LSP 补齐 `_send_lock` 与旧诊断防竞态；`RepoMap.build()` 卸载至线程；`cli.py` `resume`/`chat` 补齐 `registry.aclose()` 与 `extension_manager.aclose()` 嵌套清理。 |
| Critic 与评测计费 | 修复 `critic.py` `runtime_inconclusive` 静默丢弃 `cov_records` 与无分隔符非零探针退出码被吞的缺陷；v2 探针单行脚本支持 `python3`/`python` 回退；`submit_critique` 增加连续拒收熔断上限；新增 `shell_ast.py` 识别显式 `set -o pipefail` 管道防误降级；拆出 `harbor_pricing.py` 按真实模型家族计费（非 DeepSeek 返回 `None`）。 |
| Web 后端、安全与可观测性 | 收紧 `ModelConfig.base_url` 明文 HTTP 主机/认证校验与 `sanitize_public_url()` 私网/环回/元数据 SSRF 防护；将全部 `SW_WEB_*` 环境变量统一收敛至 Pydantic `web/settings.py` 单一事实源，内化 19 项无冲突成熟能力（含 `scoped_test_grants`、`recall_evidence` 与 `max_length_continuations=3` / `3/6` 重复失败阈值 / `max_retries=4`）为 Web 项目任务默认开启、纯对话自动保持轻量、`SW_WEB_DEVELOPMENT_TOOLS` 保持固定 `@sha256:` 安全约束，精简三份 Compose 文件 41 行冗余开关透传并将数据库连接池参数接入 `db.engine_for()`；新增 `web/observability.py`、扩容 PG 连接池与独立迁移超时；`worker.py` 隔离单任务异常并增加 30s 僵尸任务回收；`journal.py` 将重 I/O 移出 `FOR UPDATE` 行锁；`oidc.py` 改为最旧条目淘汰防 503 DoS；`app.py` 补齐 `tav_search` 来源透出、SSE 自适应退避与并发上限、注册/登录限流、安全响应头、`/readyz` 与 `/metrics`；Compose 增加 `no-new-privileges:true` 与 `worker` 健康检查。 |
| 上下文、前端、CI 与包装 | `streaming.py` 复读检测改为 4096 字符 O(1) 滑动尾窗；`ContextManager.build()` 预计算消息字节（跳过临时摘要防 `id()` 复用，逐字节对齐冻结基线）并在日常模式启用 `evidence_priority` 扩展工具摘要；新增 `context/recall.py` 确定性召回工具；Web 项目模式与交互 CLI 新增 `pin_repo_map_in_prefix`（将 `RepoMap` 固定在前缀指令区跨回合复用，消除粘性模式下每轮尾部 `cache.prefix_diverged` 并保持 `swe_full` 冻结基线零漂移）；验证/验收管线（`verification_receipts.py`、`acceptance.py`、`delivery.py`、`requirement_gate.py`）支持断网沙箱 `run_python_snippet` 的 AST 真实断言校验（须含真实 `import` + 非常量 `assert`，拦截纯打印/`assert True` 造假）、跳过“验证状态为未确认”状态回显误抽，并在发现 `Ran 0 tests` 时引导改用断言验证而非循环重跑空 `unittest`；前端增加 `ErrorBoundary`、SSE `rAF` 批渲染、隐藏页签停轮询、4 个次级视图 `React.lazy` 懒加载、`aria-live` 及跨平台 Playwright 配置；`benchmark-site` 脱敏泛化与 Markdown XSS 加固；新增 `.github/workflows/ci.yml`、`LICENSE`、`CONTRIBUTING.md`、`tests/conftest.py` 与 `tests/unit/test_audit_p0_p1_fixes.py`（22 项定向回归）。 |
| 离线门禁与线上 G5 验活 | `ruff check src tests benchmark-site/scripts` 0 错、`mypy src/stellarweaver`（130 文件）0 错、`git diff --check` 0 错；全量 `tests/unit` 首轮 `897 passed, 6 skipped, 10 failed`，3 处根因修复后定向复测对应 6 个测试文件全绿（`82 passed, 1 skipped` + `24 passed`），完整 `pytest -m eval_regression -q` **`158 passed, 1 skipped`**，`refresh_baselines.py` 干跑 **11/11 PASS**；`frontend` 与 `benchmark-site` 均构建通过；`Dockerfile`/`.dockerignore` 补齐 `LICENSE` 后完成本地 G5 四层 Compose 原地重建，`api`/`worker`/`executor`/`db` **4/4 healthy**，`127.0.0.1:8787` 的 `/healthz`、`/readyz`、`/metrics` 与安全响应头均已在线验活。 |

---

### Web 和 CLI 工程交付 P0（2026-12-22）

[具体任务与源码索引](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md#delivery) · [用户操作与预算配置](../USAGE.md)

本批在 `7f03ff2` 基线上实施。Web 项目任务、CLI `exec`、`chat`、`resume` 显式启用终态验收。普通聊天、撤销、独立复验沿用原路径。没有修改评测 YAML、冻结样本、共用 HarnessConfig 默认值或 Critic 策略。

| 验收点 | 已验证行为 |
|---|---|
| 验证语义 | Git 查询、打印通过文字、全跳过、零测试均无法单独证明通过。真实失败跨编辑保留。显式 Python 断言检查仍能支持对应局部验证 |
| 生效顺序 | 已注入的新增验证要求只接受生效后的检查。之前违反禁测约束的记录保留。终态计算不重开采样 |
| 版本与中断 | Web 先按交付报告和最终状态校准，再在同一事务写入验收与收据。保留原有队列决策。CLI 使用可观察的本轮操作，恢复时不会把历史成功直接升级为当前通过 |
| 消费端 | 初始任务与追加指令分别标记。支持定位过期检查、保留已有草稿、刷新和乱序事件去重。CLI JSONL、SQLite 回放、Web JSON 和 HTML 导出均保留结构化结果 |
| 运行收据 | 统计请求、探索、工具、计划与审批，分开记录实报、估算和缺失的用量。汇总最多扫描 20,000 条所选事件，并独立取最新终态。通过把上限设为 1 验证尾部可达性 |
| 软预算 | 假时钟覆盖审批扣时、重复计量、调低目标、恢复和缺价。数据库覆盖初始提交去重、版本竞争、终态拒绝和非指令事件。没有启用 Web 硬限额 |

#### 本机离线复核结果

| 复核范围 | 结果 |
|---|---|
| 完整单元测试 `pytest -q -rs tests/unit` | 888 通过，6 跳过。5 项涉及 Windows 符号链接权限，1 项依赖 POSIX 文件权限 |
| 单独运行 `pytest -m eval_regression -q` | 158 通过，1 跳过。与上行有重叠，不合并计数。冻结评测样本和 YAML 未重写 |
| PostgreSQL 17 集成测试 | `test_web_inputs.py`、`test_web_model_selection.py`、`test_web_recovery_consistency.py` 共 23 通过。在临时数据库完成迁移和验证，容器已移除 |
| Edge Playwright 模拟接口 | 22 个不同用例通过。覆盖验收和软预算、运行中输入、实时计划和 Diff、模型选择、桌面与移动端布局、工作台兼容。验收两例在增加证据定位断言后复跑，按唯一用例计数 |
| 静态与构建 | Ruff、mypy、前端 TypeScript 和 Vite 构建通过。主 JavaScript 包约 532 kB，Vite 提示超过 500 kB |

复跑过程修复了 CLI 显式断言检查的兼容性和测试替身缺少预算读取接口的问题。仓库内临时目录影响非 Git 工作区用例，沙箱内本地 Git 克隆受限，并发复测曾触发时间探针失败。上表采用系统临时目录、独立测试库和串行复跑的最终结果，未放宽断言和超时。

**证据边界**　每轮明细最多展示 64 项要求、64 项检查，每项要求最多关联 8 条操作，另记省略数量。未采集的计数和不可靠的范围不作为完整证据。收据汇总上限与原始导出上限独立，超大导出仍沿用既有拒绝机制。预算按请求边界刷新，费用依赖运维提供的生效价格。测试使用脚本模型和隔离环境，未发布工作台，未接入真实收费模型或重跑基准。


> 本节自 2026-12-20 起按实际交付顺序追加新的验收条目；2026-12-19 及之前的完整逐批次证据请查阅 [archive/ACCEPTANCE_2026-12-19.md](ACCEPTANCE_2026-12-19.md)、[archive/HISTORY.md](HISTORY.md) 与 [archive/DESIGN_HISTORY.md](DESIGN_HISTORY.md)。

### Terminal-Bench 4.1 两组独立实验与第三轮复审（2026-12-20）

本次使用 Harbor `0.25.0` 和 DeepSeek Flash。两份配置沿用 `fast19` 的题目和顺序，使用独立输出目录。尚未调用真实模型或生成新的官方分数。

| 模块 | 已验证行为 | 证据 |
|---|---|---|
| Fullpower | 可选 `update_plan`、交付前验证提醒、80% 时间提醒与防锚定提示。Critic 使用 `verified_warnings`。 | [配置](../../deploy/harbor-tb41-fullpower.yaml) · [11 项离线测试](../../tests/unit/test_tb41_fullpower_enhancements.py) |
| 全结果回传 | 独立会话按公开任务及 T0 来源标签检查候选。审计和预算允许时回传 PASS、混合 FAIL 或未决报告。无有效 Bash 收据时只转发运行时事实。每条发现使用内部 ID 直接绑定同轮证据，回传上限 3600 字符。 | [配置](../../deploy/harbor-tb41-fast19-always-report.yaml) · [核心测试](../../tests/unit/test_tb41_critic_always_report.py) |
| 有条件二审 | R1 审计通过、实际注入且主模型响应后，只有确认交付物变化且预算充足才启动 R2。范围不确定时保留 `unknown`。R2 先独立检查，再按条件提供历史线索。最多两轮。 | [候选比较器](../../src/stellarweaver/runtime/critic_always_report.py) · [审查执行器](../../src/stellarweaver/runtime/critic.py) |
| 报告与看板 | 保存 `critic/r{k}.json`、`critic/index.json` 与 `trial-report.json`。分别追踪注入、父请求、响应和用量。实验记录兼容旧策略、缺失字段和“全部有效审阅回传”标签。 | [报告与故障注入测试](../../tests/unit/test_tb41_critic_always_report_ops.py) · [看板回归](../../frontend/tests/experiment-dashboard.spec.ts) |

#### 离线验证

- 提交前复跑 `pytest -m eval_regression -q`，112 项通过，包含旧套件 47 项和新策略 65 项。新策略覆盖 C01–C20，含 20 项故障注入和 [3 份独立样本](../../tests/fixtures/eval_regression/always_report/)。旧冻结文件无差异。
- Fullpower、原有 Critic 和实验记录合计 66 项通过。另从仅含 Fullpower 改动的暂存快照独立复跑 11 项，全部通过。前端 `tsc --noEmit`、Edge Playwright 实验看板 3 项及 `git diff --check` 通过。
- 实施阶段记录的全量单测为 816 项通过、5 项跳过，跳过项涉及 Windows 符号链接和 POSIX 权限。实施阶段的 Ruff、mypy、Vite 构建及 11 份旧基线干跑通过。
- 第三轮复审在模拟 Harbor 入口复现了未知文件删除、混合变化和有效补修。前两例跳过 R2 并保留 `unknown`，补修例完成两次注入。注入 0.8 秒探针延迟后，正常启动二审的分轮耗时对账通过。
- Docker 预检覆盖 19 题，单容器最大要求 8192 MiB，本机当时上限 9.71 GiB，并发 1。此项只检查容量，未加载真实任务或执行评分。

#### 小试范围与待修边界

按[任务书](TB41_CRITIC_DESIGN.md#pilot)先验证三道交付范围明确的题目。当前仍共享任务容器。安装目录源码、目录下默认过滤的文件和题面提到的禁止路径需要单独核对。跳过二审时的耗时归属及缺失 Manifest 身份的处理仍待完善。正式扩跑前复核这些边界，所有定向试次单列，保留原有历史成绩。

### Terminal-Bench 4.1 试跑后证据化二版（`evidence_v2`）离线实现与验收（2026-12-20）

基于[三题小试复盘](TB4.1_EVAL.md#54-always-report全结果回传--条件二审3-题真实模型小试归档2026-12-20)与[试跑后实施计划](TB41_CRITIC_DESIGN.md#evidence-v2)，在不改动任何既有评测模式、旧 YAML 与 11 份旧冻结基线的前提下，通过独立开关 `fresh_context_critic_review_profile=evidence_v2`（协议 `always_report_v2`，实验配置 [harbor-tb41-fast19-always-report-v2.yaml](../../deploy/harbor-tb41-fast19-always-report-v2.yaml)）完成全部遗留审计项（L1–L5）、P0.1–P0.3 与 P1.1–P1.5 离线实施，真实评测仍需单独授权。

| 模块 | 已落地改进 | 核心证据 |
|---|---|---|
| **L1–L5 遗留边界收口** | 7 角色路径子句解析隔离禁止/引用路径，探针遍历前剪枝且用 `O_NOFOLLOW`/`fstat` 防符号链接逃逸；支持目录级交付和可信执行方明确授权的安装目标。仅提及包名不会扩大读取范围，目标缺失时保留覆盖未知；Manifest 严格校验非空 JSON、`session_id`、protocol 与 digest；R2 跳过准入独立记入 `declined_admissions` 并按单调时钟全区间对账；L5 v2 命令分类器分离执行类型与证据强度并识别 `environment_fault`/`assertion_or_counterexample`/`ambiguous_nonzero`。 | [critic_always_report.py](../../src/stellarweaver/runtime/critic_always_report.py) · [critic_evidence_v2.py](../../src/stellarweaver/runtime/critic_evidence_v2.py) · [terminal_bench.py](../../src/stellarweaver/evals/terminal_bench.py) |
| **P0.1–P0.3 证据链、R2 独立性与父争议闭环** | 显式公开要求覆盖清单（`requirement_coverage` + `checkpoint` 计划/观察记录），核心要求缺口禁标 `PASS`；R2 两阶段延迟注入历史线索（仅在计划登记且首个相关观察完成后解锁，记录 `independence_timeline`）；主 Agent 逐条处置解析（`accepted_and_fixed`、`disproved_with_evidence`、`disputed_reproduced`、`unresolved_kept`）落盘 `critic.parent_dispositions_recorded`，整题最多 1 次有界合并追问且不触发 R3。 | [critic_evidence_v2.py](../../src/stellarweaver/runtime/critic_evidence_v2.py) · [critic.py](../../src/stellarweaver/runtime/critic.py) · [loop.py](../../src/stellarweaver/runtime/loop.py) |
| **P1.1–P1.5 短收据、高密度回传、耗时口径、变动分类与 R2 预算** | 本轮短收据别名 `R{k}-E{i:03d}`（跨轮拒收）、精确行段摘录、压缩后有界索引刷新与分型拒收统计；回传预算扩至 6400 字符（15% 风险预留、原子发现块、区分省略与字段截断）；新增严格互斥 `post_critic_parent_review_wall_seconds` + `critic_admission_wall_seconds` 并保留旧 `post_critic_parent_wall_seconds`（Web/前端脱敏展示）；无执行静态变动分级（`identical`、`auxiliary_only`、`docs_or_format_possible`、`source_or_behavior_possible`、`structured_data_or_formula`、`mixed`、`unknown`）；5 维 R2 风险分层自适应预算（不侵占父预留）。 | [terminal_experiments.py](../../src/stellarweaver/web/terminal_experiments.py) · [experiment.tsx](../../frontend/src/experiment.tsx) · [v2 脱敏快照](../../tests/fixtures/eval_regression_v2/) |

#### 离线验收结果

- **专项与全量单测**：`pytest -m eval_regression -q` **158 passed, 1 skipped**（新增 `test_tb41_critic_evidence_v2.py`、`test_tb41_critic_evidence_v2_faults.py` 与 [test_tb41_critic_evidence_v2_hardening.py](../../tests/unit/test_tb41_critic_evidence_v2_hardening.py)，覆盖 L1–L5、P0.1–P0.3、P1.1–P1.5、G01–G10、独立冻结合成变体 `checksum_transform` 与 **F01–F15** 进程内故障注入全检出）；全量 `pytest tests/unit -q` **863 passed, 6 skipped**（跳过项均为 Windows 非特权符号链接与 POSIX 权限测试）。
- **旧基线与静态检查**：`tests/fixtures/eval_regression/refresh_baselines.py` **11/11 PASS** 且 `git diff --stat -- tests/fixtures/eval_regression/` 为空；`ruff check src tests` 0 错、`mypy src`（123 文件）0 错、`git diff --check` 0 错；新增生产差异零已知题名/官方测试名/`.validation/` 依赖。
- **前端构建与隔离 E2E**：`npm --prefix frontend run build` 通过；隔离 Vite 开发服务、模拟 API + Edge Playwright 执行 `tests/experiment-dashboard.spec.ts` **4 passed**（覆盖互斥主 Agent 复核耗时、混合账本子集标注及历史旧口径回退）。
- **既有 pilot3 只读对照验证**：只读执行 `terminal_bench summarize .validation/tb41-pilot3-always-report/2026-12-20__10-06-58 --json` 验证兼容旧字段 `post_critic_parent_wall_seconds=1041.109s` 不变，新互斥字段 `post_critic_parent_review_wall_seconds=206.923s`（`basis=ledger_disjoint`、`covered=3`）与 `critic_admission_wall_seconds=0.655s` 精确吻合。

#### 12 月 20 日补充复审与验收

- **版本与采样**。旧版配置省略 profile，`evidence_v2` 需要显式启用。核对旧版实际发送的候选脚本、分层配置身份及混合批次。生成候选、审计前和审计后的 v1/v2 脚本分别通过 Ruff 的 Python 3.10 与 3.11 语法检查。未在这两个版本的解释器上实跑容器。
- **独立审查**。用当前轮次的调用 ID 和操作 ID 关联实际 `tool.completed` 序号。登记前取得的收据不能用于观察、终审或降级恢复。终审按登记的需求原文、类型、重要性与来源核验，每张发现收据独立保存摘录。历史线索只在计划与相关观察均成立后开放。命令与需求的关联仍含启发式判断，不能证明语义正确。
- **父复核**。父循环初始化时保留 Harbor 注入的候选对比回调。只有实际展示过的发现才需要处置。修复需要明确引用父工具收据、确认交付物变化及通过修改后补验。两轮合成路径实际断言 `accepted_and_fixed` 的对应收据为 `p_ver`、验证状态为 `verified`、二审后继续修改时最终覆盖为否。其余追问有界，整题最多一次。
- **预算与时间**。R1 以首次生成终审的模型请求前快照为取证基准，首次提交工具计入首次提交。干净提交的重试模型与工具计数均为 0，插入两次拒收后均为 2，取证仍为 2 次模型请求、900 输入和 100 输出 token。混合提交与继续取证无法可靠拆分时回退共享上限。对含分项总计的新账本复算各窗口，缺口超过 5 秒或多计超过 0.5 秒时拒信。
- **泛化检查**。G07 互换标签、工作区名称与父备注，要求两组都因候选未变化跳过 R2，避免两次范围错误也能通过。G08 仅翻转公开约束；同一个模拟模型解析真实请求和模拟工具输出，正反两组都再次交换标签。检查本轮新增生产代码，未匹配本地题单名称、合成测试约束标识或历史耗时常量。这个检查不排除所有隐性偏差。
- **历史命令重放**。只读提取三题六个 Critic 会话的 145 条 Bash 完成事件。与旧分类器相比，49 条证据强度不同，其中 47 条下调、2 条上调。命令分类变化数不能当作纠错数。输出过滤管道或兜底命令可能遮蔽原始退出状态，记为 `masked_exit` 时不得据此声称功能补验成功。静态读取返回的真实内容仍可供审阅。
- **范围与顺序**。全量单测通过后，进一步收紧组合命令退出状态与 G07 准入断言，复跑 `eval_regression` 和静态检查。同步更新独立 v2 提示与回传模板指纹，原 11 份冻结基线、旧版 YAML 和历史作业保持原样。看板使用隔离 Vite 和 Playwright 拦截的模拟接口，未验证在用数据库或部署。

下一步建议先冻结代码、配置和留出题单，做小规模跨类型实测。三题历史成绩属于 v1，离线证据不足以推断 v2 提分或直接扩大到 19 题。

### Terminal-Bench 4.1 V2（`DeepSeek-V4.1-Flash-1214`）全量 19 题实测验收（2026-12-20–21）

- **实测批次**：配置 [harbor-tb41-fast19-v2.yaml](../../deploy/harbor-tb41-fast19-v2.yaml)（Fullpower 父增强 + `evidence_v2` Critic，代码提交 `7c9f373`，`config_sha256=bf3b73d7498a...`），Job ID `0866ab70-ca38-48bb-947c-95582d1cec96`，归档于 `.validation/tb41-fast19-v2/2026-12-20__16-16-13`，总壁钟 `15h 01m 19s`，完整报告见 [TB4.1_EVAL-V2.md](../TB4.1_EVAL-V2.md)。
- **核心成绩与同版本官方对照**：
  - 官方 `TrialLock` 分母校验全绿（`lock_status=valid`、`observed_receipts=19/19`、`batch_complete=true`、`exceptions=0`、`timeout=0`）；
  - 本次 `1×` 实测通过 **`13 / 19（68.4%）`**（原 1017 首轮 5 题 `5/5` 零回退，净新增 8 题，其中 `hof-topology-interpenetration`、`production-planning`、`vba-userform-port` 由 Critic R1/R2 实锤抓出缺陷并由父修复翻盘，0 误修）；
  - 对照 Harbor Hub 官方 **DeepSeek V4.1 Flash 1214** 榜单（`claude-code@2.1.346`, `max`：66 题总榜 **`57.0% ± 3.6%`**，同 19 题子集 **`60 / 95 = 63.2%`**、期望 `12.0 / 19`），本次高出同版本官方期望 **`+1.0` 题（`+5.2 pp`）**。
- **遥测、对账与暴露出的后续工程优化项**：
  - 全批 `unexpected_prefix_divergences=0`、缓存命中 **`98.05%`**（`633.33M / 645.92M`）、标准价总费 **`$18.5745`**（Pre-Critic 父 `$8.2347` / Critic R1+R2 `$9.0920` / Post-Critic 父 `$1.2478`）、`reconciliation_ok=19/19`、`wall_seconds_reconciliation_ok=19/19`、`persistence_ok=19/19`、`workspace_mutated=0/19`；新互斥父复核耗时 `3,004.452s`（`basis=ledger_disjoint`、`covered=19/19`，对比旧兼容口径 `8,967.282s`），回传注入率与父响应率均为 **`26/26（100%）`**。
  - 本批实测暴露 4 项后续降本与覆盖率优化点：① `shared` 模式下给单轮 Critic 增加软收敛与硬上限（控 `cad-model` / `hof` 长尾费用）；② 压降 `submit_critique` 校验重试（R1 总尝试 122 次，含 `satb` 32 次）；③ 增加无 `python3` 镜像（`react-lead-form` `exit 127` 致 `unverified`）的 `sh`/`node` 探针兜底与大文件/大仓库元数据指纹过滤（恢复 `provenance` 与 R2 覆盖率）；④ 优化 `python - <<'EOF' ... | tail` 只读验证命令识别与多 blocking 摘录压缩。
