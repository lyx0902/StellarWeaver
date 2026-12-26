# 数据库与持久化

本文档定义 StellarWeaver 的数据存储结构、字段契约、卷布局、迁移历史与备份恢复规程。业务界面操作与部署命令见 [USAGE.md](USAGE.md)，运行时调用链见 [ARCHITECTURE.md](ARCHITECTURE.md)。

StellarWeaver 为两类入口维护独立的持久化体系：
- **Web 工作台**：使用 PostgreSQL 17 保存账号、工作区、偏好与加密凭据、线程、持久队列、事件流、操作审批、直接编辑/写回状态及用量审计，并在 Docker 卷中保存隔离 worktree、工具输出制品与写前恢复副本。
- **CLI 与离线评测**：按会话使用本地 SQLite（`PRAGMA user_version = 3`）及同目录 `artifacts/` 保存消息、事件、工具操作、运行输入队列与制品索引。

---

## 本机 PostgreSQL 连接

工作台数据库镜像为 `postgres:17`，当前源码最新 Alembic 迁移为 **`g19_direct`**。在 PyCharm **Database → Data Source → PostgreSQL** 连接时勾选业务 schema `sw`（核对迁移版本时同时勾选 `public`）：

| 配置项 | 默认值与说明 |
| --- | --- |
| Host | `127.0.0.1`（容器间使用 `db:5432`） |
| Port | 本机覆盖层默认 `55434`（独立 DB 开发配置默认 `55432`），可通过 `SW_PG_PORT` 覆写（如本机实例可设为 `15434`） |
| Database | `stellarweaver` |
| 业务 Schema | `sw`（迁移表位于 `public.alembic_version`） |
| 应用账号 | `stellarweaver_app`（`NOBYPASSRLS`，密码取 `SW_PG_APP_PASSWORD`） |
| 迁移账号 | `stellarweaver_admin`（密码取 `SW_PG_ADMIN_PASSWORD`） |
| SQLAlchemy DSN | `postgresql+psycopg://<user>:<url-encoded-password>@127.0.0.1:<port>/stellarweaver` |

数据库密码保存于 `.stellarweaver/workbench.compose.env`，与浏览器登录密码、模型 API 密钥及个人凭据主密钥分离。应用账号受行级安全策略（RLS）约束，未设置事务租户时业务表查询返回空结果：

```sql
-- 管理员连接：核对迁移版本与 RLS 状态
SELECT version_num FROM public.alembic_version;
SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = 'sw' ORDER BY tablename;

-- 应用账号连接：在只读事务中绑定租户后查询
BEGIN READ ONLY;
SELECT set_config('sw.tenant_id', '<tenant-uuid>', true);
SELECT id, session_id, status, mode, model, created_at
FROM sw.runs ORDER BY created_at DESC LIMIT 20;
ROLLBACK;
```

数据库配置入口：[compose.yaml](../deploy/compose.yaml) · [compose.g5-local.yaml](../deploy/compose.g5-local.yaml) · [init-role.sh](../deploy/init-role.sh)。

---

## PostgreSQL 数据模型（`sw`）

`sw` 包含 **18 张业务表**。除登录索引表 `local_accounts` 外，其余 **17 张表全部启用并强制执行 RLS**（`ENABLE/FORCE ROW LEVEL SECURITY`）：API 与 Worker 在每个业务事务中通过 `set_config('sw.tenant_id', ..., true)` 绑定租户，复合外键在数据库层阻止跨租户引用，应用层再按 `workspace_grants`、成员角色与线程归属收敛可见性。

下文字段表仅对允许为空的列标注 `NULL`，其余列均为 `NOT NULL`。

```mermaid
erDiagram
    TENANTS ||--o{ MEMBERSHIPS : has
    TENANTS ||--o{ WORKSPACES : has
    MEMBERSHIPS ||--o{ WORKSPACE_GRANTS : receives
    WORKSPACES ||--o{ WORKSPACE_GRANTS : authorizes
    WORKSPACES ||--o| LOCAL_PROJECTS : maps
    MEMBERSHIPS ||--o| LOCAL_ACCOUNTS : authenticates
    MEMBERSHIPS ||--o{ BROWSER_SESSIONS : signs_in
    WORKSPACES ||--o{ SESSIONS : groups
    MEMBERSHIPS |o--o{ SESSIONS : owns
    SESSIONS ||--o{ RUNS : contains
    MEMBERSHIPS |o--o{ RUNS : submits
    RUNS ||--o| RUN_JOBS : queues
    RUNS ||--o{ RUN_INPUTS : receives
    RUNS ||--o{ RUN_INPUTS : awaits
    RUNS |o--o{ RUN_INPUTS : schedules
    MESSAGES |o--o| RUN_INPUTS : delivers
    RUNS ||--o{ MESSAGES : stores
    RUNS ||--o{ EVENTS : emits
    MESSAGES ||--o{ OPERATIONS : plans
    OPERATIONS ||--o| APPROVALS : requests
    RUNS ||--o{ CHECKPOINTS : summarizes
    RUNS ||--o{ AUDIT : records
    MEMBERSHIPS ||--o{ AUDIT : acts
    RUNS ||--o{ MODEL_USAGE : meters
    MEMBERSHIPS ||--o{ MODEL_USAGE : consumes
```

### 身份、权限与偏好配置

#### `tenants`
| 字段 | 类型与含义 |
| --- | --- |
| `tenant_id` | `uuid`，主键，多租户隔离根标识。本机模式通常一账号一租户，首账号承接配置指定的历史租户。 |

#### `memberships`
| 字段 | 类型与含义 |
| --- | --- |
| `tenant_id`, `id` | `uuid`，复合主键；`tenant_id` 引用 `tenants`。 |
| `name` | `text`，成员显示名。 |
| `role` | `text`，`CHECK` 限定为 `admin`、`member`、`viewer`。 |
| `active_limit` | `integer`（`> 0`），并发 `active` 运行数上限（本机默认 `3`）。 |
| `weekly_tokens` | `bigint`（`> 0`），每 UTC 周模型用量配额（本机默认 `100,000,000`，兼容早期的千万级默认值迁移规则见迁移表）。 |
| `web_preferences` | `jsonb`，默认 `'{}'`（`g17`）。账户级个人偏好（含四档 `requirement_gate_mode`、模型与档位默认、软预算预设与外观偏好）。 |
| `web_secrets` | `jsonb`，默认 `'{}'`（`g17`）。AES-256-GCM 加密的个人厂商凭据（绑定租户、成员、服务与版本）及脱敏尾号。 |
| `web_probe` | `jsonb`，可为 `NULL`（`g17`）。最近一次 Worker 固定端点连接测试的状态类别；换钥后失效。 |
| `web_revision` | `bigint`，默认 `0`（`g17`）。偏好与密钥写入的乐观锁版本号。 |
| `web_projects` | `jsonb`，默认 `'{}'`（`g18`）。按 `workspace_id` 存放的项目差异覆盖；直接编辑授权记录 `_direct_revision`。 |
| `web_history` | `jsonb`，默认 `'[]'`（`g19`）。最近 30 次设置变更历史。V2 项目记录含 `before_overrides`、`after_overrides`、`before` 与 `changes`；不保存密钥明文与授权版本。 |
| `web_health` | `jsonb`，默认 `'{}'`（`g19`）。脱敏的 Worker / Writer 心跳、写入阶段与恢复卷容量汇总。 |

#### `workspaces` 与 `workspace_grants`
- **`workspaces`**：`(tenant_id, id)` 复合主键 + `label text`。稳定标识项目或普通对话分组；实际宿主路径不直接存此表。
- **`workspace_grants`**：`(tenant_id, member_id, workspace_id)` 三列复合主键 + `project_skills boolean DEFAULT false`（`g10`）。控制成员可访问的工作区及是否允许加载该项目 `.stellarweaver/skills`。

#### `local_projects`、`local_accounts` 与 `browser_sessions`
- **`local_projects`**（`g6`、`g8`）：`(tenant_id, workspace_id)` 主键；`relative_path text NULL`（相对于本机受管根目录，`NULL` 表示普通对话，`UNIQUE (tenant_id, relative_path)`）；`alias varchar(80) NULL`（应用角色仅持列级更新权）。
- **`local_accounts`**（`g6`，**唯一不启用 RLS 的全库登录索引表**）：`username_key text` 主键（NFKC + `casefold`）、`username text`、`password_hash text`（16 字节随机盐 + scrypt）、`tenant_id uuid UNIQUE`、`member_id uuid UNIQUE`（引用 `memberships`）。应用角色仅具备 `SELECT` / `INSERT`。
- **`browser_sessions`**（`g5`）：`(tenant_id, digest)` 主键（随机 Cookie 令牌的 SHA-256）、`member_id uuid`、`expires_at timestamptz`（发行后 8 小时）。

### 线程、运行、队列与输入

#### `sessions`
| 字段 | 类型与含义 |
| --- | --- |
| `tenant_id`, `id` | `uuid`，复合主键，标识对话线程。 |
| `workspace_id` | `uuid`，引用同租户 `workspaces`。 |
| `member_id` | `uuid`，可为 `NULL`，标识线程所有者。 |
| `next_seq` | `bigint`，默认 `0`。每次写事件同事务递增，首条事件 `seq = 1`。 |
| `created_at` | `timestamptz`，默认 `now()`。 |
| `isolated` | `boolean`，默认 `false`，是否使用状态卷中的隔离 Git worktree。 |
| `direct_edit` | `boolean`，默认 `false`（`g19`），是否绑定原目录直接编辑模式（与 `isolated` 独立存储，已建会话不互相迁移）。 |
| `title` | `varchar(32)`，可为 `NULL`（`g14`），本地提炼的简短会话标题。 |
| `archived_at` | `timestamptz`，可为 `NULL`（`g6`），归档时间。 |
| `deleted_at`, `purge_after`, `purged_at` | `timestamptz`，可为 `NULL`（`g12`）。软删除受理、清理重试与清理完成时间；在途写回阻塞删除，后台清理移除正文、快照与制品并保留审计和用量。 |

#### `runs`
| 字段 | 类型与含义 |
| --- | --- |
| `tenant_id`, `id` | `uuid`，复合主键；`UNIQUE (tenant_id, id, session_id)` 供 `events` 三列外键引用。 |
| `session_id`, `member_id` | 所属线程与发起成员（`member_id` 可为 `NULL`）。 |
| `request_key` | `uuid`，与 `tenant_id` 唯一，用于客户端提交幂等去重。 |
| `prompt`, `provider` | `text`，本轮提示词与模型提供方标识。 |
| `model`, `reasoning_effort` | `text`，可为 `NULL`（`g16`），本轮选定的模型 ID 与思考档位。 |
| `status` | `text`，默认 `active`；终态含 `completed`、`blocked`、`cancelled`、`budget_exceeded`、`failed`、`interrupted`。 |
| `mode` | `text`，默认 `read-only`，`CHECK` 允许 `read-only`、`repair`、`auto`（`g2`、`g9`）。 |
| `created_at` | `timestamptz`，默认 `now()`。 |
| `inputs_closed`, `cancel_requested` | `boolean`，默认 `false`；分别标记运行输入封口（`g15`）与取消请求（`g2`）。 |
| `continuation` | `text`，可为 `NULL`（`g4`），记录 `history`、`fresh`、`reset` 等续接模式。 |
| `outcome` | `jsonb`，可为 `NULL`。终态结构化结果（`run_status`、`error_code`、`verification_status`、`final_text`、`answer_selection`、`system_supplements`、恢复与计数等）。**历史旧行的 `outcome` 永不原地回写。** |
| `report` | `jsonb`，可为 `NULL`（`g2`）。交付报告、变更路径、检查记录与候选补丁。 |
| `review`, `undo`, `fork` | `jsonb`，可为 `NULL`（`g4`、`g10`、`g13`）。分别保存补丁复验输入、撤销目标操作 ID 与历史分叉来源。 |
| `skills` | `jsonb`，默认 `'[]'`（`g10`）。显式选定的技能 ID、来源与 SHA-256。 |
| `context_window_tokens` | `integer`，可为 `NULL`（`g11`）。提交时冻结的上下文窗口。 |
| `workspace_snapshot` | `jsonb`，可为 `NULL`（`g13`）。已完成项目轮次的文件快照收据与归档摘要。 |
| `web_snapshot` | `jsonb`，可为 `NULL`（`g17`）。提交时冻结的公开能力配置与随机凭据版本标识（不含密钥明文）。 |
| `writeback` | `jsonb`，可为 `NULL`（`g18`）。普通写回与历史文件交付（`historical=true`）的状态、动作清单、`recovery_id`、写前后哈希及最多 32 条 `prior_receipts`；带待执行部分索引。 |

核心索引：`runs_recent (tenant_id, created_at DESC)`、`runs_by_thread (tenant_id, session_id, created_at DESC)`、`member_runs (tenant_id, member_id, status)`。

<a id="run_inputs"></a>
#### `run_jobs` 与 `run_inputs`
- **`run_jobs`**（`g3`）：`(tenant_id, run_id)` 主键；`state`（`queued`/`running`/`done`）、`queued_at`、`owner uuid NULL`、`attempt integer`、`heartbeat_at timestamptz NULL`。Worker 以 `FOR UPDATE OF r SKIP LOCKED` 领取并核对 `(owner, attempt)`；`run_jobs_queue (tenant_id, state, queued_at, run_id)` 支撑排序领取。
- **`run_inputs`**（`g15`）：`(tenant_id, id)` 主键；关联 `session_id`、`actor_id NULL`、`run_id`、`waiting_on`、`next_run_id NULL`、`client_id`、`digest`、`version`、`kind`（`steer`/`follow_up`）、`content`、`position`、`state`、`reason NULL`、`message_id NULL`、`injected_at NULL`。未投递正文仅对线程所有者可见。

### 消息、事件、操作与审计用量

#### `messages`、`events`、`checkpoints`
- **`messages`**：`(tenant_id, run_id, id)` 主键、`position bigint GENERATED ALWAYS AS IDENTITY`、`body jsonb`（完整 `Message`）。助手消息与其计划的 `operations` 同事务入库。
- **`events`**：`(tenant_id, session_id, seq)` 主键、`run_id`（三列外键引用 `runs`）、`event jsonb`；`events_run_cursor (tenant_id, run_id, seq)` 支撑 SSE 按 `seq > after` 分页补读。
- **`checkpoints`**：`(tenant_id, run_id, id)` 主键、`through_seq bigint`、`summary jsonb`，与 `context.checkpoint` 事件同事务提交。

**事件与只读投影契约（无新增表）**：
- **终态验收、软预算与主回答选择**：全部复用 `events` 与 `runs.outcome`，不新增表或迁移——包括 `acceptance.finalized`（终态验收，收据读取超 20,000 条时单独补查末条已提交事件）、`budget.progress`（运行中软预算状态与调整）、`assistant.answer_selected`（实时主回答裁决）、`run.settings` 与 `run.receipt`（含分桶的实报/估算/未知及失败请求输入用量）。
- **历史记录零回写原则**：对缺少新版字段的历史旧轮次（如曾被路径澄清覆盖主回答的旧记录），[answer_resolution.py](../src/stellarweaver/web/answer_resolution.py) 批量只读读取最小有序事件集合（过滤 `assistant.delta`）在内存中投影主回答与 `system_supplements`，供 `db.snapshot`、`db.recent`、`PgJournal.prior_turns` 与 `run_export` 四端共享，**绝不原地修改历史 `sw.runs.outcome`、`sw.events` 或 `sw.messages`**。
- **模型失败本地摘要**：[model_recovery.py](../src/stellarweaver/web/model_recovery.py) 的本地执行摘要直接基于已落库的 `runs.outcome` 与 `runs.report` 在读取/导出时纯确定性生成，同样零新表、零回写。

#### `operations` 与 `approvals`
- **`operations`**：`(tenant_id, run_id, id)` 主键、`assistant_id`、`call_id`、`tool_name`、`args`、`state`（`planned`/`approved`/`started`/结果终态）、`decision jsonb NULL`、`intent jsonb NULL`、`result jsonb NULL`、`result_event jsonb NULL`、`direct_request jsonb NULL`（`g19`，记录直接编辑待处理意图、Writer 回执及故障诊断，带待处理部分索引）。`UNIQUE (tenant_id, run_id, assistant_id, call_id)`；重复写入相同 `result` 幂等返回原事件，不同 `result` 抛出 `SessionError` 防覆写。
  - `direct_request.status` 正常流转：`pending → claimed → applying → done`。仅前两态允许超时取消；Writer 重启不自动重放遗留请求，`claimed` 标冲突，`applying` 标 `DIRECT_RECHECK_REQUIRED`。
- **`approvals`**（`g2`、`g15`）：`(tenant_id, run_id, id)` 主键并引用 `operations`；`state`（`pending`/`approved`/`denied`/`consumed`/`expired`/`cancelled`）、`expires_at`、`preview jsonb`、`superseded boolean`、`fingerprint text`（操作规范化 SHA-256）。批准仅可原子消费一次。

#### `audit` 与 `model_usage`
- **`audit`**（`g5`）：`(tenant_id, id)` 主键、`member_id`、`run_id`、`operation_id NULL`、`action`（如 `run.submit`、`review.submit`、`run.cancel`、`run.export`、`history.delivery`）、`created_at`。应用角色仅具 `SELECT` / `INSERT`。
- **`model_usage`**（`g5`、`g7`）：`(tenant_id, run_id, request_index)` 主键、`member_id`、`usage_day date`（UTC）、`started_at timestamptz NULL`、`tokens bigint`、`settled boolean`、`estimated boolean`。发起时锁成员行预留，返回后结算；失败且无可靠用量时保留预留或估算。索引 `usage_by_day` 核算 UTC 周额度，`usage_by_started_at` 核算北京时间当日统计。

---

## 卷布局、迁移历史与联合恢复

### Docker 持久化卷契约

| 卷 / 默认容器路径 | 持有服务与权限 | 保存内容与备份要求 |
| --- | --- | --- |
| **PostgreSQL 数据卷**<br>`/var/lib/postgresql/data` | `db` 读写 | `stellarweaver` 完整数据库。用 `pg_dump -Fc` 与状态卷同批次备份。 |
| **工作台状态卷**<br>`/state` | `worker` 读写、`api` / `writer` 只读 | 隔离线程的裸仓库与 detached worktree、归档工具输出与运行快照。**恢复时必须保持容器内 `/state` 挂载路径不变**（`.git` 与 `worktrees/*/gitdir` 存在双向绝对路径指针）。 |
| **写回恢复卷（`writeback_recovery`）**<br>`/recovery` | `writer` 读写（`api` / `worker` 不挂载） | 普通写回 `/recovery/<run_id>/`、历史交付 `/recovery/<recovery_id>/`、直接编辑 `/recovery/direct/<run_id>/<op_id>/`，含 `manifest.json`（路径、权限、写前后哈希）与编号写前原文副本（新建文件无副本）。含项目源码，**删除会话不自动清理，须单独备份与管控访问**。 |

> **关键提醒**：数据库转储不包含个人凭据加密主密钥 `SW_WORKBENCH_SETTINGS_KEY`（Compose 传给 API 与 Worker 的 `SW_WEB_PREFERENCES_KEY`）。灾备恢复含个人密钥的数据时必须保留原主密钥，否则需用户重录或另行迁移密文。

### Alembic 单线迁移总表（`public.alembic_version`）

通过 Compose 启动时 `migrate` 服务先以管理员角色自动升级；开发手动迁移设置 `STELLARWEAVER_MIGRATION_DSN` 后执行 `uv run --locked --extra web python -m stellarweaver.web migrate`。

| Revision | 核心结构变更 |
| --- | --- |
| `g1_initial` | 初始 8 表：`tenants`、`workspaces`、`sessions`、`runs`、`messages`、`events`、`operations`、`checkpoints`。 |
| `g2_repair` | 新增 `approvals`，`runs` 增加 `mode`、`cancel_requested`、`report`。 |
| `g3_run_jobs` | 新增持久任务队列 `run_jobs`（`SKIP LOCKED` 领取与心跳）。 |
| `g4_threads` | `sessions.isolated`、`runs.continuation` 与 `runs.review`。 |
| `g5_identity` | 新增 `memberships`、`workspace_grants`、`browser_sessions`、`audit`、`model_usage`。 |
| `g6_local_accounts` | 新增 `local_accounts`、`local_projects`，`sessions.archived_at`。 |
| `g7_model_usage_time` | `model_usage.started_at` 回填与本地日期索引。 |
| `g8_workspace_alias` | `local_projects.alias` 及列级更新授权。 |
| `g9_auto_mode` | `runs.mode` 约束扩展接纳 `auto`。 |
| `g10_workbench_parity` | `workspace_grants.project_skills`、`runs.skills`、`runs.undo`；配额列更名 `weekly_tokens`。 |
| `g11_context_window` | `runs.context_window_tokens` 及从历史主模型事件回填。 |
| `g12_thread_deletion` | `sessions.deleted_at`、`purge_after`、`purged_at`。 |
| `g13_history` | `runs.workspace_snapshot` 与 `runs.fork`。 |
| `g14_thread_title` | `sessions.title`。 |
| `g15_run_inputs` | 新增 `run_inputs`、`runs.inputs_closed`、`approvals.superseded`。 |
| `g16_run_model` | `runs.model`、`runs.reasoning_effort`。 |
| `g17_web_preferences` | `memberships` 增加 `web_preferences`、`web_secrets`、`web_probe`、`web_revision`；`runs.web_snapshot`。 |
| `g18_project_settings` | `memberships.web_projects`、`runs.writeback` 及待执行部分索引。 |
| `g19_direct` | `memberships.web_history`、`web_health`；`sessions.direct_edit`；`operations.direct_request` 及待处理部分索引。 |

### 备份与恢复

#### Windows 本机联合备份

操作入口见 [使用指南](USAGE.md#本机备份与隔离验证)。[备份脚本](../scripts/backup_workbench.ps1) 与 [验证脚本](../scripts/verify_workbench_backup.ps1) 共用 [运维实现](../scripts/workbench_backup.py)，独立于 Web 请求、CLI 和评测 Agent。

**适用范围**　Windows 当前用户、Docker Desktop Linux 容器、本地 Git 仓库、已安装 Web 依赖的 `.venv`、项目名 `stellarweaver` 的四层 Compose 部署。支持 PostgreSQL 17、`g19_direct`、单个 API / Worker / Writer / Executor 和已配置的主密钥。数据库必须运行，应用容器允许已停止。密钥应在 `.stellarweaver/workbench.compose.env` 中以单行无引号标准 Base64 保存，解码后为 32 字节。变更数据库结构或部署拓扑时先复核脚本。

1. **预检与暂停**　`-CheckOnly` 只读核对挂载、主密钥一致性、迁移和表清单、活动运行、队列、待处理输入、有效审批、直接编辑及写回。正式备份取得本机进程锁，先停止 API，再依次停止 Worker 和 Writer，每步重新检查空闲状态。请提前停止 IDE 等外部写入，不要同时改配置。脚本不锁定外部 PostgreSQL 客户端。
2. **同批采集**　从数据库容器流出 `pg_dump -Fc`，用本地 Worker 镜像以只读方式分别挂载两个卷生成 tar.gz。核对采集前后表行数和配置。每份压缩制品在内存处理，单份上限 512 MiB，每个卷解包总量上限 4 GiB、条目上限 20 万，拒绝符号链接和特殊文件。大规模部署需另行规划。
3. **恢复服务**　无论采集成功或抛出异常，都尝试按相反顺序启动本轮停止的服务，保留原先已停的容器。数据库、Executor 不停机。每个容器停止等待上限 60 秒，Writer 可能用满，首次本机备份约 90 秒。异常断电、强制结束进程或 Docker 故障后，先用 `docker compose @dc ps -a` 核对，再按备份前状态启动相应服务并检查 `/healthz` 和 `/readyz`。勿删除数据卷。
4. **密文与清单**　默认路径为 `.stellarweaver/workbench-backups/<UTC时间>-<批次ID>/`。四份 `.enc` 分别存放数据库、状态卷、写回恢复卷和部署配置。配置含 `.env`、工作台环境文件及成员清单，剔除主密钥赋值。用原主密钥和随机批次 ID 通过 HKDF-SHA256 派生独立的 AES-GCM 与 HMAC 密钥，认证数据绑定批次及组件名。`manifest.json` 记录迁移、表行数、卷名、镜像 ID、仓库 HEAD 与密文摘要，`manifest.hmac` 认证清单，`SHA256SUMS` 便于传输核对。清单和报告含运维元数据，应限制访问。失败目录可能仅有部分文件，不可据此认定备份完成。
5. **保管**　原主密钥的 Windows DPAPI 当前用户保护副本位于 `%LOCALAPPDATA%\StellarWeaver\backup-keys\<批次ID>.dpapi`。换机或重装系统前，另行安全保管原始主密钥并保留清单中的 PostgreSQL、Worker 镜像和对应源码。可用 `-KeyFile` 指向同账户可解密的 `.dpapi` 文件或受控的单行原始 Base64 密钥文件。不要把密钥文件放进批次目录、仓库或报告。密钥轮换前保留旧密钥。工作台卷不包含宿主项目全量文件、外部 Skills、评测目录或本机 CLI 会话，分别备份。

#### 真实批次隔离验证

验证先检查清单认证、四份文件摘要、解密和部署文件可读性。只使用清单所列本机镜像，不拉取镜像。独立临时 PostgreSQL 以事务还原数据库，核对迁移、18 张表的行数、17 张表的强制 RLS 与空租户可见性、队列和凭据解密。第二个临时容器将状态及恢复卷还原至匿名卷内的 `/state` 与 `/recovery`，逐文件比对内容与权限位，再用 [文件校验器](../scripts/verify_workbench_files.py) 核对 Git 双向指针和对象连通性、未清理的历史快照、输出收据和写前副本。两容器均断网，不挂载原项目，不启动工作台、任务队列或模型。结束时删除临时容器及匿名卷。

核验成功写入独立的 `verified-*.json`。以本次退出状态和报告批次为准，旧报告不代表新一次校验通过。计数为零表示本批没有对应样本。若失败，保留原卷和上一份已验证备份，核对密钥、清单和镜像，再重试。脚本不提供覆盖在用库或原项目的操作，也不自动轮换、删除旧备份。真实灾备切换前还需重新配置原主密钥、项目挂载和必要的外部依赖。

#### 仅手工导出数据库

以下命令仅用于单独导出 PostgreSQL，生成的明文转储需受控保存，不能单独恢复工作台。先排空任务并停止写入服务，保留 `db`（`$dc` 定义见 [USAGE.md](USAGE.md#本机-docker-compose-部署)）。

```powershell
$dump = 'stellarweaver-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.dump'
docker compose @dc exec -T db pg_dump -U stellarweaver_admin -Fc -d stellarweaver -f "/tmp/$dump"
docker compose @dc exec -T db pg_restore --list "/tmp/$dump"
docker compose @dc cp "db:/tmp/$dump" ".stellarweaver/$dump"
```

### 独立联合恢复演练

使用本机已缓存的 `postgres:17` 可运行独立离线联合恢复演练（自动拉起临时隔离容器与临时目录，退出即销毁，绝不触碰在用库）：

```powershell
.\.venv\Scripts\python.exe -m stellarweaver.web.backup_drill --output .validation/recovery-drill-01
```

演练产出 `db.dump`、`state.tar.gz`、`deploy_config.sanitized.json`、`manifest.json` 及 `report.json`/`.md`，覆盖三类场景：① **同批次恢复**（迁移版本、17 表 RLS、分页输出、分叉快照、中断状态与审批失效）；② **缺少制品**（安全降级为有限预览、拒绝跨租户）；③ **批次不匹配**（标出失配运行并阻止放行）。完整集成测试开关为 `STELLARWEAVER_TEST_BACKUP_DRILL=1`。

---

## CLI SQLite（`v3`）

CLI 按会话在用户数据目录创建独立数据库与制品目录（Windows 默认 `%LOCALAPPDATA%\stellarweaver\stellarweaver\sessions\<session_id>\session.sqlite3` + `artifacts/`，可用 `--data-dir` 覆写）。`SessionStore` 启用外键、WAL 模式、文件写者锁与短事务；只读回放与导出先拷贝稳定的 DB/WAL 快照再查询。

结构版本由 `PRAGMA user_version` 管理，当前最新版本为 **`3`**（打开旧库写入时自动升级：`v1 → v2` 补齐 `sessions`、完整 `tool_executions`、`checkpoints`、`artifacts`；`v2 → v3` 新增 `run_inputs` 持久化 CLI `chat` 的 `/steer` 与 `/queue`）。源码实现见 [store.py](../src/stellarweaver/session/store.py)。

| 表名 | 核心字段与职责 |
| --- | --- |
| `sessions` | `session_id`（主键）、`workspace_root`、`created_at`、`updated_at`、`status`、`config_json`（脱敏公开配置快照）、`schema_version`。 |
| `runs` | `run_id`（主键）、`session_id`、`workspace`、`outcome_json NULL`（每轮独立终态结果）。 |
| `messages` | `message_id`（主键）、`position INTEGER UNIQUE`、`body_json`（会话级有序消息序列）。 |
| `events` | `seq INTEGER PRIMARY KEY AUTOINCREMENT`、`event_json`（含 `session_id`/`run_id`/`seq`/时间/类型/负载）。 |
| `tool_executions` | `operation_id`（主键）、`assistant_message_id`（引用 `messages`）、`call_id`、`tool_name`、`state`、`args_json`、`decision_json`、`intent_json NULL`、`result_json NULL`、`started_at NULL`、`finished_at NULL`、`result_event_seq NULL`（引用 `events.seq`）；`UNIQUE (assistant_message_id, call_id)` 与 `execution_state` 索引。 |
| `run_inputs`（`v3` 新增） | `id`（主键）、`run_id`、`kind`（`steer`/`follow_up`）、`content`、`state`（默认 `pending`）、`created_at`、`injected_at NULL`、`message_id NULL`、`reason NULL`；索引 `run_inputs_run_state (run_id, state, created_at)`。 |
| `checkpoints` | `checkpoint_id`（主键）、`session_id`、`through_event_seq`、`summary_json`、`created_at`。 |
| `artifacts` | `artifact_id`（主键）、`session_id`、`kind`、`relative_storage_path`、`sha256`、`byte_length`、`metadata_json`（含 `operation_id`）。 |

备份 CLI 会话应在进程退出后整目录复制 `sessions/<session_id>/`，以同时保持数据库、WAL 与 `artifacts/` 一致。
