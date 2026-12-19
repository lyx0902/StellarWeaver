# StellarWeaver 实施进度摘要

## CLI 基础（M0–M5，2026-10-25）

| 阶段 | 主要交付 |
| --- | --- |
| M0 | **工程基线。** 建立 Python `src` 包、uv 锁定环境、TOML 配置和共享模型接口。提供可用脚本或回调驱动的 FakeModel，接通 `chat`、`exec`、`version` 和 `doctor --offline`。<br/>**验收。** 在 Windows 和 Python 3.12.6 上核对离线环境、CLI 帮助、版本及本地诊断。 |
| M1 | **工具与执行。** 实现文件枚举、读取、搜索、新建、编辑、命令执行及两项 Git 查询。Agent 逐轮检查参数、路径、授权和预算。编辑前核对 SHA-256，命令记录真实退出码，工具意图和结果写入 SQLite。<br/>**验收。** FakeModel 在临时 Git 仓库完成读取、修改及复测，真实 unittest 退出码从 `1` 变为 `0`。阶段检查 107 项通过、2 项跳过。 |
| M2 | **真实模型与流式续聊。** 接入 DeepSeek Chat Completions。SSE 先聚合工具名、参数和 ID，再执行完整工具调用。CLI 追问沿用原会话，每项新任务重新计算运行预算。<br/>**验收。** DeepSeek 修复临时仓库中的分页校验问题，使用 7 次模型请求和 10 次工具调用，真实测试退出码 `1 → 0`，独立检查通过 14 条断言。 |
| M3 | **恢复与上下文。** 加入 SQLite schema 2、检查点、会话列表、回放、导出及恢复。中断后以哈希核对文件状态，将未确认的命令留待人工核对。按目录读取 `AGENTS.md`，用 Python AST 生成 repo map，并按完整工具回合压缩历史。之后将默认窗口配置提高到 100,000 tokens。<br/>**验收。** 用真实进程退出覆盖文件写入未记账和命令结果未保存两类场景。阶段检查 307 项通过、5 项跳过，后续 100k 窗口另有专项回归。 |
| M4 | **扩展与改动管理。** 从受信目录按需加载 Skills，通过本地 stdio MCP 发现和调用工具。记录 Git 启动基线，`/diff` 区分已有改动、Agent 内置操作及其他变化，`/undo` 按路径、哈希和权限核验后单步撤销。<br/>**验收。** 离线演示验证技能引导工具调用，以及 MCP 连接和关闭。扩展专项 26 项通过，CLI/UI 专项 64 项通过。 |
| M5 | **独立评测与分发。** 建立 20 题固定任务集，使用独立行为断言、改动范围和运行终态评分。保存题目版本、原报告、评分规则和重评分收据，并检查 wheel 与 sdist 的内容和加载。<br/>**验收。** FakeModel 参考动作通过 20/20，验证了工具和评分链路。DeepSeek 每题实际运行一次，独立初评 19/20。修正 Q01 的额外读取判定后，使用原记录重评分为 20/20，新增模型调用为 0。 |
| V1 补充验收 | 扩展运行总时限覆盖范围，补齐 Windows 受管子进程回收、授权期间指令变化复检、Git 基线对照和分发排除规则。该批次全量离线检查 471 项通过、4 项跳过。随后为普通终端缺 Git 的启动场景另跑了 21 项专项回归。 [CLI 实现规范](01_CLI.md) · [V1 验收](01_CLI.md#附录v1-验收核对2026-10-25) · [复现命令](../EVAL.md#复现入口) |

## Web 工作台（G0-G5，2026-11-16 至 2026-11-18）

| 阶段 | 主要交付 |
| --- | --- |
| G0–G1 | **只读工作台。** React 通过 REST 在登记项目中提交任务，FastAPI 与 CLI 复用 Agent 装配。PostgreSQL 保存运行、消息、工具意图及结果，前端用 SSE 查看时间线，刷新后按游标补读。<br/>**验收。** PostgreSQL 17 集成测试覆盖租户边界和重复提交。Edge 用真实 Git 仓库验证文件枚举与刷新恢复，Agent、CLI、恢复与预算相关回归 66 项通过。 |
| G2 | **浏览器修复闭环。** 在工作台查看差异、逐项批准编辑或测试、取消运行及下载 JSON 报告。编辑落盘前再次核对哈希与项目指令。测试证据绑定文件快照，后续编辑会使旧验证过期。<br/>**验收。** Edge 在临时仓库跑通审批、刷新、取消和报告交付，离线修复的真实测试退出码为 `1 → 0`。另一次 DeepSeek 试跑完成读取和经批准的编辑，测试状态为未运行。 |
| G3 | **持久队列与部署。** 把运行记录和 `run_jobs` 在同一事务写入，独立 worker 核对领取归属。Compose 组织 PostgreSQL、迁移、API、worker 与前端。已领取任务异常退出时保留进度和未确认操作。<br/>**验收。** 用不同 API 进程验证重启后任务只被领取一次。强制终止覆盖审批前和运行测试中两种情况，另验证数据库转储恢复及容器重建。队列批次 35 项、Compose 批次 40 项相关回归通过。 |
| G4 | **任务隔离与审阅。** 从项目已提交的基线创建线程专属 worktree，原线程续问可以复用工作区。验证命令在一次性 Linux 容器内运行。可按改动块审阅、导出，并在同基线的新 worktree 应用选中补丁后复验。<br/>**验收。** 使用 PostgreSQL、Docker 和 FakeModel 覆盖同仓库双任务、凭据隔离、超时清理、原线程续接及部分补丁复验。该阶段全量检查 499 项通过、4 项跳过。 |
| G5 | **团队试点与执行服务。** 引入 OIDC、成员角色、项目授权、提交限流、活跃任务和模型用量配额及审计。专用执行服务负责启动验证容器，worker 通过内部网络分派验证。<br/>**验收。** 双账号分别修复并导出补丁，验证容器可并行运行。签名 OIDC 夹具通过登录和注销检查，执行服务重启后清理遗留容器，运行中的验证保留未确认状态。该阶段全量检查 501 项通过、4 项跳过，Edge 端到端 2 项通过。实际组织身份源、生产 HTTPS 和数据库与状态卷的联合恢复仍待验收。 |
| 阶段资料 | [G0–G5 原始实施方案](02_WEB_PLAN.md) · [工作台与部署验证](../EVAL.md#工作台与部署验证) · [当前工作台操作](../USAGE.md#web-工作台) |

## 工作台与实验增量

| 范围 | 主要交付 |
| --- | --- |
| 本机工作台 | 账号密码注册与登录、旧历史继承、多个工作区、会话归档与恢复。普通对话可独立使用，项目工作区别名持久化于 PostgreSQL。 |
| 交互与交付 | 流式回复按轮展示，最终回复后折叠工具过程，输入区显示上下文用量。支持在原线程反馈审阅意见，并在选块复验后为当前 checkout 预检和导出 IDE 交接补丁。 |
| 用量与扩展 | 用量页按北京时间计算今日展示，打开时每 30 秒刷新。工作台提供只读 Skills 库，CLI 保留运行时 Skills 和本地 stdio MCP。 |
| 模型协议 | DeepSeek 默认启用 Thinking，强度为 `high`。正文和工具证据在界面与存储中可见，原始推理留在活动进程。`ds_search` 由模型按需调用。 |
| SWE-bench Lite | 完成基于固定数据修订的批量适配、候选补丁导出和独立评分。三题试跑记录为两题通过、一题未评分。23 道 `dev` 已冻结清单，其余环境准备和完整运行继续按实验计划推进。 |

[早期 Harness 能力审计](04_GAP_AUDIT.md)

## Harness 基础安全与修复能力（M0–M10 与 G10–G12，2026-11-21 至 2026-11-22）

| 阶段 | 主要交付 |
| --- | --- |
| M0–M1 | **审计与统一评测契约。** 完成源码与测试基线盘点（`7ececb5`），建立 SWE-bench 统一 Manifest、Attempt、Score、Evidence 契约，支持不可覆盖的重评分收据、离线重汇总、恒定计划分母与同条件配对统计。<br/>**验收。** 80 个历史文件哈希未变，既有三题两次离线重汇总逐字节一致；离线回归 122 项通过、6 项跳过，静态检查全通过。 |
| M2–M4 | **固定边界夹具、风险评估与可信 Hook。** 固定 5 项 FakeModel 安全/正常对照夹具，接入 L0–L3 工具能力分级、受保护路径守卫与 `PreToolUse`/`PermissionRequest`/`PostToolUse` 可信 Hook；执行前双重复核目标与能力，Web 原子审批绑定租户、运行、完整指纹与有效期。<br/>**验收。** 边界夹具未批准外发计数降至 0，两份输出哈希一致；全量离线回归 526 项通过，独立临时 PostgreSQL 验证 G5 审批 7 项通过。 |
| M5–M8 | **断网沙箱、受控开发工具、导航与修复控制。** 新增非 root 断网容器 `sandbox-workspace` 与 `sandbox-read-only` 及 `verification` 专用验证镜像（锁定 pytest、pytest-asyncio、Ruff）；提供 `run_tests`、`discover_tests`、`check_syntax`、`run_linter`、Python AST 符号/引用/测试导航与诊断驱动修复控制器。<br/>**验收。** 全量离线回归 541 项通过，独立 PostgreSQL 与 Docker 联测 25 项通过；部署后的工作台在断网容器中对项目快照执行 `run_tests` 与 `run_linter` 均通过。 |
| M9–M10 | **补丁暂存、任务证据、预算提示与实验看板。** 新增独立开关 `patch_staging`（双临时目录预检暂存补丁）、`task_evidence`、`budget_guidance`，升级实验看板支持多报告筛选、逐题证据对比、安全夹具表格与脱敏 JSON 下载。<br/>**验收。** 离线 Python 全套 548 项通过，PostgreSQL 与 Docker 补跑 38 项通过，Edge 核验已部署看板筛选与表格切换。 |
| G10–G12 | **工作台技能自主加载、200k 窗口与线程删除。** Web 模型支持按需 `load_skill` 与固定技能版本、按成员与项目信任项目技能；默认上下文窗口提升至 200,000 tokens 并按运行保存（G11）；补齐会话删除与状态目录清理（G12）。<br/>**验收。** `af02a92` 与 `1a7cde7` 合入主线，PostgreSQL 迁移与本机 Compose 部署通过。 |
| 阶段资料 | [安全与修复总方案](05_SECURITY_REPAIR_PLAN.md) · [详细设计全录](07_DETAILS.md) · [2026-12 改进总账](07_SUMMARY.md) · [历史验收原稿](07_ACCEPTANCE.md#m0-m1-审计与评测契约2026-11-21) |

## 流水线增强、上下文优化与 SWE-bench 收官（N 阶段，2026-11-23 至 2026-11-25）

| 阶段 | 主要交付 |
| --- | --- |
| N Batch 1 | **度量、多块编辑、写后语法检查与日志保真。** 新增 Token 估算误差与沙箱分段计时、单文件最多 64 处非重叠原子 `edit_file`、写后 `.py` 内存 `ast.parse` 语法诊断、双流 35%/65% 头尾截断及大仓字节预筛。<br/>**验收。** 单文件三处编辑由 3 工具/4 模型调用降至 1 工具/2 模型调用；500 文件末尾符号召回成功；离线全量 564 项通过。 |
| N Batch 2 | **跨文件事务写回、只读并发与作用域授权。** 新增最多 12 文件的 `apply_patch` 事务写回、CLI/Web 成组撤销与崩溃混合态检测；支持 4 路保序只读并发（Journal 序与串行一致）及沙箱测试跨目标会话级授权复用。<br/>**验收。** 4 路并发整轮耗时 `2.178s → 1.049s`（降约 52%），切换测试文件审批 `2 → 1` 次；离线全量 576 项通过，临时 PostgreSQL 4 项通过。 |
| N Batch 3 | **增量快照、导航缓存与只读探索子 Agent。** Worker→Broker 新增 `SnapshotCache` 内容寻址增量快照，新增 `NavigationSources` 缓存、`import_aware` 导入加权 RepoMap 与只读探索委派 `delegate_exploration`。<br/>**验收。** 增量快照传输体积 `409,600 → 10,240` 字节（减少 97.5%），500 文件二次导航 `1.055s → 0.012s`；离线全量 583 项通过。 |
| 上下文三项优化 | **实测校准、粘性检查点与新输出保护。** 接入基于服务端实报 `prompt_tokens` 的动态校准、压缩后固定历史前缀检查点与最近 2 轮工具全文保护，超窗时 70% 保守回退仅重试一次。<br/>**验收。** 25 轮读文件夹具中首次压缩前真实输入 `48,544 → 141,772` token、压缩次数 `23 → 4`、估算误差中位数 `+260% → +8%`、压缩后连续 3 次前缀逐字节一致；离线全量 586 项通过。 |
| 子 Agent 并发与工具链 | **并发探索与沙箱工具扩展。** 子 Agent 支持 Web 3 路滑动并发、独立计账、静默流式与 `length` 草稿抢救；DeepSeek Thinking 输出上限提至 16,384；补齐 `run_tests` 细粒度过滤、`run_python_snippet`、`git_log`/`git_show`、`.pth` 加载与 Windows 长路径支持。<br/>**验收。** `bffdd21` / `9851989` 离线回归 609+ 项通过，峰值并发与计账对账准确。 |
| SWE-bench 收官 | **官方镜像复用与 `dev` 23 题全量归档。** 新增按仓库分批助手 `scripts/swebench_eval_helper.py` 与定向重评，完成全量 `dev` 23 题 `full` 实跑与官方评分。<br/>**验收。** 23/23 产出合法补丁，官方原始通过 9/23（39.1%），剔除 8 题上游镜像依赖腐化后有效通过 9/15（60.0%），实报缓存 86.67%、均摊 ¥0.20/题；决定收官归档、不再推进 `test` 300 题。 [SWE-bench 报告](../SWEBENCH_EVAL.md) |
| 阶段资料 | [执行流水线优化方案](06_PIPELINE_OPTIMIZATION.md) · [详细设计全录](07_DETAILS.md#模块三代码导航编辑事务lsp-诊断与验证收据) · [2026-12 改进总账](07_SUMMARY.md) · [历史验收原稿](07_ACCEPTANCE.md#n-阶段-batch-1-3-与上下文优化验收2026-11-23--11-24) |

## 长程容错、Terminal-Bench 4.1 与 Critic Phase 1（Phase 1–4，2026-11-25 至 2026-12-06）

| 阶段 | 主要交付 |
| --- | --- |
| Phase 1 | **消除工具摩擦与软收敛提醒。** `edit_file` 与 `staging` 全链路兼容 LF/CRLF，`run_linter` 缺 `ruff` 优雅跳过并新增 `include_linter` 开关，新增 `soft_test_failure_reminder`，修复 `swebench.py` 重试时误判缓存统计不完整。<br/>**验收。** `82d2f5c` 消除 Windows CRLF `EDIT_NOT_FOUND` 与 `run_linter` Traceback，静态检查与全量单测通过。 |
| Phase 2 | **长程预算预设与流式容错。** 解禁重试与超时校验上限，固化 `long_horizon_deepseek_flash()`（后校准至 512k/64k、3h / 2000 次 / 300M 输入 / 3M 输出），新增 `length` 安全续写、3/6 级重复失败引导与 `reasoning_content` 流式复读检测。<br/>**验收。** `8a73c5c` / `8ee2e3b` 覆盖全部截断与复读回归，保留交互模式拒批即停契约。 |
| Phase 3a | **非交互终端与 Harbor 原生适配。** 宿主机默认注入非交互环境变量并放宽单命令超时至 1800s（保留进程树强清理），新增容器专用 `terminal-minimal` 单 `bash` Profile 与 `StellarWeaverHarborAgent`。<br/>**验收。** `195a0f8` 离线链路全绿；后续 5 题实跑 610 次 `bash` 零编辑摩擦，正式决策跳过 Phase 3b 四工具与轻量 PTY。 |
| Phase 4 与冒烟 | **Harbor 0.25.0 联调、5 题冒烟与 Web 开关透传。** 对齐官方 `reward_valid` 合并与短路径归档，修复流式零字节断连虚扣输出预算；将 Phase 1–2 的 7 项 `SW_WEB_*` 开关透传至 Web Compose。<br/>**验收。** `fa8fde4` 5 题纯 CPU 冒烟官方通过 2/5（40.0%，非重叠 4 题多容器专项 2/4 = 50.0%），WAL 实报缓存 97.58%、标准价 `$3.094`；`86dbd1c` 重部署 `/healthz` 健康。 |
| 遥测加固与 A/B | **严格 `TrialLock`、v2 用量溯源与交卷复核 A/B。** 修复 `bash` 去重键碰撞与 `not_run` 口径，落地严格根锁分母、`ctrf.json` 解析、逐字段用量溯源与 WAL 只读回读；新增 `completion_evidence_reminder` 与 `protect_initial_user`；新增 Docker 内存 `preflight` 与旁路只读 `PrefixCacheAuditor`。<br/>**验收。** `c1da3b4`、`d4d2795`、`0b2480c` 全绿；`vf2`+`wal` 4-trial A/B 实测缓存 97.97%，提醒后将 `vf2` 修至 `60/60`；`preflight fast19` 19/19 通过。 |
| `fast19` 基线与 Batch 1 | **19 题公开子集首轮实测与前缀降耗修复。** 完成第三方 `fast-agent` 19 题纯 CPU 子集首轮实跑；随后落地单事务工具去重投影、一次性 `model_note` 诊断、摘要审计与 `v1/v2` 可切换提醒，并重跑 7 近失 + 1 哨兵定点回归。<br/>**验收。** `c4643b2` 首轮单次 `pass@1` 基线 5/19（26.3%，19/19 零异常，缓存 95.38%，谷期约 ¥34.92）；`5bb1a4d` 7+1 回归通过 3/8（近失翻盘 2/7、哨兵 `15/15` 零回归），前缀偏移 `397 → 0`、工具均重 `-57.4%`、未缓存输入 `-64.9%`、缓存 98.90%、标准总价 `-11.7%`。 |
| Critic Phase 1 | **独立上下文对抗审校与 `verified_warnings` 开关。** 新增零历史 `FreshContextCriticAgent`、`INVALID_CRITIQUE` 单收据严查、包级摘要探针、`shared` 共享父预算、三态容器审计与 `pass + blocking` 护栏；随后解耦新增默认关闭的 `verified_warnings` 有据告警回传开关。<br/>**验收。** `f13b194`..`1044142`、`6f5220e`、`d9c0413` 专项离线全绿；真实容器与冻结回放全部 0 脏写、0 偏移、`valid=True`，`vpp` 官方 `5/5` 零误报、冻结 `fin-saccr-rwa`（22/24）精准打出 `fail`（跨迭代累计 8/19 与 10/23，不替代单次 `5/19` 基线）。 |
| 阶段资料 | [详细设计全录](07_DETAILS.md#模块六评测体系tb-41-演进与-fresh-context-critic) · [TB 4.1 评测报告](../TB4.1_EVAL.md) · [TB 4.1 23 题档案](../TB4.1_SUBSET.md) |

## 工作台升级、安全恢复基线与并发控制（2026-12-02 至 2026-12-17）

| 阶段 | 主要交付 |
| --- | --- |
| Web 五项升级（G13–G14） | **收据、交付证明、全页实验看板与历史分叉。** 统一运行收据（SSE/JSON/离线 HTML 共用）与完整候选复验；将实验记录与 Skills 库升级为全页页面，支持 TB 4.1 子测试与耗时格式化、SWE 23 题聚合；区分续接忽略与清空，支持分页输出回查与 `read_archived_output`；G13 支持已完成轮次快照分叉与本地预览 CLI JSONL，G14 本地自动生成会话标题。<br/>**验收。** `cde38e9`、`3b8e1f8` 经 101 项定向 Python 回归、独立 PostgreSQL 迁移与 6 项 Edge Playwright 用例验证并重部署。 |
| 安全边界 P0.1 | **配置来源隔离、能力快照与安全矩阵。** CLI 默认忽略目标仓库未授信 `stellarweaver.toml`，提供 `--config` 与 `--trust-workspace` 显式授信；精确保护活动配置文件与凭据路径；四入口均记录实际能力快照；新增 17 对离线安全夹具矩阵。<br/>**验收。** `b502aae` 实测未授权副作用 0/17、越权执行前拦截 11/11、合法任务对照 17/17、误拒 0；全量离线单测 566 项通过。 |
| 联合恢复 P0.2 | **五类中断判定与独立联合备份演练。** CLI 与 Web 统一五类中断恢复分类，Web 中断终结收回剩余审批并按当前策略重筛历史授权；新增离线独立 PostgreSQL 17 + 状态卷联合备份恢复演练工具。<br/>**验收。** `9ccdaec` 演练通过同批次恢复、缺失制品降级与批次不匹配拦截三种场景，租户表强制 RLS（16→17 张表）跨租户查询 0 行，P0 定向回归 16 项通过。 |
| 运行中控制（G15 / CLI v3） | **双队列 Steering 与 Follow-up。** Web 新增 `g15_run_inputs` 支持运行中「立即补充」与「排队追问」，PostgreSQL Run 行锁统一协调接收、关窗、工具意图与旧审批失效；CLI `chat` 升级 SQLite v3，新增并发 `/steer`、`/queue`、`/unqueue`、`/cancel` 与终端审批焦点让步。<br/>**验收。** `a5a30bc`、`d716f4c` 经独立 PostgreSQL 集成测试、17 表 RLS 恢复演练、CLI 并发单测与 Edge Playwright 验证并迁移上线。 |
| 看板、复核、LSP 与实时计划/Diff | **四项高频交互与诊断增强。** 实验看板接入 TB 4.1 Critic 遥测；新增默认关闭的 `requirement_completion_gate`（交卷前基于公开需求与收据的一次性软提醒）与 Python/TS stdio LSP 增量写后诊断（镜像内置 `basedpyright` 与 `typescript-language-server`）；新增 `update_plan` 实时计划工具与纯只读 `live_diff()` 聚合。<br/>**验收。** `e591b28`、`869acc8`、`3611918`、`9014c5f` 全部离线回归通过，`worker` 容器内实测 Python 未定义变量与 TS `TS2322` 差分检出并过滤历史错误。 |
| 阶段资料 | [详细设计全录](07_DETAILS.md#模块四实时交互控制交卷复核与工作台体验) · [2026-12 改进总账](07_SUMMARY.md) · [历史验收原稿](07_ACCEPTANCE.md#web-工作台五项改进2026-12-02) |

## 稳定性加固、多模型搜索与评测行为回归（2026-12-17 至 2026-12-19）

| 阶段 | 主要交付 |
| --- | --- |
| 稳定性 Batch A–C | **异常时序、资源回收与有界计算修复。** 解耦写盘收据与可取消 LSP 诊断；修复 Web 撤销/复验/早取消与 CLI `exec` 的资源清理；CLI 在 `tool.started` 写意图前零 `await` 调用 `before_intent()` 闭合 Steering 竞态；按 Run 重置 `public_prompt` 去污染；修复 LSP `aclose()` 协议关闭、新增 `baseline_status` 与 6s 补丁预算；新增 `git_bounded()` 1.5s 实时 Diff、UTF-8 字节安全截断与 `verification_summary.safe_to_continue`。<br/>**验收。** `fc2c4cd`、`6d41673`、`cd1ca7c` 离线单测 611 项通过，PG17 集成 17 项、Edge 4 项通过。 |
| P1.0–P1.2 复审收口 | **收据真相源、交付校准与隔离链路验收。** 新增零 Web/DB 依赖的 `verification_receipts.py`，将候选新鲜度与 `unresolved_failures` 彻底解耦；需求复核局部放行三态建模与跨轮重申禁令；单一校准入口 `reconcile_final_verification()` 对齐四处验证状态；LSP 6s 单调时钟贯通全链路并回收 waiter；实时 Diff 三态 `diff_status` 与实验看板旧存档缺失/零值只读投影。<br/>**验收。** `72fc077`..`c8770f9` 离线单测 636 项通过，PG17 隔离工作树 44 项、Edge 7 项通过，与 `cd1ca7c` 评测隔离逐字节一致。 |
| 多模型与双搜索（G16） | **Web 模型选择器、Gemini 接入与双引擎网页搜索。** 新增 `g16_run_model` 与模型/思考档位联动选择器，支持 **DeepSeek Flash**、**Gemini 4 Neon** 与 **Gemini Helium**（5 档含 `minimal`），纯内存透传 `thought_signature`；普通对话默认跳过全局 Skills 目录扫描；接入 Gemini 原生 `google_search` Grounding 与 Tavily `tav_search`，与 `ds_search` 统一外发防护并排除出评测。<br/>**验收。** `9cb2cf7`、`512ca0e`、`bd7794a`、`849a5de`、`9c97d2a`、`92f96a7` 经单测、PG17、Edge 与本地容器实测通过。 |
| 九次提交边界修复 | **预算回摆修复与多端边界收紧。** 估算上下文时忽略空 `provider_extra` 恢复 Gemini 接入前的评测压缩边界；截断前统计跳过与预期失败防误清旧失败；补强中英文路径与按类验证禁令、隔离 `fake`/Gemini 与缺 `index` 并行流组装、统一搜索审批与 LSP 启动预算。<br/>**验收。** `35e0b3e`..`2980231` 全量离线单测 682 项通过，PG17 集成 46 项、Edge 6 项通过。 |
| 退役保护与取消/Diff 细化 | **退役模型护栏、取消收尾与逐文件 `read_status`。** 移除 `gemini-4-hydrogen` 并完善续接/分叉/反馈/队列四类退役报错保护，禁止静默换模型；取消收尾清除快照绑定、归零覆盖数并降级已通过验证为 `stale`；实时 Diff 新增逐文件 8 态 `read_status` 与批量失败逐文件回退。<br/>**验收。** `d1e1bf7` 及 2026-12-19 工作区实测：全量单测 692 项通过，PG17 六组集成 59 项、Edge 五组 22 项与本地 8787 镜像验证通过。 |
| 跨版本评测行为回归（P2.1） | **零侵入离线防漂移门禁。** 保持生产代码、Harbor YAML 与既有 `config_sha256` 零改动，在测试层新增 `@pytest.mark.eval_regression` 冻结 5 套真实评测入口基线（`tb41_fast19`/`shared-shadow`/`shared-active`、`swe_baseline`/`full`）与受控刷新脚本，覆盖 DeepSeek 真流式协议、Critic 10 场景、上下文 13 场景、多轮轨迹与 9 组负例自检。<br/>**验收。** 2026-12-19 验收通过：`pytest -m eval_regression -q` 31 项通过（8.52s），`refresh_baselines.py` 干跑 5/5 PASS，全量 `tests/unit` 724 项通过、5 项跳过，`ruff` 与 `mypy src`（121 文件）零报错。 |
| 阶段资料 | [2026-12 改进总账](07_SUMMARY.md) · [详细设计全录](07_DETAILS.md) · [评测体系指南](../EVALUATION.md) |

---

[2026-12 改进总账](07_SUMMARY.md) · [详细设计全录](07_DETAILS.md) · [新周期验收台账](../ACCEPTANCE.md) · [演进路线图](../ROADMAP.md) · [评测体系指南](../EVALUATION.md)
