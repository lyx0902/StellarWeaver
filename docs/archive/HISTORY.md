# StellarWeaver 开发历史 · 2026-10-25 至 12-23

这里按交付时间记录提交、工程决策、实测结果与当时的限制。CLI 的 V1 核对表和 Web G0–G5 的验收条件可以展开查阅。历史配置仅用于理解当时的行为。

[设计沿革](DESIGN_HISTORY.md) · [Web/CLI 交付与连续性设计](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md) · [第一周期验收](ACCEPTANCE_2026-12-19.md) · [第二周期验收](ACCEPTANCE_2026-12-23.md) · [Critic 演进](TB41_CRITIC_DESIGN.md)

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

早期交付按 CLI、工作台与共享 Harness 三条线记录。此处的版本、开关默认值和测试数均属于当时的环境。

### CLI M0–M5 · 2026-10-25

- **CLI M0–M5（`1d6b683`..`444e42f`）**：统一 `build_agent` 与单 Agent 循环、SQLite Journal（`sessions`/`replay`/`export`/`resume`）、`/diff` 与 `/undo`、Windows Job Object / POSIX 进程组受控命令清理、DeepSeek Thinking 流式/非流式协议、分目录 `AGENTS.md`、可信 Skills 与 stdio MCP。

| 阶段 | 主要交付 |
| --- | --- |
| M0 | **工程基线。** 建立 Python `src` 包、uv 锁定环境、TOML 配置和共享模型接口。提供可用脚本或回调驱动的 FakeModel，接通 `chat`、`exec`、`version` 和 `doctor --offline`。<br/>**验收。** 在 Windows 和 Python 3.12.6 上核对离线环境、CLI 帮助、版本及本地诊断。 |
| M1 | **工具与执行。** 实现文件枚举、读取、搜索、新建、编辑、命令执行及两项 Git 查询。Agent 逐轮检查参数、路径、授权和预算。编辑前核对 SHA-256，命令记录真实退出码，工具意图和结果写入 SQLite。<br/>**验收。** FakeModel 在临时 Git 仓库完成读取、修改及复测，真实 unittest 退出码从 `1` 变为 `0`。阶段检查 107 项通过、2 项跳过。 |
| M2 | **真实模型与流式续聊。** 接入 DeepSeek Chat Completions。SSE 先聚合工具名、参数和 ID，再执行完整工具调用。CLI 追问沿用原会话，每项新任务重新计算运行预算。<br/>**验收。** DeepSeek 修复临时仓库中的分页校验问题，使用 7 次模型请求和 10 次工具调用，真实测试退出码 `1 → 0`，独立检查通过 14 条断言。 |
| M3 | **恢复与上下文。** 加入 SQLite schema 2、检查点、会话列表、回放、导出及恢复。中断后以哈希核对文件状态，将未确认的命令留待人工核对。按目录读取 `AGENTS.md`，用 Python AST 生成 repo map，并按完整工具回合压缩历史。之后将默认窗口配置提高到 100,000 tokens。<br/>**验收。** 用真实进程退出覆盖文件写入未记账和命令结果未保存两类场景。阶段检查 307 项通过、5 项跳过，后续 100k 窗口另有专项回归。 |
| M4 | **扩展与改动管理。** 从受信目录按需加载 Skills，通过本地 stdio MCP 发现和调用工具。记录 Git 启动基线，`/diff` 区分已有改动、Agent 内置操作及其他变化，`/undo` 按路径、哈希和权限核验后单步撤销。<br/>**验收。** 离线演示验证技能引导工具调用，以及 MCP 连接和关闭。扩展专项 26 项通过，CLI/UI 专项 64 项通过。 |
| M5 | **独立评测与分发。** 建立 20 题固定任务集，使用独立行为断言、改动范围和运行终态评分。保存题目版本、原报告、评分规则和重评分收据，并检查 wheel 与 sdist 的内容和加载。<br/>**验收。** FakeModel 参考动作通过 20/20，验证了工具和评分链路。DeepSeek 每题实际运行一次，独立初评 19/20。修正 Q01 的额外读取判定后，使用原记录重评分为 20/20，新增模型调用为 0。 |
| V1 补充验收 | 扩展运行总时限覆盖范围，补齐 Windows 受管子进程回收、授权期间指令变化复检、Git 基线对照和分发排除规则。该批次全量离线检查 471 项通过、4 项跳过。随后为普通终端缺 Git 的启动场景另跑了 21 项专项回归。 [复现命令](../EVALUATION.md#复现入口) |

<details>
<summary>V1 的 25 条验收要求、逐条核对与平台边界</summary>

原始环境为 Windows 11、Python 3.12.6。下表将每条要求与对应的验收结果并列。编号沿用原规范，离线回归和已保存的模型实测分别记录。

| # | 要求 | 当时的证据与边界 |
|---|---|---|
| 1 | CLI 能启动 chat 和非交互 exec。 | CLI、持续聊天、真实公开runtime测试；最小入口可运行 |
| 2 | 至少一个真实 provider 可接入，缺 Key 时离线模式仍可用。 | DeepSeek历史完整20题；当前默认测试/Fake无网络。此次修复没有重新请求模型 |
| 3 | 模型可发现并调用八个内置工具。 | registry/Agent闭环与完整离线20题 |
| 4 | 能完成“定位 → 修改 → 测试失败 → 再修改 → 通过”的真实文件闭环。 | 临时Git真实文件和unittest；`python -m stellarweaver.demo` |
| 5 | 流式工具参数组装完整后才执行。 | streaming分片、坏JSON、缺finish、断流回归 |
| 6 | 参数错误、未知工具和权限拒绝都成为结构化结果。 | registry、policy与Agent完整工具回合 |
| 7 | 工具、模型和总任务均有边界明确的预算。 | 共享恢复/基线/扩展/执行deadline，清理后保存outcome；同步阶段返回后记账，CLI初始化与provider最终关闭另计 |
| 8 | 只读模式程序级禁止修改与任意命令。 | schema与dispatch双层限制，命令和写入拒绝 |
| 9 | 非交互授权不足不会挂起。 | 无TTY明确blocked、退出3，精确策略授权 |
| 10 | 超时和取消能清理受管进程。 | Windows Job Object真实PID测试，父先退出/detach/双取消；MCP SDK关闭。搜索/Git及基线不吞unknown；范围限受管创建树，非OS沙箱 |
| 11 | 修改前检查版本，冲突时保护现有文件。 | 完整SHA-256、唯一替换、授权后路径/hash/权限复检 |
| 12 | diff 区分用户原改动与 Agent 改动。 | 脏Git/index不变；基线路径删除/还原clean/rename/类型变化回归 |
| 13 | /undo 仅回退可证明匹配的内置编辑。 | before/after、权限及快照hash匹配；冲突拒绝，逆序单步 |
| 14 | SQLite 记录消息、工具执行、授权和制品。 | schema2事务、外键、单写者锁与UI持久化顺序测试 |
| 15 | resume 不自动重跑结果未知的副作用。 | 真os._exit后命令counter保持1，文件after状态只确认，连续恢复不放行unknown |
| 16 | replay 不调用模型、不执行工具。 | 只读快照、无原DB sidecar、provider未构造 |
| 17 | 上下文压缩保留完整工具回合与真实证据。 | context/M3压力及100k大源码回归；UTF-8 bytes保守估算，非精确tokenizer |
| 18 | 根与子目录 AGENTS.md 的范围可解释。 | 根到操作祖先目录；授权后新增/修改/删除返回INSTRUCTIONS_UPDATED且0副作用；最终检查后外部并发竞争仍有限制 |
| 19 | Skills 可发现、加载并记录。 | 本地技能、来源/hash、按需加载事件与演示 |
| 20 | 本地 MCP stdio 工具真实发现、调用与关闭。 | 官方SDK，本地真服务器分页/刷新/超时/取消/关闭测试和演示 |
| 21 | JSONL 事件有效且 stdout 无 UI 噪声。 | CLI/公开runtime/预算超时都解析连续seq的实际JSONL |
| 22 | 默认测试无需外网和付费 Key。 | 全量pytest离线；API需显式命令，不因.env存在自动联网 |
| 23 | 至少 20 个任务 fixture 及独立评分入口已建立。 | 8bug/4feature/4cross-file/2test/2understanding；oracle及变异回归 |
| 24 | 真实评测结果与未运行项清楚区分。 | 保留原19/20、旧回执与新来源收据；旧规则19/20、新规则20/20，0新模型调用 |
| 25 | README 的功能声明与实际实现一致。 | 同步预算/Windows/diff/指令/分发/评分范围，详见本节 V1 补充验收 |

全量离线结果：471 passed、4 skipped（206.27秒）；Ruff/格式/mypy通过。4项跳过为当前账户符号链接权限3项和POSIX权限1项。

新增回归入口：

- `tests/integration/test_total_wall_budget.py`：慢基线/真实慢MCP/同步恢复、共享deadline、清理后结果、chat初始化和用户等待。
- `tests/unit/test_diff_baseline_edges.py`：所有观察前后比较Git index及工作区字节。
- `tests/integration/test_instruction_approval.py` 和 `tests/unit/test_registry_authorization_hooks.py`：授权窗口根/子目录指令变化，读写与命令及回调恢复。
- `tests/unit/test_win32_job.py`：Job创建、后代回收、breakaway、取消和失败边界。
- `tests/unit/test_command_wrappers.py`、`tests/integration/test_command_wrapper_cleanup.py` 和 `tests/unit/test_changes_observation_failures.py`：内部查询保留终态与证据，未知观察不折无Git继续。
- `tests/integration/test_eval_provenance.py`：来源字节校验、规则差异、拒覆盖、漂移与篡改检测。
- `tests/integration/test_packaging.py`：合成私有状态的sdist与直接wheel内容检查。

分发检查包含源码包和wheel实际构建、资源清单扫描及隔离加载smoke。sdist保留源码/测试/文档/评测夹具/示例/模板，排除IDE、真实环境文件、数据库、私钥与本机验证收据；完整收据仅留在本地的 `docs/validation`，不随 GitHub 源码或 sdist 提供；公开范围见[验证记录](../EVALUATION.md)。

应用层授权、工作区锁、Job Object和oracle位置不能替代容器/低权限OS隔离。POSIX进程组不能保证回收主动setsid逃组的子进程，Windows外部broker代启也不属于Job继承树。精确tokenizer、DockerBackend、其他平台实跑、CI和评测比较是明确后续工作，不写成已经完成。

</details>

### Web 工作台 G0–G12 · 2026-11

- **Web 工作台 G0–G12（`444e42f`..`af02a92`）**：React + FastAPI + PostgreSQL 17 + 独立 Worker + 专用 Docker Executor；线程独立 Git worktree、只读/`auto`/修改三模式、原子单次审批、按文件/改动块反馈与独立复验、目标分支冲突预检与 IDE 补丁下载、无项目普通对话、共享与项目级 Skills 库、200k 窗口持久化（G11）、线程删除清理（G12）、账号密码登录与可选团队 OIDC（RBAC + RLS）。

| 阶段 | 主要交付 |
| --- | --- |
| G0–G1 | **只读工作台。** React 通过 REST 在登记项目中提交任务，FastAPI 与 CLI 复用 Agent 装配。PostgreSQL 保存运行、消息、工具意图及结果，前端用 SSE 查看时间线，刷新后按游标补读。<br/>**验收。** PostgreSQL 17 集成测试覆盖租户边界和重复提交。Edge 用真实 Git 仓库验证文件枚举与刷新恢复，Agent、CLI、恢复与预算相关回归 66 项通过。 |
| G2 | **浏览器修复闭环。** 在工作台查看差异、逐项批准编辑或测试、取消运行及下载 JSON 报告。编辑落盘前再次核对哈希与项目指令。测试证据绑定文件快照，后续编辑会使旧验证过期。<br/>**验收。** Edge 在临时仓库跑通审批、刷新、取消和报告交付，离线修复的真实测试退出码为 `1 → 0`。另一次 DeepSeek 试跑完成读取和经批准的编辑，测试状态为未运行。 |
| G3 | **持久队列与部署。** 把运行记录和 `run_jobs` 在同一事务写入，独立 worker 核对领取归属。Compose 组织 PostgreSQL、迁移、API、worker 与前端。已领取任务异常退出时保留进度和未确认操作。<br/>**验收。** 用不同 API 进程验证重启后任务只被领取一次。强制终止覆盖审批前和运行测试中两种情况，另验证数据库转储恢复及容器重建。队列批次 35 项、Compose 批次 40 项相关回归通过。 |
| G4 | **任务隔离与审阅。** 从项目已提交的基线创建线程专属 worktree，原线程续问可以复用工作区。验证命令在一次性 Linux 容器内运行。可按改动块审阅、导出，并在同基线的新 worktree 应用选中补丁后复验。<br/>**验收。** 使用 PostgreSQL、Docker 和 FakeModel 覆盖同仓库双任务、凭据隔离、超时清理、原线程续接及部分补丁复验。该阶段全量检查 499 项通过、4 项跳过。 |
| G5 | **团队试点与执行服务。** 引入 OIDC、成员角色、项目授权、提交限流、活跃任务和模型用量配额及审计。专用执行服务负责启动验证容器，worker 通过内部网络分派验证。<br/>**验收。** 双账号分别修复并导出补丁，验证容器可并行运行。签名 OIDC 夹具通过登录和注销检查，执行服务重启后清理遗留容器，运行中的验证保留未确认状态。该阶段全量检查 501 项通过、4 项跳过，Edge 端到端 2 项通过。实际组织身份源、生产 HTTPS 和数据库与状态卷的联合恢复仍待验收。 |

<details>
<summary>G0–G5 设计验收条件与任务认领约束</summary>

以下为阶段设计目标。实际交付边界以上表和逐批验收为准。G4 的隔离能力沿用到 G5，由独立执行服务负责容器操作。旧的 [G4 部署覆盖文件](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/deploy/compose.g4.yaml) 只供历史复现。

| 阶段 | 交付 | 必过验收 |
| --- | --- | --- |
| **G0：确定共享契约** | 梳理 `cli.py`、Agent、会话/制品接口；提取运行服务和审批注入；定义 OpenAPI、SSE 消息及会话游标。CLI 继续写 SQLite。 | 现有 CLI 真实临时 Git 读改测回归不退化；同一 FakeModel 脚本可用测试适配器接收持久事件，临时文本不污染恢复记录。 |
| **G1：PostgreSQL + 可运行的只读 GUI** | 数据库 Compose、Alembic 初版、个人租户、后端项目/会话/运行 API、最小 React 页面与 SSE。首版 Web 直接使用 PostgreSQL；单进程接单，崩溃时中断，历史可读。 | 从空卷迁移；浏览器用 FakeModel 真实读取临时 Git 仓库；断开、刷新及重启 API 后补读历史，不重发任务；两个租户测试身份不能访问对方数据。 |
| **G2：可审阅的修复闭环** | 三栏工作台、受控文件预览、写入审批、取消、diff、命令证据和报告下载；现有 DeepSeek 接入 GUI。检查结果与对应补丁/工作区快照绑定，变更后标为过期。 | 浏览器跑通批准编辑→测试失败→修复→测试通过→下载报告；拒绝、过期、重复审批和 hash 冲突都无写入；刷新继续显示同一运行。离线全流程过后，显式跑一条短 DeepSeek 工具任务，记录实际结果。 |
| **G3：Compose 发布与独立 worker** | 前端生产构建、Python 运行镜像、数据库迁移及持久卷；运行请求与 job 同事务入库，worker 从 PostgreSQL 接单；先不用 Redis。 | 从干净环境部署、不需在宿主手动启动 Node；数据库重启、API 重启、worker 在副作用前后死亡均有明确结论；演练备份恢复、停止与更新，表与制品均可核对。 |
| **G4：任务级隔离** | 实现受控执行服务、任务工作区、受限运行环境、限额与真实清理；明确 Windows 宿主模式和容器模式的能力差异。 | 两个任务看不到彼此的工作区及宿主/服务凭据；非授权文件操作被拒；取消、超时及执行端断联不误报清理成功；只能导出授权的补丁与制品。此阶段前不开放不可信用户写/命令执行。 |
| **G5：多用户、多会话上线准备** | 正式身份入口（优先 OIDC）、成员角色、工作区权限、限流/并发/DeepSeek 用量配额、审计与留存；脱敏报告和备份恢复流程。 | 两用户两租户交叉验证会话、SSE、审批、取消、文件与制品；连接池交替复用不串数据；同会话重入被拒；相同工作区的写入互斥；一用户超额不阻塞其他用户。G4 未完成时不上线共享执行。 |

G3 接单设计：先在短事务中从队列表认领排队项，可用 `FOR UPDATE SKIP LOCKED`；提交后才执行。API 不依赖进程内队列保留已接受任务。worker 写入时核对运行拥有者和尝试号，旧 worker 不能覆盖新状态。未开始的排队项可安全再派；已开始的运行在 worker 故障时进入核对流程，**不自动重放已取得授权或可能已执行的工具**。特别是命令已写开始意图但没有结果时，要先核查旧任务环境和制品，必要时等待人工确认。数据库拥有权能保护账本，不能阻止已经发出的一条外部命令继续运行。见 [PostgreSQL 队列行锁](https://www.postgresql.org/docs/current/sql-select.html)。

</details>

#### 账号、交付和实验管理

| 范围 | 主要交付 |
| --- | --- |
| 本机工作台 | 账号密码注册与登录、旧历史继承、多个工作区、会话归档与恢复。普通对话可独立使用，项目工作区别名持久化于 PostgreSQL。 |
| 交互与交付 | 流式回复按轮展示，最终回复后折叠工具过程，输入区显示上下文用量。支持在原线程反馈审阅意见，并在选块复验后为当前 checkout 预检和导出 IDE 交接补丁。 |
| 用量与扩展 | 用量页按北京时间计算今日展示，打开时每 30 秒刷新。工作台提供只读 Skills 库，CLI 保留运行时 Skills 和本地 stdio MCP。 |
| 模型协议 | DeepSeek 默认启用 Thinking，强度为 `high`。正文和工具证据在界面与存储中可见，原始推理留在活动进程。`ds_search` 由模型按需调用。 |
| SWE-bench Lite | 完成基于固定数据修订的批量适配、候选补丁导出和独立评分。三题试跑记录为两题通过、一题未评分。23 道 `dev` 已冻结清单，其余环境准备和完整运行继续按实验计划推进。 |

11 月 20 日的差距审查还提出了线程分叉、逐行反馈与 PR 联动、应用预览、扩展接入、跨会话记忆和调度。后续已落地的工作见第 7 节，其余方向以[路线图](../ROADMAP.md)为准。内部 20 题在原候选上修订评分规则后从 19/20 变为 20/20，不能将重评分计作新一轮模型运行。SWE 的三个早期样本另见[评测报告](SWEBENCH_EVAL.md)。

### 共享 Harness · 2026-11-21 至 11-22

- **Harness M0–M10（`91b7164`，2026-11-21 ~ 11-22）**：
  - `M0–M1`：源码审计、统一评测契约（Manifest/Attempt/Score/Evidence）与离线重汇总/配对校验（`swebench_contract.py`）。
  - `M2–M4`：固定本地边界夹具（`local_fixtures.py`）、L0–L3 工具能力与受保护路径守卫、可信 `HookManager`（`PreToolUse`/`PermissionRequest`/`PostToolUse`）与授权后复核。
  - `M5–M8`：`sandbox-workspace` / `sandbox-read-only` 断网非 root 容器与 `verification` 专用验证镜像、受控开发工具（`run_tests`/`discover_tests`/`check_syntax`/`run_linter`）、Python AST 符号/引用/相关测试导航（`find_symbol`/`find_references`/`find_related_tests`）、诊断驱动修复控制器（`feedback`/`enforce`）。
  - `M9–M10`：`stage_patch` 多文件补丁暂存、`task_evidence` 任务证据投影、`budget_guidance` 预算阶段提示与实验看板（支持多报告筛选、配对对照与脱敏 JSON 下载）。

---

## 3. N 阶段 Batch 1–3、上下文三项优化与子 Agent 并发（2026-11-23 ~ 11-24）

对应提交 `1a7cde7`、`bffdd21`、`9851989`，所有新开关默认关闭并同步接入 CLI、Web 与 SWE-bench（详细设计见 [06_PIPELINE_OPTIMIZATION.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/06_PIPELINE_OPTIMIZATION.md) 与 [DESIGN_HISTORY.md](DESIGN_HISTORY.md)）：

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
- **阶段决策**：正式收官归档至 [SWEBENCH_EVAL.md](SWEBENCH_EVAL.md)，不再推进 `test` 300 题或进一步消融，评测重心转向 Terminal-Bench 4.1。

---

## 5. Harness Phase 1–4、Terminal-Bench 4.1 评测体系与 Critic Phase 1（2026-11-25 ~ 12-06）

详细设计见 [DESIGN_HISTORY.md](DESIGN_HISTORY.md#模块六评测体系tb-41-演进与-fresh-context-critic)，逐题实测数据见 [TB4.1_EVAL.md](TB4.1_EVAL.md) 与 [TB4.1_SUBSET.md](../TB4.1_SUBSET.md)。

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

完成原 P0–P2 安全与可靠性规划（详细设计见 [DESIGN_HISTORY.md](DESIGN_HISTORY.md#模块五工具安全边界权限授权沙箱隔离与联合恢复)）中全部两项 P0 门禁：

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

此表保留 12 月 19 日的规划编号。具体历史版本可从[原稿索引](README.md#sources)调取。

| 原文档 | 处置状态 | 已实现部分去向 | 未完成 / 暂缓部分去向 |
| --- | --- | --- | --- |
| [05_SECURITY_REPAIR_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_REPAIR_PLAN.md) / [05_SECURITY_EVAL_DRAFT.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_EVAL_DRAFT.md) | 已提炼至设计沿革 | M0–M10 并入本文 §2 及 [DESIGN_HISTORY.md](DESIGN_HISTORY.md) | 外部安全套件与受限联网沙箱/跨语言索引并入 [DESIGN_HISTORY.md](DESIGN_HISTORY.md) 与 [ROADMAP.md](../ROADMAP.md) |
| [06_PIPELINE_OPTIMIZATION.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/06_PIPELINE_OPTIMIZATION.md) | 已提炼至设计沿革 | N0–N6 并入本文 §3 及 [DESIGN_HISTORY.md](DESIGN_HISTORY.md) | 热容器受控写回与宿主通配取舍写入 [DESIGN_HISTORY.md](DESIGN_HISTORY.md) |
| `StellarWeaver_Harness_Roadmap.md` | 已吸收并删除 | Phase 1–4 与增量项并入本文 §5 及 [DESIGN_HISTORY.md](DESIGN_HISTORY.md) | 跳过的 Phase 3b / PTY 列入 [ROADMAP.md](../ROADMAP.md#暂缓与不列入当前路线图的事项)；63 题全量见 `ROADMAP.md` A6 |
| `HARNESS_P0_P2_PROJECT_PLAN.md` | 已吸收并删除 | P0.1 / P0.2 并入本文 §6 及 [DESIGN_HISTORY.md](DESIGN_HISTORY.md) | P0.3→A1、P1.1→A2、P1.2→A3、P1.3→B5、P1.4→A4、P2.1→C2、P2.2→A5，统一收口至 [ROADMAP.md](../ROADMAP.md) |
| `HARNESS_REVIEW_2026-12-12.md` | 已吸收并删除 | 排名 1/2/5 与 Web Batch 1 已落地项并入本文 §7–§8，五大 Harness 借鉴并入 [DESIGN_HISTORY.md](DESIGN_HISTORY.md) | 其余未推进项并入 [ROADMAP.md](../ROADMAP.md)（A1/A3/A4/B1–B5），不投入项列入文末暂缓清单 |
| `HARNESS_STABILITY_P1_NEON_2026-12-17.md` | 已吸收并删除 | 9 项 P1.0–P1.2 修复并入本文 §8 及 [DESIGN_HISTORY.md](DESIGN_HISTORY.md) | LSP 隔离→C1、生产行为指纹→C3，列入 [ROADMAP.md](../ROADMAP.md) |
| [ACCEPTANCE_2026-12-19.md](ACCEPTANCE_2026-12-19.md) | 保留全部验收记录，修复链接 | 保留 M0–M10 至 2026-12-19 完整原始验收证据本 | 2026-12-20 至 12-23 第二周期封存于 [ACCEPTANCE_2026-12-23.md](ACCEPTANCE_2026-12-23.md) |

---

## 12. 第二周期收官：TB4.1 V2、工作台配置写回体系与稳定性加固（2026-12-20 ~ 12-23）

本周期完成 Terminal-Bench 4.1 全量收官、Web 工作台个人设置与写入安全体系（`g17`–`g19`）、工程交付 P0 与全仓加固、主回答连续性修复以及模型异常恢复收尾，之后进入功能收敛与日常使用阶段（逐批验收明细见 [ACCEPTANCE_2026-12-23.md](ACCEPTANCE_2026-12-23.md)，两份设计任务书合集见 [WEB_DELIVERY_AND_CONTINUITY_DESIGN.md](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md)）：

| 阶段 / 提交 | 核心交付 | 关键验收结论 |
| --- | --- | --- |
| **TB4.1 V2 全量收官**（`7c9f373`，12-20–21） | Fullpower 父增强 + `always_report` / `evidence_v2` 独立 Critic 在 `DeepSeek-V4.1-Flash-1214` 上跑完 `fast-agent` 19 题全量，并上线 `benchmark-site` 静态评测展示站（GitHub Pages）。 | 单次（`1×`）通过 **`13/19（68.4%）`**（高于同基座官方 Claude Code `1214 (5×)` 期望 `63.2%`），0 异常、0 非预期前缀分歧、缓存命中 `98.05%`、总标准价 `$18.57`；详见 [TB4.1_EVAL-V2.md](../TB4.1_EVAL-V2.md)。 |
| **交付验收与全仓四域加固**（12-21–22） | 落地统一有效验证（`verification_receipts.py`）、终态验收分离（`acceptance.py`）、单任务软预算（`soft_budget.py`）、运行收据增强、证据优先压缩摘要与 `recall_evidence`，以及 `Retry-After`、审批后写锁、SSRF/HTTPS 校验、SSE `rAF` 节流与路由懒加载、`/readyz`/`/metrics`、GitHub Actions CI；Web 默认内置全部无冲突 Harness 能力。 | 离线单测 **888+ passed**，PG17 集成 **23 passed**，Edge E2E **22 passed**，评测隔离 `158 passed, 1 skipped`。 |
| **工作台设置、隔离写回与直接编辑**（`c4db0d6`、`a45172a`、`5a2c7d9`、`c0f81d2`，12-21–22） | `g17`–`g19` 迁移落地账户/项目差异偏好、AES-256-GCM 个人凭据加密、配置历史与系统监控、独立 `writer` 服务、隔离手动/自动写回、历史文件交付、受控直接编辑原项目（`_direct_revision` 与写前恢复卷）、直接编辑后 LSP 诊断及 `auto` 模式只读 Git 查询。 | 临时 PG17 集成 **24 passed**，Edge 模拟回归 **20–24 passed**，独立 Windows 绑定挂载实测写入与冲突保护通过。 |
| **CI 模块冲突与主回答连续性 P0/P1**（`7fa7868`、`81cf925`，12-22–23） | 启用 `pytest --import-mode=importlib` 修复 CI；P0.4 恢复 5 个共享核心文件为纯默认语义并收敛 Web 逻辑至 `src/stellarweaver/web/`；落地统一主回答裁决与历史四端只读恢复（`answer_resolution.py`）、保守中文路径（`requirement_policy.py`）、单一四档需求检查、连续动态尾部缓存审计、跳过验证不清除失败、`sandbox-workspace` PATH 修复及超长 `run_python_snippet` 前置拦截（消除二次幂等 `SessionError`）。 | 全量单测 **996 passed, 7 skipped**，`eval_regression` **158 passed, 1 skipped**，11/11 旧基线 PASS，`git archive 7fa7868` 非 Web 行为 `EXACT_MATCH`，实时库四端恢复 `20b2b9d6` 4,083 字完整报告。 |
| **工作台稳定性收尾与文档重构**（12-23） | 新增 `model_recovery.py` 与 `modelWait.tsx`（模型等待计时、429 限流与重试倒计时、单轮累计 6 次重试 / 连续 5 次失败保护、模型失败本地确定性执行摘要与一键续跑草稿）；12,000 字续接优先保留重要更正；同项检查同版本“先失败→后通过”解除旧失败；前端区分完成态与验证态；开放 Markdown 公开导出并消除 `settings.spec.ts` 刷新竞态；冻结本地 Docker 基线 `stable-e1fcc11be4fe` 并重构全部核心文档与统一主线路线图。 | 首轮全量单测 **997 passed, 7 skipped**，专项 **36 passed**，`eval_regression` **158 passed, 1 skipped**，PG17 集成 **13 passed**，Edge E2E **18 passed**，容器 `/healthz` 与 `/readyz` 全绿。 |
