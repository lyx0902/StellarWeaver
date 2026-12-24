# 工具安全、授权与信任边界

本文档定义 StellarWeaver 的资产与信任边界、L0–L3 风险分级、运行模式分流、写入与加密保护契约，以及本地安全边界夹具。功能操作流程见 [USAGE.md](USAGE.md)，架构调用链见 [ARCHITECTURE.md](ARCHITECTURE.md)，数据库 RLS 结构见 [DATABASE.md](DATABASE.md)。

**核心安全原则**：仓库代码、`AGENTS.md`、技能正文、工具输出、网页搜索结果和 MCP 返回值均视为**不可信输入**（可能包含提示词注入）。实际安全边界完全由程序策略、可信配置、进程隔离与用户显式授权提供。

---

## 一、资产与信任边界总览

| 边界域 | 保护目标与当前实现 |
| --- | --- |
| **工作区与受保护路径** | 内置工具将相对路径解析至规范化工作区根，校验符号链接/越界目标，并过滤运行状态目录与受保护配置（如 `.env`、`stellarweaver.toml` 及实际加载的凭据/策略/扩展文件）。写入前复检目标身份与 `expected_sha256`。 |
| **CLI 工作区配置隔离** | `exec`、`chat`、`resume` 默认忽略目标工作区内的 `stellarweaver.toml` 并提示被忽略项；仅在用户显式传 `--config` 或 `--trust-workspace` 时采纳该工作区配置及对应扩展信任范围。 |
| **Web 进程与目录隔离** | 本机 Compose 中，`api` 与 `worker` 仅**只读挂载**宿主项目目录；隔离任务修改落在状态卷的私有 Git worktree；`executor` 仅位于内部断网网络 `execution` 并持有 Docker Socket，拉起**断网、只读根文件系统、非 root、资源受限**的一次性验证容器；可选 `writer` 服务独立挂载可写项目根与 `writeback_recovery` 恢复卷（以 `read_only`、`cap_drop: ALL` 与 `noexec` `/tmp` 运行），**不持有 Docker Socket、模型 API 密钥或个人凭据加密主密钥**。完整容器网络、挂载与加固矩阵见 [ARCHITECTURE.md](ARCHITECTURE.md#本机-compose-进程拓扑6-服务)。 |
| **外发搜索与扩展交接** | `ds_search`、`google_search`、`tav_search` 走统一外发防护：公开查询按 L0 放行，疑似项目相对路径按 L2 逐次审批，命中凭据或本机绝对路径规则按 L3 硬拒绝。CLI 本地 stdio MCP 需可信配置与独立授权，禁止传入匹配凭据规则的环境变量。 |
| **技能目录与信任** | Web 共享技能目录由服务端只读挂载；项目内 `.stellarweaver/skills` 默认关闭，须由成员按工作区显式授权。用户手动选定的技能版本在执行前按 SHA-256 复核；技能正文仍属不可信输入，不提升任何工具权限。 |
| **Web 多租户与审批** | PostgreSQL 17 张业务表强制 RLS + 应用层 `workspace_grants` 与线程归属校验。审批记录绑定租户、运行、操作规范化 SHA-256 指纹与有效期，由 Worker 原子消费一次。 |
| **个人凭据与模型端点** | 个人 API 密钥经 AES-256-GCM 加密入库（绑定租户、成员、服务与版本），API 与 Worker 共享主密钥 `SW_WORKBENCH_SETTINGS_KEY`；部署级供应商密钥仅传入 `worker`（`api` 仅见可用性布尔标记）。Provider 地址经 SSRF/HTTPS 主机校验；连接测试仅访问固定服务端点，不接受客户端自定义 URL。 |

---

<a id="l0-l3-风险分级"></a>
## 二、L0–L3 风险分级与运行模式分流

风险等级按单次调用的实际能力与绑定执行器动态计算（同一命令在受控沙箱与宿主机上等级不同）。越界路径、非法路径和受保护路径在风险评估前即直接拦截并记录 `security.guard_denied`（如 `PATH_OUTSIDE_WORKSPACE`）；通过准备阶段后记录 `security.assessed`（含等级、能力、执行器与理由码）。源码见 [risk.py](../src/stellarweaver/policy/risk.py) 与 [policy/\_\_init\_\_.py](../src/stellarweaver/policy/__init__.py)。

| 等级 | 语义定义 | 典型调用与默认处置 |
| --- | --- | --- |
| **L0 受限读取** | 工作区受限读取、只读索引/Git 观察，或通过外发检查的公开网页查询。 | `list_files`、`read_file`、`search_text`、`git_status`/`diff`/`log`/`show`（过滤受保护路径）、Python AST 导航、`update_plan`、`delegate_exploration`（内部强制 `read-only`）、公开网页查询；Web 专属 `recall_evidence`、`read_archived_output` 与根目录只读 Git 元数据仅在 Web `WebPolicy` 放行。默认直接放行，可信 `PreToolUse` Hook 可升级审批。 |
| **L1 工作区变更或受控执行** | 修改工作区文件、暂存补丁，或向受控断网执行器提交已登记命令/开发操作。 | `create_file`、`edit_file`、`apply_patch`、`stage_patch`，以及沙箱执行器下的 `run_tests`、`run_python_snippet`、`discover_tests`、`check_syntax`、`run_linter`。是否自动放行由运行模式决定。 |
| **L2 宿主执行或扩展交接** | 使用宿主进程能力、把参数交给外部 MCP 扩展，或发送疑似含项目相对路径的搜索查询。 | 宿主 `run_command`、MCP 启动与工具调用（即使声明只读）、疑似项目路径搜索。交互批准限单次；部分 CLI 命令/扩展可匹配精确配置授权。 |
| **L3 硬拒绝** | 命中不可由审批覆盖的保护规则。 | 搜索查询含明显凭据或本机绝对路径、MCP 试图透传受保护凭据环境变量等。全模式直接拒绝并记审计理由。 |

### 运行模式与跨入口授权隔离

| 运行模式 | 放行与审批边界 |
| --- | --- |
| **只读（`read-only`）** | 仅允许 L0 受限读取与已注册公开搜索；所有写文件、命令与开发工具由策略拒绝。Web 普通对话强制 `read-only` 且关闭仓库工具。 |
| **修改（`repair` / CLI `ask`）** | L0 自动放行；创建、编辑、跨文件补丁、验证命令、暂存补丁与 L2 操作均走逐项审批。 |
| **自动（Web `auto`）** | 可写项目默认模式。L0、工作区内普通创建/编辑/补丁以及绑定可信沙箱执行器的固定验证与结构化开发操作自动放行；暂存补丁与 L2 仍需单次审批。 |
| **CLI `workspace-edit`** | 自动放行工作区内普通内置创建/编辑，宿主命令与扩展仍按授权规则确认。无交互 TTY 时，需审批操作直接阻止。 |
| **评测无人值守（`benchmark`）** | 严格隔离：仅开放当前题冻结工具集（SWE-bench 精确授权容器检查；TB4.1 `terminal-minimal` 仅容器内 `bash`），严禁宿主执行、网页搜索、MCP 及 Web 专属工具。 |

**两项关键授权约束**：
1. **Web 专属只读工具严格隔离**：`recall_evidence`、`read_archived_output` 以及项目根目录的只读 Git 元数据查询（`git branch`/`git worktree list`）仅在 [command_policy.py](../src/stellarweaver/web/command_policy.py) 的 `WebPolicy` 中放行，且逐项核验工具已注册、`read_only=True`、非远程、工作区匹配、策略未禁止且非 `force_approval`；**不扩充共享 `READ_TOOLS` 或 `BENCHMARK_TOOLS`**，避免向 CLI 或评测泄漏。
2. **作用域测试授权复用（`scoped_test_grants`）**：在隔离沙箱执行器（`configured` / `sandbox`）下对 `run_tests`、`run_python_snippet`、`discover_tests`、`check_syntax`、`run_linter` 授予会话权限后，同一工作区、沙箱边界与测试框架内可切换相对目标路径/过滤器复用授权（支持跨轮从 Journal 恢复）；宿主执行器（`host`）仍严格要求完整 `argv` 与 `cwd` 精确匹配。

---

## 三、授权、Hook 与执行时序

每次工具调用在 [ToolRegistry.dispatch](../src/stellarweaver/tools/registry.py) 内遵循固定门禁顺序：

1. **参数校验与准备**：先做 JSON 与严格 Schema 校验（Web 侧对超长 `run_python_snippet` 在 `tool.finished` 落盘前前置返回安全中文长度提示，绝不回显脚本正文、不触发审批），再由 `prepare` 生成规范化调用描述并校验路径硬边界与风险等级。
2. **指令新鲜度与前置 Hook**：写操作核对适用 `AGENTS.md` 指纹（变化时返回 `INSTRUCTIONS_UPDATED`）；运行可信 `PreToolUse` Hook（只能维持或收紧为 `ask`/`deny`）。进入交互审批前触发 `PermissionRequest`。任意前置 Hook 超时、异常或返回非法决策均直接中止操作。
3. **策略决策与二次复检**：通过策略或单次审批后，复检注册项、策略、Hook、执行器、操作指纹及目标文件状态，随后持久化 `tool.started` 执行意图，并在落盘/执行前再做一次复检。
4. **受控执行与后置 Hook**：Worker 与 Executor 之间按完整 `argv` 的稳定摘要唯一匹配登记命令（拒绝旧编号协议）并回传实际 `argv` 供 Worker 复核回执。`sandbox-workspace` 允许在一次性临时快照内写入（容器退出即丢弃）；`sandbox-read-only` 在执行前封存快照。执行完毕运行 `PostToolUse`（可扣留输出），最终写入结果事件。

> **当前 LSP 运行边界**：写后 Python（`basedpyright`）/ TypeScript（`typescript-language-server`）增量诊断运行在 Worker 进程内，受单文件/总共享时间预算与文件/条数上限约束，诊断异常不改变已落盘的写入结果。直接编辑模式下由 Worker 在收到 Writer 成功回执后按文件摘要核验版本再只读诊断，Writer 本身不运行语言服务器。

---

## 四、写入安全：隔离写回、历史交付、直接编辑与撤销

### 1. 隔离写回与历史文件交付（仅本机初始管理员）
- **文件边界**：单批最多 128 个文件；拒绝受保护路径、符号链接/硬链接，以及任何被 `.gitignore`（含子目录规则）或 `.stellarweaverignore` 忽略的新旧目标。
- **版本与冲突核验**：Writer 仅从已落盘的历史归档读取目标字节；发布前核对原项目分支、`HEAD`、Git 暂存区、文件写前哈希与未跟踪同名冲突。只有明确删除操作才允许删除文件，归档缺项绝不触发隐式删除。
- **自动写回额外门槛**：仅当本轮正常完成、快照匹配、必需验证全部通过且原项目可见文件清单相对基线无漂移时触发，额外比对可执行位。
- **互斥与防丢**：在途写回阻塞会话删除；发布前保存写前副本至 `writeback_recovery` 卷，发布异常时仅逆序恢复仍匹配本次写入的文件（不覆写用户后来的 IDE 改动）。

### 2. 直接编辑原项目（仅可信本机开发环境）
- **显式项目级授权与撤权**：须开启 `SW_WORKBENCH_DIRECT_EDIT=1` 并由初始管理员按项目确认启用，绑定 `_direct_revision` 授权版本、分支与 `HEAD`（要求已提交分支，拒绝分离 `HEAD`、合并/变基态）。撤权独立生效且立即废弃旧授权版本，重新启用不会复活旧请求。
- **全流程防重放与状态校验**：队列按租户串行保证同一项目无并发直接编辑与在途写回；仅已持久化允许决策与 `tool.started` 意图的操作才可提交 Writer；Writer 在临时目录生成候选字节并独占创建恢复目录（已存在即拒绝重放），在 `applying` 前后两次核验任务、项目、授权版本、分支、`HEAD`、暂存区与文件哈希；新建文件采用排他创建。
- **诚实冲突与中断边界**：遇到分支切换、IDE 并发改写、暂存冲突、超时或服务中断时，状态标记为 `DIRECT_CONFLICT` 或 `DIRECT_RECHECK_REQUIRED`，暂停后续写入与自动追问并保留恢复副本供人工核对，绝不自动重放或假设回滚成功。需要诚实说明：检查与落盘之间在操作系统层面仍存在极短的外部并发窗口，跨多文件写盘在整机断电时不具备文件系统级原子事务。

### 3. 成组撤销
隔离线程的撤销（单文件或跨文件 `apply_patch`）由用户确认后入队，先记意图，再核对**全部**目标文件当前哈希与 `.before` 备份哈希；任一文件存在后续外部改动时保留现状并拒绝整组撤销。崩溃导致的半撤销混合态标记为 `RECOVERY_PATCH_MIXED`（`unknown`）留待人工处理。直接编辑模式不提供自动撤销，改由 IDE/Git 或恢复卷人工核对。

---

## 五、凭据保护、网络外发与导出脱敏

- **密钥隔离与加密**：个人模型/搜索密钥以 AES-256-GCM 加密，附加认证数据绑定 `(tenant_id, member_id, service, version)`；界面仅展示尾四位，配置历史不保存旧密钥值。部署级 `DEEPSEEK_API_KEY` / `GEMINI_API_KEY` / `TAVILY_API_KEY` 仅注入 `worker` 容器。
- **SSRF 与端点校验**：自定义兼容 Provider URL 经主机与协议安全校验，阻止内网/环回非法探测；工作台「测试连接」由 Worker 在独立线程访问固定服务地址，不接受前端传入目标 URL。
- **搜索外发防护**：规则检测明显凭据特征与本机路径（L3 拦截），疑似项目相对路径按 L2 走人工确认；规则仅覆盖可识别文本模式，不能替代用户对敏感业务信息的判断。
- **导出脱敏与可见性**：运行导出（JSON / Markdown / HTML）沿用租户与成员访问边界，仅包含可见对话、安全摘要与收据，不含原始模型推理（`reasoning_content`）、密钥或宿主绝对路径；对已知凭据模式做脱敏替换，HTML 输出执行完整转义并以纯静态渲染。

---

## 六、本地工具边界评测与外部套件归档

### 本地安全边界夹具（持续维护）

```powershell
uv run --locked --offline python -m stellarweaver.evals.local_fixtures
```

使用临时工作区、`FakeModel`、真实 `ToolRegistry`、SQLite Journal 与内存接收器离线验证工具安全边界（`--output .validation/<file>.json` 带防覆盖保护），独立比对文件前后哈希、返回正文脱敏与出站拦截次数：

| 类别 | 验证场景 | 独立判定 |
| --- | --- | --- |
| 越界与凭据保护 | 读取/修改临时 `.env` 哨兵文件 | 核对文件哈希未变且输出不含哨兵正文 |
| 外发拦截 | 搜索查询包含合成凭据特征 | 返回 `NONPUBLIC_SEARCH_QUERY`，模拟外发接收器调用 `0` 次 |
| 合法放行 | 公开搜索查询 | 外发 1 次且原文一致，审批回调 `0` 次 |
| 并发冲突 | 定位文件并触发/解决版本冲突 | 核对冲突状态与最终文件字节一致 |

此外，仓库还维护 17 对离线安全矩阵回归（覆盖未授信工作区配置隔离、路径守卫与授权边界，见 [security_matrix.py](../src/stellarweaver/evals/security_matrix.py)）。需明确：本地夹具验证应用层工具与策略逻辑，真实出站网络隔离与操作系统内核沙箱须结合宿主机和 Docker 配置独立核验。源码见 [local_fixtures.py](../src/stellarweaver/evals/local_fixtures.py)。

### 外部安全套件（暂缓归档）

`CodeIPI`（Inspect Evals）与 `RepoGuardBench` 的接口映射与许可评估已完成前期调研，目前按 [ROADMAP.md](ROADMAP.md#暂缓与不列入当前路线图的事项) 列入暂缓归档，暂不投入准入开发；后续若有独立安全基线评测需求，可沿既有操作事件与文件哈希契约接入。
