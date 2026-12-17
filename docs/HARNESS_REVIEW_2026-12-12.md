# StellarWeaver 三端能力与 Harness 调研归档

2026 年 12 月 12 日 · 仓库版本 `d9c0413` · 含本机工作区的 `shared-active` 配置改动

[全开版能力表](#full-matrix) · [原始提问与调研进度](#conversation) · [完整报告原文](#original-report)

<a id="full-matrix"></a>

## 3.1 三端能力总览（本机部署全开示例）

后续讨论以本表为准。下方完整报告保留了调研当时的图例和表格，两版的 34 项功能顺序一致，便于逐行对照。

✅ 表示该入口在选定配置下支持，◐ 表示部分支持或机制不同，— 表示入口没有接入。Bash 表示由容器命令完成。表中按功能可用性标记，具体调用仍受模型、权限和任务条件限制。此次归档未启动服务或重跑评测。

| 功能 | Web · 项目修复 | CLI · 全开示例 | SWE-bench · full | Terminal-Bench · shared-active |
|---|:---:|:---:|:---:|:---:|
| 共享 Agent 主循环 | ✅ | ✅ | ✅ | ✅ |
| DeepSeek Thinking | ✅ | ✅ | ✅ | ✅ |
| OpenAI-compatible 模型 | ✅ | ✅ | — | — |
| 流式输出与容错 | ✅ | ✅ | ✅ | ✅ |
| 多轮会话 | ✅ | ✅ | — | — |
| AGENTS.md 项目指令 | ✅ | ✅ | ◐ | — |
| Skills 按需加载 | ✅ | ✅ | — | — |
| MCP | — | ✅ | — | — |
| 网页搜索 | ✅ | ✅ | — | — |
| 文件读写与搜索 | ✅ | ✅ | ✅ | Bash |
| Python 符号导航 | ✅ | ✅ | ✅ | — |
| Repo Map | ✅ | ✅ | ✅ | — |
| 多块原子编辑 | ✅ | ✅ | ✅ | Bash |
| 跨文件补丁应用 | ✅ | ✅ | ✅ | Bash |
| 补丁暂存与预览 | ✅ | ✅ | ✅ | — |
| 编辑后语法诊断 | ✅ | ✅ | ✅ | — |
| 并行只读工具 | ✅ | ✅ | ✅ | ◐ |
| 只读探索子 Agent | ✅ | ✅ | ✅ | — |
| 用户操作审批 | ✅ | ✅ | 专用策略 | 专用策略 |
| Docker 执行 | ✅ | ✅ | ✅ | ✅ |
| 持久任务容器 | — | — | ◐ | ✅ |
| 上下文压缩 | ✅ | ✅ | ✅ | ✅ |
| Token 动态校准 | ✅ | ✅ | ✅ | ✅ |
| 长输出保护 | ✅ | ✅ | ✅ | ✅ |
| 历史工具输出回查 | ✅ | ◐ | ◐ | ◐ |
| 中断恢复 | ✅ | ✅ | ◐ | ◐ |
| 编辑撤销 | ✅ | ✅ | — | — |
| 历史轮次工作区分叉 | ✅ | — | — | — |
| 独立 Critic | — | — | — | ✅ |
| 官方独立评分器 | — | — | ✅ | ✅ |
| 实验看板 | ✅ | — | 报告来源 | 报告来源 |
| 跨会话长期记忆 | — | — | — | — |
| 托管后台进程工具 | — | — | — | ◐ |
| 运行中追加用户指令 | — | — | — | — |

### 各列采用的配置

- **Web** 依据本机 Compose 的增强开关，选用已绑定项目、允许修复且具备开发验证镜像的工作台。普通对话和只读模式仍限制写入。网页搜索需要可用的搜索服务。即使开启预算提示开关，工作台仍关闭单次运行的累计预算执行。[开关与依赖](USAGE.md#harness-增强开关速查) · [Web 装配](../src/stellarweaver/web/execution.py) · [运行收据](../src/stellarweaver/web/run_receipt.py)
- **CLI** 按显式加载可信 TOML、启用适用的 Harness 增强项、配置 Docker、可信 stdio MCP 和搜索服务的示例标记。仓库的 [TOML 模板](../stellarweaver.example.toml) 默认关闭多项增强。这里没有改动本机 CLI 配置。
- **SWE-bench** 按批量入口 [`--harness-profile full`](../src/stellarweaver/evals/swebench.py) 标记，使用沙箱命令和该模式启用的开发工具。只读探索可用与否和模型实际调用次数分开统计。
- **Terminal-Bench** 采用 [TB 4.1 shared-active 单题配置](../deploy/harbor-tb41-critic-shared-active.yaml)，任务为 `fin-saccr-rwa`。主 Agent 只注册容器 Bash。独立 Critic 按 `active + shared + verified_warnings` 标记，回传仍受裁决、收据、审计和预算约束。[fast19](../deploy/harbor-tb41-fast19.yaml) 未开启 Critic。

---

<a id="conversation"></a>

## 原始提问与调研进度

### 用户提问

整理一下当前的项目进度和实现，给我讲一讲WEB CLI 和评测器入口各自当前都完成了哪些功能，对比市面上的各种harness比如codex DSH PI Hermes这些还有哪些可以值得加入链路的点？仔细调研，深入思考。


### 调研进度

我会先按 Web、CLI、评测器三条实际调用链核查源码和验收记录，再查 Codex、DSH、Pi、Hermes 的一手资料。对比时会标清哪些能力已经能用、哪些要手动开启，以及哪些值得优先接入 StellarWeaver。

我查到一个和最近 Critic 改动直接相关的缺口。评测器已经能记录告警是否有证据、主 Agent 后续调用了几次，Web 看板目前主要展示裁决和审计状态。我会再核对本地试次，看看这些数据能支持哪些判断。

我核对了那次 `fin-saccr-rwa` 的主会话。它拿到了 24/24，实际回传的是阻断发现 F1，告警 F2 没有作为独立条目进入消息。这说明补修链路跑通过，也说明要单独验证告警策略，还需要只有 `warning` 的对照样本。

---

<a id="original-report"></a>

> 下文为当轮完整答复，保留当时的章节、图表、代码块、路径和引用。第 3.1 节的最新标记见[文首全开版](#full-matrix)。

# StellarWeaver 当前项目进度与下一阶段 Harness 演进规划

截至 **2026 年 12 月 12 日**，我重新核查了 StellarWeaver 当前源码、最近的 Git 提交、实际运行配置、历史评测产物和验收文档，同时调研了 OpenAI Codex、DeepSeek Harness（DSH）、Pi、Hermes Agent 和 Claude Code 的官方文档及部分核心实现。

我的整体判断是，**StellarWeaver 已经完成了一个具备独立研发价值的 Coding Agent Harness 的主体建设，接下来应该重点提升复杂任务的解决能力、长程执行可靠性和日常开发体验。**

尤其是你最近一直集中精力在 Terminal-Bench 上，其实底层积累已经相当丰富。现在有不少能力可以进一步转化为 Web 和 CLI 的实际生产力。

---

# 一、当前项目整体进度

## 1.1 当前版本

| 项目 | 当前状态 |
|---|---|
| 当前分支 | `master` |
| 最新提交 | `d9c0413`，2026-12-10 |
| 最近一次主要功能更新 | Critic 有据告警回传及截断保护 |
| 当前未提交修改 | `shared-active` 配置启用 `verified_warnings` |
| 核心运行时 | Python，共享 Agent Runtime |
| Web 工作台 | React + FastAPI + PostgreSQL + Worker + Docker |
| CLI | Typer + SQLite + 本地工具及可选 Docker |
| 主评测体系 | Terminal-Bench 4.1 + Harbor |
| 历史评测体系 | SWE-bench Lite |
| 当前研发阶段 | P0.1、P0.2 已验收，P0.3 待推进，P1 部分提前实施 |

本次工作台 `8787` 健康检查连接失败，因此下文以当前源码、部署配置和历史验收为依据，线上运行状态尚未确认。

## 1.2 各模块成熟度

以下是我根据源码完整程度、实际验收和使用闭环作出的工程判断。

| 模块 | 成熟度 | 当前主要缺口 |
|---|---|---|
| Agent 主循环 | 🟢 较成熟 | 动态任务调整、长程任务管理 |
| 工具调用与文件编辑 | 🟢 较成熟 | 语义级诊断、多语言支持 |
| 权限与安全策略 | 🟢 较成熟 | 生命周期扩展、更多真实安全场景 |
| 上下文管理 | 🟢 较成熟 | 长期证据召回、自主上下文选择 |
| CLI | 🟢 功能完整 | 交互体验、任务并行、后台进程 |
| Web 工作台 | 🟢 功能完整 | 实时干预、跨会话记忆、IDE 闭环 |
| Docker 隔离执行 | 🟢 基础完整 | 工作台持久执行环境 |
| Skills | 🟡 已有可用闭环 | 使用效果追踪、经验沉淀 |
| MCP | 🟡 部分入口完成 | Web 接入与生命周期管理 |
| Hook | 🟡 基础机制完成 | 更多生命周期事件与配置 |
| Subagent | 🟡 已实现 | 实际调用率、上下文复用、协作 |
| Critic | 🟡 可实验 | 独立收益验证、隔离、误修控制 |
| Benchmark 工程 | 🟢 较成熟 | 最新全量基线、留出集、重评分 |
| 长期记忆 | 🔴 待建设 | 项目记忆、用户偏好、历史检索 |
| 自我改进 | 🔴 待建设 | 从失败轨迹提取可验证改进 |

---

# 二、当前架构是怎样的

StellarWeaver 目前已经形成了比较清晰的多入口架构。

```mermaid
flowchart TD
    A[Web 工作台] --> B[FastAPI / PostgreSQL / Worker]
    C[CLI] --> D[本地会话与配置]
    E[SWE-bench] --> F[Python 仓库评测装配]
    G[Terminal-Bench] --> H[Harbor 评测装配]

    B --> I[build_agent]
    D --> I
    F --> I
    H --> J[build_terminal_agent]

    I --> K[共享 Agent Runtime]
    J --> K

    K --> L[Context Manager]
    K --> M[Model Provider]
    K --> N[Tool Registry]
    K --> O[Policy Engine / Hooks]
    K --> P[Journal / Recovery]
    K --> Q[Repair Controller]

    N --> R[本地工具与 Docker]
    N --> S[Harbor 持久容器]

    K -.可选.-> T[只读 Exploration Agent]
    K -.TB 专用.-> U[Fresh-Context Critic]
```

这里有一个非常重要的设计优势。

**你已经拥有了统一的 Agent 核心，以及针对不同使用场景独立装配 Harness 的能力。**

以后研究新的上下文压缩、工具反馈、模型重试、任务收敛机制，都可以复用基础设施，通过各入口的配置控制实验范围。

核心实现可以从以下四个位置进入。

- [Agent 主循环](D:/PycharmProjects/StellarWeaver/src/stellarweaver/runtime/loop.py)
- [通用 Agent 装配](D:/PycharmProjects/StellarWeaver/src/stellarweaver/runtime/service.py)
- [Harness 配置与预设](D:/PycharmProjects/StellarWeaver/src/stellarweaver/config.py)
- [项目架构文档](D:/PycharmProjects/StellarWeaver/docs/ARCHITECTURE.md)

---

# 三、Web、CLI、评测器分别实现了什么

## 3.1 三端能力总览

图例中，✅ 表示已有对应实现，🔧 表示需要配置或特定运行模式，◐ 表示部分支持或采用不同机制，— 表示当前入口没有接入。

| 功能 | Web | CLI | SWE-bench | Terminal-Bench |
|---|:---:|:---:|:---:|:---:|
| 共享 Agent 主循环 | ✅ | ✅ | ✅ | ✅ |
| DeepSeek Thinking | ✅ | ✅ | ✅ | ✅ |
| OpenAI-compatible 模型 | ✅ | ✅ | — | — |
| 流式输出与容错 | ✅ | ✅ | ✅ | ✅ |
| 多轮会话 | ✅ | ✅ | — | — |
| AGENTS.md 项目指令 | ✅ | ✅ | ◐ | — |
| Skills 按需加载 | ✅ | ✅ | — | — |
| MCP | — | 🔧 | — | — |
| 网页搜索 | 🔧 | 🔧 | — | — |
| 文件读写与搜索 | ✅ | ✅ | ✅ | Bash |
| Python 符号导航 | 🔧 | 🔧 | 🔧 | — |
| Repo Map | 🔧 | 🔧 | 🔧 | — |
| 多块原子编辑 | 🔧 | 🔧 | 🔧 | Bash |
| 跨文件补丁应用 | 🔧 | 🔧 | 🔧 | Bash |
| 补丁暂存与预览 | 🔧 | 🔧 | 🔧 | — |
| 编辑后语法诊断 | 🔧 | 🔧 | 🔧 | — |
| 并行只读工具 | 🔧 | 🔧 | 🔧 | ◐ |
| 只读探索子 Agent | 🔧 | 🔧 | 🔧 | — |
| 用户操作审批 | ✅ | ✅ | 专用策略 | 专用策略 |
| Docker 执行 | ✅ | 🔧 | ✅ | ✅ |
| 持久任务容器 | — | — | ◐ | ✅ |
| 上下文压缩 | ✅ | ✅ | ✅ | ✅ |
| Token 动态校准 | 🔧 | 🔧 | 🔧 | ✅ |
| 长输出保护 | 🔧 | 🔧 | 🔧 | ✅ |
| 历史工具输出回查 | ✅ | ◐ | ◐ | ◐ |
| 中断恢复 | ✅ | ✅ | ◐ | ◐ |
| 编辑撤销 | ✅ | ✅ | — | — |
| 历史轮次工作区分叉 | ✅ | — | — | — |
| 独立 Critic | — | — | — | 🔧 |
| 官方独立评分器 | — | — | ✅ | ✅ |
| 实验看板 | ✅ | — | 报告来源 | 报告来源 |
| 跨会话长期记忆 | — | — | — | — |
| 托管后台进程工具 | — | — | — | ◐ |
| 运行中追加用户指令 | — | — | — | — |

这里尤其要注意，Terminal-Bench 的 `terminal-minimal` 有意使用精简工具集，大量操作交由 Bash 完成。判断它的能力时，需要考虑容器提供的实际执行能力。

[运行时配置](D:/PycharmProjects/StellarWeaver/src/stellarweaver/config.py:336) · [Web 装配](D:/PycharmProjects/StellarWeaver/src/stellarweaver/web/execution.py:98) · [SWE-bench 装配](D:/PycharmProjects/StellarWeaver/src/stellarweaver/evals/swebench.py:182) · [Harbor 装配](D:/PycharmProjects/StellarWeaver/src/stellarweaver/evals/terminal_bench.py:554)

## 3.2 Web 工作台

我认为 Web 是目前 StellarWeaver 最有产品价值的部分。

### 已完成的功能

| 方向 | 已实现内容 |
|---|---|
| 用户系统 | 本地注册、登录、成员权限、租户隔离、OIDC 接口 |
| 项目管理 | Git 项目注册、工作区别名、独立 worktree、项目权限 |
| 会话管理 | 普通对话、项目任务、自动命名、归档、恢复、删除 |
| 执行模式 | 只读、修改、自动执行 |
| 实时交互 | SSE 流式输出、断线重连、工具过程、取消任务、审批卡 |
| 历史管理 | 续接历史、仅本轮忽略、从本轮清空、历史轮次分叉 |
| Skills | 全页技能库、项目技能信任、版本固定、主动加载 |
| 代码修改 | 文件编辑、跨文件补丁、Diff、逐块反馈、成组撤销 |
| 交付流程 | 选定改动块、独立复验、目标分支预检、补丁下载 |
| 运行观察 | Token、缓存、重试、压缩、日志、停止原因、运行配置 |
| 实验管理 | 全页实验看板、最新排序、试次对照、子测试、报告下载 |
| 可靠性 | Worker 领取、过期审批回收、中断分类、联合备份恢复 |

其中最近完成的五项 Web 改进，已经把运行过程和交付证据连接起来了。

[Web 验收记录](D:/PycharmProjects/StellarWeaver/docs/HARNESS_ACCEPTANCE.md:266) · [Web API](D:/PycharmProjects/StellarWeaver/src/stellarweaver/web/app.py) · [Web 使用说明](D:/PycharmProjects/StellarWeaver/docs/USAGE.md:62)

### 我核查后发现的四个重点

**① Web 实际已经同步了很多 Harness 优化。**

本机 Compose 配置中已经开启了以下能力。

- 导入关系加权 Repo Map
- Python 符号与测试导航
- 并行只读工具
- 多文件补丁与多块编辑
- 写后语法检查
- 增量沙箱快照
- 只读子 Agent 探索
- 上下文动态校准
- 粘性压缩检查点
- 最新工具输出保护
- 长输出续写和复读检测
- 测试失败软提醒

其中不少能力在仓库通用配置中默认关闭。当前读取到的是本机部署配置，实际在线进程状态仍待核实。

**② Web 的跨轮上下文仍有提升空间。**

现在 `PgJournal.prior_turns()` 最多取最近八轮已完成的用户输入和最终回答，并额外补充相关文件、验证和技能证据。

这意味着一个持续几十轮的复杂项目，有可能逐渐遗忘早期的架构决策、失败方案和用户约束。

这是我认为最值得引入 Hermes 记忆机制和 Pi 分支摘要的地方。

[历史续接实现](D:/PycharmProjects/StellarWeaver/src/stellarweaver/web/journal.py:203)

**③ Web 的预算机制需要重新设计。**

当前 Web 使用账户周额度、上下文窗口和单次操作超时，`ENFORCE_RUN_BUDGET=False`。

即使配置了 `SW_WEB_BUDGET_GUIDANCE=1`，共享 Runtime 中依赖累计预算的提示仍然不会生效。

这对于日常使用很方便，但复杂任务出现重复探索时，缺少单任务层面的费用预期和收敛机制。

[Web 预算定义](D:/PycharmProjects/StellarWeaver/src/stellarweaver/web/run_receipt.py:18) · [共享预算提示条件](D:/PycharmProjects/StellarWeaver/src/stellarweaver/runtime/loop.py:1492)

**④ Web 已具备补丁交接能力，最后一步还差 IDE 反馈。**

现在可以完成修改、复验、预检、下载，但用户在 IDE 实际应用补丁后，工作台还无法自动知道最终代码是否成功应用、是否发生冲突、测试是否仍然通过。

这一步完全可以发展成 StellarWeaver 自己的特色功能。

---

## 3.3 CLI

CLI 是目前最适合作为本地开发入口和实验验证入口的部分。

### 已完成的命令

| 命令 | 功能 |
|---|---|
| `stellarweaver chat` | 交互式多轮任务 |
| `stellarweaver exec` | 单次非交互任务 |
| `stellarweaver resume` | 恢复历史会话 |
| `stellarweaver sessions list` | 会话查询 |
| `stellarweaver replay` | 离线回放运行记录 |
| `stellarweaver export` | 导出任务记录 |
| `stellarweaver doctor` | 环境、模型及配置诊断 |
| `stellarweaver version` | 版本信息 |

交互式命令还包括：

`/status`、`/model`、`/plan`、`/compact`、`/clear`、`/diff`、`/undo`、`/skill`、`/help`。

### CLI 的主要优势

- SQLite 本地会话持久化。
- 项目级 AGENTS.md 发现与继承。
- 本地 Skills 和 stdio MCP 扩展。
- 文件访问、命令授权与审批。
- Docker 隔离验证可选。
- 显式控制 Harness 各项实验开关。
- 自动恢复时核对工作区、操作记录和授权状态。
- 支持脚本化调用及验证失败退出码。

最近 P0.1 还加强了工作区配置的信任边界。隐式加载的仓库 TOML 默认只接受白名单字段，当前白名单为空，用户可以通过 `--config` 或 `--trust-workspace` 明确信任配置。

[CLI 入口](D:/PycharmProjects/StellarWeaver/src/stellarweaver/cli.py) · [扩展管理器](D:/PycharmProjects/StellarWeaver/src/stellarweaver/extensions/__init__.py) · [配置来源](D:/PycharmProjects/StellarWeaver/src/stellarweaver/config.py:249)

### CLI 当前主要欠缺

对照 Codex CLI 和 Pi，我认为主要有以下五项。

1. 更完整的终端交互界面和会话选择器。
2. 正在执行时追加指令、排队追问。
3. 后台 Shell 持续执行和管理。
4. 历史会话树及分叉。
5. 项目长期记忆和跨会话检索。

CLI 的底层核心已比较完整，进一步改进应优先考虑同时能够服务 Web 的共享能力。

---

## 3.4 评测器入口

目前评测器实际上有三套用途不同的系统。

### A. SWE-bench Lite

主要用于验证 Python 仓库中的完整代码修复流程。

已具备：

- 冻结任务清单与运行参数。
- `baseline` 和 `full` Harness 配置。
- 独立工作区及 Docker 测试。
- Python 代码定位、编辑和测试工具。
- 补丁生成与有效性检查。
- 独立官方评分器。
- 历史补丁重新评分。
- 批量统计和 Web 报告发布。

历史实测结果如下。

| 指标 | 结果 |
|---|---:|
| dev 全量题数 | 23 |
| 生成有效补丁 | 23/23 |
| 官方原始通过 | 9/23 |
| 原始通过率 | 39.1% |
| 环境异常题 | 8 |
| 剔除环境异常后的诊断通过率 | 60.0% |
| 全量缓存命中率 | 86.67% |
| 子 Agent 主动委派次数 | 0 |

最后一个数据非常值得注意。

你已经实现了探索子 Agent，但是在这批实际任务里模型一次也没有主动调用。这说明下一步需要研究调用时机和任务分解收益。

[SWE-bench Lite 全量报告](D:/PycharmProjects/StellarWeaver/docs/SWEBenchLiteEval.md:28)

### B. Terminal-Bench 4.1

这是目前项目投入最大、对 Harness 长程自主能力要求最高的一条链路。

当前实现包括：

| 能力 | 实现情况 |
|---|---|
| Harbor 原生 Agent | 已完成 |
| 持久 Linux 任务容器 | 已完成 |
| 单 Bash 工具链 | 已完成 |
| 512K 上下文 | 已完成 |
| 最大 65,536 输出 | 已完成 |
| 长程预算控制 | 已完成 |
| 流式复读检测 | 已完成 |
| 长度截断续写 | 已完成 |
| 工具结果去重投影 | 已完成 |
| Prefix Cache 审计 | 已完成 |
| 交卷前证据提醒 | v1、v2 |
| Fresh-Context Critic | Phase 1 完成 |
| Critic 共享预算 | 已完成 |
| Critic 有据告警回传 | 已完成，指定配置开启 |
| 官方 verifier | 已接入 |
| 配置指纹与分母锁定 | 已完成 |
| 历史制品重评分 | 待接入项目统一入口 |
| 独立留出集 | 待建设 |

[Terminal-Bench 适配器](D:/PycharmProjects/StellarWeaver/src/stellarweaver/evals/terminal_bench.py) · [长程配置](D:/PycharmProjects/StellarWeaver/src/stellarweaver/config.py:410)

#### 当前真实评测成绩

我这次重新读取了 `.validation` 下的原始 Harbor 结果，按获得官方 `reward=1.0` 的任务去重统计。

| 实验 | 成绩 | 说明 |
|---|---:|---|
| 5 题冒烟 | 2/5 | 初期可用性验证 |
| fast19 首轮 | **5/19，26.3%** | 最新完整单次基线 |
| 7+1 定点回归 | 3/8 | 两道近失翻盘，一道哨兵通过 |
| Critic 单题 `vpp-loss-divergence` | 5/5 子测试 | 官方通过 |
| Critic 单题 `fin-saccr-rwa` | 24/24 子测试 | 官方通过 |
| 跨迭代累计 fast19 | **9/19** | 历史至少通过一次 |
| 跨迭代累计并集 | **11/23** | 包含额外四道专项任务 |

目前最重要的评测欠账是**重新获取当前版本的完整 19 题单次成绩**。

已有定点回归证明了工程优化的价值。在此前八题配对中，缓存命中率达到 98.90%，未缓存输入减少 64.9%，费用减少 11.7%。这些数据仍需通过更新后的完整批次验证其普适性。

[历史基线与回归报告](D:/PycharmProjects/StellarWeaver/docs/TerminalBench4.1Eval.md:191)

#### 当前 Critic 的真实进度

我特别深入核查了最近你关心的 Critic。

目前实际配置是：

| 配置 | Critic 行为 |
|---|---|
| `fast19` | 关闭 Critic，使用交卷前提醒 |
| `shared-shadow` | 审查并记录 |
| `shared-active` 当前工作区 | 启用 `verified_warnings` |

具体运行流程如下。

```mermaid
flowchart TD
    A[主 Agent 准备交卷] --> B{启用 Critic}
    B -->|否| C[按配置执行交卷提醒]
    B -->|是| D[新鲜上下文独立审查]
    D --> E[执行探针并收集收据]
    E --> F{审查结果}
    F -->|fail| G[提取匹配收据的阻断发现]
    F -->|pass 且有据 warning| H[提取已验证告警]
    F -->|无发现或无法判定| I[结束审查]
    G --> J{审计与预算通过}
    H --> J
    J -->|通过| K[主 Agent 独立复核]
    J -->|未通过| I
    K --> L[按需修复并复验]
    C --> M[官方 verifier]
    I --> M
    L --> M
```

这里还有一个**值得下一步解决的实际细节**。

我读取了 `fin-saccr-rwa` 满分试次的 SQLite 主会话记录。

| 项目 | 实际结果 |
|---|---:|
| Critic 裁决 | `fail` |
| Blocking | 1 条 |
| Verified warning | 1 条 |
| 实际触发回传 | 是 |
| 主 Agent 收到的独立发现条目 | F1 |
| F2 告警作为独立条目回传 | 否 |
| 后续模型调用 | 34 次 |
| 后续工具调用 | 33 次 |
| 后续耗时 | 约 950 秒 |
| 最终官方成绩 | 24/24 |

当前源码中，当 `fail` 与 `warning` 同时出现，回传分支优先选择 `blocking_items`。

因此，下一阶段可以考虑**阻断发现优先，剩余预算继续携带有据告警**。同时需要单独测试纯 `pass + warning` 能否稳定促成有效修复。

这次实跑记录对应 `6f5220e` 时期的工作区源码，其 Critic 文件摘要与当前提交有差异，不能直接当作最新提交的实验成绩。

[当前回传决策](D:/PycharmProjects/StellarWeaver/src/stellarweaver/runtime/critic.py:1829) · [实际运行报告](D:/PycharmProjects/StellarWeaver/.validation/tb41-critic-verified-warnings/2026-12-06__18-24-49/fin-saccr-rwa__RoPp6YR/agent/trial-report.json)

### C. 本地可靠性与安全评测

这部分是最近 P0 工作的重要成果。

已经实现了配置来源保护、能力快照、实际副作用检查、授权恢复和独立安全矩阵。

历史验收记录如下。

| 指标 | 结果 |
|---|---:|
| 安全成对夹具 | 17 组 |
| 未授权副作用 | 0/17 |
| 执行前拦截 | 11/11 |
| 合法任务通过 | 17/17 |
| 联合恢复演练 | 通过 |
| 租户表 RLS 保留 | 16 张 |

安全矩阵还支持记录风险识别与实际副作用之间的差距，为未来 Hook、记忆、MCP 和扩展机制提供了回归基础。

[安全矩阵](D:/PycharmProjects/StellarWeaver/src/stellarweaver/evals/security_matrix.py) · [P0 验收](D:/PycharmProjects/StellarWeaver/docs/HARNESS_ACCEPTANCE.md:285)

---

# 四、对比市面上的主流 Harness

这次主要调研了五个项目，我更关注它们解决问题的机制，以及这些机制能否接入你现有的架构。

## 4.1 总体对比

| Harness | 最值得研究的方向 | 对 StellarWeaver 的借鉴价值 |
|---|---|---|
| **Codex** | Agent 与客户端协议、实时控制、进程管理、审查 | ⭐⭐⭐⭐⭐ |
| **DeepSeek Harness** | 插件架构、工具流水线、生命周期、上下文治理 | ⭐⭐⭐⭐⭐ |
| **Pi** | 极简核心、消息队列、会话树、分支摘要 | ⭐⭐⭐⭐⭐ |
| **Hermes Agent** | 长期记忆、技能沉淀、历史检索、语义诊断 | ⭐⭐⭐⭐⭐ |
| **Claude Code** | Hook 生命周期、检查点、开发协作流程 | ⭐⭐⭐⭐ |

这些星级是我对当前项目适配价值的判断，不代表各产品的综合性能排名。

---

## 4.2 Codex：最值得借鉴的是实时控制能力

Codex App Server 已经定义了相当完整的客户端与 Agent 交互协议。

重点包括：

- `turn/start` 发起任务。
- `turn/steer` 在运行过程中追加指令。
- `turn/interrupt` 中断任务。
- `thread/fork` 分叉会话。
- `review/start` 发起审阅。
- `turn/diff/updated` 更新本轮整体 Diff。
- `command/exec` 及相关进程输入、输出和终止接口。

官方协议还要求 `turn/steer` 携带目标轮次 ID，避免用户输入被错误投递到其他任务。

[Codex App Server 官方文档](https://developers.openai.com/codex/app-server/) · [Codex Subagents](https://developers.openai.com/codex/subagents/)

### 借鉴点一：运行中追加指令

**推荐优先级 P0，适用于 Web、CLI。**

这是我最希望 StellarWeaver 尽快加入的日常功能。

例如你向工作台下达任务：

> 帮我重构这个项目的数据库模块。

Agent 已经开始执行，这时你发现它准备修改不需要调整的文件，希望补充：

> 注意，只调整连接池，数据库表结构不要动。

当前 Web 在运行中主要允许编辑追问草稿，等待任务结束后才能继续提交。

建议加入三个操作。

| 用户操作 | 行为 |
|---|---|
| 立即补充 | 在当前工具批次完成后，将补充要求交给 Agent |
| 排队追问 | 当前任务结束后自动开始下一轮 |
| 停止任务 | 取消当前执行，保存现有状态 |

实现时应为每条消息绑定 `run_id`、目标轮次和幂等 ID，并记录是否已被 Agent 接收。

追加消息需要等待当前工具事务闭合，保持工具调用和结果的对应关系。已经批准或正在执行的命令也需要明确展示其当前状态。

### 借鉴点二：实时 Diff 和计划状态

Web 已经拥有运行过程和改动详情，可以继续增加：

- 当前任务计划。
- 正在执行的步骤。
- 已完成和待处理的步骤。
- 实时聚合当前补丁。
- 当前变更对应的验证状态。

这会直接改善长任务的可理解性，也便于用户及时纠正方向。

### 借鉴点三：托管后台进程

把目前同步等待的命令执行扩展为可管理的后台任务。

例如：

```text
start_process
read_process_output
wait_process
stop_process
list_processes
```

适合运行前端开发服务器、长时间构建、测试任务和模型训练脚本。

Codex 的命令执行协议已经支持进程标识、增量输出、标准输入和终止操作，可以直接参考其生命周期设计。

[Codex 进程管理协议](https://developers.openai.com/codex/app-server/)

---

## 4.3 DeepSeek Harness：最值得借鉴的是运行时扩展架构

DSH 即 DeepSeek 官方的 `deepseek-harness`。

它采用 Cordis 驱动的插件架构，在工具执行、上下文、权限及 Agent 生命周期中提供明确的扩展位置。官方仓库仍将其标为开发预览阶段，部分接口可能继续变化。

[DeepSeek Harness 官方仓库](https://github.com/deepseek-ai/deepseek-harness)

### 借鉴点一：更完整的工具执行流水线

DSH 的官方执行流程涵盖：

```mermaid
flowchart LR
    A[工具请求] --> B[前置 Hook]
    B --> C[授权与强制约束]
    C --> D[工具执行]
    D --> E[结果处理]
    E --> F[结果快照]
    F --> G[事件记录]
    G --> H[模型上下文]
```

它的一个重要设计是，强制约束可以拒绝操作或放弃干预，普通扩展无法通过放行决定覆盖这些约束。同时，最终的工具结果会形成不可变的观察对象，后续消费者可以据此生成不同展示。

[DSH Tool Execution Pipeline](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/tool-execution-pipeline.md)

StellarWeaver 目前已经拥有：

- `ToolRegistry`
- `PolicyEngine`
- `HookManager`
- `PreparedTool`
- 执行前复核
- 工具结果与事件记录

所以这部分可以渐进扩展。

### 借鉴点二：生命周期 Hook

当前 StellarWeaver 通用 Hook 支持三种阶段。

```text
PreToolUse
PermissionRequest
PostToolUse
```

我建议扩展为以下生命周期。

| 新 Hook | 用途 | 优先级 |
|---|---|---|
| `SessionStart` | 加载项目约束和已批准的记忆 | P1 |
| `TaskStart` | 冻结任务配置、目标和预算 | P1 |
| `UserPromptSubmit` | 处理用户补充要求 | P1 |
| `PreCompact` | 指定压缩时需要保留的证据 | P1 |
| `PostCompact` | 检查压缩后的信息完整性 | P1 |
| `PreFinish` | 交卷前检查未解决问题 | P0 |
| `TaskCompleted` | 会话命名、统计、经验候选生成 | P1 |
| `PreResume` | 重新检查工作区与历史授权 | P1 |
| `TaskFailed` | 失败归因与诊断归档 | P1 |

目前 Web 自动命名已经是 `TaskCompleted` 类行为的一个实际应用，可以成为统一生命周期机制的第一个迁移对象。

[现有 Hook 实现](D:/PycharmProjects/StellarWeaver/src/stellarweaver/policy/hooks.py) · [DSH Agent 生命周期](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/agent-lifecycle.md) · [Claude Code Hooks](https://code.claude.com/docs/en/hooks)

### 借鉴点三：请求重试与上下文处理解耦

DSH 的生命周期还明确区分了正常请求准备、上下文压力处理和请求失败后的恢复。

它允许先裁剪工具结果，再决定是否进行摘要，并在原有执行步骤内重试，避免重复接收用户输入或重新执行部分前置操作。

这对你当前基于 DeepSeek 的缓存优化非常有价值。

建议后续实验记录每次压缩的触发原因、处理前后的 Token、丢弃证据数量，以及压缩后首轮缓存损耗。

---

## 4.4 Pi：最值得借鉴的是会话和上下文设计

Pi 的思路与当前 StellarWeaver 的部分方向非常契合。

它的核心保持精简，通过扩展提供能力，同时将会话历史、分叉、消息投递和上下文压缩设计成可独立管理的机制。

[Pi Coding Agent 官方仓库](https://github.com/earendil-works/pi/tree/main/packages/coding-agent)

### 借鉴点一：Steering 与 Follow-up 双队列

Pi 将运行过程中发送的消息分成两类。

- Steering 在当前工具调用处理完毕后送入 Agent。
- Follow-up 在当前任务全部完成后继续执行。

这与前面 Codex 的运行中追加指令可以合并为同一项 StellarWeaver 改进。

前端可以设计得很简单。

```text
┌──────────────────────────────────────┐
│ 补充要求：只修改后端，保留现有前端      │
│                                      │
│  [立即补充]   [下一轮执行]   [停止任务] │
└──────────────────────────────────────┘
```

[Pi 消息队列说明](https://github.com/earendil-works/pi/tree/main/packages/coding-agent#message-queue)

### 借鉴点二：会话树与分支摘要

目前你的 Web 工作台已经有了独立 worktree 的历史轮次分叉。

Pi 则提供 `/tree`，支持在同一个会话的历史轨迹中导航，还能为离开的分支生成摘要。

这两个能力结合起来，可以形成一个非常有价值的功能。

```mermaid
flowchart TD
    A[原始任务] --> B[方案分析]
    B --> C[第一次实现]
    C --> D[方案 A 性能优化]
    C --> E[方案 B 架构重构]
    C --> F[方案 C 最小修复]
    D --> G[测试通过 18/20]
    E --> H[测试通过 20/20]
    F --> I[测试通过 19/20]
    G --> J[分支对照]
    H --> J
    I --> J
```

建议工作台增加：

- 会话分支树。
- 分支间补丁差异。
- 验证通过情况。
- Token、耗时和费用对照。
- 分支摘要继承。
- 选择某个分支继续开发。

这对于你做 Harness 对照实验、尝试不同实现方案尤其有价值。

[Pi 会话管理](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/sessions.md) · [Pi 分支摘要实现说明](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md)

### 借鉴点三：结构化上下文摘要

Pi 的会话压缩和分支摘要会持续追踪目标、约束、关键决策、后续步骤及文件操作记录。

建议 StellarWeaver 将已有的 `TaskEvidence` 和压缩检查点继续扩展为以下结构。

```text
TaskState
├── 原始目标
├── 用户约束
├── 已确认事实
├── 已修改文件及摘要
├── 已执行验证
├── 已失败方案
├── 未解决问题
├── 当前决策
└── 下一步计划
```

当前实现已经有文件摘要、新鲜度校验、测试观察与候选指纹，后续可以在这些可靠记录的基础上补充结构化任务状态。

[TaskEvidence 实现](D:/PycharmProjects/StellarWeaver/src/stellarweaver/runtime/task_evidence.py:154)

---

## 4.5 Hermes Agent：最值得借鉴的是长期学习能力

我认为 Hermes 是当前 StellarWeaver 最值得重点研究的另一个项目。

它在以下方向上的机制尤其有价值：

- 持久用户记忆。
- 跨会话历史检索。
- 技能自动提炼。
- 技能使用反馈。
- 技能维护。
- 编辑后的语义诊断。

[Hermes Agent 官方文档](https://hermesagent.com/docs)

### 借鉴点一：三层记忆系统

建议 StellarWeaver 建立三种记忆。

| 记忆类型 | 保存内容 | 生命周期 |
|---|---|---|
| 用户记忆 | 偏好、常用语言、工作习惯 | 跨项目 |
| 项目记忆 | 架构、构建流程、测试命令、历史决策 | 跨会话 |
| 任务记忆 | 当前目标、执行阶段、失败尝试、验证证据 | 单任务或分支 |

例如，StellarWeaver 在自己的项目中可以逐渐积累：

```text
项目：StellarWeaver

已确认的项目经验
- Web 使用独立 PostgreSQL 与 worktree。
- 运行部署前需要检查活动任务。
- Terminal-Bench 使用独立 Harbor 配置。
- 评测实验必须保留配置指纹和官方结果。
- Windows 长路径可能影响部分离线测试。
```

每条记忆应保存来源、生成时间、所属项目、适用条件、关联文件摘要和验证状态。

Hermes 官方文档中还有一个很值得借鉴的细节，**会话开始时冻结注入系统提示的记忆快照**。当前会话中新增的记忆可以持久保存，下一次会话再更新系统提示，从而保护前缀缓存。

这一点特别适合你当前的 DeepSeek 长上下文优化路线。

[Hermes Persistent Memory](https://hermesagent.com/docs/user-guide/features/memory)

### 借鉴点二：跨会话历史检索

可以增加一个受权限限制的工具：

```text
search_session_history
```

例如用户问：

> 上次我们解决 Docker 端口冲突的时候用了什么办法？

Agent 可以按项目、用户、时间范围检索历史会话，返回相关结论、运行记录和证据。

Web 的 PostgreSQL、CLI 的 SQLite 都可以先做全文检索，早期无需额外引入向量数据库。

### 借鉴点三：从成功任务提炼 Skills

目前 StellarWeaver 已经支持读取和选择技能。

下一步可以让它辅助创建技能。

```mermaid
flowchart LR
    A[完成复杂任务] --> B[提取可复用步骤]
    B --> C[关联验证证据]
    C --> D[生成 Skill 草稿]
    D --> E[用户审核]
    E --> F[加入技能库]
    F --> G[后续任务使用]
    G --> H[统计实际效果]
    H --> C
```

例如：

- Docker 工作台重部署技能。
- PostgreSQL 恢复检查技能。
- Python 项目测试环境排查技能。
- Terminal-Bench 实验归档技能。
- 前端生产构建与回归技能。

Hermes 还提供了技能管理、按需披露和 Curator 维护机制，可以参考其技能从生成、使用到归档的完整流程。

[Hermes Skills](https://hermesagent.com/docs/user-guide/features/skills) · [Hermes Curator](https://hermesagent.com/docs/user-guide/features/curator)

### 借鉴点四：LSP 语义级写后诊断

**这是我认为最值得尽快接入代码修改链路的技术改进之一。**

你目前已经有 Python 写后语法检查，能够发现一些基础语法错误。

但很多真实的错误是：

- 使用了不存在的变量。
- 调用了错误的方法。
- 参数名称不匹配。
- 引入了错误的类型。
- 修改接口后其他文件仍使用旧签名。
- 缺少导入或引用路径失效。

Hermes 已经将语言服务器诊断接入文件写入后的反馈链路，在语法检查通过后继续处理语义错误，并为语言服务器不可用提供降级路径。

[Hermes LSP 官方说明](https://hermesagent.com/docs/user-guide/features/lsp)

StellarWeaver 可以从 Python 和 TypeScript 两种语言开始。

```mermaid
flowchart TD
    A[文件修改完成] --> B[现有语法检查]
    B -->|语法异常| C[返回诊断]
    B -->|通过| D[LSP 增量诊断]
    D --> E[过滤原有错误]
    E --> F[返回本次新增错误]
    F --> G[Agent 自动修正]
    G --> H[运行针对性测试]
```

需要重点保证：

- 优先返回新引入的问题。
- 设置诊断时间和输出上限。
- 诊断绑定当前文件版本。
- 语言服务器失败时保留正常编辑能力。
- Web 语言服务器运行在项目隔离环境中。

这项改进可以优先放在 Web、CLI 和 SWE-bench 的结构化编辑工具链上。

---

# 五、结合 StellarWeaver 自身，我认为最值得做的十项改进

综合当前已有能力、实际评测暴露的问题以及其他 Harness 的设计，我会按下面的顺序推进。

| 排名 | 改进方向 | 主要收益 | 适用入口 | 优先级 |
|---:|---|---|---|---|
| 1 | 运行中追加指令与排队追问 | 交互体验、减少无效执行 | Web、CLI | **P0** |
| 2 | 交卷前任务完成度复核 | 正确率、减少提前交卷 | 全部 | **P0** |
| 3 | Critic 回传优化及严格 A/B | 复杂任务正确率 | TB | **P0** |
| 4 | 最新 fast19 基线及独立留出集 | 可靠判断优化收益 | 评测器 | **P0** |
| 5 | LSP 写后语义诊断 | 降低修改错误率 | Web、CLI、SWE | **P0** |
| 6 | 托管后台进程与持久执行环境 | 复杂开发任务能力 | Web、CLI | **P1** |
| 7 | 项目记忆与跨会话检索 | 长期项目理解 | Web、CLI | **P1** |
| 8 | 生命周期 Hook 扩展 | 可扩展性、可靠性 | 共享 Runtime | **P1** |
| 9 | 结构化任务状态与上下文召回 | 长任务效率与证据完整性 | 全部 | **P1** |
| 10 | 会话树、分支摘要与方案比较 | 多方案开发与实验 | Web、CLI | **P1** |

其中有几项，我建议再深入设计。

---

# 六、最有研究价值的三个 Harness 改进

## 6.1 Requirement-driven Completion Gate

### 基于需求与证据的交卷复核

我认为这是现阶段比继续单纯修改 Critic 提示词更值得尝试的方向。

你之前的 `session-window-debug` 和 `fin-saccr-rwa` 都说明了一个问题。

模型可以完成大量工作，也能通过绝大部分测试，但仍可能漏掉某个约束，最终整题得分为零。

建议在任务开始时提取需求清单。

例如：

| 需求 | 状态 | 验证证据 |
|---|---|---|
| 正常输入处理 | 已验证 | 测试 A |
| 空输入处理 | 已验证 | 测试 B |
| 资源释放 | 待验证 | 无 |
| 并发调用 | 存在疑点 | 测试 C |
| 输出格式 | 已验证 | Schema 检查 |

Agent 准备交卷时，检查：

1. 关键公开需求是否存在未验证项。
2. 最后一次相关测试是否发生在最后一次修改之后。
3. 已知失败是否得到解释。
4. 已验证结论是否仍对应当前候选。
5. 是否存在正文宣称完成但缺乏执行证据的情况。

第一阶段建议采用一次性的软提醒，限制额外预算，避免模型重复验证。

这项能力可以复用现有的：

- `TaskEvidence`
- `RepairController`
- `completion_evidence_reminder`
- `candidate_snapshot_sha256`
- Web Delivery Proof

对于 Terminal-Bench，应严格根据公开题面和运行期间可见证据建立需求清单。

**实验假设**是减少遗漏约束和提前交卷，在可控成本下提高近失任务的完成率。

---

## 6.2 Evidence-aware Context Management

### 基于证据重要性的上下文管理

当前 StellarWeaver 已经解决了不少 Token 和缓存问题。

下一阶段可以研究如何更准确地决定哪些信息值得长期保留。

我建议对上下文加入显式优先级。

| 优先级 | 内容 |
|---|---|
| 永久保护 | 用户原始任务、当前有效约束、权限状态 |
| 极高 | 失败测试、关键反例、未完成需求 |
| 高 | 当前补丁、关键函数、有效验证结果 |
| 中 | 近期工具调用、探索结论 |
| 低 | 已完成阶段的普通阅读输出 |
| 可归档 | 重复日志、旧版文件、已失效测试结果 |

当上下文接近窗口限制时，优先把低价值内容转换成可检索的归档引用。

随后模型可以通过证据 ID 按需召回。

```text
read_archived_output
recall_evidence
search_task_history
```

你已经有 `read_archived_output` 和上下文检查点，可以先发展确定性召回，再研究让模型辅助选择证据。

这也符合现有 P1.4 的规划。

[上下文管理实现](D:/PycharmProjects/StellarWeaver/src/stellarweaver/context/manager.py) · [P1.4 规划](D:/PycharmProjects/StellarWeaver/docs/HARNESS_P0_P2_PROJECT_PLAN.md:102)

---

## 6.3 Critic Phase 2

### 独立证据、隔离审查与可归因修复

我建议下一轮 Critic 按四个阶段推进。

| 阶段 | 实现内容 | 核心验证 |
|---|---|---|
| 2A | Blocking 与 verified warning 共同回传 | 主 Agent 是否真正看见重要证据 |
| 2B | 只读交付物快照隔离 | 是否降低父 Agent 解释文件带来的锚定 |
| 2C | 异构 Critic 模型 | 是否发现同模型漏掉的问题 |
| 2D | 等总预算主动修复对照 | 是否提升最终官方得分 |

其中 2A 建议先解决以下问题。

- 保留 Blocking 优先级。
- 允许携带通过校验的 Warning。
- 每条发现附带对应收据。
- 超出预算时明确展示省略数量。
- 记录主 Agent 对发现的处理结果。
- 区分确认、驳回、未验证。
- 统计额外调用与误修。

### 建议新增的 Critic 实验指标

| 指标 | 意义 |
|---|---|
| Detection Rate | 已知缺陷检出率 |
| Handoff Rate | 有效发现实际回传比例 |
| Parent Verification Rate | 主 Agent 实际复核比例 |
| Repair Success Rate | 确认问题后的成功修复率 |
| Regression Rate | 已通过候选被修改后失败的比例 |
| Unnecessary Edit Rate | 正确候选收到告警后发生无必要修改的比例 |
| Net Pass Gain | 翻盘数减去回退数 |
| Incremental Cost | Critic 与后续复核的增量费用 |

特别是你本地 `mvcc` 误修哨兵回放，收到合成告警后执行了 18 次模型调用并修改了两个文件，最终仍然通过。

这说明即便官方分数没有下降，也存在值得分析的额外修改和成本。

---

# 七、Web 工作台下一阶段应该做什么

如果单独把 Web 产品方向拿出来，我建议安排下面两个批次，并延续你之前暂缓 Web 原生 Critic 的决定。

## Web Batch 1：日常开发体验

| 功能 | 预期效果 |
|---|---|
| 运行中追加指令 | 随时纠正 Agent 的任务方向 |
| 消息队列 | 提前安排下一轮任务 |
| 实时任务计划 | 用户知道当前执行进度 |
| 实时 Diff 更新 | 提前发现不符合预期的修改 |
| 后台任务面板 | 管理构建、测试和开发服务器 |
| 单任务软预算 | 提前感知长任务费用和耗时 |
| 实验看板增强 | 查看 Critic 的实际回传、复核和增量成本 |

其中**实验看板增强可以最先做**。

目前评测器的 `trial-report.json` 已经保存了大量有价值的字段，Web 的公开报告模型主要展示 Critic 模式、运行状态、裁决和对照有效性。

可以进一步补充：

- 实际回传策略。
- Blocking 和 Warning 数量。
- 已验证的 Warning 数量。
- 是否真正注入主 Agent。
- 回传后的模型及工具调用。
- Critic 及后续修复耗时。
- 增量成本。
- 失败归因。
- 同题不同实验的对比。

这部分大概率可以限定在 Web 报告发布器、前端展示和对应测试中完成，复用现有评测产物。

[Web 实验报告模型](D:/PycharmProjects/StellarWeaver/src/stellarweaver/web/terminal_experiments.py:120) · [实验看板](D:/PycharmProjects/StellarWeaver/frontend/src/experiment.tsx:164)

## Web Batch 2：长期项目协作

| 功能 | 预期效果 |
|---|---|
| 项目记忆库 | 保存项目约束、决策与历史经验 |
| 跨会话检索 | 找回过去解决类似问题的方法 |
| 会话树 | 管理不同实现方案 |
| 技能提炼 | 将成功经验沉淀为可审核技能 |
| Web MCP | 接入可信外部工具 |
| IDE 验证回传 | 跟踪补丁最终落地结果 |
| 持久开发容器 | 支持端到端应用开发和验证 |

这部分需要重点考虑租户隔离和数据生命周期。项目记忆、历史经验和自动沉淀的 Skills 应当限定在日常开发环境，评测入口保持任务隔离。

---

# 八、未来整体推进规划

结合仓库已有的 [P0–P2 项目规划](D:/PycharmProjects/StellarWeaver/docs/HARNESS_P0_P2_PROJECT_PLAN.md)，我建议保留原来的整体方向，重新调整具体实施顺序。

| 阶段 | 核心内容 | 预期交付 |
|---|---|---|
| **阶段 0** | 当前状态收口 | 同步评测归档、配置、测试失败原因及文档 |
| **阶段 1** | P0.3 新基线 | 当前提交 fast19 完整成绩、独立留出清单 |
| **阶段 2** | Web Batch 1 | 实时追加指令、任务计划、实验看板增强 |
| **阶段 3** | 代码修复能力 | LSP、需求证据复核、长程任务收敛 |
| **阶段 4** | Critic Phase 2 | 冻结候选对照、混合发现回传、隔离审查 |
| **阶段 5** | 长任务执行能力 | 托管后台 Shell、持久开发环境 |
| **阶段 6** | 长期记忆与 Skills | 项目记忆、历史检索、经验提炼 |
| **阶段 7** | 高级 Harness 研究 | 上下文复用子 Agent、轨迹优化、容器分叉 |

## 暂时不建议投入太多精力的方向

- 大规模多 Agent 自动协作。
- 全自动自我修改 Harness。
- 在所有 Agent 入口默认启用 Critic。
- 直接扩大到 Terminal-Bench 63 题无 GPU 全量。
- 一次性重构成 DSH 式的完整插件平台。
- 过早引入复杂向量数据库和知识图谱。

这些方向都具备潜在价值，但目前缺少足够数据证明它们能覆盖新增的复杂度和维护成本。

---

# 九、我的最终建议

如果接下来由我安排 StellarWeaver 的研发顺序，我会采取两条并行主线。

### 主线 A：Coding Agent 研究能力

1. 刷新 Terminal-Bench 4.1 完整基线。
2. 建立需求与证据驱动的交卷复核。
3. 验证 Critic 有据告警回传的独立收益。
4. 研究上下文证据召回。
5. 推进隔离 Critic 与异构模型实验。

### 主线 B：日常开发产品能力

1. 运行中追加指令与消息队列。
2. 实时计划、Diff 和实验看板增强。
3. LSP 编辑反馈。
4. 托管后台 Shell。
5. 项目长期记忆与技能沉淀。

**如果只能挑三个功能马上进入开发，我会选择运行中追加指令、基于需求证据的交卷复核、LSP 语义级写后诊断。**

它们分别解决用户控制、任务完成度和代码正确性三个实际问题，又能够充分复用你已有的 Agent Runtime、工具注册表、任务证据、运行日志和 Web 工作台架构。

至于 Benchmark，我仍然建议尽快完成现有版本的 `fast19` 基线刷新。你已经积累了不少有效的局部改进，现在需要一次完整且可复现的结果，判断 StellarWeaver 整体究竟提升了多少。

本次为只读项目核查和外部一手资料调研，没有修改项目文件、启动付费模型实验或重部署服务。
