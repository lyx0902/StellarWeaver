# 使用与部署指南

本文档面向日常使用者与本机/团队运维，覆盖 Docker 部署、Web 工作台完整操作动线、CLI 命令以及 Harness 配置开关速查。系统架构与调用链见 [ARCHITECTURE.md](ARCHITECTURE.md)，数据库表结构与备份演练见 [DATABASE.md](DATABASE.md)，安全信任边界见 [SECURITY.md](SECURITY.md)。

---

## 一、快速开始与部署

### Windows 首次启动向导

v1.0.1 源码提供本机安装脚本。准备 Git for Windows 和已启动的 Docker Desktop（Linux 容器，Compose 2.24.4+），在全新源码根目录打开 Windows PowerShell 5.1 或 PowerShell 7。无需另装 Python、Node.js 和 PostgreSQL。首次构建需联网下载镜像与依赖。

```powershell
.\scripts\setup.ps1
```

执行策略阻止脚本时，先核实来源，可对本次运行使用 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1`。向导检查 Docker、端口、项目归属和路径，生成数据库密码、管理员 UUID、执行器令牌及凭据主密钥。浏览器打开后注册首个账号，选择已关联的项目并提交任务。

| 模式 | 需要提供 | 默认行为 |
| --- | --- | --- |
| 1 离线体验 | 无 | 在 `.stellarweaver/examples/hello` 创建示例 Git 项目。模拟模型只用于验证流程，不调用外部模型。 |
| 2 日常开发 | DeepSeek 或 Gemini、对应密钥和项目路径 | 在隔离工作树中修改，默认不开启宿主写入。 |
| 3 增强开发 | 同上 | 另外构建并固定 verification 镜像 ID，开启开发工具、修复反馈与任务证据。项目额外依赖和验证命令按需配置。 |
| 4 自定义 | 在线模型、密钥和项目，可选只读或增强工具 | 按需启用修改、写回、直接编辑。脚本参数支持用模拟模型测试自定义配置。 |

**信任范围**　选择有初始提交的独立 Git 项目。其上级目录作为项目根挂载，建议使用专门存放可信项目的目录。开启写回后，Writer 对该根目录有写权限。直接编辑需同时启用写回，再在设置中按项目选择。向导只在新建的示例仓库创建首次提交。

**凭据**　隐藏输入的模型密钥保存在本机 `.env`，部署配置和成员清单位于 `.stellarweaver/`。两个 env 文件含敏感明文，请限制访问，切勿提交或分享。另存 `SW_WORKBENCH_SETTINGS_KEY`，解密个人密钥依赖它。在线 Worker 首次启动需要部署级密钥。

#### 快捷命令和多实例

```powershell
# 全新目录，无需填写模型或项目
.\scripts\setup.ps1 -Mode Offline

# 或在另一个独立源码目录配置在线模型，交互输入 API Key
.\scripts\setup.ps1 -Mode Standard -Provider deepseek -ProjectPath 'D:\Projects\MyApp' -ProjectName swdev -WebPort 8788 -DbPort 55435

# 日常使用，在对应目录执行
.\scripts\status.ps1
.\scripts\stop.ps1
.\scripts\start.ps1 -OpenBrowser
```

- 模式参数为 `Offline`、`Standard`、`Enhanced`、`Custom`。可选 `-NoBrowser`、`-ReadOnly`、`-DevelopmentTools`、`-Writeback`。直接编辑须传 `-Writeback -DirectEdit`。不要把密钥明文写进命令行，自动化可用 `-ApiKey` 传 SecureString 变量。
- 默认项目名 `stellarweaver`，Web 和数据库端口为 `8787`、`55434`。多实例要使用不同目录、项目名及端口。向导以 `SW_SETUP_PROJECT` 记录项目名，手动 Compose 命令的 `-p` 也需匹配。下方联合备份脚本仍限定默认项目及其既有前提。
- 同名项目、端口占用或仅有部分配置时不会覆盖。遇到环境变量冲突，请在没有同名变量的会话中执行。手动部署沿用原配置。向导重跑复用原配置，忽略新模式与密钥。首次构建失败可修复网络后重试。
- 启停脚本保留容器和卷，不热更新 env。更换供应商需同时修改 `.env` 和 `SW_WORKBENCH_PROVIDER`，核对项目和卷并排空任务后使用下面的 Compose 命令应用配置。`fake` 不会因填写密钥自动切换。
- `status.ps1` 检查服务、健康与就绪端点，未就绪时返回非零。若有任务、待审批、待处理输入、写入或无法确认空闲，`stop.ps1` 拒绝停机。

### v1.0.1 发行包

从 [GitHub Release](https://github.com/lyx0902/StellarWeaver/releases/tag/v1.0.1) 下载所需文件和 `SHA256SUMS`，对照 `Get-FileHash -Algorithm SHA256 <文件路径>` 的输出。建议在干净的 Python 3.12 环境安装。仓库开发继续使用 `uv sync --locked`，Web 工作台使用下方源码部署流程。

```powershell
uv venv --python 3.12
uv pip install .\stellarweaver-1.0.1-py3-none-any.whl
.\.venv\Scripts\stellarweaver.exe --version
.\.venv\Scripts\stellarweaver.exe doctor --offline
.\.venv\Scripts\python.exe -m stellarweaver.demo
```

离线演示使用临时 Git 仓库和模拟模型。完整仓库、Wheel 与源码包的用途及升级注意事项见 [发行说明](RELEASE_v1.0.1.md)。

### 本机 Docker Compose 部署

在仓库根目录配合 `.env`、`.stellarweaver/workbench.compose.env` 与成员清单启动（`migrate` 会先自动应用数据库迁移）：

```powershell
$dc = @('--env-file', '.env', '--env-file', '.stellarweaver/workbench.compose.env',
  '-p', 'stellarweaver', '-f', 'deploy/compose.yaml', '-f', 'deploy/compose.workbench.yaml',
  '-f', 'deploy/compose.g5.yaml', '-f', 'deploy/compose.g5-local.yaml')
docker compose @dc up -d --wait
docker compose @dc ps -a
Invoke-RestMethod 'http://127.0.0.1:8787/healthz'
Invoke-RestMethod 'http://127.0.0.1:8787/readyz'
```

- **更新源码后重建**：在 `up` 命令加 `--build`；仅重启应用层保留数据库时可加 `--no-deps api worker writer executor`。
- **排查日志与停机**：`docker compose @dc logs --tail 80 api worker executor writer migrate`；`docker compose @dc stop` 停服并保留数据卷。
- **记录镜像版本**：构建前设置 `SW_WEB_BUILD_REVISION` 可将修订号写入运行收据。

### 本机备份与隔离验证

在 Windows 本机四层部署、已启用 Writer 和个人凭据主密钥的环境中，从仓库根目录执行下列命令。先确认工作台空闲并暂停外部数据库写入。联合备份会短暂停止 API、Worker 和 Writer，期间请勿重建容器或启动任务。

```powershell
.\scripts\backup_workbench.ps1 -CheckOnly
.\scripts\backup_workbench.ps1
# 将下方路径换成上一步 Backup complete 输出的完整批次目录
.\scripts\verify_workbench_backup.ps1 -Backup '.stellarweaver\workbench-backups\<批次目录>'
```

可用 `-Destination 'E:\StellarWeaver-Backups'` 指定备份根目录。验证使用断网临时容器，成功后批次目录中会多出一份 `verified-*.json`。请将原始 `SW_WORKBENCH_SETTINGS_KEY` 另存至安全位置。Windows 当前账户保护的本机副本不能保证换机可用。不要用 `down -v` 清理工作台，写回恢复卷可能一并删除。适用条件、密钥迁移与故障处理见 [联合备份规程](DATABASE.md#备份与恢复)。

### Docker Compose 四层配置与构建构件

工作台部署文件统一放在 `deploy/` 下，由 **4 份按层叠加的 Compose 文件**、**1 份多阶段 `Dockerfile`** 与 **1 份首启角色初始化脚本**组成。各层遵循“底座 → 应用 → 团队隔离 → 本机覆盖”依次覆写，避免把本机调试端口或宿主机写权限带入团队部署。

#### 1. 四层 Compose 文件叠加关系

| 叠加顺序 | 文件 | 职责与核心覆写 |
| --- | --- | --- |
| **1（底座）** | [compose.yaml](../deploy/compose.yaml) | 仅定义 `db`（`postgres:17`）与 `postgres_data` 卷，挂载 [init-role.sh](../deploy/init-role.sh) 首次初始化应用角色；默认仅绑定回环 `127.0.0.1:${SW_PG_PORT:-55432}:5432`。 |
| **2（应用）** | [compose.workbench.yaml](../deploy/compose.workbench.yaml) | 引入 `migrate`、`api`、`worker` 与 `workbench_state` 卷（支持 `SW_WORKBENCH_EXTERNAL_VOLUMES=true` 复用旧卷），集中透传 `x-runtime` 内置开关；**密钥分离**：模型与搜索 API Key 仅入 `worker`，`api` 只接收 `*_ENABLED` 布尔标记；发布 `127.0.0.1:${SW_WORKBENCH_PORT:-8787}:8765`。 |
| **3（隔离）** | [compose.g5.yaml](../deploy/compose.g5.yaml) | ① 以 `db.ports: !reset []` 取消数据库宿主机端口暴露；② 只读挂载成员清单 `/config/members.json` 并配置 OIDC；③ 新增独立 `executor` 服务（持 `/var/run/docker.sock`、入口 `stellarweaver.web.broker`）；④ 创建 **`execution` 内部断网网络**（`internal: true`），`executor` 仅入 `execution`，由 `worker` 桥接 `[default, execution]`（默认并发槽 `SW_G5_EXECUTOR_SLOTS=2`）并强制只读挂载 `/workspaces/project`。 |
| **4（本机）** | [compose.g5-local.yaml](../deploy/compose.g5-local.yaml) | ① 以 `db.ports: !override` 在 `127.0.0.1:${SW_PG_PORT:-55434}:5432` 重新开放本机调试端口；② 只读挂载多项目根 `/projects`、共享 Skills（`/installed-skills/*`）与实验报告目录 `/local-experiment`；③ 在 **`profiles: ["writeback"]`** 下定义可选 `writer` 服务与 `writeback_recovery` 卷，仅显式启用该 profile 时才挂载可写 `/projects`。 |

> **常见启动组合**：仅启 PostgreSQL 开发测试用 **①**；团队 OIDC 正式部署用 **①+②+③**；本机常规只读/隔离开发用 **①+②+③+④**（默认 5 服务）；本机启用隔离写回或直接编辑在四文件基础上加 `COMPOSE_PROFILES=writeback`（启用全部 6 服务）。所有宿主机 bind 挂载均声明 `create_host_path: false`，防止路径误填时 Docker 静默创建空目录。各容器的网络、凭据与内核加固矩阵见 [ARCHITECTURE.md](ARCHITECTURE.md#本机-compose-进程拓扑6-服务)。

#### 2. `deploy/Dockerfile` 多阶段目标与 `init-role.sh`

[deploy/Dockerfile](../deploy/Dockerfile) 先构建 4 个共享基础阶段——`frontend`（Node 22 编译 React 静态产物）、`lsp-node`（锁定 `typescript@5.8.3` 与 `typescript-language-server@4.3.3`）、`docker-cli`（仅提取 `docker:28-cli` 客户端二进制）与 `python-runtime`（`python:3.12-slim-bookworm` + `git` + `ripgrep` + `uv==0.9.7` 锁定依赖）——再派生出 **3 个按职责隔离的最终构建目标**：

| 构建目标 | 对应服务 / 用途 | 预装内容与最小权限剪裁 |
| --- | --- | --- |
| `workbench` | `api`、`worker`、`migrate`、`writer` | 合并 `frontend` 静态资源（`/app/static`）、Node + TS LSP、`basedpyright==1.29.1` 与后端源码，入口 `python -m stellarweaver.web`；**不含 `docker` CLI**。 |
| `isolated-worker` | `executor` | 仅在 `workbench` 基础上拷入 `/usr/local/bin/docker`，配合 `/var/run/docker.sock` 与内部令牌拉起并清理一次性断网验证容器。 |
| `verification` | 隔离验证沙箱镜像（`SW_RUNNER_IMAGE`） | 基于 `python-runtime` 额外安装 `verification` 依赖组（`pytest`、`pytest-asyncio`、`ruff`），不带前端与 `docker` CLI；容器内 `/app/.venv/bin` 已在 `PATH` 中。 |

- **[deploy/init-role.sh](../deploy/init-role.sh)**：仅在全新空 `postgres_data` 卷首次启动时由官方 Postgres 入口脚本执行一次，使用 `SW_PG_APP_PASSWORD` 创建最小权限应用角色 `stellarweaver_app`（`NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`），与仅用于迁移的管理员角色 `stellarweaver_admin` 严格分离。

### 新机器首次配置

手动部署请准备 Docker Desktop（Linux 容器）、`docker pull python:3.12-slim-bookworm` 与至少一个有已提交 HEAD 的 Git 项目。以下命令仅用于新装，不覆盖已有文件。

```powershell
[IO.Directory]::CreateDirectory("$PWD\.stellarweaver") | Out-Null
[IO.File]::Copy("$PWD\.env.example", "$PWD\.env")
[IO.File]::Copy("$PWD\deploy\workbench.compose.env.example", "$PWD\.stellarweaver\workbench.compose.env")
[IO.File]::Copy("$PWD\deploy\workbench.members.json.example", "$PWD\.stellarweaver\workbench.members.json")
```

填写[部署模板](../deploy/workbench.compose.env.example)的密码、令牌及绝对路径，核对[成员模板](../deploy/workbench.members.json.example)的 UUID。内部令牌须为 32–128 个字母、数字、下划线或短横线。在线模式需同时指定供应商和对应密钥。最后使用上方[四层启动命令](#本机-docker-compose-部署)，首次构建加 `--build`。

| 配置项 | 填写说明 |
| --- | --- |
| `SW_PG_ADMIN_PASSWORD` / `SW_PG_APP_PASSWORD` | 数据库管理员密码（供迁移）与应用角色密码（供日常运行）。 |
| `SW_WORKBENCH_WORKSPACE` / `SW_WORKBENCH_PROJECTS_ROOT` | 初始 Git 项目绝对路径与允许浏览的上级目录（Windows 使用正斜杠，如 `D:/Projects`）。 |
| `SW_WORKBENCH_PROVIDER` / `SW_WORKBENCH_REPAIR` | `fake` 仅离线；`deepseek` 或 `gemini` 决定默认在线模型。修复开关设为 `1` 时，可写项目开放 `auto` 和「修改」。 |
| `STELLARWEAVER_API_KEY` / `GEMINI_API_KEY` / `TAVILY_API_KEY` | 在 `.env` 中配置；仅传入 `worker` 容器（`api` 只见可用性标记）。填入 `GEMINI_API_KEY` 即可启用 **Gemini 4 Neon** 与 **Gemini Helium**（默认走 Google AI Studio OpenAI 兼容端点，可用 `SW_WEB_GEMINI_BASE_URL` 覆写）。 |
| `SW_WEB_DEEPSEEK_THINKING` / `SW_WEB_DEEPSEEK_REASONING_EFFORT` / `SW_WEB_GEMINI_REASONING_EFFORT` | 默认思考档位：DeepSeek 默认 `enabled`/`high`（可选 `low`/`high`/`max`）；Gemini 默认 `high`（Neon 可选 `low`/`medium`/`high`/`xhigh`，Helium 另支持 `minimal`，选 `minimal` 时 Neon 自动回退 `low`）。 |
| `SW_WORKBENCH_HTTPS_PROXY` | Worker 通过宿主机代理访问模型 API 时设置（如 `http://host.docker.internal:7890`）。 |
| `SW_WEB_CONTEXT_WINDOW_TOKENS` | 新运行默认上下文窗口（默认 `200000`），提交时冻结。 |
| `SW_G5_LOCAL_OWNER_ID` / `SW_G5_MEMBERS_FILE` / `SW_G5_EXECUTOR_TOKEN` | 本机初始管理员固定 UUID、成员 JSON 绝对路径、至少 32 字符的内部执行器通信令牌。 |
| `SW_WORKBENCH_PORT` / `SW_PG_PORT` | 本机默认分别为 `8787`、`55434`（如端口冲突可在 env 文件覆盖，如 `15434`）。 |
| `SW_WORKBENCH_SETTINGS_KEY` | 可选，32 字节随机值的标准 Base64 编码；配置后开放个人 API 密钥加密保存（务必单独备份，勿提交仓库）。 |
| `COMPOSE_PROFILES=writeback`、`SW_WORKBENCH_WRITEBACK=1`、`SW_WORKBENCH_DIRECT_EDIT=1` | 可选本机扩展：开启独立 `writer` 服务以支持隔离写回、历史交付与直接编辑原项目；默认全部关闭保持只读安全。 |
| `SW_WORKBENCH_EXTERNAL_VOLUMES` / `SW_WORKBENCH_POSTGRES_VOLUME` / `SW_WORKBENCH_STATE_VOLUME` | 复用既有迁移卷时设 `true` 并指定实际卷名。 |

最小 `.stellarweaver/workbench.members.json` 示例（`id` 与 `SW_G5_LOCAL_OWNER_ID` 一致）：

```json
[
  {
    "id": "30000000-0000-0000-0000-000000000001",
    "tenant": "408f4403-a999-48de-94dc-cc049f8a95fd",
    "name": "本机管理员",
    "role": "admin",
    "workspace_indexes": [0]
  }
]
```

### 项目验证命令与专用验证镜像

通过 `SW_VERIFY_COMMANDS` 配置登记的验证命令 argv 列表（默认 `[["python","-m","unittest","-q"]]`），`SW_RUNNER_IMAGE` 指定受信任的 Linux 镜像（需含 Python 3.12+ 且不声明 `VOLUME`）：

```powershell
# 构建包含锁定项目依赖、pytest、pytest-asyncio 与 Ruff 的本机验证镜像
docker build --target verification -t stellarweaver-verification:m6-local -f deploy/Dockerfile .
$env:SW_RUNNER_IMAGE = docker image inspect --format '{{.Id}}' stellarweaver-verification:m6-local
```

在 `.stellarweaver/workbench.compose.env` 中固定镜像摘要与命令（`sandbox-workspace` 容器已将 `/app/.venv/bin` 纳入 `PATH`，镜像内置 `ruff` 与 `pytest` 可离线直接调用）：

```dotenv
SW_RUNNER_IMAGE=sha256:<镜像完整ID>
SW_WEB_DEVELOPMENT_TOOLS=1
SW_VERIFY_COMMANDS='[["python","-m","unittest","-q"],["python","scripts/check_build.py"]]'
```

### 团队身份配置

团队部署使用 `compose.yaml` + `compose.workbench.yaml` + `compose.g5.yaml`（不含本机账号覆盖层 `compose.g5-local.yaml`），配置 `SW_G5_OIDC_ISSUER`、`SW_G5_OIDC_ORIGIN`、`SW_G5_OIDC_CLIENT_ID`、`SW_G5_OIDC_CLIENT_SECRET`（支持授权码 + PKCE S256 + RS256，回调 `<origin>/api/v1/auth/callback`；回环测试可设 `SW_G5_OIDC_LOOPBACK_HTTP=1`）。成员默认最多 3 个并发活跃运行、同时领取 1 个任务、每分钟最多提交 20 轮，配额与角色如下：

| 角色 | 允许操作范围 |
| --- | --- |
| `admin` | 查看授权项目的线程、审计与用量，管理项目审批和取消，续接自己的线程。 |
| `member` | 访问授权项目中自己的线程，提交、续接、审批和取消自己的任务。 |
| `viewer` | 只读查看授权项目的运行、报告与补丁。 |

---

## Web 工作台

### 1. 登录、工作区与会话基础
- 打开 `http://127.0.0.1:8787/` 注册或登录（升级单人部署时首个注册账号承接原项目历史）。
- 点「新建工作区」从已配置根目录添加 Git 项目，支持为项目设别名、折叠分组及归档/恢复/删除会话（会话右侧 `⋯`）。
- 侧栏顶部「新任务」开启独立普通对话（始终 `read-only`）；项目内新任务默认 `auto`（可切换「只读」或「修改」）。新建会话时切换项目会保留输入草稿并自动切到目标项目的默认模型、预算与交付策略。
- 快捷键：`Enter` 提交 / 运行中「立即补充」，`Shift+Enter` 换行，`Ctrl+Enter` 运行中「排队追问」。普通任务完成后自动在本地提炼简短线程标题（零额外模型请求）。

### 2. 多模型切换、退役保护、技能与搜索
- **按轮切换模型与思考档位**：每轮回复旁显示实际模型与档位，输入框底部选择器决定下一轮目标。切换模型时自动保留兼容档位，不兼容则取新模型默认档位。若历史模型已退役或密钥未配置，提交前需显式重选可用模型；队列中遇到模型失效会暂停并保留原草稿与历史收据。
- **Skills 库**：侧栏「Skills 库」或输入框 `＋` 按钮可搜索本机共享技能（`SW_WORKBENCH_AGENT_SKILLS_ROOT` / `SW_WORKBENCH_CODEX_SKILLS_ROOT`）并单轮固定选用最多 3 个版本；项目内 `.stellarweaver/skills` 默认关闭，可按项目单独信任。普通对话默认跳过全局 Skills 目录扫描。
- **联网搜索**：按模型与密钥自动开放 `ds_search`、`google_search`、`tav_search`；公开查询自动放行，疑似项目路径需人工审批，凭据/本机绝对路径直接拦截。

### 运行中补充与排队追问
| 操作 | 触发方式 | 行为要点 |
| --- | --- | --- |
| **立即补充** | 运行中按 `Enter` | 保留本轮工作区、历史与权限；当前模型响应或已启动工具结束后注入新要求，并使未启动的旧审批失效。每条限 8,000 字。 |
| **排队追问** | 运行中按 `Ctrl+Enter` | 当前轮正常完成后按顺序自动创建后续运行（沿用模式、技能与「续接历史」）；遇失败、中断、验证失败或未确认操作自动暂停，可「取回草稿」核对重发。 |
| **取消运行** | 点「取消运行」 | 优先中止当前操作；若取消发生在验证落库前，旧验证标为过期且排队追问暂停。 |

- **实时任务计划**：项目任务默认启用 `update_plan` 工具，模型判断属于多步骤任务时会主动更新步骤卡片，结束后自动折叠。
- **实时改动**：运行中点右侧「改动」查看 1.5 秒有界采样的相对 `HEAD` 差异（标注截断、二进制或行数不完整状态；最终范围以结束后报告为准）。

### Web 工作台的模型等待与失败恢复
- **模型等待状态**：运行中「等待模型响应」依据服务端事件时间对当前主模型请求单独计时（切页或刷新可恢复）；排队、审批、工具执行不计入等待时间。
- **上游重试与熔断**：界面实时展示重试序号、本轮累计重试数、预计退避倒计时以及 HTTP 429 限流提示。每轮保留单次请求重试上限（默认 4 次，设为 0 不重试），同时由工作台保护 **单轮主模型累计最多 6 次自动重试、连续失败 5 次即停止**（一次成功清零连续计数；联网搜索与委派探索不占额度）。
- **失败后本地执行摘要与一键续跑**：当模型请求最终失败时，工作台零模型调用地根据已有记录生成「本地执行摘要」（最多列出 8 个变化路径、检查状态计数及未确认操作提示；注意直接编辑已落盘内容不会自动回滚）。最新可续接失败轮次可点击「继续未完成工作（填入草稿）」，自动将原任务与已注入补充置于当前草稿前，供你核对后再手动发送（不自动提交、写回或重放工具）。

### 上下文、续接与额度

- **主回答连续性与系统补充**：系统验收补充（如路径澄清或跳过检查说明）默认折叠展示，不会把已经生成的有效完整报告静默顶掉；若后续出现真实测试失败或重要纠错，则突出展示并优先进入续接历史。每轮历史续接最多保留 12,000 字符（默认最多带入最近 8 轮），**重要更正与限制优先占用配额**，防止长回复截断关键结论。输入框另提供「仅本轮忽略」和「从本轮清空」上下文边界。
- **任务验收面板**：点击会话下方或右侧检查器「验收」核对初始要求与追加指令的验证状态，可点击跳转对应检查、发起独立工作区复验，或点「继续处理缺口」生成可编辑跟进草稿。界面清晰区分 **分析完成 / 文件修改完成 / 部分验证通过 / 完整验证通过 / 验证未通过 / 部分完成待恢复**，辅助检查通过时仍会提示核对正式命令与覆盖范围。
- **单任务软预算**：在输入框上方展开「软预算」，按本次任务可选设置主动分钟（排除排队与审批等待）、输入 Token、输出 Token 或估算美元（留空不限制），运行中可点「更新预算」动态调整。达到 **70%** 提醒用户，**80% / 95%** 在下一次正常请求前提醒 Agent 收敛，**100%** 提示已达目标但**不强杀任务**。估算费用需运维配置 `SW_SOFT_BUDGET_RATES`（按精确模型名索引的 JSON 费率表，缺价或过期时显示未知）。
- **运行收据、分页输出与导出**：「运行详情 → 日志」展示模型、策略、有效需求检查模式、计划与审批统计，以及分列实报/估算/未知（并单列失败请求输入量）的用量统计；大输出可分页回查，结束后支持 **导出 Markdown**（主回答、系统补充与失败摘要）、**导出 JSON** 与 **离线回放 HTML**。账户默认每 UTC 周配额 1 亿 Token（北京时间周一 08:00 重置），管理员可在「审计与用量」查看。

### 直接编辑原项目

项目默认在隔离 worktree 运行，以下交付与直接编辑方式按需选用（写回、历史交付与直接编辑仅开放给本机初始管理员）：

| 方式 | 适用场景与操作入口 | 关键注意事项 |
| --- | --- | --- |
| **补丁审阅与 IDE 交接（默认）** | 在「改动」勾选 hunk → 「在独立工作区应用所选并验证」→ 「预检目标分支」→ 「下载已复验补丁」。 | 不触碰原目录；要求全部改动已复验、基线一致且涉及文件无本地改动。支持「撤销最近一次文件修改」（含跨文件 `apply_patch` 成组撤销）。 |
| **隔离写回（手动 / 自动）** | 启用 `writer` 后，在「设置 → 工作区与 Git」按项目选「当前工作区」初始化及「显示一键写回」或「验证通过后自动写回」。 | 单批最多 128 文件；自动写回仅在正常完成、快照匹配、必需验证全通过且原目录无漂移时触发；不自动 `git add`/`commit`/`push`。 |
| **历史文件交付** | 切到直接编辑后若需取回旧隔离会话产物，打开该隔离会话点「历史文件交付」，勾选最多 128 个文件写入原项目或单文件下载。 | 不调用模型、不重跑验证、不提交 Git。 |
| **直接编辑原项目** | 启用 `SW_WORKBENCH_DIRECT_EDIT=1` 后按项目在设置中确认启用，新建会话确认顶部显示「直接编辑 · 立即写入原目录」。 | 获准文件修改立即落盘原目录，测试仍在隔离容器运行；无工作树实时 Diff、分叉与一键撤销，请直接用 IDE/Git 核对。可在项目设置随时「撤销直接编辑授权」。 |

**故障与恢复副本**：遇到写回中断、`DIRECT_CONFLICT` 或 `DIRECT_RECHECK_REQUIRED` 时，先打开「查看诊断」核对本地 IDE/Git 状态。Writer 将写前副本保存在恢复卷，可直接拷贝到安全目录核对 `manifest.json` 哈希后再决定是否手动恢复：

```powershell
# 直接编辑副本（隔离写回路径为 /recovery/<运行UUID>）
docker cp stellarweaver-writer-1:/recovery/direct/<运行UUID> ./direct-recovery
```

### 7. 个人设置、系统监控与实验记录
- **设置页（左下角「设置」或 `/?view=settings`）**：支持账户级默认与顶部项目级差异覆盖（点「恢复继承」移除覆盖），内置常规、模型与密钥、Agent 能力（沿用部署 / 常规 / 增强 / 自定义）、联网搜索、工作区与 Git、上下文与预算、安全与权限、配置诊断、外观与通知、配置历史（保留最近 30 次，支持按继承关系或当时生效值预览载入）及系统与部署。
  - **需求完成检查（单一入口）**：在设置中统一选择四档模式 `off`（关闭）/ `record_only`（仅记录）/ `smart`（智能提醒，默认）/ `strict`（严格提醒）；旧布尔覆盖项已隐藏并保守迁移。已启用直接编辑的项目修改其他设置时无需重复确认直接编辑。
- **系统与部署**（本机初始管理员）：实时监控 Worker/Writer 心跳（45 秒过期）、Executor 连通性、活动任务与审批、数据库及恢复卷容量，支持逐个清理归档会话。
- **实验记录（`/?view=experiments`）**：只读浏览 `SW_WORKBENCH_EXPERIMENT_ROOT` 下已发布的 Terminal-Bench 4.1、SWE-bench Lite 与本地安全夹具报告；可用 `uv run --locked --offline --extra web python -m stellarweaver.web.terminal_experiments <harbor_job_dir> <out.json>` 发布新的 Harbor 汇总报告。

---

## CLI

运行需要 Python 3.12+、uv 与 Git（文件搜索优先 `rg`，缺省回退内置 Python 搜索）：

```powershell
uv sync --locked
uv run stellarweaver doctor --offline
uv run --offline python -m stellarweaver.demo
```

在线运行将 [.env.example](../.env.example) 复制为 `.env` 并设置 `STELLARWEAVER_API_KEY`（可用 `--env-file` 指定，进程环境优先）。默认忽略目标工作区内的 `stellarweaver.toml`，确认可信后用 `--config <路径>` 或 `--trust-workspace` 启用。

```powershell
uv run stellarweaver doctor --check-model --provider deepseek --env-file .env
uv run stellarweaver chat --workspace . --provider deepseek --env-file .env --stream
uv run stellarweaver exec --workspace . --provider deepseek --env-file .env --policy read-only --json --prompt "梳理项目入口和核心调用链"
uv run stellarweaver sessions list
uv run stellarweaver replay <SESSION_ID> --json
uv run stellarweaver export <SESSION_ID> --format jsonl --output session.jsonl
uv run stellarweaver resume <SESSION_ID> --provider deepseek --env-file .env --prompt "继续验证当前状态"
```

### 会话、策略和改动

| 命令 | 作用 |
| --- | --- |
| `/status`、`/model` | 查看任务状态、预算与模型配置，或切换模型。 |
| `/plan`、`/compact`、`/clear` | 只读规划、压缩上下文，或开启新活动上下文（原始 Journal 保留）。 |
| `/diff`、`/undo` | 查看相对启动基线的增量变化；按逆序核验哈希撤销最近一次内置修改（含 `apply_patch` 成组撤销）。 |
| `/steer`、`/queue`、`/unqueue`、`/cancel` | 运行中补充要求（执行期间直接输入非斜杠文本也作补充）、排队追问、移出队列或取消并暂停队列（持久化于本地 SQLite v3）。 |
| `/skill`、`/help`、`/exit` | 查看/选用技能、帮助与退出。 |

- **CLI 软预算**：通过环境变量 `SW_CLI_SOFT_BUDGET` 传入与 Web 同格式的 JSON（如 `$env:SW_CLI_SOFT_BUDGET='{"minutes":30,"output_tokens":12000}'`，分钟 1–10080，Token 1–10^10，美元 0–100000），配合 `SW_SOFT_BUDGET_RATES` 启用费用估算。
- **CLI 策略与 Docker 沙箱**：策略支持 `read-only`、`ask`、`workspace-edit`；在 `[execution]` 配置 `backend = "docker"` 与固定本地镜像即可启用断网沙箱（需 `allow_argv = true` 才开放通用命令工具）。模板见 [stellarweaver.example.toml](../stellarweaver.example.toml)。

---

### Harness 增强能力与开关速查

Web 与评测入口严格分层：共享 [HarnessConfig](../src/stellarweaver/config.py) 默认保守关闭以保护评测基线；Web 工作台在 [settings.py](../src/stellarweaver/web/settings.py) 默认内置经验证的无冲突能力，所有项均保留同名 `SW_WEB_*` 环境变量作部署上限或紧急降级：

- **Web 全部模式默认开启（含纯对话）**：`smart_tool_truncation`、`calibrated_context_budget`、`sticky_context_checkpoint`、`protect_fresh_tool_output`（`fresh_tool_rounds=2`）、`stream_repetition_detection`、`max_length_continuations=3`、`repeated_failure_soft/hard=3/6`、`max_retries=4`、`pipeline_metrics`。
- **Web 项目模式默认开启（纯对话自动关闭）**：`issue_navigation`、`navigation_prefilter`、`import_aware_repomap`、`parallel_read_tools`、`task_plan_tool`、`subagent_exploration`（`20/60/300s/3`）、确定性召回 `recall_evidence`；项目修改模式（`repair`/`auto`）进一步默认开启 `multi_edit_tools`、`multi_file_apply`、`post_edit_syntax_hook`、`post_edit_lsp_diagnostics`、`include_linter`、`scoped_test_grants`、`incremental_sandbox_snapshots`、`soft_test_failure_reminder`、`requirement_completion_gate`（同时受个人/项目四档设置 `requirement_gate_mode` 控制）。
- **默认关闭（按需显式开启）**：`SW_WEB_DEVELOPMENT_TOOLS`（须绑定 `@sha256:` 摘要镜像）、`SW_WEB_REPAIR_CONTROLLER=off`、`SW_WEB_PATCH_STAGING=0`、`SW_WEB_TASK_EVIDENCE=0`、`SW_WEB_BUDGET_GUIDANCE=0`（已被软预算取代）。

| Web 环境变量 | Web 默认值 | CLI `[harness]` 字段 | 作用与约束 |
| --- | --- | --- | --- |
| `SW_WEB_DEVELOPMENT_TOOLS` | `0`（显式） | `development_tools` | 开放隔离沙箱的 `run_tests`、`run_python_snippet`（`code` 上限 4,096 字符，超长前置返回安全中文提示）、`discover_tests`、`check_syntax`、`run_linter`。 |
| `SW_WEB_REQUIREMENT_COMPLETION_GATE` | `1`（部署上限） | `requirement_completion_gate` | 控制需求完成检查的部署硬上限；设为 `1` 时由个人/项目四档设置（`off`/`record_only`/`smart`/`strict`）决定行为，设为 `0` 时强制关闭。 |
| `SW_WEB_TASK_PLAN_TOOL` | `1`（项目内置） | `task_plan_tool` | 注册 L0 只读 `update_plan` 工具（1–12 步），向对话区推送实时任务计划（CLI 可用 `--no-plan-tool` 关闭）。 |
| `SW_WEB_SUBAGENT_EXPLORATION` | `1`（项目内置） | `subagent_exploration` | 开放 `delegate_exploration` 只读探索子 Agent（Web 最多 3 路滑动并发，预算由 `SW_WEB_EXPLORATION_*` 调整）。 |
| `SW_WEB_POST_EDIT_SYNTAX_HOOK` / `POST_EDIT_LSP_DIAGNOSTICS` | `1` / `1`（修改内置） | 同名字段 | 写后 Python AST 语法检查与 Python（`basedpyright`）/ TS（`typescript-language-server`）增量语义诊断（缺服务零阻塞降级）。 |
| `SW_WEB_MULTI_EDIT_TOOLS` / `MULTI_FILE_APPLY` | `1` / `1`（修改内置） | 同名字段 | `edit_file` 单文件多处替换（≤64 处）与 `apply_patch` 跨文件事务写回（≤12 文件，支持成组撤销）。 |
| `SW_WEB_PARALLEL_READ_TOOLS` / `ISSUE_NAVIGATION` / `NAVIGATION_PREFILTER` / `IMPORT_AWARE_REPOMAP` | 均 `1`（项目内置） | 同名字段 | 4 路保序只读并发、AST 符号/引用/测试导航、>100 文件预筛缓存与导入加权 RepoMap。 |
| `SW_WEB_SCOPED_TEST_GRANTS` / `INCREMENTAL_SANDBOX_SNAPSHOTS` / `INCLUDE_LINTER` | 均 `1`（修改内置） | 同名字段 | 沙箱测试作用域授权复用、Worker→Executor 增量内容快照缓存、启用 `run_linter`（缺 Ruff 优雅跳过）。 |
| `SW_WEB_CALIBRATED_CONTEXT_BUDGET` / `STICKY_CONTEXT_CHECKPOINT` / `PROTECT_FRESH_TOOL_OUTPUT` / `SMART_TOOL_TRUNCATION` | 均 `1`（内置） | 同名字段 | 实报 Token 校准、粘性压缩前缀与固定 RepoMap、最近 `SW_WEB_FRESH_TOOL_ROUNDS`（默认 2）轮原文保护、35/65 双流截断。 |
| `SW_WEB_STREAM_REPETITION_DETECTION` / `MAX_LENGTH_CONTINUATIONS` / `REPEATED_FAILURE_*` / `MAX_RETRIES` | `1` / `3` / `3,6` / `4` | 对应字段 / `[retry]` | 推理流式复读检测、截断安全续写、双级重复失败提醒与熔断、单次模型请求最大重试（Web 另带单轮累计 6 次 / 连续 5 次保护）。 |
| `SW_WEB_SOFT_TEST_FAILURE_REMINDER` / `PIPELINE_METRICS` | `1` / `1` | 同名字段 | 未复测失败测试轻量提醒（最多 1 次）与估算误差/分段耗时遥测。 |
| `SW_WEB_REPAIR_CONTROLLER` / `PATCH_STAGING` / `TASK_EVIDENCE` / `BUDGET_GUIDANCE` | `off` / `0` / `0` / `0` | 同名字段 | 按需显式开启项；日常工作台已有验收、软预算与粘性压缩，默认保持关闭。 |
