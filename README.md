# StellarWeaver

**面向 Git 项目的本地 Coding Agent 与评测 Harness。**

在 React 工作台提交项目修复任务，Agent 会自主定位源码，默认在当前线程的隔离 Git worktree 中编辑、在断网容器中验证，并交付可逐块审阅的补丁；本机可信环境也按需支持隔离写回、历史文件交付与受控直接编辑原项目。工作台同时支持无项目对话、运行中补充与排队追问、任务验收、失败本地恢复及历史回放。CLI 与评测入口共用同一套 Python Agent 运行时，兼顾终端交互、自动化脚本与离线防漂移复现。

**Python · React · FastAPI · SQLite / PostgreSQL 17 · Docker** · **[Terminal-Bench 4.1 在线评测展示站](https://lyx0902.github.io/StellarWeaver/)**

[核心能力](#核心能力) · [项目状态与代表性成果](#项目状态与代表性成果) · [工作原理](#工作原理) · [快速开始](#快速开始) · [数据库与部署](#数据库与部署) · [核心配置速查](#核心配置速查) · [任务管理与开发门禁](#任务管理与开发门禁) · [模块文档](#模块文档)

## 三步体验 Web 工作台（Windows，v1.0.1 源码）

1. 安装 Git，启动 Docker Desktop（Linux 容器，Compose 2.24.4+），下载本仓库并在根目录打开 PowerShell。
2. 运行 `.\scripts\setup.ps1`，选「离线体验」自动创建示例项目，或选「日常开发」配置在线模型。首次构建需要联网，离线体验不调用模型服务。
3. 浏览器打开后注册本机账号，选择项目，提交第一条任务。默认不写回原项目。

日常使用可运行 `.\scripts\start.ps1`、`.\scripts\status.ps1` 和 `.\scripts\stop.ps1`。已有安装无需重新初始化。[向导与常见问题](docs/USAGE.md#windows-首次启动向导) · [手动配置](docs/USAGE.md#新机器首次配置) · [CLI 快速开始](#快速开始)

## 核心能力

| 能力 | 实现方式 |
| --- | --- |
| 仓库导航、事务编辑与 LSP | 全文搜索、Python AST 定义/引用/相关测试导航（>100 文件字节预筛与元数据缓存）、导入加权 RepoMap；支持多处精确编辑 `edit_file`（≤64 处）、跨文件事务写回 `apply_patch`（≤12 文件）、4 路保序只读并发、3 路滑动只读探索子 Agent（`delegate_exploration`）、写后 Python 语法检查与 Python / TypeScript stdio LSP 增量差分诊断。 |
| 工作台交互与多模型配置 | 账号登录、多项目分组、线程归档、无项目纯对话、运行中「立即补充 / 排队追问」、实时任务计划（`update_plan`）与 1.5s 有界实时 Diff。按轮切换 **DeepSeek Flash**、**Gemini 4 Neon** 与 **Gemini Helium**（含原生思考档位、退役模型保护）；提供账户/项目两级偏好设置、个人 API 密钥 AES-256-GCM 加密保存、能力预设与最近 30 次配置历史。 |
| 权限守卫与断网隔离验证 | 统一 L0–L3 风险分级与不可绕过路径守卫。工作台可写项目默认 `auto`（可切「只读」或「修改」），支持单次原子审批与沙箱测试作用域授权复用；验证由独立 `executor` 通过内容增量快照在一次性断网 Linux 容器中运行，CLI 支持 `read-only` / `ask` / `workspace-edit` 及未授信工作区 TOML 隔离。 |
| 四种交付与受控直接编辑 | 默认按文件或改动块审阅、发送局部反馈、独立工作区复验、预检目标分支、下载已复验补丁并支持单文件/`apply_patch` 成组撤销；本机启用独立 `writer` 服务后，按项目可选手动/自动隔离写回、历史文件交付或受控直接编辑原项目，写前自动留存 `/recovery` 恢复副本。 |
| 任务验收、主回答保护与软预算 | 统一纯函数验证收据解析（`verification_receipts.py`）与终态只读验收（`acceptance.py`），清晰区分分析完成、修改完成、部分通过、完整通过与验证失败；设置页统一管理四档需求完成检查（`off` / `record_only` / `smart` / `strict`），配合统一主回答连续性裁决防止系统补充覆盖完整报告；Web/CLI 均支持可选单任务软预算（70%/80%/95%/100% 提醒，不强杀任务）。 |
| 上下文治理、缓存与扩展 | CLI/Web 默认 200k 窗口（长程预设 512k/64k），具备实报 Token 校准、粘性压缩检查点、最近 2 轮工具原文保护、35/65 双流截断、`evidence_priority` 压缩摘要、确定性证据召回（`recall_evidence`）与分页归档读取（`read_archived_output`）。支持 `ds_search` / `google_search` / `tav_search` 统一外发防护、共享/项目 Skills（普通对话跳过全局扫描）与 CLI 本地 stdio MCP。 |
| 等待可观测、故障恢复与导出 | 前端依据服务端事件时间展示主模型思考等待计时、HTTP 429 限流提示与退避倒计时；Web 保护单次 4 次 / 单轮累计 6 次自动重试 / 连续 5 次失败熔断，模型请求最终失败时零模型调用生成本地执行摘要并支持一键填入续接草稿。Web 用 PostgreSQL 17、CLI 用 SQLite v3 持久化，支持脱敏 **Markdown / JSON / 离线 HTML** 导出与独立联合恢复演练。 |
| 离线质量门禁与评测体系 | 内置跨版本评测行为一致性离线回归门禁（`@pytest.mark.eval_regression`，11 份冻结基线零漂移）与本地工具安全边界夹具。Terminal-Bench 4.1（Harbor 原生 `terminal-minimal` + Independent Critic）与 SWE-bench Lite `dev` 均已完成全量实测收官归档，配套静态 [评测展示站](https://lyx0902.github.io/StellarWeaver/)（[benchmark-site/](benchmark-site/README.md)）与 Web 全页实验看板。 |

## 项目状态与代表性成果

v1.0.0 的发布验收见[演进路线图](docs/ROADMAP.md#v100-发布前核对)。下表保留 **2026-12-23** 的历史验收数据，完整里程碑见[开发历史](docs/archive/HISTORY.md)、[第一期验收](docs/archive/ACCEPTANCE_2026-12-19.md)与[第二期验收](docs/archive/ACCEPTANCE_2026-12-23.md)。

| 维度 | 关键结果与基线口径 | 详细记录 |
| --- | --- | --- |
| **日常工作台与离线门禁** | 全量离线单测 **`997 passed`**，跨版本评测行为回归 `@pytest.mark.eval_regression` **`158 passed`**（11/11 冻结基线零漂移），一次性 PostgreSQL 17 集成（13 passed）与 Edge Playwright E2E（18 passed）通过；`ruff`、`mypy`、TypeScript 与 Vite 构建全绿，GitHub Actions CI 同步校验。 | [验收记录](docs/archive/ACCEPTANCE_2026-12-23.md) · [评测指南](docs/EVALUATION.md) |
| **Terminal-Bench 4.1 V2（收官）** | `DeepSeek-V4.1-Flash-1214` + Fullpower + `always_report` / `evidence_v2` 独立 Critic（[harbor-tb41-fast19-v2.yaml](deploy/harbor-tb41-fast19-v2.yaml)），在 `fast-agent` 19 题公开子集上单次（`1×`）通过 **`13 / 19（68.4%）`**（0 异常、0 前缀偏移、缓存 **`98.05%`**、标准价 `$18.57`、19/19 账本对账），高出同基座官方 Claude Code `1214 (5×)` 期望 `63.2%`（官方 66 题总榜 `57.0% ± 3.6%`）；Critic 实锤翻盘 3 题且 0 误修。 | [TB 4.1 V2 报告](docs/TB4.1_EVAL-V2.md) · [在线展示站](https://lyx0902.github.io/StellarWeaver/) |
| **Terminal-Bench 4.1 V1 与 Batch 1（归档）** | `DeepSeek-V4.1-Flash-1017` 首轮 19 题单次基线 `5/19（26.3%）`；经旁路前缀审计定位冗余与分叉后，Batch 1 在 7 近失 + 1 哨兵定点回归中将前缀分叉压至 **`397 → 0`**、缓存升至 **`98.90%`**、未缓存输入降 **`64.9%`**、总费降 **`11.7%`**。 | [TB 4.1 V1 报告](docs/archive/TB4.1_EVAL.md) · [23 题档案](docs/TB4.1_SUBSET.md) |
| **SWE-bench Lite `dev`（归档）** | 全量 23 题产出合法补丁，官方原始通过 **`9 / 23（39.1%）`**，剔除 8 题上游镜像损坏后有效通过 **`9 / 15（60.0%）`**，缓存 `86.67%`、闲时均摊 ¥0.20/题；不再推进 `test` 300 题。 | [SWE-bench 报告](docs/archive/SWEBENCH_EVAL.md) |

**v1.0.1** 面向个人本机部署。使用 CLI 可下载 [Wheel 与 SHA-256 清单](https://github.com/lyx0902/StellarWeaver/releases/tag/v1.0.1)，使用 Web 工作台请按标签源码部署。已有部署升级前建议完成[联合备份与隔离验证](docs/USAGE.md#本机备份与隔离验证)。详见[发行说明](docs/RELEASE_v1.0.1.md)和[演进路线图](docs/ROADMAP.md)。

## 工作原理

### 整体架构

```mermaid
flowchart TB
    CLI["CLI<br/>exec · chat · resume · 软预算"] --> Direct["CLI 装配<br/>未授信 TOML 隔离 · 终端审批"]
    Web["React 工作台<br/>项目任务 · 对话 · 设置 · 验收 · 审阅"] --> Queue["FastAPI · PostgreSQL 队列 · Worker<br/>+ Web 专属适配层（依赖注入）"]
    Eval["离线门禁与归档评测<br/>eval_regression · TB 4.1 V2 · SWE-bench"] --> Batch["Harbor 适配器 (terminal-minimal + Critic)<br/>SWE-bench 批量运行器"]

    Direct --> Agent["build_agent / build_terminal_agent<br/>共享 Agent 主循环（非 Web 零漂移）"]
    Queue --> Agent
    Batch --> Agent
    Batch -->|候选补丁 / 容器终态| Score["独立官方评分 / Harbor Verifier"]

    Agent --> Context["上下文与代码导航<br/>AGENTS.md · AST/RepoMap · 粘性压缩<br/>evidence_priority · recall_evidence"]
    Agent <-->|流式请求 · 重试 · 复读防护| Model["ModelProvider<br/>DeepSeek Flash · Gemini 4 Neon/Helium · FakeModel"]
    Agent <-->|工具与验收| Tools["ToolRegistry · PolicyEngine · LSP<br/>L0–L3 守卫 · 4 路读并发 · 只读探索子 Agent"]
    Agent --> Journal["RunJournal & 验收/软预算<br/>消息 · 操作 · 检查点 · 终态收据"]
    Tools --> Execution["隔离 worktree · 断网验证容器<br/>可选 writer（写回/直接编辑）· Harbor 容器"]
    Journal --> SQLite[("SQLite v3<br/>CLI 与评测")]
    Journal --> PG[("PostgreSQL 17<br/>18 表 · 17 表 RLS")]

    classDef core fill:#e8f1ff,stroke:#38639b,color:#172a47,stroke-width:2px
    classDef storage fill:#edf4f1,stroke:#527a69,color:#16382e
    class Web,Agent core
    class SQLite,PG storage
```

多种入口共用同一套 `Agent` 主循环、上下文治理与流式容错引擎：CLI、Web 与 SWE-bench 经 `build_agent` 装配完整工具面；Terminal-Bench 4.1 经 Harbor 原生适配器调用 `build_terminal_agent` 装配容器专用 `terminal-minimal` 单 `bash`（及 Fullpower / Critic）运行时。Web 专属逻辑（主回答连续性裁决、保守中文路径需求检查、动态尾部缓存审计、跳过验证归一、超长脚本前置拦截与模型断连恢复）全部通过 `Agent` 实例默认 `None` 的扩展插槽显式注入，确保 CLI 与评测入口零行为漂移。 [整体架构](docs/ARCHITECTURE.md#一系统全景与进程拓扑) · [共享隔离契约](docs/ARCHITECTURE.md#三共享-harness-runtime-与隔离扩展边界) · [共享装配入口](src/stellarweaver/runtime/service.py)

### 从工作台到 Agent Runtime

```mermaid
flowchart TB
    UI["React 工作台<br/>提交任务 · 立即补充 · 排队追问 · 个人/项目设置"]
    API["FastAPI<br/>认证 · 偏好与加密凭据 · REST / SSE · /readyz"]
    Queue[("PostgreSQL 17<br/>运行队列 · 偏好 · 凭据")]
    Worker["Worker + Web 专属适配层<br/>准备线程 worktree / 直接编辑 / 对话目录<br/>主回答保护 · 四档检查 · 断连恢复"]
    Agent["Agent 回合<br/>上下文组装 · 多模型调用 · 软预算 · 终态验收"]
    Subagent["只读探索子 Agent<br/>3 路滑动并发 · 私密上下文"]
    Guard["ToolRegistry & PolicyEngine<br/>只读 · auto · 修改 · 写后语法与 LSP"]
    Approval[("待审批操作<br/>单次原子授权与复检")]
    Worktree["线程 worktree<br/>隔离文件与 Git 操作"]
    Executor["Executor 服务<br/>增量快照 · 断网一次性验证容器"]
    Writer["Writer 服务（本机可选）<br/>隔离写回 · 历史交付 · 直接编辑<br/>恢复卷 /recovery"]
    Journal[("PostgreSQL 运行记录<br/>消息 · 事件 · 验收 · 补丁 · 用量")]
    Display["React 工作台<br/>流式回复 · 等待/重试计时 · 审批<br/>任务验收 · 改动审阅 · MD/JSON/HTML 导出"]

    UI -->|REST| API -->|事务入队| Queue -->|领取| Worker --> Agent
    Agent <-->|delegate_exploration| Subagent
    Agent <-->|工具调用与结果| Guard
    Guard <-->|需要时申请并消费批准| Approval
    Guard -->|隔离读写| Worktree
    Guard <-->|快照、受控命令与结果| Executor
    Guard -.->|直接编辑意图 / 写回请求| Writer
    Writer -.->|更新写回与恢复状态| Journal
    Agent -->|PgJournal · 验收与本地失败摘要| Journal -->|FastAPI 快照与 SSE| Display

    classDef entry fill:#dbeafe,stroke:#2563a5,color:#142c4c,stroke-width:2px
    classDef storage fill:#edf4f1,stroke:#527a69,color:#16382e
    classDef optional fill:#f8fafc,stroke:#64748b,color:#334155,stroke-dasharray: 4 3
    class UI,Display entry
    class Queue,Approval,Journal storage
    class Writer,Subagent optional
```

FastAPI 受理请求后在同一事务写入运行记录、队列与冻结的配置快照并返回 `run_id`，`worker` 独立领取执行。审批决定经 API 落库，等待中的 `worker` 核对操作指纹与适用指令指纹后继续推进；浏览器断线或刷新后可用原 `run_id` 读取快照并按事件序号 `seq` 补齐 SSE 进度。图中队列、审批、偏好与运行记录存于同一个 PostgreSQL 17 实例（`sw` schema）。 [Web 异步执行与调用链](docs/ARCHITECTURE.md#五web-异步执行写入链路与前后端契约)

### 任务提交、工作区隔离与偏好冻结

工作台用 `workspace_id` 区分项目与普通对话空间，用 `session_id` 标识一条线程，用 `run_id` 标识其中的单次任务、追问、复验、撤销或写回。FastAPI 核对成员身份、租户与项目授权，解析账户默认与项目级差异覆盖偏好（模型、思考档位、能力预设、四档需求检查、软预算目标、交付模式及已选技能版本哈希），在同一事务冻结快照后入队；相同请求 ID 重试幂等返回原运行。

| 入口与模式 | Worker 或 CLI 准备的执行环境与边界 |
| --- | --- |
| Web 项目隔离（默认） | 从源仓库已提交 `HEAD`（或可写回配置指定的当前工作区基线）在状态卷 `/state` 建立或复用线程 Git worktree，源项目对 `api`/`worker` 只读挂载。可写项目默认 `auto`（自动放行常规工作区编辑与登记的隔离验证），可切「只读」或「修改」（逐项审批）。 |
| Web 项目直接编辑（可选） | 仅本机启用 `writer` 与 `SW_WORKBENCH_DIRECT_EDIT=1` 且项目级显式确认后可用。读取走只读挂载，获准的文件修改交由独立 `writer` 直接落盘原目录并在 `/recovery/direct/<run_id>` 留存写前副本；测试与验证仍在断网隔离容器运行。 |
| Web 普通对话 | 使用独立对话目录，沿用多模型、软预算、用量计量与 SSE。关闭仓库指令、文件与命令工具，自动跳过全局 Skills 目录扫描，可按配置使用联网搜索与显式选定的共享技能。 |
| CLI | 运行在显式指定的工作目录，默认忽略工作区内未授信的 `stellarweaver.toml`（需 `--config` 或 `--trust-workspace` 启用）。`chat` 支持多轮与并发运行控制，`exec` 执行单次任务，`resume` 恢复原 SQLite 会话。 |

[Web API](src/stellarweaver/web/app.py) · [任务队列](src/stellarweaver/web/db.py) · [工作区隔离](src/stellarweaver/web/isolation.py) · [Web 专属适配层](docs/ARCHITECTURE.md#四web-专属适配层主回答连续性与故障恢复)

### Agent 回合、多模型适配与流式容错

1. **组装请求与预算预检。** `Agent` 汇总任务、适用 `AGENTS.md`、历史消息、软预算提醒与本轮允许的工具 schema，交由 `ContextManager` 生成窗口内请求；每次发送前做前置预检并记录只读前缀缓存审计。
2. **流式接收与协议校验。** 适配器实时推送可见文本 delta，按索引累积工具调用的 ID、函数名与参数 JSON，**在流彻底结束且完整校验前绝不把半截工具调用交给主循环**；`ChatCompletionAccumulator` 同时对 `reasoning_content` 4096 字符尾部做 O(1) 滑动窗口复读检测，命中即中断并退避重试；遇到 `stop_reason == "length"` 时自动安全续写（默认最多 3 次）。
3. **保序工具执行与失败归类。** 主循环先将助手回复与计划工具写入 Journal，随后按调用顺序分派；连续纯只读工具自动启用 4 路保序并发，写操作、审批与状态变更命令形成严格串行边界。`RepairController` 对报错去噪归一化并维护双级阈值（3 次软引导贴附于工具输出尾部、6 次硬熔断）。
4. **终态交付与验收分离。** 模型返回无工具调用的完整回答（或触发取消、预算/重试上限）时，运行先按四档需求检查决定是否仅一次补验，再由无副作用的 `acceptance.py` 产出独立 `acceptance.finalized` 验收结论，确保「模型回复结束」与「交付物确实通过验证」严格分开记录。

多模型支持按轮切换 **DeepSeek Flash**（默认 Thinking High，进程内透传 `reasoning_content`）、**Gemini 4 Neon** 与 **Gemini Helium**（通过 Google AI Studio OpenAI 兼容端点纯内存透传 `thought_signature`，切换不兼容档位自动映射，退役或无密钥模型在提交前拦截）。原始思考文本与签名仅驻留活动进程内存，不落库、不导出。限流或断连时遵循 `Retry-After` 并受 Web 单次默认 4 次 / 单轮累计 6 次自动重试 / 连续 5 次失败熔断保护。`FakeModel` 用脚本化回复驱动同一主循环，支撑全仓离线演示与回归。 [Agent 主循环](src/stellarweaver/runtime/loop.py) · [模型适配器](src/stellarweaver/providers/) · [离线演示](src/stellarweaver/demo.py)

### 仓库定位、上下文治理与前缀缓存

- **AST 导航、大仓预筛与只读子 Agent 探索。** `RepoMap` 用 Python AST 提取类名、函数签名与行号，并按 `import_aware` 依赖关系与访问记录加权排序；在 Web 粘性模式下固定置于前缀区以防每轮刷新破坏缓存。`find_symbol` / `find_references` / `find_related_tests` 在超过 100 个 `.py` 文件时先按字节预筛并缓存源码元数据。主 Agent 还可通过 `delegate_exploration` 将跨文件调研委派给纯内存、强制 `read-only` 的只读探索子 Agent（Web 下支持 3 路滑动并发并严格保序回填，触及预算或停滞时执行无 Thinking 收尾总结返回带 `{path, sha256}` 的结构化结论）。
- **按路径发现项目指令与防篡改复核。** `InstructionLoader` 沿工作区根至目标目录收集适用 `AGENTS.md` 并记录 SHA-256；文件写入前检查模型是否已读适用指令，等待人工审批结束后复核指纹，若指令已变更则返回 `INSTRUCTIONS_UPDATED` 让模型重读再行动。
- **校准预算、粘性前缀压缩与证据召回。** CLI 与 Web 默认 200,000 token 窗口（DeepSeek Thinking 预留 16,384 输出与 2,048 余量，长程预设可扩展至 512k/64k），利用最近 6 次服务端实报 `prompt_tokens` 动态校准估算系数。占用超过 80% 时向 55% 压缩：始终成组移除助手及其工具消息以维持协议交替，逐字节保留最近 2 轮完整工具输出，对超长工具输出执行 35% 头 + 65% 尾双流截断，并通过 `sticky_context_checkpoint` 固定压缩检查点避免破坏 Prefix Cache。压缩摘要启用 `evidence_priority` 优先保留补丁、编辑、测试、语法与 LSP 记录；压缩后模型仍可通过确定性只读工具 `recall_evidence` 与分页读取 `read_archived_output` 按需回查历史证据。
- **动态尾部缓存审计与长回答续接。** `PrefixCacheAuditor` 只观测不改写请求，Web 适配层将连续动态尾部消息（如修复反馈 + 派生证据）归为正常 `ephemeral_tail_refresh`，仅真实历史前缀变动计为非预期分叉。多轮追问默认带入最近 8 轮常规问答，每轮上限 12,000 字符且**重要更正与限制优先占用配额**，旧文件或测试快照变化后自动标为过期证据；输入框同时提供「仅本轮忽略」和「从本轮清空」上下文边界。

[上下文与导航](docs/ARCHITECTURE.md#上下文与代码导航) · [只读子 Agent 探索](docs/ARCHITECTURE.md#只读子-agent-探索) · [Web 上下文与额度](docs/USAGE.md#上下文续接与额度)

### 工具权限、隔离验证、LSP 与终态验收

`ToolRegistry` 严格拆分为 **参数校验 → `prepare()` 规范化与差异预计算 → 路径/风险硬守卫 → 指令检查与 `PreToolUse` Hook → 策略与单次原子审批 → 执行前二次复核（防 TOCTOU）→ `tool.started` → 执行 → `PostToolUse` Hook → `tool.finished`**。

- **安全编辑与写后即时诊断。** `edit_file` 要求读取时的 SHA-256 与唯一匹配，单次支持最多 64 处非重叠替换并保留 LF/CRLF；`apply_patch` 支持最多 12 个文件事务写回（先写全套 `.before` 备份，异常自动补偿回滚）。写入 `.py` 后立即在内存中运行 `ast.parse` 语法诊断；开启 LSP 后（Web 修改模式默认开启），通过 Python（`basedpyright`）/ TypeScript（`typescript-language-server`）stdio LSP 做增量基线差分诊断（过滤历史已有报错、无语言服务器时零阻塞降级）。
- **断网隔离验证与统一验证收据。** `worker` 通过内部令牌与内容摘要缓存（`SnapshotCache`）仅传输增量文件快照和登记命令摘要给 `executor`，由后者拉起一次性断网非 root Linux 容器执行受控验证（镜像内 `/app/.venv/bin` 已纳入 `PATH`，超长 >4,096 字符的 `run_python_snippet` 在落盘前直接返回中文安全提示且不触发审批）。`verification_receipts.py` 统一解析真实测试计数与退出码，拒绝把 `git status`、零测试退出码 `5`、全跳过或缺少 Ruff 的跳过结果误判为验证通过；仅相同检查、相同候选版本的有效复验通过才清除历史失败。
- **主回答连续性、四档需求检查与单任务软预算。** Web 设置统一以四档 `requirement_gate_mode`（`off` / `record_only` / `smart` / `strict`）控制交付前复核，配合保守中文路径与否定意图解析，避免把“读取某文件”误认成必须创建的交付物。当系统追加复核澄清时，`answer_resolution.py` 在详情、历史列表、续接上下文与导出四端统一保留原始完整主回答，将普通澄清折叠为系统补充，仅真实错误更正进入主展示与续接。任务结束后，「验收」面板清晰展示 **分析完成 / 文件修改完成 / 部分验证通过 / 完整验证通过 / 验证未通过 / 部分完成待恢复**。Web 与 CLI 均可按任务设置可选软预算（主动分钟排除排队与审批等待、输入/输出 Token、可选费率表估算费用），在 **70% / 80% / 95% / 100%** 分级提醒而不强杀任务。

[工具、LSP 与策略](docs/ARCHITECTURE.md#工具lsp-与策略) · [验证收据与验收](docs/ARCHITECTURE.md#验证收据与验收) · [安全与信任边界](docs/SECURITY.md)

### 补丁审阅、写回与受控直接编辑

| 交付方式 | 适用场景与核心机制 | 安全边界与撤销 |
| --- | --- | --- |
| **补丁审阅与 IDE 交接（默认）** | 在「改动」按文件或 hunk 审阅、针对局部改动发反馈继续修改、勾选 hunk 触发**独立工作区程序化应用与复验**（无须模型重生成补丁），再预检目标分支并下载已复验补丁。 | 不触碰原项目目录；支持「撤销最近一次文件修改」（含 `apply_patch` 成组撤销）。 |
| **隔离写回（手动 / 自动）** | 本机启用 `writer` 后，在项目设置开启「显示一键写回」或「验证通过后自动写回」；服务端核对快照、必需验证与原目录无漂移后批量落盘（单批 ≤128 文件）。 | 写前备份至恢复卷 `/recovery/<run_id>`；绝不自动 `git add`/`commit`/`push`。 |
| **历史文件交付** | 项目切到直接编辑后若需取回旧隔离会话产物，打开原隔离会话勾选最多 128 个文件写入原项目或单文件下载。 | 不调用模型、不重跑验证、不提交 Git。 |
| **受控直接编辑原项目** | 本机启用 `SW_WORKBENCH_DIRECT_EDIT=1` 且项目设置显式授权后，获准的文件修改经 `writer` 立即落盘原目录；验证仍在断网容器执行。 | 写前留存 `/recovery/direct/<run_id>` 恢复副本；遇到外部漂移返回冲突诊断；随时可撤销授权。 |

[审阅与预检](src/stellarweaver/web/review.py) · [写入与直接编辑安全边界](docs/SECURITY.md#四写入安全隔离写回历史交付直接编辑与撤销) · [操作步骤](docs/USAGE.md#直接编辑原项目)

### 状态持久化、运行中控制与故障恢复

| 维度 | CLI | Web 工作台 |
| --- | --- | --- |
| 会话与队列 | SQLite `v3` 保存任务、运行、配置指纹与 `run_inputs` 输入队列。 | PostgreSQL 17（`g19_direct`，18 表 / 17 表强制 RLS）保存账号、偏好、加密凭据、线程、`run_jobs` 队列与 SSE 事件游标。 |
| 运行中干预与观察 | `chat` 支持并发 `/steer`、`/queue`、`/unqueue`、`/cancel`，审批弹窗自动接管终端输入焦点；支持 `update_plan`、`/diff` 与 `/undo`。 | 运行中按 `Enter`「立即补充」、按 `Ctrl+Enter`「排队追问」；顶部实时显示任务计划与 1.5s 有界纯只读实时 Diff（三态完整性与 8 态文件读状态）。 |
| 中断与模型断连恢复 | 恢复时按文件 SHA-256 核对中断前后状态，已启动而结果未知的命令标为 `unknown` 交人工核对，绝不自动重放。 | 服务重启将未落终态运行标为中断并暂停排队追问；主模型请求等待按服务端事件时间计时（刷新可恢复），模型请求最终失败时零模型调用生成 `outcome.local_report` 本地执行摘要，并支持「继续未完成工作」一键回填可编辑草稿。 |
| 扩展与外发防护 | 支持项目/用户 Skills 与本地 stdio MCP；`ds_search` 等受公开查询检查约束。 | 模型按目录自主 `load_skill` 或由输入框 `＋` 单轮固定最多 3 个版本哈希；支持 `ds_search` / `google_search` / `tav_search` 三引擎外发防护（拦截凭据与本机绝对路径）。 |

[会话存储](src/stellarweaver/session/) · [PostgreSQL Journal](src/stellarweaver/web/journal.py) · [模型等待与失败恢复](docs/USAGE.md#web-工作台的模型等待与失败恢复) · [数据库文档](docs/DATABASE.md)

## 快速开始

### 1. 安装依赖

CLI 需要 Python 3.12+、uv 和 Git（文本搜索优先 `rg`，缺省回退内置 Python 搜索）；Web 工作台需要支持 Linux 容器的 Docker 与 Compose。以下 PowerShell 命令在仓库根目录执行：

```powershell
uv sync --locked
```

### 2. 配置服务

在线使用 DeepSeek 时，CLI 与 Web 都读取 `.env` 的 `STELLARWEAVER_API_KEY`。Gemini 使用 `GEMINI_API_KEY`，搜索可选 `TAVILY_API_KEY`。Web 手动部署还需指定 `SW_WORKBENCH_PROVIDER=deepseek` 或 `gemini`，默认 `fake` 只使用模拟模型。[新机器首次配置](docs/USAGE.md#新机器首次配置)

### 3. 启动离线演示、工作台或 CLI

**离线修复演示。** FakeModel 在临时 Git 仓库中完成“测试失败 → 修改源码 → 测试通过”真实闭环（`demo_passed: true`，`test_exit_codes: [1, 0]`）：

```powershell
uv run --locked --offline stellarweaver doctor --offline
uv run --locked --offline python -m stellarweaver.demo
```

**启动本机 Web 工作台。** 用四份 Compose 文件启动（如需启用隔离写回 / 直接编辑，在 env 文件设置 `COMPOSE_PROFILES=writeback`），随后打开 [http://127.0.0.1:8787/](http://127.0.0.1:8787/) 注册或登录：

```powershell
$dc = @('--env-file', '.env', '--env-file', '.stellarweaver/workbench.compose.env',
  '-p', 'stellarweaver', '-f', 'deploy/compose.yaml', '-f', 'deploy/compose.workbench.yaml',
  '-f', 'deploy/compose.g5.yaml', '-f', 'deploy/compose.g5-local.yaml')
docker compose @dc up -d --build --wait
Invoke-RestMethod 'http://127.0.0.1:8787/healthz'
Invoke-RestMethod 'http://127.0.0.1:8787/readyz'
```

**在 CLI 使用在线模型。**

```powershell
uv run --locked stellarweaver chat --workspace . --provider deepseek --env-file .env --stream
uv run --locked stellarweaver exec --workspace . --provider deepseek --env-file .env --policy read-only --json --prompt "梳理项目入口和核心调用链，给出文件路径与行号。"
```

## 数据库与部署

本机工作台使用 **PostgreSQL 17**（最新 Alembic 迁移 **`g19_direct`**，`sw` schema 共 **18 张业务表、17 张表强制执行租户 RLS**），数据库卷保存业务数据，状态卷 `/state` 保存线程 worktree 与归档制品，恢复卷 `/recovery` 保存写前副本：

| Compose 服务 | 职责与隔离边界 |
| --- | --- |
| `db` | PostgreSQL 17 持久化账号、项目、偏好与加密凭据、线程队列、事件、审批、写回状态与用量，强制行级租户隔离。 |
| `migrate` | 以迁移管理员角色自动执行 Alembic 迁移（至 `g19_direct`）后退出。 |
| `api` | 托管 React 前端，提供 `/api/v1/*` REST、SSE 及 `/healthz`、`/readyz`、`/metrics`；只读挂载项目目录与状态卷，持有个人凭据加密主密钥但不持有部署级模型 API Key。 |
| `worker` | 领取队列任务、管理线程 worktree、调用在线模型与 LSP 并提交运行收据；只读挂载源项目，无 Docker Socket。 |
| `executor` | 经私有网络接收增量工作区快照与登记命令摘要，持有 Docker Socket 负责启动和清理一次性断网验证容器。 |
| `writer`（可选 profile） | 仅用于可信本机开发环境，挂载可写项目根与独立恢复卷 `/recovery`，按数据库批准意图执行隔离写回、历史交付与直接编辑；无 Docker Socket、模型密钥或凭据主密钥。 |

本机部署使用账号密码与会话 Cookie 登录，团队部署可选 OIDC（授权码 + PKCE S256 + RS256）。默认映射 `127.0.0.1:8787`（工作台）与 `127.0.0.1:55434`（PostgreSQL，支持 `SW_PG_PORT` 覆写）。 [Compose 四层配置与构建构件](docs/USAGE.md#docker-compose-四层配置与构建构件) · [容器网络与加固隔离矩阵](docs/ARCHITECTURE.md#本机-compose-进程拓扑6-服务) · [团队身份配置](docs/USAGE.md#团队身份配置) · [数据库与联合恢复](docs/DATABASE.md)

## 核心配置速查

CLI 通过 `--config` 或 `--trust-workspace` 加载项目配置（模板见 [stellarweaver.example.toml](stellarweaver.example.toml)）；Web 通过 `.stellarweaver/workbench.compose.env` 设置部署默认值与上限，账户/项目日常偏好可在工作台「设置」页热更新。 [完整 Harness 开关速查](docs/USAGE.md#harness-增强能力与开关速查)

| 配置项 | 默认或示例 | 作用 |
| --- | --- | --- |
| `[model].provider` / `SW_WORKBENCH_PROVIDER` | CLI `fake` / Web `fake` | 选择离线模型、DeepSeek、Gemini 或 Chat Completions 兼容端点。 |
| `STELLARWEAVER_API_KEY` / `GEMINI_API_KEY` / `TAVILY_API_KEY` | 存于 `.env`（仅入 `worker`） | 按密钥启用 DeepSeek Flash、Gemini 4 Neon / Helium 及三引擎网页搜索。 |
| `[model].thinking`、`reasoning_effort` | DeepSeek `enabled`/`high`；Gemini `high` | 控制原生思考强度（Web 对应 `SW_WEB_DEEPSEEK_*` / `SW_WEB_GEMINI_*`）。 |
| `[model].context_window_tokens` / `SW_WEB_CONTEXT_WINDOW_TOKENS` | `200000` | 设置新运行上下文窗口，提交时冻结；长程评测预设支持 `512000`。 |
| `[policy].preset` / `SW_WORKBENCH_REPAIR` | CLI `ask` / Web `0` 或 `1` | 控制 CLI 策略与 Web 是否开放项目修改（`auto` / 「修改」）。 |
| `SW_WEB_REQUIREMENT_COMPLETION_GATE` | `1`（部署上限） | 允许用户在设置页选择 `off`/`record_only`/`smart`/`strict` 四档需求检查；设 `0` 强制关闭。 |
| `SW_CLI_SOFT_BUDGET` / `SW_SOFT_BUDGET_RATES` | 可选 JSON | 配置 CLI 单任务软预算目标及估算费用费率表（Web 软预算直接在界面设置）。 |
| `SW_WORKBENCH_SETTINGS_KEY` | 可选 32 字节 Base64 | 启用个人 API 密钥 AES-256-GCM 加密保存（需独立备份，勿入库）。 |
| `COMPOSE_PROFILES=writeback`、`SW_WORKBENCH_WRITEBACK`、`SW_WORKBENCH_DIRECT_EDIT` | 默认全部关闭 | 按需在本机启用 `writer` 服务的隔离写回、历史交付与直接编辑原项目。 |
| `SW_RUNNER_IMAGE`、`SW_VERIFY_COMMANDS` | 固定 `@sha256:` 镜像与命令列表 | 指定断网验证容器镜像与允许执行的测试、构建、检查命令。 |

## 任务管理与开发门禁

### 会话回放与报告导出

工作台在「运行详情 → 日志」中支持导出脱敏 **Markdown**（含主回答、系统补充与失败摘要）、**JSON** 与 **离线回放 HTML**，并支持按运行撤销最近一次隔离编辑或预检下载补丁。CLI 提供对应的本地查询、导出与恢复命令：

```powershell
uv run --locked stellarweaver sessions list
uv run --locked stellarweaver replay SESSION_ID --json
uv run --locked stellarweaver export SESSION_ID --format markdown --output session-report.md
uv run --locked stellarweaver resume SESSION_ID --provider deepseek --env-file .env --prompt "重新读取当前状态，继续验证。"
```

[CLI 命令与工作台操作](docs/USAGE.md#会话策略和改动)

### 离线质量门禁与静态检查

仓库全部核心门禁可在无外网、零模型费用环境下复现（PostgreSQL 17 集成测试与 Playwright 模拟 E2E 详见 [复现入口](docs/EVALUATION.md#复现入口)）：

```powershell
uv sync --locked --extra web
uv run --locked --extra web pytest -q tests/unit
uv run --locked --extra web pytest -q -m eval_regression
uv run --locked --extra web python tests/fixtures/eval_regression/refresh_baselines.py
uv run --locked --extra web ruff check src tests
uv run --locked --extra web mypy src
Push-Location frontend; npm exec -- tsc --noEmit; npm run build; Pop-Location
```

### 项目结构

```text
StellarWeaver/
├── src/stellarweaver/
│   ├── cli.py                  # 终端入口与退出码映射
│   ├── config.py               # 严格配置校验、未授信 TOML 隔离与长程预设
│   ├── domain/                 # 跨入口领域契约（消息、事件、工具结果、终态）
│   ├── runtime/                # 共享 Agent 主循环、验收、软预算、只读探索与 Critic
│   ├── providers/              # DeepSeek / Gemini / 兼容端点、流式聚合与 FakeModel
│   ├── context/、instructions/ # 粘性压缩、证据召回、AST/RepoMap 与 AGENTS.md 加载
│   ├── tools/、policy/         # 工具注册、编辑/补丁事务、LSP、L0–L3 风险与 Hook
│   ├── session/、changes/      # CLI SQLite v3 持久化、中断恢复与 /diff /undo
│   ├── extensions/、ui/        # Skills、本地 stdio MCP 与终端并发交互控制
│   ├── web/                    # FastAPI、PG 队列/Journal、Web 适配层、executor 与 writer
│   └── evals/                  # Harbor TB4.1 适配器、SWE-bench 归档运行器与安全夹具
├── frontend/                   # React 工作台、设置/验收/审阅界面与 Playwright E2E
├── benchmark-site/             # Terminal-Bench 4.1 静态评测展示站（GitHub Pages）
├── deploy/                     # 6 服务 Compose、应用/验证镜像与 Harbor 冻结配置
├── .github/workflows/          # GitHub Actions 离线 CI 与 Pages 自动部署
├── tests/                      # 单元测试、eval_regression 冻结基线与集成测试
├── docs/                       # 核心技术文档、TB4.1 V2 报告与工程归档
└── LICENSE                     # MIT 开源许可证
```

## 模块文档

| 文档 | 内容 |
| --- | --- |
| [项目文档导航](docs/README.md) | 按 CLI / Web 能力维度总览与全部文档职责索引。 |
| [使用与部署](docs/USAGE.md) · [架构与调用链](docs/ARCHITECTURE.md) | Docker 部署、Web 工作台完整动线、CLI 用法、共享隔离边界与十一模块详解。 |
| [数据库与持久化](docs/DATABASE.md) · [工具安全与信任边界](docs/SECURITY.md) | PostgreSQL 17（`g19_direct` / 18 表）与 SQLite `v3` 字段字典、联合恢复演练及 L0–L3 / 写回安全边界。 |
| [离线质量门禁与评测体系](docs/EVALUATION.md) · [演进路线图](docs/ROADMAP.md) | 离线回归与冻结基线门禁、归档评测运行器参考及发布前核对清单。 |
| [TB 4.1 V2 报告（1214）](docs/TB4.1_EVAL-V2.md) · [23 题基准档案](docs/TB4.1_SUBSET.md) | Fullpower + `evidence_v2` 全量 19 题 `13/19（68.4%）` 实测报告与逐题档案。 |
| [工程归档索引](docs/archive/README.md) | [开发历史](docs/archive/HISTORY.md)、[两期验收](docs/archive/ACCEPTANCE_2026-12-23.md)、[设计沿革（含交付与连续性）](docs/archive/DESIGN_HISTORY.md)、[Critic 设计](docs/archive/TB41_CRITIC_DESIGN.md)与历史实验报告。 |
