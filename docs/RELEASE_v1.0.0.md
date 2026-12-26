# StellarWeaver v1.0.0

首个稳定版本面向个人本机开发，提供 Python CLI、React 工作台与独立评测入口。可以从一个 Git 项目开始，查看 Agent 的计划和逐步变更，在执行中补充要求，完成后检查实际验证过的内容，再决定是否写回原项目。

## 主要能力

- **Web 工作台**　支持多模型选择、个人与项目偏好、联网搜索、实时计划与 Diff、运行中追加指令、排队追问、历史分叉和逐块反馈。请求等待和重试可见，失败时保留本地执行摘要与续接入口。
- **历史快照保护**　Worker 先在临时目录生成快照，在提交终态时复核任务归属和取消状态。已转交或取消的任务不会抢占正式快照路径，已有快照不会被覆盖。
- **修改与验收**　默认使用隔离工作树。可信本机部署可按项目开启写回或直接编辑。写入前核对文件状态，发现冲突时保留诊断与恢复信息。终态收据区分有效验证、未验证和已过期的检查。
- **CLI**　保留 `chat`、`exec`、`resume`、工具审批、会话恢复和离线诊断，继续使用 SQLite 会话结构 v3。
- **存储与恢复**　工作台使用 PostgreSQL 17，可在受支持的 Windows 本机部署中联合备份数据库、状态卷、写回恢复卷和部署配置，并在断网容器内验证真实批次。
- **评测**　保留 SWE-bench Lite 与 Terminal-Bench 入口、历史报告及离线回归。Terminal-Bench 4.1 Fast19 V2 历史单次结果为 13/19（68.4%），仅适用于报告中的公开子集和配置。发布验收未重新调用付费模型。

## 安装与升级

Python 需要 3.12 或更高版本。下载发行附件并先核对 `SHA256SUMS`。在新的虚拟环境中安装 CLI 后可执行以下命令。

```powershell
uv pip install .\stellarweaver-1.0.0-py3-none-any.whl
stellarweaver --version
stellarweaver doctor --offline
```

Web 用户请使用标签对应的仓库源码，按[部署指南](https://github.com/lyx0902/StellarWeaver/blob/v1.0.0/docs/USAGE.md)配置数据库、成员和工作区，再构建工作台。Wheel 提供 Python 包，React 静态资源由前端构建生成。使用备份脚本时请从 Git 克隆目录运行，并安装 Web 依赖。

已有部署升级前先排空任务，保存原镜像、部署配置与独立的主密钥，完成[备份与隔离还原](https://github.com/lyx0902/StellarWeaver/blob/v1.0.0/docs/DATABASE.md#备份与恢复)。从本次候选版本之前的 `g19_direct` 部署升级无需新增迁移。出现异常时停止写入，核对数据库兼容性并切回原镜像和配置，保留原卷。需要数据恢复时先在隔离环境验证，避免覆盖在用数据。

## 使用边界

- 本版验收范围为个人本机部署。公网多租户部署、生产 OIDC 与 HTTPS 运维需要单独验收。
- 工作台备份不含整个宿主项目、CLI 会话或外部技能目录。Windows DPAPI 副本依赖当前账户，换机前请另存原始主密钥并保留对应镜像。不要使用 `docker compose down -v` 清理工作台。
- 前端构建保留技能页混合导入与主包体积提示。自动定时备份、旧备份轮换和一键覆盖正式数据库均未启用。

[发布验收与维护计划](https://github.com/lyx0902/StellarWeaver/blob/v1.0.0/docs/ROADMAP.md) · [评测与冻结基线](https://github.com/lyx0902/StellarWeaver/blob/v1.0.0/docs/EVALUATION.md) · [Fast19 V2 报告](https://github.com/lyx0902/StellarWeaver/blob/v1.0.0/docs/TB4.1_EVAL-V2.md)
