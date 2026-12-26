# StellarWeaver 项目文档

StellarWeaver 是一个本地 Coding Agent Harness，通过共享 Python Agent 运行时同时驱动终端 CLI 与 Docker 化 Web 工作台，完成代码阅读、受控修改、隔离验证与可审计交付。

首次使用请阅读 [v1.0.1 发行说明](RELEASE_v1.0.1.md)、[Windows 安装向导](USAGE.md#windows-首次启动向导)或[手动部署指南](USAGE.md#新机器首次配置)。已有工作台升级前请核对[数据备份与恢复](DATABASE.md#备份与恢复)。

## 当前能力总览

| 能力维度 | CLI | Web 工作台 |
| --- | --- | --- |
| 模型与交互 | `chat`（并发 `/steer`、`/queue`、`/unqueue`、`/cancel` 与审批焦点协调）、`exec`、`resume`、流式输出与 JSONL；支持 DeepSeek、兼容端点与离线 FakeModel。 | 按轮流式回复、模型等待计时与 429 重试倒计时、实时任务计划（`update_plan`）、运行中「立即补充」与「排队追问」、多模型与思考档位切换（DeepSeek Flash / Gemini 4 Neon / Gemini Helium，含退役模型保护）及独立普通对话。 |
| 项目操作与导航 | 文件读写、AST 符号/引用/测试导航（含预筛缓存）、多处 `edit_file`、`apply_patch` 跨文件写回、4 路只读并发、只读探索子 Agent、命令执行与 Git 差异。 | 按项目分组管理线程，共用导航、写回、3 路滑动只读探索与 1.5s 有界实时 Diff；支持隔离补丁审阅复验、本机隔离写回、历史文件交付与受控直接编辑原项目。 |
| 权限、预算与安全 | `read-only` / `ask` / `workspace-edit`；默认忽略未授信工作区 `stellarweaver.toml`（`--config`/`--trust-workspace`）；L0–L3 风险分级、作用域测试授权与 `SW_CLI_SOFT_BUDGET` 软预算。 | 可写项目默认 `auto`（可切只读/修改）；原子单次审批、个人/项目级设置与加密凭据、单任务软预算（70%/80%/95%/100% 提醒）、每账户 UTC 周额度及独立 `writer` 进程隔离。 |
| 验收、诊断与恢复 | 写后 Python 语法与可选 LSP 增量诊断、终态验收摘要、`/diff` 与 `/undo` 成组撤销；SQLite v3 会话存储与中断协调。 | 统一主回答连续性保护与历史只读恢复、四档需求完成检查（`off`/`record_only`/`smart`/`strict`）、任务验收面板、模型失败本地摘要与一键续跑草稿、Markdown/JSON/HTML 导出；PostgreSQL 17（`g19_direct`，17 表强制 RLS）与独立联合恢复演练。 |
| 上下文与扩展 | 默认 200k 窗口（长程预设 512k/64k）、实报校准预算、粘性前缀压缩、最近 2 轮原文保护、`evidence_priority` 摘要、`AGENTS.md`、导入加权 RepoMap、Skills 与本地 stdio MCP。 | 共用上下文管线与 `recall_evidence` / `read_archived_output` 回查；普通对话自动跳过全局 Skills 扫描，项目模式支持自主加载与固定版本技能；支持 `ds_search`、`google_search`、`tav_search` 外发防护。 |
| 门禁与实验看板 | 内置本地安全边界夹具与跨版本评测行为一致性离线回归门禁（`@pytest.mark.eval_regression`）。 | 本机账号密码与可选团队 OIDC；独立全页实验看板（`/?view=experiments`）只读展示已归档的 Terminal-Bench 4.1、SWE-bench Lite 与本地夹具报告。 |

终端可用离线演示快速复现一次“测试失败 → 修改代码 → 测试通过”的完整闭环：

```powershell
uv sync --locked
uv run --offline python -m stellarweaver.demo
```

## 文档导航（按职责分工）

| 文档 | 核心职责 |
| --- | --- |
| [使用与部署](USAGE.md) | Docker Compose 部署、Web 工作台完整操作指南、CLI 命令与 Harness 开关速查。 |
| [架构与调用链](ARCHITECTURE.md) | 系统分层、共享 Runtime 与 Web 隔离扩展边界、主回答连续性与故障恢复链路、API/前端结构与 6 服务拓扑。 |
| [数据库与持久化](DATABASE.md) | PostgreSQL 17（18 表 / `g19_direct`）与 SQLite `v3` 字段字典、卷布局、迁移、[真实备份与隔离验证](DATABASE.md#备份与恢复)及合成恢复演练。 |
| [工具安全与信任边界](SECURITY.md) | 资产边界、L0–L3 风险分级、模式分流、写入/直接编辑与凭据加密安全边界、SSRF/外发防护与本地安全夹具。 |
| [离线质量门禁与评测体系](EVALUATION.md) | 日常离线测试与 `eval_regression` 防漂移门禁，以及已收官归档的 Terminal-Bench 4.1（Harbor）与 SWE-bench Lite 运行器技术参考。 |
| [演进路线图](ROADMAP.md) | v1.0.1 安装验收、已验收基线、日常维护与后续可选方向。 |
| [TB 4.1 V2 评测报告（1214）](TB4.1_EVAL-V2.md) · [23 题基准档案](TB4.1_SUBSET.md) | DeepSeek V4.1 Flash 1214 官方标杆对照、Fullpower + `evidence_v2` 全量 19 题实测报告（`13/19 = 68.4%`）与 23 题逐题档案。 |
| [历史归档索引](archive/README.md) | 全局开发历史（[HISTORY.md](archive/HISTORY.md)）、两周期逐阶段验收（[2026-12-19](archive/ACCEPTANCE_2026-12-19.md) / [2026-12-23](archive/ACCEPTANCE_2026-12-23.md)）、[Web/CLI 交付](archive/DESIGN_HISTORY.md#delivery)与[主回答裁决](archive/DESIGN_HISTORY.md#continuity)、TB4.1 V1（[TB4.1_EVAL.md](archive/TB4.1_EVAL.md)）与 SWE-bench 报告（[SWEBENCH_EVAL.md](archive/SWEBENCH_EVAL.md)）。 |
