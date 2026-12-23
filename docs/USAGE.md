# 使用与部署

## 任务验收与单任务软预算

### 怎样查看交付证据

Web 项目任务结束后，点击会话下方的「验收」或右侧检查器的「验收」。运行中只展示已有工具结果和最近一次预检，结束后按最终交付快照核对。初始任务与追加指令按注入顺序编号。排队的下一轮追问不算本轮要求。旧记录、无项目聊天及单独复验没有普通项目任务的验收时，面板显示未采集。

- 点击检查可跳到「验证」，核对命令、范围、输出和测试快照。原始通过后改了文件，证据可能过期。仅执行部分测试、全部跳过或缺少正式检查时，请查看范围和原因。没有可用明细的引用会明确提示。
- 「继续处理缺口」将建议追加到当前输入框，现有草稿保留。检查后手动发送才会启动普通任务。可复验的完整补丁仍由原入口在独立工作区复验，沿用既有权限和版本检查。
- 运行收据里的「执行与预算明细」列出计划更新、工具、审批和模型标识等。JSON 和 HTML 导出包含终态验收，仍受既有导出体积与条数限制。未采集的历史记录不追溯补写。

CLI 的 `exec`、`chat` 和 `resume` 输出简短摘要。JSONL 及 SQLite 事件保留 `acceptance.finalized`。原有 `verification_status` 继续使用 `passed`、`failed` 和 `not_run`。只有实际有效的检查可支持通过，超时、跳过、取消、过期或缺少必要信息的检查都不能单独支持通过。CLI 依据本轮可观察的工具记录判断，不保证本地工作树未被外部进程修改。恢复时不会自动重跑任何旧检查。

### 怎样设预算

在 Web 输入框上方展开「软预算」，可按本次任务设置主动分钟、输入 Token、输出 Token 或估算美元。选项留空即不限制该维度。运行中可以修改或清除后按「更新预算」。同时编辑发生冲突时，放弃本地编辑并核对最新目标后重试。目标只属于该轮，下一轮重新设置。

CLI 从启动进程的 `SW_CLI_SOFT_BUDGET` 读取相同的 JSON 对象。例如在 PowerShell 中设置 `$env:SW_CLI_SOFT_BUDGET='{"minutes":30,"output_tokens":12000}'`。用 `Remove-Item Env:SW_CLI_SOFT_BUDGET` 取消。分钟取 1–10080 的整数，Token 目标取 1–10000000000 的整数，费用目标大于 0 且不超过 100000 美元。

- 主动时长从 Agent 开始执行计时，排除排队和审批等待。界面随正常请求边界和结束事件刷新，长命令执行中数值可能滞后。
- 70% 提醒用户，80% 和 95% 在后续正常请求前提示 Agent 收敛。同一次跨越多档只提示最高档，100% 不强制终止。已有硬限额、周额度、审批时效和取消功能保持有效。未配置目标时不注入预算提示。
- 费用需要运维在 Worker 或 CLI 环境设置 `SW_SOFT_BUDGET_RATES`。按精确模型名索引，每项包含价格版本、带时区的生效和到期时间，以及每百万 Token 的未缓存输入、缓存输入、输出美元单价。以下仅示范格式，数值为虚构示例。

```json
{"example-model":{"version":"example-v1","valid_from":"2026-01-01T00:00:00Z","valid_until":"2027-01-01T00:00:00Z","input":1.0,"cached":0.25,"output":2.0}}
```

价格缺失、过期、用量不完整或不能区分适用的缓存单价时，费用显示未知。估算只用于提示，不等同账单。此功能无需数据库迁移。重建工作台时须同步更新 API、Worker 和前端，便于展示新事件和调用调整接口。

## CLI

项目从源码安装，运行需要 Python 3.12+、uv 和 Git。文件搜索优先使用 `rg`，缺少时使用内置 Python 搜索。离线命令要求依赖已经同步或缓存在本机。

```powershell
uv sync --locked
uv run stellarweaver doctor --offline
uv run --offline python -m stellarweaver.demo
```

默认 provider 为可脚本化的 FakeModel。使用真实模型时，将仓库根目录的 [.env.example](../.env.example) 复制为 `.env`，设置 `STELLARWEAVER_API_KEY`。用 [配置模板](../stellarweaver.example.toml) 生成配置后，通过 `--config <路径>` 显式选择。`run`、`chat` 与 `resume` 默认忽略目标工作区的 `stellarweaver.toml` 配置项并提示被忽略的字段。确认该工作区可信时，也可以传 `--trust-workspace` 接受其配置及相应的扩展信任范围。进程环境优先于 dotenv。`--env-file` 可显式选择凭据文件。普通 CLI 启动时优先查找启动目录的 `.env`，再按配置回退到工作区。

`doctor` 显示配置来源和工作区保护范围。CLI 会话保留配置来源、摘要及能力快照，便于核对启动和恢复时的实际边界。编辑工具保护 `stellarweaver.toml`，实际加载的配置、策略、凭据和扩展配置在工作区内还会做精确路径保护。 [权限矩阵与验收](archive/ACCEPTANCE_2026-12-19.md#p01-权限边界与-p02-恢复验收2026-12-06)

```powershell
uv run stellarweaver doctor --check-model --provider deepseek --env-file .env
uv run stellarweaver chat --workspace . --provider deepseek --env-file .env --stream
uv run stellarweaver exec --workspace . --provider deepseek --env-file .env --policy read-only --json --prompt "梳理项目入口和核心调用链，给出文件路径与行号。"
```

`doctor --offline` 检查本机配置和可执行文件。`doctor --check-model` 显式发送一条短模型请求。DeepSeek 默认模型为 `deepseek-flash`，协议为 Chat Completions。`openai-compatible-chat` 接受自定义模型和服务地址，具体能力由实际 endpoint 决定。可通过 `--stream` 或 `--no-stream` 覆盖 CLI 的流式选择。

CLI 和 Web 的 DeepSeek 默认启用 Thinking，强度为 `high`。CLI 通过 `[model]` 的 `thinking` 和 `reasoning_effort` 调整。设置 `thinking = "disabled"` 可运行 Non-thinking，启用时强度可选 `low`、`high`、`max`。原始推理只在当前进程的工具对话中回传，界面、持久化会话和导出记录保存可见回复与工具证据。

DeepSeek Thinking 默认单次输出上限为 16,384 token，包含推理和可见文本。CLI 保留配置中显式设置的 `max_output_tokens`。模型输出仍受整轮运行预算限制。

### 会话、策略和改动

下列命令使用既有 CLI 会话的 ID。`replay` 读取历史并输出事件，`resume` 进入恢复流程。`export` 支持导出持久会话记录。

```powershell
uv run stellarweaver sessions list
uv run stellarweaver replay SESSION_ID --json
uv run stellarweaver export SESSION_ID --help
uv run stellarweaver resume SESSION_ID --provider deepseek --env-file .env --prompt "重新读取当前状态，继续验证。"
```

| 操作 | 行为 |
| --- | --- |
| `/status`、`/model` | 查看任务状态、预算与模型配置，或切换模型。 |
| `/plan`、`/compact`、`/clear` | 在原有权限内规划，压缩历史，或开启新的活动上下文。原始 Journal 保留。 |
| `/diff` | 查看相对启动基线的新增变化、已记录的内置编辑，以及待核对的操作。 |
| `/undo` | 按逆序撤销最后一项符合条件的内置修改。重新检查文件哈希、备份和授权，Git index 保持原状态。有后续外部修改时返回冲突，维护者按记录处理。 |
| `/skill`、`/help`、`/exit` | 查看或选择技能、查询命令、退出交互。 |
| `/steer`、`/queue`、`/unqueue`、`/cancel` | 在交互式 CLI `chat` 中运行中补充当前要求（执行期间直接输入非斜杠文本也作为补充）、查看或排队下一轮追问、按序号或 `all` 移出队列、取消当前任务并暂停队列；消息持久化于本地 SQLite v3 `run_inputs` 表，审批等待期间自动让出终端输入焦点并在收到新补充时使旧审批失效。 |

`read-only` 供源码阅读。`ask` 按策略请求确认。`workspace-edit` 允许受控文件编辑，命令仍走相应授权规则。需要交互批准的操作在无 TTY 时停止。本地 stdio MCP 的发现、调用及关闭流程由[集成测试](../tests/integration/test_mcp_extensions.py)覆盖。配置字段见[示例配置](../stellarweaver.example.toml)，加载与协议边界见[架构](ARCHITECTURE.md#模型上下文与扩展)。

在 Git 工作区可使用 `[execution]` 的 `backend = "docker"` 和固定本地镜像启用断网沙箱。设置 `allow_argv = true` 才会向模型公开沙箱里的通用命令工具，命令仍需授权。`[harness]` 可单独开启开发工具、Python 代码导航和修复反馈。工作台与评测的开关及验证口径见 [M5–M8 验收](archive/ACCEPTANCE_2026-12-19.md#m5-m8-沙箱与修复工具2026-11-21)。

需要用工作台验证 StellarWeaver 自身时，可从仓库根目录构建专用镜像。镜像包含锁定的项目依赖、pytest、pytest-asyncio 和 Ruff。执行时从任务快照读取源码，pytest 只显式加载镜像中安装的异步插件，容器保持断网。

```powershell
docker build --target verification -t stellarweaver-verification:m6-local -f deploy/Dockerfile .
$env:SW_RUNNER_IMAGE = docker image inspect --format '{{.Id}}' stellarweaver-verification:m6-local
$env:SW_WEB_DEVELOPMENT_TOOLS = '1'
```

把 `SW_RUNNER_IMAGE` 的固定 ID 与开发工具开关存入 `.stellarweaver/workbench.compose.env`，按下文更新当前 Compose 项目。其他仓库需要的依赖由其自己的验证镜像提供。

## Web 工作台

1. 打开 `http://127.0.0.1:8787/`，用账号名和密码注册或登录，用户名显示在侧栏底部。升级已有单人部署时，首个注册账号继承原登记项目的历史。后续账号拥有各自的工作区与会话。
2. 点击「新建工作区」，从已配置的项目根目录选择 Git 项目。工作区标题可以折叠，组内 `＋` 从该项目发起新任务。点击 `＋` 左侧的编辑图标可修改工作区别名，留空可恢复原名称。点击会话标题切换，输入框底部单独一行显示当前项目路径。已结束的会话可以归档和恢复。
3. 侧栏顶部的「新任务」开启普通对话。这类会话排在项目组下方，使用独立的聊天上下文。可写项目的新任务默认用 `auto`，输入框下方也可选择「只读」或「修改」。打开已有运行时，输入框以该运行的模式作为续问初值。
4. 通过会话右侧的 `⋯` 可归档或删除自己的会话。「已归档」分组支持恢复和删除。删除会清理会话及专属状态目录。待执行、正在运行或依赖该会话的复验与分支首轮结束后即可删除。
5. `auto` 放行工作区内的普通编辑和已登记的隔离验证，暂存补丁及需要单次确认的操作仍显示审批卡。「修改」继续逐项审批编辑与验证。完成后的工具调用折叠到「执行过程」，右侧「运行详情」提供日志和测试证据。悬停或点击输入框底部的上下文圆环，可查看最近一次模型请求的输入量与配置窗口，新运行的默认分母为 200,000 tokens，历史运行使用当时记录的窗口。有实际用量时采用返回值，其余情况展示估算。 [分流规则](SECURITY.md#运行模式与分流)
6. 在「查看改动」中展开文件，可选择「反馈此文件」或「反馈此改动块」。从线程最新完成的修复发送反馈时，原线程会新开一轮修订，编辑沿用当前运行模式的授权规则。
7. 选择改动块后可下载 Diff，或点击「在独立工作区应用所选并验证」。复验完成后点「预检并交接到 IDE」，再点「预检目标分支」。目标是当前项目目录里已检出的分支和提交，预检展示补丁基线、涉及文件和冲突。只有全部改动已复验、基线一致、目标能应用补丁且涉及文件没有本地改动时，才显示「下载已复验补丁」。切换目标分支或继续编辑后应重新预检，最后在 IDE 核对并应用。
8. 如果上轮中断，核对面板列出的未确认操作后再继续。之前的审批仅作用于原操作。切换到有快照的已完成项目轮次后，点击「从此轮分叉」，填写新任务。新线程从该轮结束时的文件快照创建独立工作区，并开启新对话。首轮结束后，删除原线程不会影响分支工作区。

Enter 提交，Shift+Enter 换行。任务运行期间，发送按钮会变成「立即补充」。

普通任务完成后，Web 会把本轮任务说明提炼为约十个中文字的标题，保存到线程并更新侧栏和页头。简单的继续指令沿用已有标题。旧线程没有保存标题时仍显示首轮任务说明。标题生成在本地完成，无需额外模型请求。

### 运行中补充与排队追问

| 目的 | 操作 | 何时处理 |
|---|---|---|
| 纠正本轮计划，例如“保留现有表结构” | **立即补充**，Enter | 保留本轮工作区、历史、用量和权限。当前模型响应或已启动的工具收尾后，主 Agent 将按顺序收到待处理的补充。 |
| 安排下一项工作，例如“完成后写测试” | **排队追问**，Ctrl+Enter | 仅在独立 Worker 模式提供。当前轮正常完成后，在同一会话按顺序逐条创建新运行，沿用项目、模式和技能版本，使用「续接历史」。 |
| 停止本轮 | **取消运行** | 取消优先。未投递的补充会标记为未投递，剩余追问暂停。 |

- 「立即补充」会使旧计划的待审批请求失效。批准过但还没有记录执行意图的工具也要复查。已经启动的操作可能完成，补充或撤回不会回滚改动或恢复旧审批。要求立即停机时使用取消键。
- 输入框上方可查看、编辑和撤回待处理消息，刷新后仍可查看。每条最多 8,000 字，本轮关联的消息上限为 64 条，包含撤回记录和从上一轮继承的追问。提交时若本轮恰好结束，页面保留草稿，请确认目标后再发送。
- 「已加入本轮」表示消息已持久化并加入上下文。「已随模型请求发送」对应主模型请求开始事件，不能证明模型遵循了要求。可在运行日志、收据和导出记录里核对。
- 失败、中断、额度不足、验证失败或无法确认操作结果时，追问会暂停。检查工作区后，可用「取回草稿」手动重新提交。未消费的补充不会自动投递到其他轮次。
- 只读项目仍按原模式执行。消息不能修改模型、工作区或授权。补丁复验、撤销、只读观察者、CLI 和评测 Agent 不提供此入口。历史分叉继续只恢复选定轮次的文件快照，新线程不会接收旧队列。

### 实时改动与取消

在运行中的项目任务里点击「改动」查看最近一次采样。绿色和红色数字分别是已统计的新增、删除行数。空文件计为零，二进制或非 UTF-8 内容、超出读取上限、非普通文件、读取失败和已消失的文件显示各自的状态。无法可靠计数时只合计其余文件，全部无法计数时显示「行数未知」。

「差异已截断」表示预览受限，已完整计数的行数仍然有效。「行数统计不完整」表示合计未覆盖所有文件。Git 扫描整体失败时，页面会标注上次可用的结果，下一次成功采样后刷新。实时预览只在相关工具完成后更新。最终交付范围以任务结束后的报告为准。

如果任务在验证完成、结果落库前被取消，历史检查仍可查看。取消会解除验证凭据与快照的绑定，已通过的验证标为过期，等待本轮的追问暂停。

### 历史模型与切换

每轮回复旁显示当时记录的模型 ID 和思考档位。输入框下方的选择器决定下一轮使用哪个模型。续接参考线程最新一轮，分叉单独参考所选轮次，文件与改动块反馈和主输入框共用选择。切换模型时保留双方都支持的档位，否则使用新模型的默认档位。

若模型已移除、厂商未配置或在线历史轮次缺少模型记录，请手动选择可用模型。即使只剩一个选项也需选择。原档位失效时请重新选档。提交返回 422 时页面会尝试更新模型目录，保留输入且不会自动重发。所有模型均不可用时，请先检查服务配置。目录可用性反映本地配置，无法保证上游账号权限或实时服务状态。

已入队的原模型任务若在执行前失效，Worker 将报告具体原因并暂停等待该轮的追问。请核对历史内容后再决定是否改用其他厂商，原始运行收据与快照不会被替换。

### 技能与网页搜索

按模型和密钥配置，普通对话和项目任务可使用 `ds_search`、`google_search` 或 `tav_search`。公开查询按 L0 自动执行。疑似项目相对路径（如 `src/example.py`）需要逐次确认，审批卡显示搜索服务和查询原文。命中凭据或本地绝对路径保护规则的查询会被拦截。Web 对关联成员的搜索模型请求按周额度记账，CLI 按配置的运行预算记录调用。 [工具安全](SECURITY.md#l0-l3-风险分级) · [DeepSeek 搜索说明](https://api-docs.deepseek.com/guides/search/)

点击侧栏「Skills 库」，在与会话同级的页面搜索、查看和刷新本机技能。输入框的技能菜单也可进入该页，点「返回会话」可继续编辑原来的草稿。项目任务和普通对话的模型收到可用目录，可自主调用 `load_skill` 读取 `SKILL.md`。执行过程会显示名称与来源，技能中的操作仍遵循当前权限。

输入框底部的上下文圆环与运行模式之间有一个「＋」按钮。悬停或点击会展开「技能」，可以搜索并为当前会话选择最多三个技能版本，也可在同一面板移除。发送时加载所选正文，后续追问沿用选择。技能更新后需要重新选择新版本。项目技能默认关闭，登录用户可在对应项目的 Skills 库信任 `.stellarweaver/skills`，授权按成员和工作区保存。

本机 Compose 通过 `SW_WORKBENCH_AGENT_SKILLS_ROOT` 和 `SW_WORKBENCH_CODEX_SKILLS_ROOT` 指定共享目录，API 与 worker 均以只读方式挂载。共享目录按 Agents、Agents 下的 `skills-codex`、Codex 的顺序查找同名技能。已授权的项目目录也可提供项目技能。存在可用条目时，工作台向模型注册 `load_skill`。

### 上下文、续接与额度

追问默认带上最近最多八轮已完成的普通问答，以及文件哈希、验证结果和技能版本。文件或验证快照发生变化时，相关结果作为历史证据。输入框的「仅本轮忽略」让当前请求从新提示开始。「从本轮清空」还会给后续追问划定持久边界，边界之前的问答和证据仍可在历史中查看。两种方式都沿用项目线程的 worktree。

| 限制 | 实际作用 |
| --- | --- |
| 单次模型请求窗口 | 默认 200,000 token。DeepSeek Thinking 预留 16,384 输出和 2,048 安全余量，可用输入为 181,568。超窗时尝试归纳较早的完整工具回合，仍放不下必需内容时显示 `CONTEXT_WINDOW_EXCEEDED`。 |
| 账户周额度 | 关联账户默认每 UTC 周 100,000,000 token。每次 DeepSeek 请求先预留，完成后按输入和输出结算。周一 00:00 UTC 即北京时间周一 08:00 重置，超额可显示 `WEEKLY_MODEL_QUOTA`。 |
| 单次操作超时 | 模型请求、命令和审批按各自的超时或有效期处理。Web 运行内累计 token、模型及工具调用次数和整轮时长无额外上限。 |

管理员可在「审计与用量」查看北京时间今日用量、自己的 UTC 周额度及审计。面板每 30 秒刷新，今日统计在北京时间零点切换。独立 CLI 评测和 DeepSeek 账户额度由各自的配置管理。 [数据库计量](DATABASE.md#审计与用量)

### 运行记录与撤销

「运行详情 → 日志」显示 worker 实际使用的模型、策略、Harness 设置、验证配置及其指纹。收尾后显示运行状态、停止原因、重试和压缩次数，以及分为实报、估算和未知的用量。脱敏 JSON 和离线回放 HTML 包含同一份收据，旧运行仍可查看原有事件。日志中有留存输出的工具和复验命令可分页回查标准输出及标准错误，界面会标出部分留存。支持归档工具的 Web 修复任务也可使用 `read_archived_output` 回查本轮操作的留存输出。

「运行详情 → 验证」显示检查覆盖以及候选通过、失败、未运行、过期或无法确认。可从该页发起完整候选复验。对准备用 IDE 应用的补丁，使用工作台的预检和下载，并可同时导出运行 JSON 留存证据。工作台已移除 CLI 记录预览入口。CLI 的 `stellarweaver export SESSION_ID --format jsonl --output session.jsonl` 仍可独立使用。

隔离项目线程的最新运行可在「改动」中确认「撤销最近一次文件修改」。撤销仅处理已登记的单文件创建或编辑，先核对最后一次写入的哈希和文件权限，再恢复旧字节或删除本轮创建的文件。操作会在同一线程生成新运行和交付报告，先前的检查结果仍对应各自的历史快照。

### 个人设置

在启用队列与账户的工作台中，具有写权限的用户可以从左下角进入「设置」，也可打开 `/?view=settings`。设置顶部的范围选择器可以切换到当前账户有权访问的项目。项目只保存与个人配置不同的字段，点击「恢复继承」即可移除项目覆盖。模型密钥、普通对话技能和界面偏好由账户共用。保存后界面偏好立即更新，执行参数从下一次手动提交开始生效。已入队、运行中及其自动排队追问沿用原任务快照。跨窗口保存冲突时请刷新后重新确认。退出登录前保存更改。

| 页面 | 用法 |
| --- | --- |
| 常规 | 选择新项目任务的默认模式、追问是否续接、完成后自动命名、滚动跟随、过程折叠与新会话聚焦。普通对话始终只读，清空历史需逐轮选择。 |
| 模型与密钥 | 选择新会话默认模型和各模型的默认思考档位。历史任务继续使用原模型和档位，失效时需明确重选。DeepSeek 和 Gemini 支持设置个人密钥。 |
| Agent 能力 | 「沿用部署」读取服务环境。「常规」减少子 Agent 探索和 LSP 诊断。「增强」启用探索、诊断、任务证据与修复反馈。这两套模式基于代码默认值，均关闭补丁暂存。切换前可查看差异。编辑任一项后保存为自定义配置。 |
| 联网搜索 | 分别控制模型原生搜索与 Tavily 工具。可在此设置 Tavily 个人密钥。工具还需对应的模型能力或密钥。 |
| 工作区与 Git | 设置新会话的初始化来源、是否带入未跟踪文件以及修改完成后的交付方式。 |
| 上下文与预算 | 在部署窗口内缩小上下文，调整历史证据召回、截断、压缩和近期输出保护。可预设主动时间、输入与输出 Token 和美元软预算，查看本周额度和今日用量。 |
| 安全与权限 | 选择只读、审批修改或自动模式，控制同范围测试授权复用、Skills 自动发现及普通对话全局 Skills。可选择部署登记的验证命令，查看沙箱、镜像与最近一次实际工具清单。 |
| 配置诊断 | 按名称或环境变量搜索，对比内置值、部署值、保存值、最近一次 Agent 运行收据。只读和普通对话会关闭部分项目能力。破折号表示没有收据字段。 |
| 外观与通知 | 在个人默认中设置浅色、深色或跟随系统，选择紧凑、标准或宽松密度。浏览器允许通知后，当前打开的任务在页面处于后台时结束会发出提醒。 |
| 配置历史 | 账户保留最近 30 次变更，按当前范围筛选。可预览原有继承关系或当时生效值，载入草稿后保存并重新校验权限及版本。密钥只记录服务和操作，不能恢复旧值。 |
| 系统与部署 | 本机初始管理员可以查看服务心跳、端口、任务数、部署默认值差异和容量。预览并确认后可逐个删除归档会话。部署参数仅用于生成非敏感 Compose 配置片段，手动合并后需要重建服务。 |

个人设置保存在 PostgreSQL。界面不会回写部署文件，端口、挂载、镜像、修复授权和沙箱权限仍由部署控制。Compose 现在明确向 API 和 Worker 传入 Web 能力环境值，包括修复控制器、补丁暂存和任务证据。旧版预算提示没有接入。修改环境文件后需重建相应容器。升级前请检查过去未传入容器的开关。运行详情中的设置版本和配置指纹可以用于复核。

**启用个人密钥**。为 `.stellarweaver/workbench.compose.env` 设置唯一的 `SW_WORKBENCH_SETTINGS_KEY`，值为 32 个随机字节的标准 Base64 编码，单独安全备份。不要提交到仓库或写入共享的 CLI 环境文件。Compose 将它以 `SW_WEB_PREFERENCES_KEY` 传给 Web API 和 Worker。未配置时仍能使用部署凭据和非密钥偏好。在线部署仍需先配置默认供应商的 Worker 密钥。离线模式不发起外部检查。

点击「保存密钥」单独保存，之后界面只显示后四位。「测试连接」由 Worker 检查服务访问权限，不验证模型推理和具体工具调用。个人密钥优先，移除后新任务使用可用的部署密钥。替换、移除或丢失解密密钥会使依赖旧个人凭据的待执行任务失败，需要重新提交。已开始的请求无法通过删除密钥撤回。

### 切换项目和恢复设置

新建会话时在输入框切换项目会保留输入文字，清除手选模型、思考档位、临时模式和技能草稿，重新使用目标项目的预算、上下文和交付策略。再次切回不会恢复已放弃的临时选择。历史会话继续按来源轮次和绑定的工作区策略处理。

在「设置」选择具体项目，展开「查看配置来源与单项继承」可按项恢复个人默认。能力预设与自定义能力一起恢复。点「配置历史」可以选择两种预览。

- 「恢复原有继承关系」按历史记录中的项目指定字段和当前个人默认重新解析。适合保留项目例外、继续跟随个人设置的情况。
- 「恢复当时生效的配置」会固定当时可用的项目级选项，即使它们恰好等于当前个人默认。旧记录没有继承证据，只能预览历史值。账户级选项仍从个人设置管理。

预览后点击「载入草稿」，核对差异再保存。过期的模型和档位会在预览中标出并移除。历史不能恢复旧密钥和授权版本，直接编辑需要手动重新授权。当前部署不支持的验证命令、预算或权限可能阻止保存。另一个窗口刚刚更新设置时请刷新并重新预览。

### 工作区同步与写回

默认仍从 HEAD 新建隔离工作树，完成后保留在工作台。以下功能仅开放给本机初始管理员，其他账户沿用隔离流程。

1. 在「设置 → 工作区与 Git」顶部选中具体项目。选择「当前工作区」后，新会话第一次执行时读取本地已跟踪文件的当前内容和删除，按需包含未跟踪文件。不复制 Git 元数据、受保护文件及被忽略的未跟踪文件。未解决的合并冲突、链接、数量与大小超限会阻止初始化。普通续接沿用已有工作树，历史分叉使用原快照。
2. 选择「显示一键写回」，保存后提交修改任务。完成后在输入框上方打开文件清单，点击「一键写回」并确认。未通过完整验证时会明确提示。完整差异和下载补丁以 HEAD 为基准，可能包含本地带入的修改。清单逐项标出新增、修改和删除。同一会话存在未交付的前轮修改时，工作台提示累计范围，需要手动确认整批文件。
3. 选择「验证通过后自动写回」需确认。只有本轮正常完成、快照匹配且必需检查全部通过时自动排队。验证不完整，或写入前原项目可见文件清单与验证基线不同，均需手动审阅。存在目标冲突时须先解决冲突。自动写回会真实修改本地文件，建议先在单个测试项目使用。不会自动提交、推送或更新 Git 暂存区。
4. 写回最多处理 128 个文件。服务核对 HEAD、暂存记录与每个目标的旧内容。若同一文件已有暂存修改、内容冲突或后来出现同名文件，会停止整批操作。先在 IDE 检查冲突，保留自己的改动，再决定重新发起任务或重试。只接受当前会话最新轮次，不支持强制覆盖。写回已开始时请等它结束，再续接或删除会话。
5. 普通写回从上次完整交付后回查最多 64 个可能修改文件的轮次。只读查询、没有文件操作的拒绝和空追问不占用该额度。撤销、异常中断、证据缺失或跨轮摘要不连续时可能阻止写回，请核对并导出补丁。旧版本缺少动作清单的请求不能直接重放。只有明确的删除操作才允许删除文件，归档缺项不会触发删除。
6. 两种写入方式都拒绝受保护配置、被忽略的目标和不安全链接，包括新文件命中的子目录 Git 忽略规则。请自行维护 `.gitignore`、`.stellarweaverignore` 等项目规则。若写入期间出现冲突，服务会尝试恢复仍与此次写入匹配的文件。显示「写回中断」时，先核对原目录和恢复卷。

本地 Compose 通过 `COMPOSE_PROFILES=writeback` 与 `SW_WORKBENCH_WRITEBACK=1` 启用独立的 `writer` 服务。需要对同一套 Compose 配置运行 `up -d --build migrate api worker executor writer`。仅启用服务不会改变账户的默认隔离策略。禁用时先切回「仅展示修改」，等待在途写回结束，停止 writer 后关闭部署开关并重建 API 和 Worker。API、Worker 继续只读挂载项目目录。

预算为提醒值，输入框里可以单次调整或清空。费用依赖部署费率。上下文窗口须大于模型输出上限且不超过部署窗口。验证命令仅能从已登记的结构化参数中选择，新增命令需管理员更新 `SW_VERIFY_COMMANDS` 并同步部署。Worker 和 Executor 使用完整参数生成的命令标识，升级时必须一同重建，旧编号协议会被拒绝。历史默认模型或思考档位失效时，可以在设置中「清理失效选项」，重新选择后保存。自动发现与按需加载由同一开关控制，手工选择的技能仍按原权限加载。

### 从旧会话取回文件

项目改用直接编辑后，原有隔离会话仍保留独立工作树。若只想把已经生成的文件放回项目，无需让模型再次生成或合并。

1. 本机初始管理员启用写回服务后，打开自己的隔离会话，在输入区上方点「历史文件交付」。当前轮被阻止或没有快照时，系统向前寻找可用的已完成快照。请核对来源轮次、目标分支和文件差异。
2. 可单独下载文件，也可勾选最多 128 项，点「写入原项目」并确认。仅处理所选文件，结果显示在会话最新轮次。此操作不调用模型、不重跑验证，也不提交 Git。普通一键写回仍按整批处理。
3. 若提示提交、暂存区、同名文件或原文变化，请先在本地比对。缺少连续修改记录的文件不能直接写入。被忽略和受保护的路径不展示。交付部分文件后，若工作区与快照尚未一致，请继续逐项交付或从当前项目新建会话。
4. 后续要直接开发，点「新建直接编辑会话」并核对顶部标记。新会话保留输入草稿，不自动迁移原对话和隔离目录。

### 直接编辑原项目

默认继续使用独立工作树。仅在可信的本机开发环境按项目启用直接编辑。开始前请另外保存重要修改，避免 IDE、格式化器、其他会话或进程同时写同一目录。

1. 在上面的写回服务基础上，在本地 `.stellarweaver/workbench.compose.env` 加入 `SW_WORKBENCH_DIRECT_EDIT=1`，重建 API、Worker、Writer 并完成数据库迁移。确认「系统与部署」显示 Writer 和 Worker 在线。设置页面不能直接修改宿主机环境文件。
2. 初始管理员打开「设置 → 工作区与 Git」，在顶部选定具体项目，选择「直接编辑原项目」并保存确认。项目必须有已提交的 Git 分支，不能处于分离 HEAD、合并或变基中。普通对话、只读新会话和历史分叉不会得到直接写权限。
3. 新建自动或修改会话，确认顶部显示「直接编辑 · 立即写入原目录」。新会话首次提交时确认。同一直接编辑会话的自动模式追问无需逐轮确认原目录，修改模式保留提交确认和工具审批。运行中追加和自动排队追问沿用原策略，建议先在临时项目试用。已建立的隔离会话不迁移。直接会话关闭授权后不能改为隔离续接，请新建会话。
4. Agent 可修改已有的未暂存内容。获准的创建、编辑和多文件补丁立即落盘，测试仍在隔离副本执行。不会自动提交、暂存或推送。此模式不提供工作树实时差异、历史工作树快照、分叉、整轮补丁复验和一键撤销。请用 IDE 或 Git 核对实际差异。
5. 目标内容、暂存记录、分支或授权变化会阻止写入。遇到 `DIRECT_CONFLICT`、`DIRECT_RECHECK_REQUIRED`、超时或中断，先核对本地状态。取消、失败、停用直接编辑或删除会话均不会撤销此前已写入的改动。检查与落盘之间仍可能发生外部并发写入，跨文件操作也无法保证断电时的原子性。
6. 在设置顶部切到对应项目，点「撤销直接编辑授权」并确认。即使模型已下线或项目无法检出，也可以单独撤权。项目恢复隔离，重新授权不会使旧请求复活。已进入最终写入的操作可能先完成。
7. 只有尚未进入写入阶段的请求可以超时取消。若已经进入写入阶段，工作台等待回执，结果不明时要求人工复核，重启不会自动重做。`published.json` 记录该批目标已写入，`verified.json` 记录随后通过文件和 Git 状态检查。缺少标记不能证明没有写入。

自动和修改模式可在项目根目录查询 `git branch`、`git branch -a`、`git branch --show-current` 和 `git worktree list`。查询范围跟随会话，工作树列表隐藏本机路径。未登记的命令无法通过审批执行，首次遇到时模型可以改用文件工具或已登记的验证命令。同轮重复该命令或尝试第三种未登记命令会停止。界面会分别提示命令未配置、审批过期、审批失效或用户拒绝。Git 提交、分支合并请在本地完成。

**恢复副本**保存在 Writer 的 `/recovery/direct/<运行 UUID>/<操作 UUID>/`。用 `docker cp stellarweaver-writer-1:/recovery/direct/<运行 UUID> ./direct-recovery` 将该轮副本复制到安全目录。按清单时间从后往前核对 `manifest.json` 中各路径的写前、写后哈希。普通编辑的原文为 `<操作 UUID>.before`，多文件补丁按路径顺序从 1 编号为 `<操作 UUID>.<序号>.before`。新建文件没有原文。先保存当前内容，只在哈希匹配且确认没有后续改动时手动恢复，否则在 IDE 合并。恢复卷包含源码，需单独备份和管控访问。

### 写入诊断与编辑后检查

会话内的「查看诊断」显示当前操作的执行阶段、冲突原因、文件状态和可用的摘要。摘要反映处理冲突时的观察结果。文件内容可能在此后继续变化。已完成的其他操作保留原效果。「本次操作未写入」只针对对应操作。

- 对于文件或 Git 冲突，先检查 IDE、分支与暂存区，保留自己的变更。可复制路径和诊断信息。累计文件清单按交付动作统计，「查看项目差异」展示项目相对 HEAD 的差异，范围可能包含带入的本地改动。
- 对于写入结果未知或部分成功，先备份现有文件，避免重复执行。存在恢复清单时可复制导出命令，默认容器名为 `stellarweaver-writer-1`。请在安全目录执行，核对清单后再决定如何恢复。界面不会强制覆盖或自动恢复旧文件。

启用编辑后 LSP 诊断时，直接编辑由 Worker 收到成功回执后只读检查。单个文件最多 3 秒，单次操作最多检查 5 个文件，总预算 8 秒，反馈上限为每文件 8 条、每操作 20 条。诊断超时、版本变化、文件不支持或服务不可用时仍保留成功的写入回执。运行收据展示完成和跳过原因、耗时及新增错误、警告数量。无可靠写前基线的问题单独统计。设置中的「配置诊断」可对照最近运行。

### 系统状态与存储

本机初始管理员在「系统与部署」查看服务心跳、活动任务、审批及待核对历史记录。服务心跳有效期 45 秒，任务异常提示采用部署的任务心跳阈值。长时间没有事件仅作提醒，不会自动结束任务。部署端口来自 Compose，接口和数据库查询成功不能证明宿主机端口连通。

页面可见时每 10 秒刷新活动数据，约每分钟更新数据库容量，每 5 分钟扫描工作台文件。手动刷新不会重置正在编辑的端口。独立恢复卷由 Writer 汇总直接编辑与写回清单数、逻辑字节数和时间范围。数据可能滞后或因扫描限时不完整。工作台不会自动清理恢复副本。

### 实验记录

本机初始管理员可通过 `/?view=experiments` 打开全页「实验记录」。侧栏已移除此入口，原有发布数据仍保留。看板列表按时间从新到旧排列，打开时显示最新一条。报告记录了实验时间时优先使用该时间，其他报告显示文件更新时间。看板支持已发布的 Terminal-Bench 4.1、SWE-bench Lite、本地夹具和旧单题记录。可筛选题号和评分状态、查看逐题数据、对照可比试次并下载脱敏 JSON。`SW_WORKBENCH_EXPERIMENT_ROOT` 指向只读挂载目录，历史单题使用根目录 `report.json`，其他记录放在 `reports/*.json`。

在维护者终端使用已有 Harbor 作业目录生成 Terminal-Bench 看板文件。每次发布使用新文件名，报告保留锁定计划分母、官方 Verifier 结果、Critic 状态和逐字段用量来源。

```powershell
$job = 'D:/path/to/harbor-job'
$publishedReport = 'D:/path/to/experiment-root/reports/tb41-run.json'
uv run --locked --offline --extra web python -m stellarweaver.web.terminal_experiments $job $publishedReport
```

[工作台验收](archive/ACCEPTANCE_2026-12-19.md#web-工作台五项改进2026-12-02)

## 本机 Compose

### 已部署实例

在 StellarWeaver 仓库根目录用现有 `.env`、`.stellarweaver/workbench.compose.env` 和成员配置启动。`migrate` 服务先更新数据库，随后服务健康检查通过。

```powershell
$dc = @('--env-file', '.env', '--env-file', '.stellarweaver/workbench.compose.env',
  '-p', 'stellarweaver', '-f', 'deploy/compose.yaml', '-f', 'deploy/compose.workbench.yaml',
  '-f', 'deploy/compose.g5.yaml', '-f', 'deploy/compose.g5-local.yaml')
docker compose @dc up -d --wait
docker compose @dc ps -a
Invoke-RestMethod 'http://127.0.0.1:8787/healthz'
```

更新源码后在 `up` 命令中加入 `--build`。用 `docker compose @dc logs --tail 80 api worker executor migrate` 检查启动、模型连接或验证服务状态。用 `docker compose @dc stop` 停止服务并保留数据卷。数据库端口、迁移、备份和恢复见[数据库文档](DATABASE.md)。

构建已知 Git 修订的工作台镜像时，可在构建前设置 `SW_WEB_BUILD_REVISION`。运行收据将记录这个修订和按实际配置计算的指纹。

### 新机器首次配置

Docker Desktop 使用 Linux 容器。先拉取验证镜像 `docker pull python:3.12-slim-bookworm`。准备一个带有已提交 HEAD 的 Git 项目，并在 StellarWeaver 根目录创建 `.env` 和 `.stellarweaver/workbench.compose.env`。已有数据卷的部署沿用其数据库密码、卷名及工作区配置。

| 配置项 | 本机工作台填写方法 |
| --- | --- |
| `SW_PG_ADMIN_PASSWORD`、`SW_PG_APP_PASSWORD` | 为首次创建的数据库分别设置密码。管理员供迁移，应用角色供日常运行。 |
| `SW_WORKBENCH_WORKSPACE`、`SW_WORKBENCH_PROJECTS_ROOT` | 初始 Git 项目的绝对路径，以及允许用户浏览选择的上级项目目录。用正斜杠表示 Windows 路径，例如 `D:/Projects/Example` 与 `D:/Projects`。 |
| `SW_WORKBENCH_PROVIDER`、`SW_WORKBENCH_REPAIR` | `fake` 仅允许离线模型，即使环境里已有在线密钥也会拒绝切换。`deepseek` 或 `gemini` 决定默认在线模型。修复开关设为 `1` 时，可写项目提供 `auto` 和「修改」。 |
| `SW_WEB_DEEPSEEK_THINKING`、`SW_WEB_DEEPSEEK_REASONING_EFFORT`、`SW_WEB_GEMINI_REASONING_EFFORT` | 分别设置 DeepSeek（默认 `enabled`/`high`）与 Gemini（默认 `high`，Neon 可选 `low`/`medium`/`high`/`xhigh`，Helium 可选 `minimal`/`low`/`medium`/`high`/`xhigh`；若设为 `minimal`，Neon 自动回退 `low`）的默认思考档位；同时可在 Web 输入框底部按轮次实时切换模型与思考档位。 |
| `GEMINI_API_KEY`、`SW_WEB_GEMINI_BASE_URL` | 在仓库根 `.env` 中填入 Google AI Studio 密钥 `GEMINI_API_KEY` 即可在 Web 工作台启用 **Gemini 4 Neon**（`gemini-4-neon`）与 **Gemini Helium**（`gemini-helium`）；默认走官方 OpenAI 兼容端点 `https://generativelanguage.googleapis.com/v1beta/openai/`，自动复用 `SW_WORKBENCH_HTTPS_PROXY` 代理，密钥仅传入 `worker` 容器（`api` 仅接收可用性布尔标记）。 |
| `SW_WEB_CONTEXT_WINDOW_TOKENS` | Web 新运行的上下文窗口，默认 `200000`。API 在提交时保存该值，已入队的运行按保存值执行。 |
| `SW_G5_LOCAL_OWNER_ID`、`SW_G5_MEMBERS_FILE` | 为初始本机管理员选一个固定 UUID。成员文件使用绝对路径，示例见下方。已有实例保留原 UUID。 |
| `SW_G5_EXECUTOR_TOKEN` | 生成一个至少 32 字符的随机执行服务凭据，供 worker 和执行器内部通信。浏览器使用账号密码。 |
| `SW_WORKBENCH_PORT`、`SW_PG_PORT` | 本机覆盖层默认分别为 `8787`、`55434`。配置中的显式端口优先生效。 |
| `SW_WORKBENCH_EXTERNAL_VOLUMES`、`SW_WORKBENCH_POSTGRES_VOLUME`、`SW_WORKBENCH_STATE_VOLUME` | 首次启动使用默认新卷。复用迁移自旧项目的卷时设置 `true` 和两个实际卷名。 |
| `SW_WORKBENCH_HTTPS_PROXY` | worker 需要通过宿主代理访问模型时设置，例如 `http://host.docker.internal:7890`。 |

### Harness 增强能力与开关速查

为兼顾**日常工作台开箱即用**与**基准评测严格可复现**，Web 与评测入口采用明确分层：
- **评测与共享 `HarnessConfig` 默认值**：共享类 [HarnessConfig](../src/stellarweaver/config.py) 默认保持保守关闭，确保 Terminal-Bench / SWE-bench 冻结基线不受影响；CLI 在显式选择或授信的 TOML 中配置 `[harness]` 与 `[context]`；SWE-bench 批量入口通过对应连字符参数启用。
- **Web 工作台默认内置能力**（单一事实源见 [settings.py](../src/stellarweaver/web/settings.py)）：
  - **全部 Web 模式默认开启（含纯对话）**：`smart_tool_truncation`、`calibrated_context_budget`、`sticky_context_checkpoint`、`protect_fresh_tool_output`（`fresh_tool_rounds=2`）、`stream_repetition_detection`、`max_length_continuations=3`、`repeated_failure_soft/hard=3/6`、`max_retries=4`、`pipeline_metrics`。
  - **项目任务模式默认开启（纯对话自动关闭以节省 Token）**：代码导航与并发（`issue_navigation`、`navigation_prefilter`、`import_aware_repomap`、`parallel_read_tools`、`task_plan_tool`、`subagent_exploration` 及其 `20/60/300s/3` 安全预算、确定性历史召回 `recall_evidence`）；在项目修改模式（`repair` / `auto`）进一步默认开启 `multi_edit_tools`、`multi_file_apply`、`post_edit_syntax_hook`、`post_edit_lsp_diagnostics`、`include_linter`、`scoped_test_grants`、`incremental_sandbox_snapshots`、`soft_test_failure_reminder`、`requirement_completion_gate`。
  - **仍默认关闭（按需显式启用）**：`SW_WEB_DEVELOPMENT_TOOLS`（安全约束：要求 `SW_RUNNER_IMAGE` 固定 `@sha256:` 摘要）、`SW_WEB_REPAIR_CONTROLLER=off`、`SW_WEB_PATCH_STAGING=0`、`SW_WEB_TASK_EVIDENCE=0`、`SW_WEB_BUDGET_GUIDANCE=0`（已被 P0 单任务软预算取代）。
  - **紧急降级**：上述默认内置能力均保留同名 `SW_WEB_*` 环境变量覆盖能力（例如设 `SW_WEB_POST_EDIT_LSP_DIAGNOSTICS=0` 可在不改代码的前提下临时关闭单项能力），Compose 文件不再冗余罗列几十行 `:-0` 透传。

| Web 环境变量 | Web 默认值 | CLI `[harness]` 字段 | 作用与依赖说明 |
| --- | --- | --- | --- |
| `SW_WEB_DEVELOPMENT_TOOLS` | `0`（显式） | `development_tools` | 开放隔离沙箱内的 `run_tests`（支持 `selector`/`keyword` 细粒度过滤）、`run_python_snippet`、`discover_tests`、`check_syntax`、`run_linter`（强制要求固定 `@sha256:` 摘要的验证镜像）。 |
| `SW_WEB_ISSUE_NAVIGATION` | `1`（项目内置） | `issue_navigation` | 启用题面信号提取与 `find_symbol`、`find_references`、`find_related_tests`（纯对话自动关闭）。 |
| `SW_WEB_REPAIR_CONTROLLER` | `off`（显式） | `repair_controller` | 设为 `feedback` 或 `enforce`；日常工作台已有交卷需求复核与任务验收，默认保持 `off`。 |
| `SW_WEB_PATCH_STAGING` | `0`（显式） | `patch_staging` | 开放只读暂存多文件补丁工具 `stage_patch`；Web 工作台已有 worktree 与 `apply_patch` 逐块审阅，默认关闭。 |
| `SW_WEB_TASK_EVIDENCE` | `0`（显式） | `task_evidence` | 每轮尾部动态注入摘要块；与粘性压缩及证据优先摘要重叠，默认关闭。 |
| `SW_WEB_TASK_PLAN_TOOL` | `1`（项目内置） | `task_plan_tool` | 注册 L0 只读元工具 `update_plan`（1–12 步，最多 1 步 `in_progress`），实时向 Web 对话区和 CLI 终端推送 `plan.updated` 任务进度（纯对话自动关闭）。 |
| `SW_WEB_BUDGET_GUIDANCE` | `0`（显式） | `budget_guidance` | 依赖硬累计预算；当前 Web 已由 P0 软预算（SoftBudget）接管，默认关闭。 |
| `SW_WEB_PIPELINE_METRICS` | `1`（内置） | `pipeline_metrics` | 记录本地输入估算与服务端真实 token 的误差比，以及沙箱分段耗时。 |
| `SW_WEB_MULTI_EDIT_TOOLS` | `1`（修改内置） | `multi_edit_tools` | 扩展 `edit_file` 支持单文件一次最多 64 处非重叠精确替换，一次原子落盘。 |
| `SW_WEB_POST_EDIT_SYNTAX_HOOK` | `1`（修改内置） | `post_edit_syntax_hook` | 写入 `.py` 文件后执行内存 `ast.parse`，语法错误随当次工具结果返回并在压缩时保留。 |
| `SW_WEB_POST_EDIT_LSP_DIAGNOSTICS` | `1`（修改内置） | `post_edit_lsp_diagnostics` | 语法检查通过后调用 Python（`basedpyright`）或 TypeScript（`typescript-language-server`）stdio LSP 获取增量写后语义诊断，自动过滤旧报错、与落盘取消解耦、受 6s 共享预算约束并在缺服务时零阻塞降级。 |
| `SW_WEB_SMART_TOOL_TRUNCATION` | `1`（内置） | `smart_tool_truncation` | 上下文压缩时对超长工具输出按 35% 头 + 65% 尾保留，并为 `stdout`/`stderr` 双流分配配额。 |
| `SW_WEB_NAVIGATION_PREFILTER` | `1`（项目内置） | `navigation_prefilter` | 超过 100 个 `.py` 文件时先按符号名全仓库预筛并缓存源文件元数据，再做 AST 解析。 |
| `SW_WEB_MULTI_FILE_APPLY` | `1`（修改内置） | `multi_file_apply` | 开放跨文件事务写回工具 `apply_patch`（最多 12 文件，支持修改/新建/删除、I/O 补偿回滚与成组撤销）。 |
| `SW_WEB_PARALLEL_READ_TOOLS` | `1`（项目内置） | `parallel_read_tools` | 对连续的内置只读工具启用最多 4 路并发执行，同时保持 Journal 事件顺序与串行完全一致。 |
| `SW_WEB_SCOPED_TEST_GRANTS` | `1`（修改内置） | `scoped_test_grants` | 沙箱测试授予会话权限后，同工作区、沙箱边界与框架内可切换目标路径复用授权，减少重复审批弹窗。 |
| `SW_WEB_INCREMENTAL_SANDBOX_SNAPSHOTS` | `1`（修改内置） | `incremental_sandbox_snapshots` | Worker→Broker 之间复用内容寻址基线缓存，仅上传变更文件与删除清单，摘要不符自动回退全量。 |
| `SW_WEB_IMPORT_AWARE_REPOMAP` | `1`（项目内置） | `import_aware_repomap` | RepoMap 对当前相关文件的直接导入方与被导入方加权，提高邻居模块进入预算窗口的召回。 |
| `SW_WEB_SUBAGENT_EXPLORATION` | `1`（项目内置） | `subagent_exploration` | 开放只读探索委派工具 `delegate_exploration`（默认预算 `20 / 60 / 300s / stall=3`；纯对话自动关闭）。 |
| `SW_WEB_CALIBRATED_CONTEXT_BUDGET` | `1`（内置） | `calibrated_context_budget` | 按最近 6 个服务端真实 `prompt_tokens` 样本动态校准本地估算系数，避免 200k 窗口过早压缩。 |
| `SW_WEB_STICKY_CONTEXT_CHECKPOINT` | `1`（内置） | `sticky_context_checkpoint` | 压缩后固定历史前缀检查点；Web 项目模式同时将 `RepoMap` 固定在前缀指令区跨回合复用，消除每轮尾部 `cache.prefix_diverged` 并进一步提升前缀缓存命中率。 |
| `SW_WEB_PROTECT_FRESH_TOOL_OUTPUT` | `1`（内置） | `protect_fresh_tool_output` | 压缩时逐字节保留最近 `SW_WEB_FRESH_TOOL_ROUNDS`（默认 `2`）轮完整工具输出。 |
| `SW_WEB_INCLUDE_LINTER` | `1`（修改内置） | `include_linter` | 默认 `1`；设为 `0` 时跳过注册 `run_linter`（保留 `1` 时缺 `ruff` 也会优雅降级）。 |
| `SW_WEB_SOFT_TEST_FAILURE_REMINDER` | `1`（修改内置） | `soft_test_failure_reminder` | 当存在尚未复测通过的失败测试且模型试图结束时，最多注入 1 次轻量软提醒（`convergence.reminder`）。 |
| `SW_WEB_REQUIREMENT_COMPLETION_GATE` | `1`（修改内置） | `requirement_completion_gate` | 交卷前基于公开题面与运行中补充确定性提取需求清单（自动忽略状态回显句，支持断网沙箱内含真实 `import` + 非常量 `assert` 的 `run_python_snippet` 作为有效通用验证，并在检测到 `Ran 0 tests` 时引导改用断言核验而非重复跑空 `unittest`）；仅在发现缺口时一次性注入结构化复核提醒，零缺口不增加模型调用。 |
| `SW_WEB_MAX_LENGTH_CONTINUATIONS` | `3`（内置） | `max_length_continuations` | 触发 `length`/`max_tokens` 截断时的安全续写上限（Web 默认 `3`；丢弃不完整工具调用并防止空助手消息）。 |
| `SW_WEB_STREAM_REPETITION_DETECTION` | `1`（内置） | `stream_repetition_detection` | 针对 `reasoning_content` 4096 字符滑动尾部启用 O(1) 流式复读检测，命中后触发可重试中断并退避重试。 |
| `SW_WEB_REPEATED_FAILURE_SOFT_THRESHOLD` / `HARD_THRESHOLD` | `3` / `6`（内置） | `repeated_failure_soft_threshold` / `hard_threshold` | 双级重复失败阈值（Web 默认 `3` 次软提醒换思路、`6` 次硬停；须满足 `hard >= soft`）。 |
| `SW_WEB_MAX_RETRIES` | `4`（内置） | `[retry].max_retries` | 模型瞬态断连/限流的最大重试次数（Web 默认 `4`，合法范围 `0–8`）。 |

本机 `.stellarweaver/workbench.members.json` 的最小示例。`id` 与 `SW_G5_LOCAL_OWNER_ID` 相同，初始租户使用源码定义的本机租户 UUID。准备好文件后按上面的 `$dc` 命令执行 `up -d --build --wait`。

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

### 项目验证命令

服务器通过 `SW_VERIFY_COMMANDS` 配置 argv 列表，默认 `[["python","-m","unittest","-q"]]`。例如可在 `.stellarweaver/workbench.compose.env` 中配置下面两项。

```dotenv
SW_RUNNER_IMAGE=python:3.12-slim-bookworm
SW_VERIFY_COMMANDS='[["python","-m","unittest","-q"],["python","scripts/check_build.py"]]'
```

脚本路径以隔离任务根目录为准。使用 pytest、Node 或系统编译器时，选择已装好相应依赖的可信 Linux 镜像。镜像需包含 Python 3.12+，且不声明 `VOLUME`。Agent 单次运行检查需审批，补丁复验按配置顺序运行全部检查。之后修改文件会让旧验证证据失效。

### 团队身份配置

团队 OIDC 使用 `compose.yaml`、`compose.workbench.yaml` 与 `compose.g5.yaml`。本机账号入口由额外的 `compose.g5-local.yaml` 配置。这两种运行方式共享同一应用代码。

OIDC 客户端需支持授权码、PKCE S256、`client_secret_basic` 和 RS256 ID token。设置 `SW_G5_OIDC_ISSUER`、`SW_G5_OIDC_ORIGIN`、`SW_G5_OIDC_CLIENT_ID` 和 `SW_G5_OIDC_CLIENT_SECRET`，回调为 `<origin>/api/v1/auth/callback`。以 HTTPS 运行时使用实际入口，回环 HTTP 测试可启用 `SW_G5_OIDC_LOOPBACK_HTTP=1`。成员文件按固定 `id`、`tenant`、签发的 `subject` 和 `workspace_indexes` 分配项目。标准 Compose 注册一个静态项目，索引为 `0`。

| 角色 | 范围 |
| --- | --- |
| `member` | 访问获授权项目中自己的线程，提交、继续、审批与取消自己的任务。 |
| `admin` | 查看获授权项目的线程、审计和用量，管理该项目的审批及取消，继续自己拥有的线程。 |
| `viewer` | 读取获授权项目的运行、报告和补丁。 |

成员默认最多 3 个活跃运行、每个成员同时领取一个任务、每分钟最多创建 20 个新运行。`active_limit`、`weekly_tokens` 可按成员设置。`SW_G5_EXECUTOR_SLOTS` 控制执行容量。管理面板展示 UTC 周配额和项目审计，历史明细仍按 UTC 日聚合。变更成员配置时先排空任务，再重启 API 与 worker。团队 OIDC 验证范围见[实施与验收记录](ACCEPTANCE.md#当前实现进度核对)。
