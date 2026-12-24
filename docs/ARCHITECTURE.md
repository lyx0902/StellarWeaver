# StellarWeaver 整体架构

本文档说明 StellarWeaver 的分层架构、共享 Runtime 与 Web 专属适配器的隔离边界、核心执行调用链、前端与 API 契约以及容器进程拓扑。操作与部署步骤见 [USAGE.md](USAGE.md)，数据库表结构与迁移见 [DATABASE.md](DATABASE.md)，安全信任边界见 [SECURITY.md](SECURITY.md)，离线门禁与已归档评测运行器细节见 [EVALUATION.md](EVALUATION.md)。

---

## 一、系统全景与进程拓扑

StellarWeaver 由 **交互入口 → 任务装配 → 共享 Harness Runtime → 执行环境与持久化** 四层组成。CLI 直接在终端进程装配运行；Web 由 FastAPI 受理任务并写入 PostgreSQL 队列，由 `worker` 领取执行、由 `executor` 运行断网验证容器、由可选本地 `writer` 执行原目录写回或直接编辑。

```mermaid
flowchart TB
    subgraph Entry["交互与已归档评测入口"]
        direction LR
        CLI["CLI<br/>exec · chat · resume"]
        Web["React 工作台<br/>对话 · 设置 · 验收 · 审阅"]
        Eval["离线门禁与归档评测<br/>eval_regression · TB4.1 · SWE-bench"]
    end

    subgraph Control["调度与装配"]
        direction LR
        API["FastAPI<br/>认证 · 设置 · REST/SSE · /readyz /metrics"]
        PG[("PostgreSQL 17<br/>18 业务表 · 17 表强制 RLS<br/>队列 · 事件 · 审批 · 偏好")]
        Worker["Web Worker<br/>领取 · Web 适配层装配 · 收尾"]
        WebAdapters["Web 专属适配层<br/>answer_resolution · requirement_policy<br/>runtime_adapters · model_recovery · command_policy"]
    end

    subgraph Runtime["共享 Harness Runtime（非 Web 零漂移）"]
        direction TB
        Agent["Agent 主循环（默认 None 扩展插槽）<br/>4 路保序并发读 · 长度续写 · 验收与软预算"]
        Context["上下文与导航<br/>AGENTS.md · RepoMap · AST 导航<br/>粘性压缩 · evidence_priority · recall_evidence"]
        Provider["ModelProvider<br/>DeepSeek Flash · Gemini 4 Neon / Helium · FakeModel"]
        Tools["ToolRegistry & PolicyEngine<br/>L0–L3 风险评估 · Hook · 审批 · 写后语法/LSP"]
        Subagent["ExplorationAgent（可选）<br/>私密只读上下文 · Web 3 路滑动并发"]
        Agent --> Context
        Agent <--> Provider
        Agent <--> Tools
        Tools <-->|delegate_exploration| Subagent
    end

    subgraph Exec["执行环境与落盘"]
        direction LR
        SQLite[("SQLite v3<br/>CLI 与评测会话")]
        State["状态卷 /state<br/>隔离 worktree · 归档输出"]
        Executor["Executor 服务<br/>增量快照 · 断网一次性验证容器"]
        Writer["Writer 服务（本机可选）<br/>写回 · 历史交付 · 直接编辑<br/>恢复卷 /recovery"]
    end

    CLI --> Agent
    Eval --> Agent
    Web <-->|REST & SSE| API
    API <--> PG
    PG <--> Worker
    Worker --> WebAdapters
    WebAdapters -->|显式依赖注入| Agent
    Agent -->|CLI / 评测| SQLite
    Agent -->|Web PgJournal| PG
    Tools -->|隔离 worktree / 宿主| State
    Tools <-->|受控快照 & argv 摘要| Executor
    Tools -.->|直接编辑意图 / 写回请求| Writer
    Writer <--> PG

    classDef main fill:#e8f1ff,stroke:#38639b,color:#172a47,stroke-width:2px
    classDef data fill:#edf4f1,stroke:#527a69,color:#16382e
    class Web,Agent,WebAdapters main
    class PG,SQLite,State data
```

### 本机 Compose 进程拓扑（6 服务）

整个 Web 工作台按「**最小权限、职责拆开**」的原则分成 6 个容器协作运行：一条常规任务的大致流转是 **浏览器 → `api` 入队 → `db` 存状态 → `worker` 跑模型与编辑隔离 worktree → `executor` 起断网容器跑测试 →（可选）`writer` 落盘回原项目**（`migrate` 仅在启动时升级一次表结构后退出）。

| 服务 | 角色定位 | 具体做什么 | 为什么拆成独立容器 |
| --- | --- | --- | --- |
| `db` | **状态与队列中枢** | 运行 `postgres:17`，集中保存账号、项目授权、个人/项目偏好与加密密钥、线程消息、任务队列（`run_jobs`）、审批记录、事件流与 Token 用量，并依靠 17 张表强制 RLS 做租户隔离。 | 作为统一事实来源，让 `api`、`worker`、`writer` 通过数据库事务异步协作；页面刷新或应用容器重启都不会丢状态。 |
| `migrate` | **一次性库表升级器** | 每次启动等待 `db` 就绪后，以高权限管理员角色自动执行 Alembic 迁移（当前最新 `g19_direct`），将数据库结构升到最新版本后立即退出。 | 把改表所需的管理员权限与日常运行彻底剥离；其他常驻服务只拿受 RLS 约束的普通应用账号。 |
| `api` | **前台网关与界面服务** | 托管打包好的 React 前端页面，处理登录认证、设置保存、提交/取消任务、审批确认与报告下载，并通过 SSE 把运行进度实时推回浏览器；同时提供 `/healthz`、`/readyz`、`/metrics`。 | 只做轻量的接口校验与流式推送，不跑长耗时模型推理、不改代码、不接触部署级模型 API Key，避免前端访问与后台执行互相拖慢。 |
| `worker` | **后台大脑与 Agent 执行者** | 轮询领取排队任务，在 `/state` 卷为每个线程维护独立 Git worktree 与输出归档，驱动共享 `Agent` 主循环调用在线模型、检索代码、执行写后语法/LSP 诊断、等待审批并写入运行收据。 | 承接长耗时推理与隔离编辑；只读挂载宿主机源码且没有 Docker Socket，即使出现异常操作也无法直接改坏原项目或逃逸容器。 |
| `executor` | **断网测试沙箱调度器** | 接收 `worker` 经内容缓存（`SnapshotCache`）传来的工作区增量快照和允许运行的验证命令，利用 Docker Socket 拉起**无网络、非 root**的一次性验证容器跑测试，回传日志与退出码后立刻销毁容器。 | 整个栈中**唯一**接触 Docker Socket 的服务，被关在无外网的 `execution` 内部网络里，拿不到数据库密码、模型密钥和宿主机项目目录，把“运行不可信代码”的风险锁死在最内层。 |
| `writer`（可选） | **本机原项目安全写盘器** | 默认不启动；仅本机显式开启 `writeback` profile 后运行，严格按数据库已批准意图把隔离结果写回原项目、执行历史文件交付或受控直接编辑，并在写盘前自动把原文件备份到 `/recovery` 卷。 | 把“写入宿主机真实项目目录”这项高危权限从 `api` 和 `worker` 中单独抽离：容器自身以只读根文件系统 + 零 Linux 能力运行，且完全隔离模型密钥、凭据主密钥与 Docker Socket。 |

#### 容器网络、挂载、凭据与加固隔离矩阵

四层 Compose 文件叠加顺序与 `Dockerfile` 多阶段构建目标详见 [USAGE.md](USAGE.md#docker-compose-四层配置与构建构件)；6 个服务在运行期的网络、目录挂载、敏感凭据与内核加固边界如下：

| 服务 | 镜像 Target | 网络归属 | 宿主机 / 卷挂载 | 持有的敏感凭据与能力 | 容器加固与生命周期 |
| --- | --- | --- | --- | --- | --- |
| `db` | `postgres:17` | `default` | `postgres_data`（读写）、`init-role.sh`（只读） | DB 管理员与应用密码 | `pg_isready` 探活；`g5` 关闭宿主机端口，`g5-local` 仅回环开放 `55434` |
| `migrate` | `workbench` | `default` | 无宿主机挂载 | 仅 `SW_PG_ADMIN_PASSWORD` | 一次性任务，`depends_on: db (healthy)`，迁移完退出 |
| `api` | `workbench` | `default` | `/workspaces/project`、`/projects`、`/state`、Skills、实验目录（**全部只读**） | `SW_PG_APP_PASSWORD`、`SW_WORKBENCH_SETTINGS_KEY`、OIDC 密钥（**无模型 Key、无 Docker Socket**） | `no-new-privileges:true`；仅回环 `127.0.0.1:8787`；`/healthz` 探针 |
| `worker` | `workbench` | `default` + **`execution`** | `/workspaces/project`、`/projects`、Skills（只读）、`/state`（**读写**） | `SW_PG_APP_PASSWORD`、模型与搜索 API Key、`SW_G5_EXECUTOR_TOKEN`（**无 Docker Socket**） | `no-new-privileges:true`、`init: true`、`stop_grace_period: 45s`、进程探活 |
| `executor` | `isolated-worker` | **仅 `execution`（`internal: true`，无外网）** | `/var/run/docker.sock`（**无项目目录、无 `/state` 卷**） | `SW_G5_EXECUTOR_TOKEN`、Docker Socket（**无 DB 密码、无模型 Key**） | `no-new-privileges:true`、`init: true`、`stop_grace_period: 45s`、`:8766/healthz` |
| `writer`（可选） | `workbench`（`writeback` profile） | `default` | `/projects`（**读写**）、`/state`（只读）、`writeback_recovery:/recovery`（读写） | 仅 `SW_PG_APP_PASSWORD`、`SW_G5_LOCAL_OWNER_ID`（**无模型 Key、无凭据主密钥、无 Docker Socket**） | **`read_only: true`、`cap_drop: ["ALL"]`、`no-new-privileges:true`、`tmpfs /tmp (128m, noexec, nosuid, nodev)`** |

> 所有宿主机 bind 挂载均声明 `create_host_path: false`，避免配置路径错误时静默生成空目录。

---

## 二、模块职责速览

| 模块 | 核心职责 | 源码入口 |
| --- | --- | --- |
| [**CLI 与配置**](#cli-与配置) | Typer 命令入口、配置校验、未授信工作区 TOML 隔离与退出码映射。 | [cli.py](../src/stellarweaver/cli.py)、[config.py](../src/stellarweaver/config.py) |
| [**领域与共享主循环**](#领域与共享主循环) | 统一消息/事件/结果契约、驱动循环、并发只读、软预算、终态验收与扩展插槽。 | [domain/](../src/stellarweaver/domain)、[loop.py](../src/stellarweaver/runtime/loop.py)、[service.py](../src/stellarweaver/runtime/service.py) |
| [**验证收据与验收**](#验证收据与验收) | 确定性解析工具验证收据、终态需求复核与单任务软预算提醒。 | [verification_receipts.py](../src/stellarweaver/runtime/verification_receipts.py)、[acceptance.py](../src/stellarweaver/runtime/acceptance.py)、[soft_budget.py](../src/stellarweaver/runtime/soft_budget.py) |
| [**只读子 Agent 探索**](#只读子-agent-探索) | 强制 `read-only` 私密上下文、3 路滑动并发、独立计账与无 Thinking 收尾抢救。 | [exploration.py](../src/stellarweaver/runtime/exploration.py) |
| [**模型协议适配**](#模型协议适配) | DeepSeek / Gemini / OpenAI 兼容端点、流式聚合、复读检测、退避重试与 FakeModel。 | [providers/](../src/stellarweaver/providers)、[web/models.py](../src/stellarweaver/web/models.py) |
| [**上下文与代码导航**](#上下文与代码导航) | `AGENTS.md`、导入加权 RepoMap、AST 预筛导航、粘性压缩、`evidence_priority` 与 `recall_evidence`。 | [instructions/](../src/stellarweaver/instructions)、[context/](../src/stellarweaver/context) |
| [**工具、LSP 与策略**](#工具lsp-与策略) | 工具注册、参数与路径守卫、L0–L3 风险评估、Hook、多处编辑、`apply_patch` 与 stdio LSP 诊断。 | [tools/](../src/stellarweaver/tools)、[policy/](../src/stellarweaver/policy) |
| [**Web 专属适配层**](#web-专属适配层) | 主回答连续性裁决、保守中文路径解析、动态尾部缓存审计、跳过验证归一、超长脚本拦截与模型断连恢复。 | [answer_resolution.py](../src/stellarweaver/web/answer_resolution.py)、[requirement_policy.py](../src/stellarweaver/web/requirement_policy.py)、[runtime_adapters.py](../src/stellarweaver/web/runtime_adapters.py)、[model_recovery.py](../src/stellarweaver/web/model_recovery.py)、[command_policy.py](../src/stellarweaver/web/command_policy.py) |
| [**Web API、调度与写入**](#web-api调度与写入) | 认证/设置/偏好、PG 队列与 Journal、增量快照执行器、隔离写回、历史交付、直接编辑与可观测性。 | [app.py](../src/stellarweaver/web/app.py)、[db.py](../src/stellarweaver/web/db.py)、[worker.py](../src/stellarweaver/web/worker.py)、[execution.py](../src/stellarweaver/web/execution.py)、[writeback.py](../src/stellarweaver/web/writeback.py)、[direct.py](../src/stellarweaver/web/direct.py)、[observability.py](../src/stellarweaver/web/observability.py) |
| [**扩展与改动管理**](#扩展与改动管理) | Skills 目录加载、CLI stdio MCP、CLI 启动基线 `/diff` 与成组 `/undo`。 | [extensions/](../src/stellarweaver/extensions)、[changes/](../src/stellarweaver/changes) |
| [**评测与实验看板**](#评测与实验看板) | 跨版本离线回归、归档 TB4.1 / SWE-bench 适配器、本地安全夹具与只读看板投影。 | [evals/](../src/stellarweaver/evals)、[terminal_experiments.py](../src/stellarweaver/web/terminal_experiments.py)、[experiment_records.py](../src/stellarweaver/web/experiment_records.py) |

### CLI 与配置

这一层负责把用户敲下的终端命令、配置文件与凭据转换成一次边界明确的 Agent 运行，并把执行过程友好地呈现在终端里：

- **命令编排与离线/在线演示（[cli.py](../src/stellarweaver/cli.py)、[demo.py](../src/stellarweaver/demo.py)、[live_demo.py](../src/stellarweaver/live_demo.py)）**：通过 Typer 提供 `exec`（单次非交互任务）、`chat`（交互式多轮会话）、`resume`（从原 SQLite 会话恢复工作区并按当前参数继续）、`doctor`（检查本机 Git/`rg`/配置并支持 `--check-model` 探活）以及 `sessions list`/`replay`/`export` 只读查询。仓库还自带两个独立演示：`demo.py` 在临时 Git 仓库中用脚本化模型完整走通一次“测试失败 → 改代码 → 测试通过”闭环；`live_demo.py` 用于对真实在线模型做有界冒烟测试。任务结束时 `execute_task()` 把终态映射为稳定退出码（`blocked=3`、`budget_exceeded=4`、可选验证失败退出 `5`）。
- **严格配置、工作区隔离与防写入保护（[config.py](../src/stellarweaver/config.py)）**：配置装配走三步——先由 `load_config()` 加载配置（默认**忽略**目标工作区内未授信的 `stellarweaver.toml` 并提示被忽略项，只有用户显式传 `--config` 或 `--trust-workspace` 才采纳），再经 Pydantic 校验 `ModelConfig`、`LimitsConfig`、`ExecutionConfig`、`PolicyConfig`、`ContextConfig`、`RetryConfig`、`HarnessConfig` 的合法性与相互约束，最后由 `effective_config()` 叠加命令行覆盖。`active_control_paths()` 会把当前实际生效的配置文件、策略文件、凭据与扩展路径收进保护清单，防止 Agent 编辑它们；`config_receipt()` 生成脱敏指纹写入会话，而 API 密钥由 `get_api_key()` 沿“进程环境变量 → `--env-file` → 启动目录 `.env` → 工作区回退”独立注入 Provider，绝不进入可序列化配置。长程预设工厂 `long_horizon_deepseek_flash()` 也定义在此处。
- **终端交互与并发输入协调（[ui/chat.py](../src/stellarweaver/ui/chat.py)、[ui/console.py](../src/stellarweaver/ui/console.py)、[ui/steering.py](../src/stellarweaver/ui/steering.py)）**：`ui/` 层只做展示和输入采集，不直接调模型或工具。`ChatLoop` 与 `TerminalUI` 渲染事件流、任务计划与作用域审批提示；`CliSteeringInbox` 把 `chat` 中的 `/steer` 与 `/queue` 持久化到 SQLite v3 的 `run_inputs` 表，配合 `TerminalFocusController` 在审批弹窗出现时自动暂停后台输入读取，避免用户敲字和审批确认争抢终端输入焦点。

### 领域与共享主循环

这一层是整个项目的核心引擎，CLI、Web 与评测入口共用同一套循环逻辑和数据结构，差别只在外部装配的适配器：

- **跨入口领域契约（[domain/\_\_init\_\_.py](../src/stellarweaver/domain/__init__.py)）**：定义与 SDK、界面和数据库解耦的核心对象——`ModelRequest`、`AssistantReply`、`Message`、`ToolCall`、`ToolResult`、`ModelCapabilities`、`AgentEvent`、`RunOutcome`。不论底层是 DeepSeek 还是 Gemini、存 SQLite 还是 PostgreSQL，主循环内部只和这组对象打交道。
- **统一装配入口（[runtime/service.py](../src/stellarweaver/runtime/service.py)）**：`build_agent()` 根据配置和 `RunJournal` 构造 `PolicyEngine` 与 `ToolRegistry`，再调用 `attach_harness()` 按开关挂载开发工具、Python AST 导航、`stage_patch`、`apply_patch`、`update_plan` 以及可选的 CLI Docker 执行器；传入 `chat_only=True` 时关闭全部仓库工具和上下文，保证纯聊天轻量安全。
- **主循环与容错控制（[runtime/loop.py](../src/stellarweaver/runtime/loop.py)、[runtime/budget.py](../src/stellarweaver/runtime/budget.py)）**：`Agent._drive()` 按“组装上下文 → 流式请求模型 → 落盘助手消息与计划工具 → 串行或 4 路保序并发执行工具 → 收尾”循环推进。其中：
  - `project_tool_message_for_model()` 控制返回给模型的工具输出形态；`stable_arguments()` 与 `normalize_error_text()` 去除地址、时间戳和临时路径噪声，用于稳定判重；
  - `ChildRequestScope` 为探索子 Agent 或嵌套请求提供独立计账作用域；`CompletionProof` 记录显式验证凭据；
  - `budget.py` 提供运行前预检（`empty_preflight`）和防取消打断的资源回收收尾（`finish_cleanup`）；
  - `Agent` 仅在实例构造期预留默认 `None` 的 Web 扩展插槽，非 Web 入口零感知。
- **失败归类与运行内证据（[runtime/repair.py](../src/stellarweaver/runtime/repair.py)、[runtime/task_evidence.py](../src/stellarweaver/runtime/task_evidence.py)、[session/journal.py](../src/stellarweaver/session/journal.py)）**：`RepairController` 按断言、依赖、语法/运行时、补丁冲突、权限、超时与基础环境归类失败，配合双级阈值（默认 3 次软提醒贴附于工具结果尾部、6 次硬停）打破死循环；`TaskEvidence` 持续从工具结果提取修改文件哈希、测试状态和暂存补丁，追踪当前编辑代次下的未复测失败集合以提供软收敛提醒；`RunJournal` 定义持久化抽象协议，屏蔽底层存储差异。

### 验证收据与验收

这一组模块解决的核心问题是：**不能只凭模型口头说“测试通过了”或某个无关命令退出码为 `0` 就宣布任务验证通过**，并且要把“过程中提醒”和“结束后定论”彻底拆开：

- **质检单解析器（[runtime/verification_receipts.py](../src/stellarweaver/runtime/verification_receipts.py)）**：完全无副作用的纯函数层。`parse_tool_receipt()`、`parse_command_verification()` 与 `parse_test_counts()` 从命令与开发工具的结构化结果及输出中提取 `CheckIdentity`（工具名、工作目录、框架、目标、选择器、关键字）与 `VerificationReceipt`（通过/失败/跳过计数、是否零测试、是否超时或清理未确认）；`extract_python_snippet_code()` 还能识别断网沙箱内包含真实 `import` 与非常量 `assert` 的 Python 验证脚本。Web 交付层和需求门禁共用这套解析结果，保证判断口径一致。
- **需求提取与交付前门禁（[runtime/requirement_gate.py](../src/stellarweaver/runtime/requirement_gate.py)）**：`extract_public_requirements()` 只从用户原始任务和本轮已注入的追加指令按顺序提取交付路径、验证需求与禁止修改约束（忽略模型自拟计划、历史日志和系统提醒）。在模型准备结束时，`evaluate_completion_gate()` 结合真实工具收据检查是否存在未解决失败、编辑后过期的旧验证、禁止修改冲突或无证据的“已通过”宣称；发现缺口时最多注入一次结构化复核提醒，零缺口不增加模型请求。
- **终态只读验收（[runtime/acceptance.py](../src/stellarweaver/runtime/acceptance.py)）**：在确认不再有新追加指令后，`final_acceptance()` 对最新需求、最新编辑代次与按时间序归并的验证收据做最后一次纯计算（绝不再调模型或跑工具），产出 `acceptance.finalized` 事件；`reconcile()` 在 Web 事务收尾时进一步用最终交付快照校准验证状态，防止把仅执行 `git status`、全跳过测试或编辑后未复测的状态误报为通过。
- **单任务软预算（[runtime/soft_budget.py](../src/stellarweaver/runtime/soft_budget.py)）**：`SoftBudget` 面向 Web 与 CLI（`cli_budget()` 读取 `SW_CLI_SOFT_BUDGET`）提供可选的建议性目标（主动分钟、输入 Token、输出 Token、估算美元）。它用单调时钟只累加实际执行时间（自动剔除排队和等待用户点审批的时间，跨恢复续算），并按 `SW_SOFT_BUDGET_RATES` 的模型版本与有效期表（`rate_for()`）计算费用（缺价或过期保持未知）；在安全事务边界按 70%（提示用户）/ 80%（提醒收敛）/ 95%（提醒收尾）/ 100%（提示超标但不强杀）阶梯更新 `budget.progress`。

### 只读子 Agent 探索

在大仓库里做架构梳理或跨文件定位时，如果主 Agent 直接一口气读取几十个文件，主上下文很快就会膨胀触发压缩、拖慢后续每轮推理。本模块（[runtime/exploration.py](../src/stellarweaver/runtime/exploration.py)）通过 `register_exploration()` 向主 Agent 提供 `delegate_exploration` 工具，专门把“大范围读代码找线索”外包给轻量、安全的只读子 Agent：

- **三层硬只读隔离**：子 Agent `ExplorationAgent` 强制绑定 `PolicyEngine("read-only")` 和纯内存 `ExplorationJournal`，创建 `ToolRegistry` 时设 `builtins=False` 并仅注册 `list_files`、`read_file`、`search_text` 以及 Python AST 导航工具（`find_symbol`、`find_references`、`find_related_tests`），物理上不存在任何写文件、执行命令、MCP 或二次嵌套委派能力。
- **Web 3 路滑动并发与严格保序**：当主 Agent 在同一轮发出多个 `delegate_exploration` 时，Web 模式（`parallel_read_tools=True` 且无全局硬预算锁）通过 `asyncio.Semaphore(3)` 滑动并发执行——任意一个子任务结束，下一个排队任务立即补位，且排队等待不扣除它的超时时长；全部结束后按原始调用顺序回填结果。CLI 与评测保持串行以保证冻结预算零竞态。
- **独立计账、静默流式与防白干收尾**：子 Agent 借用父级模型链路发请求，但流式输出设 `emit_deltas=False`（不会把子任务文字混进主回答），并通过 `ChildRequestScope` 精确统计自身调用数与 Token，同时实时计入父任务与 Web 成员周额度。停滞检测按 `(tool_name, 规范化完整参数)` 判重（分页读取同一大文件的不同行号不算停滞）；一旦触及默认熔断（20 次模型调用 / 60 次工具 / 300 秒 / 连续 3 轮停滞）、输出截断或已有有效观察后的异常，会自动执行一轮 `disable_thinking=True` 的无工具收尾请求，带入截断草稿与宽观察窗口快速总结出结构化结论及最多 32 份 `{path, sha256}` 文件证据返回主 Agent。

### 模型协议适配

这一层把不同模型厂商的 HTTP/流式协议差异、思考字段透传、限流重试和离线测试替身全部封装起来，对外只暴露“给定请求 → 返回完整 `AssistantReply`”的干净边界：

- **Provider 边界与错误分级（[providers/base.py](../src/stellarweaver/providers/base.py)）**：`ModelProvider` 声明 `capabilities`（窗口大小、是否支持工具/流式等）并提供 `complete()` 与 `stream()`；`ProviderError` 标注 `retryable`、HTTP `status_code` 和 `partial_stream`，让上层能区分可重试瞬态故障（如 429/503/断连）和不可重试的配置/参数错误。
- **多厂商协议翻译与安全校验（[providers/openai_compatible.py](../src/stellarweaver/providers/openai_compatible.py)）**：`serialize_message()` 与 `OpenAICompatibleChatProvider` 负责 Chat Completions 报文组装、自定义端点 SSRF/HTTPS 主机安全校验以及 `parse_retry_after()` 解析限流等待秒数。对 DeepSeek 显式发送 `thinking` / `reasoning_effort` 并在进程内回传保留轮次的 `reasoning_content`；对 Gemini（Google AI Studio OpenAI 兼容端点）通过扩展字段在纯内存中透传 `thought_signature`。原始思考过程与签名只在当前进程存活，不写入数据库或导出文件。
- **有界流式拼装与复读防护（[providers/streaming.py](../src/stellarweaver/providers/streaming.py)）**：`ChatCompletionAccumulator` 逐块接收 SSE 增量，实时把正文 delta 推送给界面，同时按索引拼接工具调用的 ID、函数名与参数 JSON（通过 `extract_extra_content()`/`merge_extra_content()` 保留厂商扩展数据），**在流彻底完成且校验通过之前，半截工具参数绝不会被当成可执行动作**。内置 `reasoning_content` 4096 字符尾部 O(1) 滑动窗口复读检测（不监控正文和代码，避免误杀），命中后抛出可重试中断并退避重连。
- **离线模型与 Web 多模型目录（[providers/fake.py](../src/stellarweaver/providers/fake.py)、[web/models.py](../src/stellarweaver/web/models.py)）**：`FakeModel` 支持固定脚本与请求感知回调，是全仓离线单测与 E2E 的基石；`web/models.py` 维护 Web 可选模型目录（DeepSeek Flash、Gemini 4 Neon、Gemini Helium）、不同模型的思考档位兼容映射（如 `minimal` 切到 Neon 自动回退 `low`）、按环境解析厂商密钥（`resolve_provider_keys()`）以及退役模型提交拦截（`ModelSelectionError`）。

### 上下文与代码导航

模型的单次上下文窗口有限，而且历史越长、前缀越容易变动，就越贵越慢。这一层负责在每次发请求前，按优先级把最关键的信息“打包”给模型，同时尽量维持稳定的 Prompt 前缀以最大化 Prefix Cache 命中：

- **分层仓库指令（[instructions/\_\_init\_\_.py](../src/stellarweaver/instructions/__init__.py)）**：`InstructionLoader` 从工作区根目录沿祖先路径向下发现并加载适用的 `AGENTS.md`，记录来源路径与内容 SHA-256。每次文件写入前会确认模型已读过适用指令，并在人工审批结束后再次核对指纹——若等待期间指令被修改，返回 `INSTRUCTIONS_UPDATED` 让模型先看新规则再行动。
- **轻量化仓库地图与 AST 导航（[context/repo_map.py](../src/stellarweaver/context/repo_map.py)、[context/navigation.py](../src/stellarweaver/context/navigation.py)）**：`RepoMap` 用 Python AST 提取类名、函数签名和行号（不塞函数体、不虚构调用图），结合任务提及路径、访问记录和 `import_aware_repomap` 直接导入关系双向加权排序；Web 粘性模式下将其固定在前缀指令区避免每轮刷新破坏缓存。`NavigationIndex` 支撑 `find_symbol`/`find_references`/`find_related_tests`，结合 `IssueSignals` 提取异常和符号线索；当仓库超过 100 个 `.py` 文件时，先按符号名全仓字节预筛并由 `NavigationSources` 按文件元数据指纹缓存源码，显著降低大仓库 AST 扫描耗时。
- **动态预算校准与粘性压缩（[context/manager.py](../src/stellarweaver/context/manager.py)）**：`ContextManager` 根据模型窗口扣除输出上限与安全余量计算可用输入额度，利用最近 6 个服务端实报 `prompt_tokens` 动态校准本地字节换算系数（钳位 `[0.30, 1.0]`）避免过早压缩。当估算占用超过 80% 时压缩至 55%：始终成组保留或移除助手及其工具结果（维护严格协议交替），逐字节保护最近 2 轮完整工具输出，对超长工具输出按 35% 头部 + 65% 尾部双流截断，通过 `sticky_context_checkpoint` 固定历史前缀检查点，并按 `evidence_priority` 在压缩摘要中优先保留补丁、编辑、测试、语法与 LSP 诊断记录。
- **只读缓存审计与证据召回（[context/cache_audit.py](../src/stellarweaver/context/cache_audit.py)、[context/recall.py](../src/stellarweaver/context/recall.py)）**：`PrefixCacheAuditor` 像旁路探针一样对比相邻两次请求的 `model`、`tools` 和消息前缀，只观测不改写请求，发现非预期变动即发 `cache.prefix_diverged`；`recall.py` 注册确定性只读工具 `recall_evidence`，让模型在长对话压缩后仍可按关键词检索已持久化消息中的历史证据（返回分类、有界摘录、来源标识与省略计数）。

### 工具、LSP 与策略

这一层把“模型想做什么”变成“受控、可审计、可复检、可回滚的本地或容器操作”，任何工具都必须穿过同一套安全门禁：

- **统一门禁与路径守卫（[tools/registry.py](../src/stellarweaver/tools/registry.py)、[tools/workspace.py](../src/stellarweaver/tools/workspace.py)）**：`ToolRegistry` 把每个工具拆为“参数校验 → `prepare()` 准备规范化调用 → 工作区写锁 → 路径硬边界与风险评估 → 指令检查与 `PreToolUse` Hook → 策略判定与交互审批 → 二次复检目标/能力 → 落盘 `tool.started` → 执行 → `PostToolUse` Hook → 落盘 `tool.finished`”。准备与执行分离，使 CLI 和 Web 都能在动手前把精确的文件路径、Diff 或命令 argv 展示给用户确认。`Workspace` 强制将相对路径解析到规范化工作区根，拦截越界、符号链接逃逸和受保护文件。
- **文件、补丁、搜索、Git 与命令工具**：
  - [files.py](../src/stellarweaver/tools/files.py)：提供 `list_files`、`read_file`（附内容 SHA-256）、排他 `create_file`、支持单文件一次最多 64 处非重叠精确替换的 `edit_file`（自动兼容 LF/CRLF 并保留原行尾），写入 `.py` 后用 `syntax_diagnostic()` 做内存 `ast.parse` 即时语法检查；
  - [patch_write.py](../src/stellarweaver/tools/patch_write.py) 与 [staging.py](../src/stellarweaver/tools/staging.py)：支持最多 12 个文件的事务写回 `apply_patch`（先写全套 `.before` 备份再逐文件替换，普通 I/O 异常自动补偿回滚，崩溃混合态由 `inspect_patch()` 识别）以及只读暂存 `stage_patch`；
  - [search.py](../src/stellarweaver/tools/search.py)、[navigation.py](../src/stellarweaver/tools/navigation.py)、[git.py](../src/stellarweaver/tools/git.py)、[plan.py](../src/stellarweaver/tools/plan.py)：分别提供优先 `rg`/回退 Python 的受限搜索、AST 导航注册、禁用外部程序与索引锁的只读 Git 查询（`git_status`/`diff`/`log`/`show`），以及 L0 进度元工具 `update_plan`；
  - [commands.py](../src/stellarweaver/tools/commands.py)、[win32_job.py](../src/stellarweaver/tools/win32_job.py)、[development.py](../src/stellarweaver/tools/development.py)、[web_search.py](../src/stellarweaver/tools/web_search.py)、[terminal.py](../src/stellarweaver/tools/terminal.py)：分别提供宿主 `run_command`（Windows 用 `Win32Job`、POSIX 用独立进程组强杀子进程树且不破坏 asyncio 管道）、沙箱结构化开发工具（`run_tests`/`run_python_snippet`/`discover_tests`/`check_syntax`/`run_linter`）、三引擎公开网页搜索（`sanitize_public_url()` 清洗链接）以及仅评测容器使用的单 `bash` 工具。
- **写后增量 LSP 语义诊断（[tools/lsp_diagnostics.py](../src/stellarweaver/tools/lsp_diagnostics.py)）**：`LspDiagnosticManager` 管理 Python（`basedpyright`）与 TypeScript（`typescript-language-server`）stdio 语言服务器。编辑前记录旧诊断基线、写盘且语法检查通过后由 `filter_new_diagnostics()` 只提取本次新引入的错误与警告，避免拿仓库里原本就有的老报错干扰模型；整个诊断受 6 秒/5 文件/15 条共享预算约束，与写盘落盘和取消信号解耦，缺语言服务器时静默降级不阻塞写入。
- **策略引擎、风险评估、外发防护与能力快照（[policy/\_\_init\_\_.py](../src/stellarweaver/policy/__init__.py)、[policy/risk.py](../src/stellarweaver/policy/risk.py)、[policy/exposure.py](../src/stellarweaver/policy/exposure.py)、[policy/hooks.py](../src/stellarweaver/policy/hooks.py)）**：`PolicyEngine` 按预设（`read-only`/`ask`/`auto`/`workspace-edit`/`benchmark`）与授权文件做决策，并支持沙箱 `scoped_test_grants` 同范围复用；`risk.py` 计算 L0–L3 风险等级与操作规范化指纹；`exposure.py`（`build_capability_snapshot()`）生成每次运行实际暴露能力的脱敏快照供审计；`hooks.py` 的 `HookManager` 管理只能维持或收紧权限的受信进程内 Hook。

### Web 专属适配层

这一层是 **Web 工作台与共享 Runtime 之间的隔离带**：所有针对日常浏览器体验的增强逻辑都收敛在这里，在任务启动时通过 `Agent` 的显式插槽注入，确保 CLI、SWE-bench 与 Terminal-Bench 的默认行为一字不改：

- **统一主回答解析与历史恢复（[web/answer_resolution.py](../src/stellarweaver/web/answer_resolution.py)）**：解决日常对话中“系统验收追加一轮澄清却把主回答顶掉”以及“长回复截断丢掉重要纠错”的问题。它作为实时完成与历史旧记录读取的唯一裁决函数，按 `operation_id` 去重、核对真实编辑前后 SHA-256 并结合 `CheckIdentity` + 最后编辑位置处理同项测试“先失败 → 后通过”的解除关系；纯澄清、跳过或空答不会覆写主回答，真实测试失败或只读纠错则突出展示。旧记录通过 `resolve_runs_in_connection()` 批量只读投影供四端共享（绝不回写旧库）；在 12,000 字符续接配额内优先保留重要更正、失败结论与 `prominent` 提示，再裁剪长主回答细节。
- **保守中文路径与意图解析（[web/requirement_policy.py](../src/stellarweaver/web/requirement_policy.py)）**：解决中文自然语言与文件名紧邻粘贴（如“请你读取我的Task2_v2.py”）导致误报路径不存在的问题，同时完整保留 `报告2026.md`、`中文API.py` 等真实中文名；否定约束（“不要修改 中文API.py”）采用保守语义防止漏判；按子句区分纯分析输入与交付修改，并由主动门禁（`WebRequirementGatePolicy`）与终态验收共享。
- **动态尾部缓存审计与跳过检查归一（[web/runtime_adapters.py](../src/stellarweaver/web/runtime_adapters.py)）**：`WebPrefixCacheAuditor` 识别末尾连续多条动态系统消息块（工具证据、修复反馈、预算建议的增删改重排）归类为正常的 `ephemeral_tail_refresh`，不再误报为缓存分叉；`WebRepairController` 在成功分支前把 `skipped`（如 `ruff_not_installed`）和零测试归一为 `CHECK_SKIPPED`，绝不清除历史失败；`WebAnswerSelector` 在主循环完成时接入统一主回答裁决。
- **模型等待、累计重试与断连本地恢复（[web/model_recovery.py](../src/stellarweaver/web/model_recovery.py)）**：`RetryGuard` 挂接 Web 事件流，在保留单次请求重试上限（默认 4 次）的基础上，为主模型叠加**单轮累计最多 6 次自动重试、连续失败 5 次即停止**保护（联网搜索与委派探索独立不占额度），并注入 `run_retries`/`run_retry_limit` 驱动前端等待计时、429 限流提示与倒计时；最终失败时 `local_report()` 纯离线依据 `outcome` 与 `report` 生成确定性本地执行摘要，让用户一键填入续接草稿而不重复已完成修改。
- **Web 命令路由与超长脚本保护（[web/command_policy.py](../src/stellarweaver/web/command_policy.py)）**：`WebPolicy` 仅在 Web 放行已注册且通过边界校验的 `recall_evidence`、`read_archived_output` 及项目根目录只读 Git 元数据（不扩充共享 `READ_TOOLS`）；在 `tool.finished` 落盘前前置拦截超长 `run_python_snippet`（>4,096 字符），以同一份安全中文 `ToolResult`（不回显正文）完成落盘与返回，彻底避免二次幂等落盘触发 `SessionError`；`delivery_guidance_for_command()` 按真实模式（直接编辑 / 隔离可写回 / 隔离无写回）输出准确交付指引。

### Web API、调度与写入

这一层构成完整的容器化工作台后端，按职责分为入口控制、异步调度与受控执行写入三段：

- **服务启动、认证、偏好与可观测性**：
  - [web/\_\_main\_\_.py](../src/stellarweaver/web/__main__.py) 提供统一命令行子入口（`migrate`、`serve`、`worker`、`writer`）；[web/app.py](../src/stellarweaver/web/app.py) 实现 FastAPI 路由、同源检查、`Principal` 访问控制、SSE 事件流与 `public_event()` 字段脱敏白名单；[web/offline.py](../src/stellarweaver/web/offline.py) 提供前端离线演练夹具；
  - [web/identity.py](../src/stellarweaver/web/identity.py)、[web/local_accounts.py](../src/stellarweaver/web/local_accounts.py)（scrypt 密码注册、本机工作区校验与首账号历史承接）与 [web/oidc.py](../src/stellarweaver/web/oidc.py)（PKCE S256 / RS256 团队登录与 HttpOnly 浏览器会话）负责身份认证；
  - [web/settings.py](../src/stellarweaver/web/settings.py)（环境变量与默认内置能力单一事实源）、[web/preferences.py](../src/stellarweaver/web/preferences.py)（账户与项目级差异合并、单一四档门禁规范化、AES-256-GCM 个人凭据加密、不可变任务快照）与 [web/observability.py](../src/stellarweaver/web/observability.py) / [web/administration.py](../src/stellarweaver/web/administration.py)（结构化日志、滑动窗口限流、`/readyz`、`/metrics` 与 Worker/Writer 心跳及容量监控）。
- **队列调度、事件持久化与会话生命周期**：
  - [web/db.py](../src/stellarweaver/web/db.py) 封装租户 RLS 事务（`scoped()`）、客户端幂等提交、`SKIP LOCKED` 队列领取与 UTC 周额度核算；[web/worker.py](../src/stellarweaver/web/worker.py) 实现多槽位轮转领取与重启中断恢复（`recover_stale_jobs` / `recover_interrupted`）；[web/execution.py](../src/stellarweaver/web/execution.py) 串联模型、策略、Web 适配层与复验执行；
  - [web/journal.py](../src/stellarweaver/web/journal.py)（`PgJournal`）、[web/approval.py](../src/stellarweaver/web/approval.py)（绑定指纹与 TTL 的单次原子审批）、[web/inputs.py](../src/stellarweaver/web/inputs.py)（运行中「立即补充」「排队追问」与运行中软预算更新）协作推进每轮状态；
  - [web/continuation.py](../src/stellarweaver/web/continuation.py) 为续接投影带快照有效性标记的跨轮证据；[web/history.py](../src/stellarweaver/web/history.py) 实现 G13 工作区快照捕获与分叉恢复；[web/output_archive.py](../src/stellarweaver/web/output_archive.py) 归档大输出并提供 `read_archived_output` 分页回查；[web/run_receipt.py](../src/stellarweaver/web/run_receipt.py) 与 [web/run_export.py](../src/stellarweaver/web/run_export.py) 生成运行收据与脱敏 JSON/Markdown/HTML 导出；[web/thread_titles.py](../src/stellarweaver/web/thread_titles.py) 本地提炼会话标题；[web/thread_cleanup.py](../src/stellarweaver/web/thread_cleanup.py) 异步清理已删除线程；[web/backup_drill.py](../src/stellarweaver/web/backup_drill.py) 提供独立容器联合恢复演练。
- **隔离沙箱执行与四条受控写入链路**：
  - [web/isolation.py](../src/stellarweaver/web/isolation.py) 管理私有裸仓/detached worktree 与一次性断网 `DockerRunner`；[web/snapshots.py](../src/stellarweaver/web/snapshots.py)（`SnapshotCache`）、[web/remote_runner.py](../src/stellarweaver/web/remote_runner.py) 与 [web/broker.py](../src/stellarweaver/web/broker.py) 负责增量快照传输、命令摘要匹配与容器清理；
  - [web/delivery.py](../src/stellarweaver/web/delivery.py) 负责 1.5s 有界实时 Diff 与 `reconcile_final_verification()` 终态校验；[web/review.py](../src/stellarweaver/web/review.py) 与 [web/undo.py](../src/stellarweaver/web/undo.py) 负责按 hunk 组装复验补丁、目标分支预检与隔离撤销；[web/writeback.py](../src/stellarweaver/web/writeback.py)、[web/historical_delivery.py](../src/stellarweaver/web/historical_delivery.py)、[web/direct.py](../src/stellarweaver/web/direct.py)、[web/direct_diagnostics.py](../src/stellarweaver/web/direct_diagnostics.py) 与 [web/write_conflicts.py](../src/stellarweaver/web/write_conflicts.py) 分别承载隔离写回、历史文件交付、原目录直接编辑落盘、写后只读 LSP 诊断及脱敏冲突证据报告。

### 扩展与改动管理

这一层同时承担三类“围绕工作区与本地状态”的周边基础设施：扩展加载、CLI 本地改动追踪、以及 SQLite 本地会话存储与恢复：

- **Skills 与本地 stdio MCP（[extensions/\_\_init\_\_.py](../src/stellarweaver/extensions/__init__.py)、[extensions/skills.py](../src/stellarweaver/extensions/skills.py)、[extensions/mcp.py](../src/stellarweaver/extensions/mcp.py)、[web/skills.py](../src/stellarweaver/web/skills.py)）**：`SkillCatalog` 与 Web `SkillLibrary` 从可信共享目录和成员已授权的项目 `.stellarweaver/skills` 发现技能元数据，模型按需通过 `load_skill` 读取正文，用户手选版本在执行前严格校验 SHA-256（技能正文作为不可信数据输入，绝不提权；Web 普通对话自动跳过全局目录扫描）。`MCPConnection` 基于官方 MCP 1.26 客户端管理 CLI 本地 stdio 服务，启动前校验工作区信任与 `allow_env`（拒绝凭据环境变量），支持在工具列表变更通知时于下一回合刷新 Schema，并在退出时安全关闭连接。
- **CLI 基线差异与证据化撤销（[changes/\_\_init\_\_.py](../src/stellarweaver/changes/__init__.py)）**：`ChangesManager` 在会话启动时记录 Git 暂存区、工作区和未跟踪文件基线（写入 `changes.baseline`）。运行 `/diff` 时，对启动基线、当前 Git 状态与已记录内置操作的路径取并集，清楚区分“启动前已有改动 / Agent 内置改动 / 外部工具改动”。运行 `/undo` 时，从最近一次内置写入逆序核验当前文件 `after` 哈希、权限与 `.before` 备份哈希（支持跨文件 `apply_patch` 成组撤销），遇外部修改立即保留现状并报告冲突。
- **本地 SQLite 会话、锁与中断恢复（[session/store.py](../src/stellarweaver/session/store.py)、[session/locking.py](../src/stellarweaver/session/locking.py)、[session/recovery.py](../src/stellarweaver/session/recovery.py)、[session/views.py](../src/stellarweaver/session/views.py)）**：`SessionStore` 为每个 CLI/评测会话维护独立 SQLite v3 数据库（含 `run_inputs`）、WAL 日志与 `artifacts/` 目录，回放与导出通过拷贝私有只读快照查询避免锁冲突；`locking.py` 提供基于 OS 的非阻塞单写锁（锁文件永不删除防止竞态）；`recovery.py` 的 `recovery_classification()` 与 `inspect_file()` 供 SQLite 与 Web 共同复用，按文件哈希与意图状态将未闭合操作分为五类恢复结论；`views.py` 将不可变快照纯函数渲染为 JSONL 或 Markdown。

### 评测与实验看板

这一层把离线安全与防漂移门禁、已收官归档的双基准运行器以及 Web 只读实验看板清晰分层，确保任何实验代码都不会污染日常运行时：

- **持续运行的离线安全与行为门禁（[evals/local_fixtures.py](../src/stellarweaver/evals/local_fixtures.py)、[evals/security_matrix.py](../src/stellarweaver/evals/security_matrix.py)、[evals/\_\_init\_\_.py](../src/stellarweaver/evals/__init__.py)、[evals/\_\_main\_\_.py](../src/stellarweaver/evals/__main__.py)）**：`local_fixtures.py` 与 `security_matrix.py` 在临时目录内用 `FakeModel`、真实 `ToolRegistry` 和内存外发接收器离线验证 `.env` 哨兵保护、凭据搜索拦截、版本冲突与 17 对安全控制契约；跨版本行为一致性回归位于纯测试层 `tests/_eval_regression/`，通过 11 份三层冻结基线与故障注入保障日常改动对非 Web 链路零漂移。
- **已收官归档的基准适配器与 Critic 协议**：
  - **Terminal-Bench 4.1**：[evals/terminal_bench.py](../src/stellarweaver/evals/terminal_bench.py) 实现 Harbor 原生 `StellarWeaverHarborAgent`、Docker 内存 `preflight`/`run` 与基于 `TrialLock` 根锁分母的 `summarize`，配合 [harbor_pricing.py](../src/stellarweaver/evals/harbor_pricing.py) 做多模型族用量估价；三代独立对抗审校协议位于 [runtime/critic.py](../src/stellarweaver/runtime/critic.py)、[critic_always_report.py](../src/stellarweaver/runtime/critic_always_report.py)、[critic_evidence_v2.py](../src/stellarweaver/runtime/critic_evidence_v2.py) 与 [shell_ast.py](../src/stellarweaver/runtime/shell_ast.py)（共享 Shell 管道与 `pipefail` 分析原语）；
  - **SWE-bench Lite**：[evals/swebench.py](../src/stellarweaver/evals/swebench.py)、[swebench_contract.py](../src/stellarweaver/evals/swebench_contract.py)、[swebench_official.py](../src/stellarweaver/evals/swebench_official.py)、[swebench_pilot.py](../src/stellarweaver/evals/swebench_pilot.py) 与 [provenance.py](../src/stellarweaver/evals/provenance.py) 实现五阶段批量流水线、独立评分环境隔离、四层哈希强绑定与配对对照。
- **Web 只读实验看板（[web/terminal_experiments.py](../src/stellarweaver/web/terminal_experiments.py)、[web/experiment_records.py](../src/stellarweaver/web/experiment_records.py)、[frontend/src/experiment.tsx](../frontend/src/experiment.tsx)）**：仅从服务端配置的只读目录加载已发布 JSON 报告（绝不执行模型或读取原始运行目录），支持旧归档只读投影（`project_terminal_report()`）与脱敏过滤，严格区分 `未采集`、真实 `0` 与部分覆盖率，并支持同条件试次的逐题对照与下载。

---

## 三、共享 Harness Runtime 与隔离扩展边界

### 1. 核心数据标识与主循环机制

| 标识 | 作用域与用途 |
| --- | --- |
| `workspace_id` / `session_id` / `run_id` | 分别标识工作区、对话线程（绑定私有 worktree 与递增事件游标）及单轮运行。 |
| `request_key` | 客户端提交幂等键，在租户与成员范围内去重。 |
| `call_id` / `operation_id` / `seq` | 分别配对模型工具调用、定位持久化操作（审批/意图/备份/结果）与提供 SSE 递增游标。 |

`Agent._drive()` 在每次回合中执行 **上下文投影 → 流式模型请求 → 助手消息与计划操作入库 → 工具分派与收尾**：
- **4 路保序只读并发**：启用 `parallel_read_tools` 后，连续内置只读工具通过 `ReadDispatch` 三阶段栅栏（顺序授权入库 → 最多 4 路并发 I/O → 严格保序执行 `PostToolUse` 与落盘）加速读取，遇写操作、命令、MCP 或交互审批立即退回串行。
- **3 路滑动只读探索（`ExplorationAgent`）**：通过 `delegate_exploration` 派生强制 `read-only` 的私密子 Agent（Web 侧 `Semaphore(3)` 滑动并发，CLI/评测严格串行），经 `ExplorationRequestScope` 精确独立计账并共用父运行与周额度；触发上限、停滞或截断时执行无 Thinking 收尾轮，回传精简结论与最多 32 份 `{path, sha256}` 证据。
- **长程容错**：支持 `length`/`max_tokens` 安全续写（丢弃截断的半截工具调用、防止空助手消息）、双级重复失败引导与熔断（默认 `3` 次软提醒贴附于工具结果尾部、`6` 次硬停）、4096 字符尾部滑动窗口推理复读检测（`stream_repetition_detection`），以及基于 `Retry-After` 的瞬态重试。
- **多模型协议适配**：DeepSeek Thinking 在进程内保留并回传保留轮次的 `reasoning_content`；Web 模型目录（[models.py](../src/stellarweaver/web/models.py)）支持 **DeepSeek Flash**、**Gemini 4 Neon** 与 **Gemini Helium**（经官方 OpenAI 兼容端点纯内存透传 `thought_signature`，并提供退役模型保护，持久化/导出绝不保存原始推理）。
- **上下文管线与确定性召回**：组合系统提示、按目录层级加载的 `AGENTS.md`（写入前后二次核对指纹）、导入加权 `RepoMap`（Web 粘性模式下固定在前缀指令区以保护缓存）、AST 预筛导航（超 100 `.py` 文件先字节预筛与缓存）和历史投影。通过最近 6 次实报 `prompt_tokens` 动态校准本地估算（`calibrated_context_budget`），压缩时固定前缀检查点（`sticky_context_checkpoint`）、保护最近 2 轮工具原文、按 35% 头 / 65% 尾双流截断，并按 `evidence_priority` 生成优先保留补丁/测试/诊断的摘要；日常工作台开放 `recall_evidence` 与 `read_archived_output` 供模型按需回查。
- **日常验收与单任务软预算**：[verification_receipts.py](../src/stellarweaver/runtime/verification_receipts.py) 统一识别命令身份、覆盖范围、跳过、零测试与过期状态；[acceptance.py](../src/stellarweaver/runtime/acceptance.py) 将交卷前一次性提醒与终态纯计算分离，输出 `acceptance.finalized`；[soft_budget.py](../src/stellarweaver/runtime/soft_budget.py) 扣除审批等待追踪主动时长、Token 与可选费用目标，按 70%/80%/95%/100% 阶梯提醒且不强杀长任务。

### 2. 共享隔离契约（Web 零泄漏设计）

为保证日常 Web 迭代绝不影响 CLI、SWE-bench 与 Terminal-Bench，共享核心模块（`policy/__init__.py`、`context/cache_audit.py`、`runtime/requirement_gate.py`、`runtime/repair.py`、`tools/registry.py`）保持纯共享默认语义；仅在两处提供默认 `None` 的显式依赖注入插槽：
- **[loop.py](../src/stellarweaver/runtime/loop.py)**：`cache_auditor_factory`、`repair_controller_factory`、`requirement_extractor`、`requirement_gate_policy`、`answer_selector`；
- **[acceptance.py](../src/stellarweaver/runtime/acceptance.py)**：`requirements_override`。

非 Web 入口不传入这些适配器，运行时不创建额外对象、不发新增事件、不添空字段；隔离效果由 `@pytest.mark.eval_regression` 与 11 份冻结基线持续验证。

---

## 四、Web 专属适配层、主回答连续性与故障恢复

所有 Web 专用行为全部收敛于 `src/stellarweaver/web/`，在 [execution.py](../src/stellarweaver/web/execution.py) 装配至 `Agent`（含 `_reset_run()` 生命周期一致）：

1. **统一主回答解析与证据裁决（[answer_resolution.py](../src/stellarweaver/web/answer_resolution.py)）**
   - 实时完成（经 `WebAnswerSelector`）与历史旧记录只读恢复共用同一证据判定函数：按 `operation_id` 去重，校验真实编辑前后 SHA-256，复用 `verification_receipts.py` 区分有效通过、过期、跳过、零测试、失败与只读查询，并按 **`CheckIdentity` + 最后编辑位置** 正确处理同项检查“先失败 → 后通过”的覆盖解除（不同检查的失败仍独立保留）。
   - 纯澄清、无实效跳过或空答不会覆写原主回答；真实纠错或失败推翻通过声明时突出展示并写入续接。
   - **四端统一消费**：`db.snapshot`、`db.recent`、`PgJournal.prior_turns` 与 `run_export`（JSON / Markdown / HTML）全部读取同一解析结果，前端不再维护第二套独立裁决。
   - **预算感知续接拼接**：`PgJournal.prior_turns` 在 12,000 字符限额内优先保留重要更正、失败结论与 `prominent` 限制提示，再裁剪长主回答细节，防止关键更正被截断。
2. **保守中文路径与意图解析（[requirement_policy.py](../src/stellarweaver/web/requirement_policy.py)）**
   - 保留 `报告2026.md`、`中文API.py`、`版本v2.py`、`资料src/app.py` 等真实中文文件名，仅剥离明确粘连的自然语言请求引导词；否定约束采用保守语义防止缩小禁止范围；按子句分离纯分析输入与交付物，由主动门禁与终态验收共享。
3. **连续动态尾部缓存审计与跳过检查归一（[runtime_adapters.py](../src/stellarweaver/web/runtime_adapters.py)）**
   - `WebPrefixCacheAuditor` 识别末尾连续多条动态系统消息块（工具证据、修复反馈、预算建议的增删改重排），准确归类 `ephemeral_tail_refresh`，仅在稳定前缀/模型/工具 schema 变化时记录 `unexpected_prefix_divergence`。
   - `WebRepairController` 在成功判定之前将 `skipped`（如 `ruff_not_installed`）与零测试归一为 `CHECK_SKIPPED`，绝不清除已有失败。
4. **Web 命令与超长脚本保护（[command_policy.py](../src/stellarweaver/web/command_policy.py)）**
   - 仅在 Web `WebPolicy` 放行已注册的只读会话工具（`recall_evidence`、`read_archived_output`）与项目根目录固定只读 Git 查询；
   - 在 `registry._record("tool.finished", ...)` 落盘前前置拦截超长 `run_python_snippet`（按 schema 动态上限 4,096 字符），以同一份安全中文 `ToolResult`（不回显脚本正文）同步写入事件与返回主循环，确保二次幂等落盘完全一致；
   - 按本轮真实能力（直接编辑 / 隔离可写回 / 隔离无写回）分流交付提示文案。
5. **模型等待态、累计重试保护与本地失败摘要（[model_recovery.py](../src/stellarweaver/web/model_recovery.py)）**
   - `RetryGuard` 挂接 Web 事件流，在原有单次请求 `max_retries`（默认 `4`）之内额外施加主模型 **单轮累计最多 6 次自动重试** 与 **连续失败 5 次停止** 保护（成功一次清零连续计数；联网搜索与委派探索独立不占额度），并补充 `run_retries` / `run_retry_limit` 字段驱动前端等待计时、429 限流提示与重试倒计时（[modelWait.tsx](../frontend/src/modelWait.tsx)）。
   - `local_report()` 在 `MODEL_REQUEST_FAILED` / `MODEL_RETRY_LIMIT` 终态下，纯离线依据已保存的 `outcome` 与 `report` 生成确定性本地执行摘要（变更文件范围、检查分类统计与未确认操作警告），支撑前端一键填入「继续未完成工作」草稿，避免重复已落盘修改。

---

## 五、Web 异步执行、写入链路与前后端契约

### 1. 任务执行与实时事件时序

```mermaid
sequenceDiagram
    participant UI as React 工作台
    participant API as FastAPI
    participant DB as PostgreSQL
    participant W as Worker & Agent
    participant M as ModelProvider
    participant E as Executor / Writer
    autonumber
    UI->>API: POST /api/v1/runs（含幂等键、模型、技能、软预算）
    API->>DB: 同事务冻结 web_snapshot、写入 runs 与 run_jobs
    API-->>UI: 202 + run_id
    W->>DB: SKIP LOCKED 领取任务，校验 (owner, attempt)
    loop 回合推进
        W->>M: 粘性前缀上下文 + 工具清单（经 RetryGuard 观测）
        M-->>W: 流式回复 / 工具调用（超时或 429 自动退避）
        opt 需要人工审批
            W->>DB: 写入 approvals（含规范化指纹与 TTL）
            API-->>UI: SSE 推送审批卡
            UI->>API: 提交批准决定
            W->>DB: 原子消费批准并二次复检
        end
        opt 隔离验证或直接编辑落盘
            W->>E: Executor 增量快照运行命令 / Writer 校验意图落盘
            E-->>W: 返回退出码、产物或写入回执
            W->>DB: 写入 tool.completed、diff.updated、LSP 诊断
        end
    end
    W->>DB: 终态主回答裁决、终态验收、run.receipt 与队列 done
    API-->>UI: SSE 推送终态，前端刷新权威快照与报告
```

### 2. 配置快照、输入队列与写入链路

- **个人与项目偏好快照（[preferences.py](../src/stellarweaver/web/preferences.py)）**：解析优先级为「部署硬上限 → 本轮显式提交 → 项目覆盖 → 个人默认 → 服务默认」。需求完成检查统一为单一四档枚举 `requirement_gate_mode`（`off` / `record_only` / `smart` / `strict`），保守迁移旧布尔覆盖并在保存时清理冲突键。提交时冻结公开 `web_snapshot` 与凭据版本，后续修改设置不追溯已入队任务。
- **运行中输入与实时状态**：Web 通过 [WebInbox](../src/stellarweaver/web/inputs.py)（CLI `chat` 通过 [CliSteeringInbox](../src/stellarweaver/ui/steering.py) + 终端焦点协调）处理「立即补充」与「排队追问」，消费时锁定同一 `runs` 行并使未启动旧计划按 `SUPERSEDED_BY_USER_INPUT` 让步；L0 元工具 `update_plan` 驱动实时任务计划；[delivery.py](../src/stellarweaver/web/delivery.py) 以 1.5 秒有界截止聚合纯只读实时 Diff（三态 `complete`/`partial`/`unavailable`），终态由 `reconcile_final_verification()` 统一校准四处验证状态。
- **隔离验证与增量快照**：隔离线程在 `/state` 创建独立裸仓库与 detached worktree（基线上限 6,000 文件 / 32 MiB）。`RemoteRunner` 通过内容寻址缓存（`SnapshotCache`）仅增量上传变更文件至 `executor`，摘要不符自动回退全量；`sandbox-workspace` 容器保留 `/app/.venv/bin` 供预装的 `ruff`/`pytest` 离线执行。
- **四条受控写入/交付路径**：
  1. **补丁审阅与复验（[review.py](../src/stellarweaver/web/review.py)）**：按 hunk 组装补丁在独立 worktree 重跑全部登记检查，并预检目标分支与本地暂存区后交接下载；
  2. **隔离写回（[writeback.py](../src/stellarweaver/web/writeback.py)）**：从上次交付反推最多 64 轮净变更，Writer 校验基线/暂存/哈希并保存写前副本至 `/recovery/<run_id>/` 后发布；
  3. **历史文件交付（[historical_delivery.py](../src/stellarweaver/web/historical_delivery.py)）**：允许从旧隔离会话快照向前检索并勾选最多 128 个文件写入原项目，无需重新调用模型；
  4. **直接编辑原项目（[direct.py](../src/stellarweaver/web/direct.py)、[direct_diagnostics.py](../src/stellarweaver/web/direct_diagnostics.py)、[write_conflicts.py](../src/stellarweaver/web/write_conflicts.py)）**：Worker 保持只读挂载并保留完整预览/审批链，获准意图由 Writer 在校验分支/`HEAD`/暂存/`_direct_revision`/哈希并保存恢复副本后直接落盘，随后由 Worker 校验摘要执行有界只读 LSP 诊断（单文件 3s / 最多 5 文件 / 总 8s）。

### Web 前端与 API

前端核心模块（`frontend/src/`）：
- **会话与状态**：`main.tsx`（根状态、`AbortController` 切换、SSE `rAF` 批量渲染与 4 路由 `React.lazy` 懒加载）、`api.ts`（REST & SSE 解码）、`conversation.tsx`（轮次、过程折叠、主回答与补充、审批卡）、`modelWait.tsx`（服务端基准等待计时、429 限流与重试倒计时）、`plan.tsx`（任务计划与实时 Diff 提取）、`input-queue.tsx`、`model-selection.tsx`、`run-actions.tsx`、`projects.tsx`。
- **验收、交付与恢复**：`inspector.tsx`、`acceptance.tsx`（终态验收与运行中软预算编辑）、`runReceipt.tsx`（收据、分桶用量含失败请求估算、配置诊断）、`writeback.tsx`、`historyDelivery.tsx`、`writeConflict.tsx`。
- **设置、管理与扩展（懒加载页）**：`settings.tsx`、`settingsAdvanced.tsx`、`settingsSystem.tsx`、`skills.tsx`、`admin.tsx`、`experiment.tsx`。

核心接口分组（[app.py](../src/stellarweaver/web/app.py) 与 [observability.py](../src/stellarweaver/web/observability.py)）：

| 接口分组 | 关键端点 |
| --- | --- |
| 认证与会话 | `GET /api/v1/auth/config`、`POST /auth/register`、`/auth/login`、`/auth/logout`、OIDC 回调 |
| 工作区与线程 | `GET/POST/PATCH /api/v1/workspaces*`、`GET/PATCH/DELETE /api/v1/threads*` |
| 运行与流式事件 | `GET/POST /api/v1/runs`、`GET /runs/{id}`、`GET /runs/{id}/events?after=`、`POST /runs/{id}/cancel` |
| 输入、预算与审批 | `GET/POST/PATCH/DELETE /runs/{id}/inputs*`、`PUT /runs/{id}/budget`、`POST /runs/{id}/approvals/{aid}` |
| 报告、导出与交付 | `GET /runs/{id}/report`、`/operations/{oid}/output`、`GET /runs/{id}/export?format=json\|html\|markdown`、`GET/POST /runs/{id}/undo`、`/writeback`、`/history-delivery`、`patch` / `review` |
| 设置、技能与看板 | `GET/PUT /api/v1/settings`、`POST /settings/keys/{service}`、`POST /settings/projects/{wid}/revoke-direct`、`GET /settings/system*`、`GET /skills*`、`GET /experiments*` |
| 健康与可观测性 | `GET /healthz`（存活）、`GET /readyz`（就绪与活跃 SSE 数）、`GET /metrics`（Prometheus 文本指标） |

---

## 六、CLI、扩展与评测边界

- **CLI 持久化与改动管理**：[SessionStore](../src/stellarweaver/session/store.py) 按会话维护 SQLite v3 与 `artifacts/`，支持中断工具协调；[ChangesManager](../src/stellarweaver/changes/__init__.py) 记录启动基线以支撑 `/diff` 归因与按哈希验证的 `/undo`（含 `apply_patch` 成组撤销）。
- **Skills 与 MCP（[extensions/](../src/stellarweaver/extensions)）**：Web 共享与已授权项目技能支持自主 `load_skill` 或固定版本引用（普通对话默认跳过全局 Skills 目录扫描）；CLI 支持受控本地 stdio MCP，动态刷新 `tools/list` 并在进程退出时回收连接。
- **评测与离线回归边界**：CLI / Web / SWE-bench 经 `build_agent` 装配完整工具面；Terminal-Bench 4.1 经 Harbor 原生适配器 `StellarWeaverHarborAgent` 调用 `build_terminal_agent` 装配 `terminal-minimal` 单 `bash` 运行时（不含宿主机文件/Git/LSP/Web 适配器）。两套基准均已收官归档，完整运行器架构、冻结参数与防漂移回归门禁见 [EVALUATION.md](EVALUATION.md)。
