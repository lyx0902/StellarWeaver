# StellarWeaver 项目文档

StellarWeaver 是一个本地 Coding Agent。它根据任务读取代码、提出并执行经授权的变更、运行项目检查并交付可审阅的结果。命令行 CLI 和浏览器工作台共用 Python Agent 循环，分别提供终端自动化与可交互的任务管理。

## 当前能力

| 能力 | CLI | Web 工作台 |
| --- | --- | --- |
| 模型与交互 | `chat` 交互（含并发 `/steer`、`/queue`、`/unqueue`、`/cancel` 与审批焦点协调）、`exec` 单次运行、流式输出、JSONL；支持 DeepSeek 与离线 FakeModel。 | 按轮流式回复与实时任务计划（`update_plan`），支持运行中「立即补充」与「排队追问」、模型与思考档位选择器（DeepSeek Flash / Gemini 4 Neon / Gemini Helium，含退役模型保护）及独立普通对话。 |
| 项目操作与导航 | 枚举、读取、搜索、AST 符号与引用导航（含预筛与缓存）、多处 `edit_file`、`apply_patch` 跨文件写回、4 路只读并发、只读探索子 Agent、执行命令与 Git 差异。 | 在选定项目中运行只读或修复任务；侧栏按工作区组织会话并支持归档与删除；与 CLI 共用导航、写回、探索工具及 1.5s 有界实时 Diff 聚合。 |
| 权限与预算 | 只读、询问与工作区编辑策略；默认忽略未授信工作区 TOML（`--config`/`--trust-workspace`）；精确路径保护、L0–L3 风险授权与作用域测试授权复用。 | 可写项目默认 `auto`，可切换只读或修改；单次原子审批与行锁同步；默认每账户每 UTC 周 1 亿 token，今日统计按北京时间显示。 |
| 测试、诊断与交付 | `/diff` 基线增量对照、写后 Python 语法检查与可选 Python/TS LSP 增量语义诊断、交卷需求复核、`/undo` 单文件与 `apply_patch` 成组撤销。 | 隔离验证（`SnapshotCache` 增量快照）、内置 Python/TS LSP 诊断与交卷需求复核、按块审阅、独立复验、目标分支预检、IDE 补丁交接及成组撤销。 |
| 会话与恢复 | SQLite v3 会话与输入队列存储，支持列表、回放、导出与五类中断恢复判定。 | PostgreSQL 17 持久队列、17 表强制 RLS 与事件流；支持带证据续接、仅本轮忽略/从本轮清空、分页输出回查、G13 历史快照分叉、运行收据、离线回放 HTML 与独立联合备份演练。 |
| 上下文与扩展 | 默认 200k 窗口（`long_horizon` 支持 512k/64k），实测校准预算、粘性前缀压缩、最近 2 轮原文保护、分目录 `AGENTS.md`、导入加权 RepoMap、Skills 与本地 stdio MCP。 | 默认 200k 并按轮保存窗口，共用上下文管线；普通对话默认跳过全局 Skills 目录扫描，项目模式支持自主加载与固定版本技能；支持 `ds_search`、`google_search`、`tav_search` 统一外发防护。 |
| 身份、部署与评测 | 本机配置与当前操作系统用户权限；内置安全矩阵与跨版本评测行为一致性离线回归门禁（`eval_regression`）。 | 本机 Compose 账号密码登录与可选团队 OIDC；独立全页实验看板展示 Terminal-Bench 4.1（含 Critic 遥测与子测试）、SWE-bench Lite 与本地安全夹具。 |

当前本机入口为 `http://127.0.0.1:8787/`，支持按轮次切换 DeepSeek Flash、Gemini 4 Neon 与 Gemini Helium（按环境变量配置密钥）。项目源目录只读挂载，线程在持久卷中的独立 Git worktree 内编辑。专用执行服务接收该线程的快照并启动断网验证容器。普通对话可直接从侧栏「新任务」开始。

## 一次修复的完整流程

选择 Git 工作区并发起修复。Agent 读取相关文件后，在隔离 worktree 编辑并验证。`auto` 自动执行范围内的普通编辑与登记的检查，「修改」在对应动作前展示审批卡。任务结束后，可查看工具过程、测试退出码和补丁。选中改动块后，工作台基于同一提交创建审阅工作区并重跑配置的检查。

终端可用离线演示复现一次失败与修复。演示使用临时 Git 仓库，实际测试退出码依次为 `1`、`0`。

```powershell
uv sync --locked
uv run --offline python -m stellarweaver.demo
```

## 阅读顺序

| 文档 | 内容 |
| --- | --- |
| [使用与部署](USAGE.md) | CLI 命令、模型配置、Harness 增强开关速查、浏览器操作、Compose 与团队配置。 |
| [架构与调用链](ARCHITECTURE.md) | 模块职责、主循环（并发读/探索/上下文管线）、异步执行、授权边界和中断恢复。 |
| [数据库](DATABASE.md) | PostgreSQL、SQLite、表关系、连接参数、迁移与恢复。 |
| [工具安全、授权与评测](SECURITY.md) | 信任边界、L0–L3 风险分级、作用域授权复用、审批与 Hook、本地安全夹具。 |
| [评测体系与运行器技术指南](EVALUATION.md) | 复现入口、跨版本评测行为一致性离线回归、Terminal-Bench 4.1（Harbor 原生评测器）全参数与溯源契约、SWE-bench Lite 批量评测参考。 |
| [TB 4.1 23 题基准档案](TB4.1_SUBSET.md) | `fast-agent` 19 题公开标准子集原理 + 4 题多容器/专项补充（共 23 题）逐题档案，与 Claude Code（1017 / 1214）/ Ante 同模型对照。 |
| [Terminal-Bench 4.1 评测记录 V2（1214）](TB4.1_EVAL-V2.md) | DeepSeek V4.1 Flash 1214 官方总榜标杆（`57.0% ± 3.6%`，19 题 `60/95`）与 Fullpower + `evidence_v2` 全量 19 题实测报告（`13/19 = 68.4%`）。 |
| [Terminal-Bench 4.1 评测记录（V1 历史）](TB4.1_EVAL.md) | Harbor 0.25.0 5 题冒烟、4-trial A/B、`fast19` 1017 首轮基线（`5/19`）、Batch 1 7+1 回归（`3/8`、缓存 `98.90%`）、Critic Phase 1 与 3 题小试归档。 |
| [SWE-bench Lite dev 23 题报告（已归档）](SWEBENCH_EVAL.md) | `dev` 23 题逐题明细、上游镜像故障归因、6 道失败题归因、改进行动核对及历史试跑归档。 |
| [Harness 实施与验收（新周期）](ACCEPTANCE.md) | 当前实现基线核对表与 2026-12-20 起的新周期验收台账。 |
| [演进路线图](ROADMAP.md) | 尚未推进的评测研究（A）、工作台与 CLI 产品（B）、P2 独立专项（C）及暂缓/不列入事项清单。 |
| [历史归档索引](archive/README.md) | 截至 2026-12-19 的统一改进总账（`07_SUMMARY.md`）、详细设计思想全录（`07_DETAILS.md`）与全部历史规划、审查及旧验收原稿。 |

当前实现基线见[当前实现进度核对](ACCEPTANCE.md#当前实现进度核对)；截至 2026-12-19 的已落地总账见 [07_SUMMARY.md](archive/07_SUMMARY.md) · 详细设计思想全录见 [07_DETAILS.md](archive/07_DETAILS.md) · [归档索引](archive/README.md)。
