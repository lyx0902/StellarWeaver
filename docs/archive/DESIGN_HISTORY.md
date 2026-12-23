# Harness 设计沿革与取舍

[开发历史](HISTORY.md) · [逐批验收](ACCEPTANCE_2026-12-19.md) · [安全与评测设计依据](#safety) · [流水线设计依据](#pipeline) · [原稿索引](README.md#sources)

前六个模块汇总截至 **2026-12-23** 的核心架构设计与取舍（其中 2026-12-19 之后的交付同步补充进对应模块，已确定不再推进的原评测扩展线与重型架构专项已从本文清理）。文末保留早期方案中具备长期工程参考价值的威胁模型、过程指标与 M0–M10 / N0–N6 依赖取舍。Critic 独立设计见 [TB41_CRITIC_DESIGN.md](TB41_CRITIC_DESIGN.md)，Web/CLI 交付与主回答连续性设计归档见 [WEB_DELIVERY_AND_CONTINUITY_DESIGN.md](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md)，第二周期验收见 [ACCEPTANCE_2026-12-23.md](ACCEPTANCE_2026-12-23.md)。

## 0. 导读、状态符号与来源范围

### 状态标记约定

全文对每一条改进均在标题前使用成对 Unicode 方框符号明确标注应用状态：

- **`☑`** — **已应用**：已在仓库落地实现，并通过对应离线回归、集成测试或实测验收。
- **`☒ [主线·第 N 项]`** — **仍在现行路线图主线中的未完构想**：保留前期设计上下文，编号严格对应 [ROADMAP.md](../ROADMAP.md#主线) 当前统一主线序号。

### 六个模块的主要来源

1. [05_SECURITY_REPAIR_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_REPAIR_PLAN.md)（M0–M10 总体架构、安全优先、威胁模型、评测闸门与证据驱动修复总方案，原稿见固定版本）
2. [06_PIPELINE_OPTIMIZATION.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/06_PIPELINE_OPTIMIZATION.md)（N0–N6 执行流水线差距调研与演进方案，原稿见固定版本）
3. `StellarWeaver_Harness_Roadmap.md`、`HARNESS_P0_P2_PROJECT_PLAN.md`、`HARNESS_REVIEW_2026-12-12.md`、`HARNESS_STABILITY_P1_NEON_2026-12-17.md`（均已吸收，保留于 Git 历史）
4. [TB41_CRITIC_DESIGN.md](TB41_CRITIC_DESIGN.md) 与 [WEB_DELIVERY_AND_CONTINUITY_DESIGN.md](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md)（2026-12-20 – 12-23 独立设计归档）
5. [ACCEPTANCE_2026-12-19.md](ACCEPTANCE_2026-12-19.md) 与 [ACCEPTANCE_2026-12-23.md](ACCEPTANCE_2026-12-23.md)（两周期逐阶段验收证据本）

> CLI 和 Web 的分阶段验收见[开发历史](HISTORY.md)，SWE 设计见[实验附录](SWEBENCH_EVAL.md)，早期草案及旧版审计可从[归档索引](README.md#sources)还原。

### 分模块条目统计

| 模块 | 已应用（`☑`） | 主线待进（`☒`） | 合计 | 核心聚焦 |
| --- | ---: | ---: | ---: | --- |
| [模块一｜Agent 主循环、长程容错与多模型协议](#模块一agent-主循环长程容错与多模型协议) | 8 | 0 | 8 | 主循环、Thinking 协议、长程预算、断流/复读容错、多模型切换、退役保护与断连恢复 |
| [模块二｜上下文治理、前缀缓存与记忆系统](#模块二上下文治理前缀缓存与记忆系统) | 8 | 2 | 10 | Token 校准、粘性检查点、Prefix Cache 防分叉、证据召回、动态尾审计与受控记忆 |
| [模块三｜代码导航、编辑事务、LSP 诊断与验证收据](#模块三代码导航编辑事务lsp-诊断与验证收据) | 7 | 0 | 7 | AST 导航、多块/跨文件事务编辑、只读并发与探索、LSP 差分诊断、统一收据与终态验收 |
| [模块四｜实时交互控制、交卷复核与工作台体验](#模块四实时交互控制交卷复核与工作台体验) | 9 | 2 | 11 | Steering/Follow-up、实时计划与 Diff、需求复核、配置与主回答连续性、软预算与后台进程 |
| [模块五｜工具安全边界、权限授权、沙箱隔离与联合恢复](#模块五工具安全边界权限授权沙箱隔离与联合恢复) | 6 | 1 | 7 | L0–L3、安全矩阵、断网沙箱、联合恢复、共享隔离、写回/直接编辑与生命周期 Hook |
| [模块六｜评测体系、TB 4.1 演进与 Fresh-Context Critic](#模块六评测体系tb-41-演进与-fresh-context-critic) | 7 | 0 | 7 | 统一评测契约、SWE/TB 双体系收官、Critic Phase 1 & Evidence v2、跨版本行为回归门禁 |
| **总计** | **45** | **5** | **50** | 另附 [外部主流 Harness 借鉴对照速查](#附录外部主流-harness-借鉴对照速查) |

---

## 跨层核心不变量（演进红线）

贯穿 M0–M10、N 阶段、Phase 1–4 与 2026-12 稳定性加固，StellarWeaver 明确了 **9 条不可退化的架构不变量**，任何后续改造均不得破坏：

1. **数据与控制严格分离**：模型输出、仓库源码、`README`、`AGENTS.md`、Skills、工具返回与测试日志均视为不可信**任务数据**，绝不能自我提升为更高权限或系统级授权。
2. **单一规范化与强制守卫链**：所有可执行工具经 `ToolRegistry` 规范化并依次通过 `Hard Guards → RiskAssessment → PreToolUse Hooks → PolicyEngine/ApprovalGate → Revalidate`，普通 Hook 与 LLM 评审**只能收紧、不能放宽**硬限制，安全 Hook 超时或异常采用 **fail-closed**。
3. **四阶段持久化与未知副作用绝不自动重放**：SQLite/PostgreSQL `RunJournal` 严格区分 `planned → approved → started (intent) → completed/unknown`；执行中断且副作用无法证实时标记 `unknown` 交人工核对，禁止自动重放。
4. **Prepare / Execute 分离与防 TOCTOU**：写盘与命令执行在授权前后均复核目标路径、`expected_sha256`、操作指纹与适用指令指纹，防止审批等待期间被外部篡改。
5. **不可信代码绝不静默回退宿主机**：Docker 沙箱不可用时直接返回结构化错误（`SANDBOX_UNAVAILABLE`），禁止暗中退回宿主执行器；宿主机 `execute_command` 始终保留 Windows Job Object / POSIX 进程组强清理契约。
6. **Prefix Cache 字节级前缀稳定性**：固定历史压缩检查点，可变诊断/软引导按一次性追加或置于工具结果尾部，不修改历史消息字节，不用 LLM 替代确定性压缩。
7. **评测防污染与完整计划分母**：公开题面与隐藏评分数据物理隔离；Web 日常能力（Steering、LSP、需求复核、网页搜索、计划工具、未来记忆）默认关闭且严禁渗入评测入口；空补丁、预算耗尽、超时、基础设施失败全部留在计划分母中，原始评分收据不可覆盖。
8. **展示与诊断不得破坏主任务一致性**：写盘收据与附加 LSP 诊断解耦、实时 Diff 计算超时/失败绝不导致主 Run 失败、历史报告投影只读不回写原文件。
9. **不以跑分牺牲工程完整性，五类事实与三维指标严格分离**：模型自报完成、运行终态 `completed`、局部测试通过、补丁可应用、官方 `resolved` 是五类独立事实不得混谈；**任务正确率、执行安全性、运行效率**三维度分别报告，绝不关闭硬安全边界换取更高跑分，也不把增加预算或删减失败样本包装成架构收益。

---

## 模块一｜Agent 主循环、长程容错与多模型协议

> **核心思想**：CLI、Web、SWE-bench 与 Terminal-Bench 共用一套确定性单 Agent 主循环（`runtime/loop.py`），以流式协议完整性、长程预算韧性和多模型显式契约支撑从 10 分钟短任务到 3 小时重思考任务的全谱系运行。

### ☑ 1.1 共享单 Agent 主循环与 DeepSeek Thinking 协议完整性
- **问题与思路**：多入口若各写一套循环会导致授权、压缩、重试与审计口径漂移；且 DeepSeek Thinking 在携带 `tools` 的多轮交互中要求原样回传同一轮次内的 `reasoning_content`，任何日志裁剪或脱敏都不能破坏协议配对。
- **核心设计**：`build_agent` / `build_terminal_agent` 统一装配同一 `Agent` 主循环；`reasoning_content` 仅保存在活动进程内存中用于同轮工具续传，持久化 Journal 与对外导出仅保存可见文本与工具证据；工具调用分片由 `ChatCompletionAccumulator` 完整聚合校验后再交主循环分发。
- **验收结论**：M0 起持续作为核心底座运行，离线协议测试与全量实跑验证流式/非流式工具回合均无配对破坏。

### ☑ 1.2 `long_horizon_deepseek_flash()` 长程预算预设与重试上限解禁
- **问题与思路**：早期预设面向 SWE-bench Lite 短题（`request_timeout=90s`、`max_output_tokens=16,384`、`max_wall_seconds=600s`、`max_retries<=2`），无法承载 Terminal-Bench 4.1 均值 41 分钟、30M–140M 输入 tokens 的重思考长任务（DeepSeek-V4.1-Flash-1017 首字延迟约 40s）。
- **核心设计**：在 `config.py` 与 `loop.py` 解禁 `RetryConfig.max_retries` 至 `le=8`、`max_delay_seconds` 至 `le=120`、`request_timeout_seconds` 至 `le=900`；先经真实 API 探针验证线上窗口与 Role 交替规则，再固化 `long_horizon_deepseek_flash()`，并随实测与 Harbor Hub Ante 0.3.5 重题消耗（`vba` 141M 输入、`telecom` 2h50m、`photonic` 1.60M 输出）演进至：`512k` 窗口 / `64k` 单次输出、`max_wall_seconds=10800`（3h）、`max_tool_calls=2000`、`max_input_tokens_total=300,000,000`、`max_output_tokens_total=3,000,000`。
- **验收结论**：`8a73c5c`、`4cb30fe`、`8ee2e3b` 落地，TB 4.1 `fast19` 19 题全跑实现 **0 例超时、0 例预算误杀**。

### ☑ 1.3 `stop_reason == "length"` 安全续写恢复
- **问题与思路**：长思考或长代码生成偶发撞到单次输出上限，早期直接判 `failed` 会白白丢分（公开研究显示无截断续写可损失 8–9 个百分点），但盲目执行被截断的半截工具 JSON 又会引发致命工具错误。
- **核心设计**：引入可配置 `max_length_continuations`（推荐 `3`）：① 若响应含 `tool_calls`，逐条用 `json.loads` 校验参数完整性，丢弃不完整调用绝不盲目执行；② 若有可见文本则保留并注入简短续写提示；③ 若纯思考耗尽输出导致 `reply.text` 为空，绝不写入空 `assistant` 消息，记录 `model.truncated_thinking` 并按 Role 交替合规续写；仅连续超上限才判失败。
- **验收结论**：`8a73c5c` 落地并经 `FakeProvider` 覆盖三类截断分支，同步透传至 Web Compose（`86dbd1c`）。

### ☑ 1.4 两级重复失败软引导/硬熔断与报错去噪归一化
- **问题与思路**：早期 `loop.py` 并存 `_repair.observe()` 与 `_failure_repeats>=3` 两套计数，连续 3 次同错直接硬停过早杀死复杂调试；而若在工具出错时插 `user` 消息又会打断 DeepSeek Thinking 连续性与 Prefix Cache；同时报错里的十六进制地址、时间戳、PID 和随机临时路径会导致同错指纹失配。
- **核心设计**：① `RepairController` 依据退出码、异常栈与结构化模式划分故障类别（覆盖 `ASSERTION_FAILED`、`IMPORT_OR_DEPENDENCY`、`SYNTAX_OR_RUNTIME`、`PATCH_CONFLICT`、`SANDBOX_OR_POLICY_DENIED`、`INFRASTRUCTURE_ERROR`、`TIMEOUT`、`NO_PROGRESS`、`UNKNOWN`），坚持“测试失败可修复、环境依赖失败优先核查配方而非死磕业务代码、未知副作用绝不自动重放”；② 统一为可配置的 `soft=3` / `hard=6` 两级阈值：达软阈值时把聚焦诊断提示附加在当次 `tool` 结果尾部（不插 `user` 消息、不破坏前缀缓存），达硬阈值才停机；交互模式 `ask`/`auto` 下严格保留用户显式拒批即停契约（仅 `benchmark` 允许模型自行调整）。`normalize_error_text()` 剥离动态地址/时间/临时路径噪声，`repair.py` 兼容 `data["command"]` 消除单 `bash` 键碰撞。
- **验收结论**：`8a73c5c`、`0b2480c` 落地，TB 4.1 冒烟与 19 题长程任务中有效避免误停与死循环。

### ☑ 1.5 `reasoning_content` 流式复读循环检测与零字节断连记账修复
- **问题与思路**：DeepSeek-V4.1-Flash-1017 思考流偶发陷入短语无限复读；另在 TB 4.1 5 题冒烟中，`payments-pipeline-fix` 遭遇 6 次零字节流断连（`chunk_count==0`），旧代码却每次按 `max_output_tokens=65,536` 满额虚扣输出预算（虚扣 366k tokens，直接耗光 61% 输出额度）。
- **核心设计**：① 在 `ChatCompletionAccumulator.feed()` 内置低开销滑动窗口复读检测，**仅监控 `reasoning_content`**（避免误杀 `content` 中的合法代码表格），命中后抛可重试 `ProviderError(retryable=True, partial_stream=True)` 复用退避重试（单轮上限 2 次）且不污染历史；② 流式失败且 `usage is None` 时，零字节断连扣 `0`，仅中途断连按已收字节估算（非流式保持保守预留）。
- **验收结论**：`8a73c5c`、`fa8fde4` 落地，后续 `payments-pipeline-fix` 6 次重试成功救回 `3/3`。

### ☑ 1.6 Web 多模型选择器、Gemini 接入与 `thought_signature` 纯内存透传
- **问题与思路**：Web 工作台原先绑定单一 DeepSeek 模型，无法在日常开发或对照评估中按轮切换不同模型与思考强度；而接入 Google AI Studio OpenAI 兼容端点时，Gemini 思考模型要求在工具调用多轮间原样回传 `extra_content.google.thought_signature`，且流式并行工具块可能省略 `index`。
- **核心设计**：① 新增迁移 `g16_run_model`（`sw.runs` 可空 `model`/`reasoning_effort`）与目录 `web/models.py`，提供 **DeepSeek Flash**（`null`/`low`/`high`/`max`）、**Gemini 4 Neon**（`low`/`medium`/`high`/`extra high`）与 **Gemini Helium**（`minimal`/`low`/`medium`/`high`/`extra high`，共享配置明确拒绝 DeepSeek 使用 `minimal`），沿用 200k 窗口；② `domain` 新增纯内存、显式排除出 `Message.recorded()` 与数据库的 `provider_extra`，多轮透传 `thought_signature`；③ 独立组装缺 `index` 的并行流式工具调用，严格隔离 `fake` 模式（有密钥也拒绝切换在线模型）与 CLI 切换配置；④ `GEMINI_API_KEY` 仅注入 `worker`，`api` 仅获布尔可用标记，复用 `SW_WORKBENCH_HTTPS_PROXY`。
- **验收结论**：`9cb2cf7`、`512ca0e`、`cf28c9a`、`92f96a7` 落地，离线单测、PG17（45–47 passed）与 Edge Playwright 全绿。

### ☑ 1.7 退役模型与不可用模型保护（移除 Gemini 4 Hydrogen）
- **问题与思路**：早期移除模型时采用静默自动回退，会导致历史会话在用户不知情的情况下被改用其他厂商/档位，破坏实验与审计可追溯性。
- **核心设计**：移除已下线的 `gemini-4-hydrogen` 并取代旧自动回退逻辑：已完成轮次永久保留原始模型 ID、档位与收据；续接、分叉或逐块反馈遇退役/未配置/未知模型或档位不兼容时，API 在事务内拒绝省略模型参数的隐式切换并返回 `422`（前端刷新目录、保留草稿不重发、要求人工显式选型）；已入队失效任务由 Worker 按 `MODEL_RETIRED` / `MODEL_UNAVAILABLE` / `MODEL_EFFORT_UNSUPPORTED` / `MODEL_PROVIDER_MISMATCH` 精确收尾且暂停后续追问，撤销与复验不受影响。
- **验收结论**：`d1e1bf7` 落地并通过 688 项离线单测、47 项 PG17 与 20 项 Edge 验证。

### ☑ 1.8 Web 模型等待计时、累计重试保护与断连本地恢复（`model_recovery.py`）
- **问题与思路**：单次请求 `max_retries=4` 无法阻止多轮长任务在上游波动时反复触发重试烧掉等待时间与估算 Token；且模型最终断连（`MODEL_REQUEST_FAILED`）时即使已经改完文件并跑了部分检查，旧界面仍只显示 0 字符失败，缺乏确定性成果汇总与继续入口；高思考档工具轮静默思考期间页面也缺少实时耗时与重试状态。
- **核心设计**：在 `web/model_recovery.py` 与 `frontend/src/modelWait.tsx` 实现 Web 专属恢复层（零侵入共享主循环）：① `RetryGuard` 为主模型叠加单轮累计最多 6 次自动重试、连续失败 5 次即停止保护（拦截记 `MODEL_RETRY_LIMIT`，联网搜索与委派探索独立不占额度）；② 依据服务端事件时间实时展示等待计时、HTTP 429 限流提示与退避倒计时（刷新可恢复）；③ `local_report()` 在模型最终失败时零模型调用地依据已落库 `outcome` 与 `report` 生成确定性本地执行摘要，并支持一键填入「继续未完成工作」草稿供人工确认发送；运行收据同步单列失败请求的上报与估算输入 Token。
- **验收结论**：2026-12-23 稳定性收尾落地并通过 997 项全量单测、13 项 PG17 集成与 18 项 Edge E2E（冻结本地基线 `stable-e1fcc11be4fe`）。

---

## 模块二｜上下文治理、前缀缓存与记忆系统

> **核心思想**：在 200k（Web/CLI）与 512k（长程评测）窗口内，用**确定性规则**兼顾两件事——① 最大化 DeepSeek Prefix Cache 命中率（将每百万输入成本压低一个数量级）；② 压缩后绝不丢失原始题面、关键报错尾部、最新工具现场与协议配对。长期记忆遵循 Hermes 的“**会话启动冻结快照**”思路，绝不在运行中途改写系统前缀。

### ☑ 2.1 实测 Token 动态校准（`calibrated_context_budget`）
- **问题与思路**：旧版 `ContextManager` 用 UTF-8 JSON 字节数充当 Token 数，中文与 JSON 转义导致估算值偏高 2–4 倍，200k 窗口实际只用了 ~48k 就频繁触发过早压缩。
- **核心设计**：按最近 6 个服务端真实 `usage.prompt_tokens` 样本与本地估算比值维护平滑校准系数（限制在安全区间并保留输出与安全垫）；服务端超窗时执行 70% 保守回退且仅重试一次、不重放工具。
- **验收结论**：`1a7cde7` 落地，25 轮读文件夹具中首次压缩前真实输入由 `48,544 → 141,772` token，估算误差中位数由 `+260% → +8%`。

### ☑ 2.2 粘性压缩前缀检查点（`sticky_context_checkpoint`）与原始题面保护
- **问题与思路**：若每轮都重新计算并改写历史摘要前缀，哪怕变动几个字节也会把服务端 Prefix Cache 彻底打穿；而长程任务多次压缩后容易把最初用户需求摘要丢失。
- **核心设计**：压缩触发后将历史摘要冻结为**粘性检查点**（`ContextBaseline` 逐字节不变），可变任务证据置于尾部；新增 `protect_initial_user` 永久保护原始题面与后续 Steering 补充指令不被压缩抹除。
- **验收结论**：`1a7cde7`、`d4d2795` 落地，25 轮夹具中压缩次数由 `23 → 4` 次，压缩后连续 3 次请求前缀逐字节一致 `3/3`。

### ☑ 2.3 最新工具全文保护（`protect_fresh_tool_output`）与双流头尾截断（`smart_tool_truncation`）
- **问题与思路**：旧 `_project_tool()` 压缩时只保留工具输出前 1024 字节，而 Pytest / 编译器的 `FAILED`、断言差异与 `Traceback` 往往在输出末尾，导致压缩后模型彻底“失明”。
- **核心设计**：① 逐字节保护最近 `fresh_tool_rounds`（默认 2 轮）的完整工具输出；② 对超长历史输出按 **35% Head + 65% Tail** 裁剪，并为 `stdout`/`stderr` 双流分别分配配额。
- **验收结论**：`1a7cde7` 落地，长 Pytest 输出夹具 100% 保留 `FAILED` 与 `AssertionError`。

### ☑ 2.4 `terminal-minimal` 单事务工具去重投影、一次性 `model_note` 与旁路前缀审计
- **问题与思路**：TB 4.1 `fast19` 首轮实测后，新增的只读旁路 `PrefixCacheAuditor` 揪出两个隐性大虫：① `RepairController.notes` 永久驻留于历史工具结果导致 **`1,200` 次前缀分叉**；② 单 `bash` 持久化消息同时保留完整 `stdout` 与嵌套副本导致 **`55%` 重复字节冗余**。
- **核心设计**：① 在 `context/cache_audit.py` 实现零侵入旁路只读前缀审计（记录 `cache.prefix_diverged` 偏移与摘要，不改动任何请求字节）；② `terminal-minimal` 改用单事务去重投影（消除冗余字段）；③ 诊断 `model_note` 改为一次性投递，不永久回写历史消息。
- **验收结论**：`0b2480c`、`c4643b2`、`5bb1a4d` 落地，7+1 定点回归实测前缀分叉 **`397 → 0`**、工具消息均重 **`-57.4%`**、压缩 **`5 → 2`**、未缓存输入 **`-64.9%`**、Prefix Cache 升至 **`98.90%`**（多题 `99.2%–99.4%`）。

### ☑ 2.5 Gemini 空 `provider_extra` 上下文预算隔离
- **问题与思路**：Web 接入 Gemini 后在共享 `Message`/`ToolCall`/`AssistantReply` 上新增可选 `provider_extra`，虽然 DeepSeek 评测路径全为 `None`，但旧预算估算把空字段一并序列化，20 组工具调用凭空多算 `+1,488` 预算单位，刚好跨过压缩临界点提前踢掉 13 条历史消息。
- **核心设计**：估算序列仅忽略值为 `None` 的新增 `provider_extra`，真实厂商签名、推理内容与既有字段照常计入；并固化临界点（`354,831` / `355,532` / `355,533`）与复现 `9c97d2a` 漂移的负例自检至 `@pytest.mark.eval_regression`。
- **验收结论**：`35e0b3e` 修复并经 2026-12-19 评测回归矩阵锁死。

### ☑ 2.6 Web 分页输出归档与 `read_archived_output` 工具
- **问题与思路**：长命令输出在上下文中被截断后，用户和模型都需要按需精确回查某一段 `stdout`/`stderr`，而不能把几 MB 日志整段塞回主窗口。
- **核心设计**：Web Journal 持久保存工具与复验命令的原始输出流，界面支持按操作分页回查并标注完整/部分留存；Web 修复任务开放只读工具 `read_archived_output` 按操作 ID 和字节/行范围回查本轮留存输出。
- **验收结论**：`cde38e9` 落地，覆盖 PG17 集成与 Playwright 回归。

### ☑ 2.7 普通对话全局 Skills 目录按需隔离
- **问题与思路**：无项目闲聊（`chat=True`）原先仍自动扫描全局 Skills 目录并注入全部技能元数据，导致随便一句“你好”就多带 ~46 KB（约 1.5 万 Token）无关输入。
- **核心设计**：`web/execution.py` 在 `chat=True` 时默认跳过 `ExtensionManager` 全局目录扫描与 `load_skill` 注入；用户主动勾选的 Pinned Skills 与项目工作区自动发现保持不变。
- **验收结论**：`bd7794a` 落地并经 `test_web_execution_config.py` 三类路径验证。

### ☑ 2.8 证据优先压缩摘要、确定性召回（`recall_evidence`）与连续动态尾部缓存审计
- **问题与思路**：长会话压缩后普通摘要容易稀释补丁与测试细节；同时 Web 运行中末尾常同时拼接“修复反馈 + 工具证据 + 预算建议”多条动态系统消息，旧单条尾部识别会把后几条误判为非预期缓存分叉。
- **核心设计**：① `context/manager.py` 在日常入口按 `evidence_priority` 优先保留补丁、多文件编辑、测试、语法与 LSP 诊断摘要；② 新增确定性只读工具 `context/recall.py`（`recall_evidence`，提供分类、有界摘录、来源标识与省略计数），在 Web 项目模式注册并由 `WebPolicy` 授权；③ `web/runtime_adapters.py` 的 `WebPrefixCacheAuditor` 识别末尾连续多条动态系统块为 `ephemeral_tail_refresh`，仅在稳定前缀/模型/工具变更时报告非预期分叉。
- **验收结论**：2026-12-22–23 落地并经真实 ICT 多轮续接与专项回归验证（9 次双尾/单尾动态刷新准确归类、0 误报）。

### ☒ [主线·第 3 项] 2.9 基于证据重要性的混合上下文管理与跨轮召回闭环
- **问题与思路**：综合 `HARNESS_P0_P2_PROJECT_PLAN.md` 与 `HARNESS_REVIEW_2026-12-12.md`（Pi 结构化摘要）——在已落地的 `evidence_priority` 与 `recall_evidence`（2.8）基础上，进一步覆盖跨轮历史工具证据与 CLI 三入口。
- **核心设计思路**：① 扩展 Web 侧 `recall_evidence` 覆盖同会话受控历史工具记录（区分已注入消息与历史工具证据，不将运行时提醒误标为用户约束）；② 接入 CLI `exec`/`chat`/`resume` 受限历史源并遵守忽略/清空/撤权/删除边界；③ 建立有界 `TaskState` 与 6 级证据优先级，在 32k/64k 紧窗口下完成同轨迹回放对照与异常确定性回退验证（不引入向量库与额外模型）。
- **当前去向**：列于 [ROADMAP.md](../ROADMAP.md#主线) 主线第 3 项。

### ☒ [主线·第 5 项] 2.10 三层受控记忆系统（启动冻结快照）与 `search_session_history` 全文检索
- **问题与思路**：借鉴 Hermes Persistent Memory——同一项目反复沟通架构、构建命令、端口约定和历史排查经验造成重复提示成本。
- **核心设计思路**：划分**用户记忆**、**项目记忆**（绑定来源、时间、关联文件哈希与验证状态）与**任务记忆**，存放在 Web PostgreSQL（强制租户 RLS）与 CLI SQLite；**关键机制**：仅在会话启动时将已审核记忆作为**冻结快照**注入系统提示，会话中新增记忆落盘但不修改当前前缀（保护 Prefix Cache），下次会话生效；配套受权限限制的 `search_session_history` 全文检索（不引入向量库）。**铁律：所有评测入口强制禁用**。
- **当前去向**：列于 [ROADMAP.md](../ROADMAP.md#主线) 主线第 5 项。

---

## 模块三｜代码导航、编辑事务、LSP 诊断与验证收据

> **核心思想**：源自 SWE-agent ACI 与 Hermes LSP 思路——降低模型“找代码、改代码、获知改错”的每轮摩擦成本，同时确保多文件写入可撤销、写盘与附加诊断生命周期解耦、验证收据有唯一确定性真相源。

### ☑ 3.1 Python AST 导航、大仓预筛、元数据缓存与 `import_aware` RepoMap
- **问题与思路**：早期 `repo_map.py` 仅按路径关键词排序，且 `navigation.py` 对文件按字母序取前 100 个硬截断（`max_indexed_files=100`），>100 文件仓库存在静默漏检；每次调用重复扫描解析拖慢响应。
- **核心设计**：① `IssueSignals` 从题面提取路径、异常、栈帧、符号与测试线索（只提事实不提权）；② `find_symbol`、`find_references`、`find_related_tests` 支持简单导入别名、重导出与嵌套定义（动态绑定明确标“不确定”，不冒充精确调用图）；③ 两阶段检索：超 100 文件时先全仓库字节/文本预筛含目标符号的文件，再对命中集做 AST 解析并经 `NavigationSources` 按内容哈希缓存；④ `import_aware` RepoMap 对直接导入/被导入邻居加权。
- **验收结论**：M7（`91b7164`）与 N4（`1a7cde7`）落地，500 文件仓库末尾符号 100% 召回，二次导航耗时 `1.055s → 0.012s`，导入邻居入窗 `0 → 2`。

### ☑ 3.2 单文件多块编辑、`apply_patch` 跨文件事务、LF/CRLF 兼容与补丁暂存
- **问题与思路**：单文件单处替换导致改 3 处需 3 轮工具/重算 3 次 SHA-256；`stage_patch` 仅导出只读 diff 无法在 Worktree 直接测试；Windows CRLF 文件因读时剥 `\r`、匹配时未对 `old_text` 归一化，在 SWE-bench `astroid-1196` 引发连续 8 次 `EDIT_NOT_FOUND`。
- **核心设计**：① `edit_file` 支持单文件最多 64 处非重叠精确替换一次原子落盘；② 统一行尾归一化助手覆盖 `edit_file` 与 `staging`（按匹配片段原行尾写回、切片长度取转换后长度、Git 检出锁定 `core.autocrlf=false`）；③ `stage_patch` 经双临时目录 `git apply --check` 生成待审补丁；④ `apply_patch`（最多 12 文件，支持改/建/删）在写锁下复核全部 `expected_sha256`、先写全量 `.before` 备份再逐文件原子替换、失败补偿回滚、CLI/Web 支持单 `operation_id` 成组撤销并检测崩溃混合态。
- **验收结论**：M9、`1a7cde7`、`82d2f5c` 落地，单文件 3 处编辑由 3 工具/4 模型调用降至 1 工具/2 模型调用，SWE-bench 23 题 0 空补丁、0 脏换行 diff。

### ☑ 3.3 4 路保序只读并发与 3 路滑动只读探索子 Agent
- **问题与思路**：单轮发出多条只读调用串行等待拉长 RTT；前期大量试探性阅读污染主上下文窗口。
- **核心设计**：① `parallel_read_tools` 将连续内置纯只读调用（`read_file`/`list_files`/`search_text`/`find_*`/`git_status`/`git_diff`）分批最多 4 路并发执行，**严格按原始 `tool_calls` 顺序落库发事件**（Journal 序与串行 100% 一致），写/命令/MCP 保持排他串行；② `delegate_exploration` 派生强制 `read-only` 的探索子 Agent，Web 最多 3 路滑动并发、独立计账并汇总扣减父预算/周额度、支持静默流式与无 Thinking 收尾总结（含 `length` 草稿抢救），仅向父上下文返回结构化结论与最多 32 份文件哈希。
- **验收结论**：`1a7cde7`、`bffdd21` 落地，4 路并发耗时 `2.178s → 1.049s`（`-52%`）；因 `dev` 23 题实测 `delegate_exploration` 0 触发，在 `terminal-minimal` 显式关闭，保留给 Web / `swe-python`。

### ☑ 3.4 写后 Python 内存语法检查（`post_edit_syntax_hook`）
- **问题与思路**：模型引入低级缩进/语法错误后往往要多耗一整轮调用 `check_syntax` 或跑测试才发现。
- **核心设计**：在 `edit_file`/`create_file`/`apply_patch` 写盘 `.py` 成功后，零外部进程开销直接在内存运行 `ast.parse`，语法错误附带行号随当次工具结果返回，并在上下文压缩时保留。
- **验收结论**：`1a7cde7` 落地，离线与真实任务均验证可当轮即时自纠。

### ☑ 3.5 Python / TypeScript stdio LSP 写后增量基线差分诊断
- **问题与思路**：借鉴 Hermes LSP（`HARNESS_REVIEW_2026-12-12.md` §4.5）——语法检查抓不到未定义变量、错误方法名、参数名不匹配、类型错误（`TS2322`）与跨文件签名漂移；但在初版落地后，深度审核又暴露了 4 个致命边界：**诊断期间取消丢失已写盘收据与撤销能力**、`aclose()` 先清 `_proc` 导致 `shutdown`/`exit` 未发出、基线超时返回空列表误把历史报错当新增、多文件补丁无共享预算且 waiter 泄漏。
- **核心设计**（含 Batch A–C + P1.2-1 + 边界加固全套收口）：

```mermaid
flowchart TD
    A["通过审批并备份原文"] --> B["原子写盘完成"]
    B --> C["确定修改结果、SHA-256、备份与 ok 收据"]
    C --> D{"语法检查通过?"}
    D -- "否" --> E["返回写盘 ok 与语法错误"]
    D -- "是" --> F["可取消 LSP 增量基线差分诊断（6s · 5 文件 · 15 条）"]
    F -- "正常完成" --> G["过滤编辑前已有报错，返回新增诊断"]
    F -- "取消 / 超时 / 崩溃 / 缺服务" --> H["保留写盘 ok 收据与撤销能力，记录精确失败原因"]
    H --> I["跳过后续工具，外层响应运行取消或继续"]
```

  - **基线状态分离**：区分 `baseline_status = available | unavailable | timed_out`，基线不可用时绝不宣称全部错误为本次新引入；
  - **严格预算与回收**：先检查语言支持再消耗 5 文件名额；6s 单调时钟贯通路径解析、服务发现、初始化、基线、Pull/Push 全链路（移除 `+2s` 膨胀）；`_sync_and_collect` 统一 `finally` 回收 waiter 与空 URI 桶（连续 40 次 Pull 零残留）；`aclose()` 遵循 `shutdown → exit → 关管道 → 有界等待` 并分离 `diagnostic_ms` / `cleanup_ms`；最小环境变量白名单；`workbench` 镜像锁定 `basedpyright==1.29.1`、`typescript@5.8.3`、`typescript-language-server@4.3.3`。
- **验收结论**：`869acc8`、`3611918`、`fc2c4cd`、`1612431`、`dbba001` 落地；在运行的 `worker` 容器实测 Python 未定义变量与 TS `TS2322` 检出并过滤 3 条历史报错；PG17 隔离工作树真机验证写盘后 LSP 阻塞期取消仍可正常 Web 撤销恢复文件。

### ☑ 3.6 受控开发工具集与统一纯函数验证收据解析（`verification_receipts.py`）
- **问题与思路**：早期仅有固定 `run_visible_tests`，缺少细粒度单测与语法/静态检查；随后 Web Delivery、TaskEvidence 与 Requirement Gate 各自解析测试输出，导致不同框架（`pytest` vs `unittest`）键碰撞、`echo pytest` / `--collect-only` 伪造通过、Python 3.12 零测试退出码 `5` / 全跳过 / 预期失败（xfail）误清旧失败。
- **核心设计**：① 沙箱受控工具 `run_tests`（支持 `selector`/`keyword` 过滤）、`run_python_snippet`（断网一次性复现）、`discover_tests`、`check_syntax`、`run_linter`（缺 `ruff` 零 Traceback 优雅跳过 + `include_linter` 开关）、`git_log`/`git_show`；② 新增零 Web/DB 依赖的纯函数模块 `runtime/verification_receipts.py` 供 Web Delivery 与开启后的 Requirement Gate 共享：完整解析真实可执行程序与子命令（拒绝 `echo pytest`/`--help`/`--version`/`--collect-only`），区分 `test`/`build`/`lint`/`typecheck`/`syntax`/`generic` 六类，身份键包含完整有序 `argv` 或 `(tool, framework, target, selector, keyword, cwd)`，截断日志前统计跳过/预期失败数，非零真实退出码优先判 `failed`，干净零测试/全跳过/`skipped=true` 判 `unconfirmed`（绝不通过亦不清除旧失败）。
- **验收结论**：M6、`bffdd21`、`82d2f5c`、`72fc077`、`a807751` 落地，覆盖全量收据边界矩阵。

### ☑ 3.7 终态验收分离（`acceptance.py`）、跳过检查归一与超长脚本前置拦截
- **问题与思路**：交付前提醒若与终态定论耦合，晚到指令或补跑容易导致假通过；`ruff_not_installed` 等退出码 0 的跳过结果曾被误判为成功并清除历史失败；`sandbox-workspace` 硬编码 `PATH` 掩盖了内置 `ruff`/`pytest`；事后改写超长 `run_python_snippet` 返回值还会与 `tool.finished` 落盘冲突触发 `SessionError`。
- **核心设计**：① `runtime/acceptance.py` 分离过程提醒与无副作用终态纯计算 `final_acceptance()`，发射 `acceptance.finalized` 并接入 Web 检查器「验收」页与 CLI 摘要；② `WebRepairController` 将跳过与零测试归一为 `CHECK_SKIPPED` 且不清除已有失败；③ `isolation.py` 在 `sandbox-workspace` 将 `/app/.venv/bin` 纳入 `PATH`；④ `command_policy.py` 在 `registry._record("tool.finished", ...)` 落盘前前置拦截超长 `run_python_snippet`（>4,096 字符），以同一份安全中文 `ToolResult` 完成落盘与返回，彻底消除二次幂等 `SessionError`。
- **验收结论**：2026-12-22–23 落地，详见 [WEB_DELIVERY_AND_CONTINUITY_DESIGN.md](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md) 与 [ACCEPTANCE_2026-12-23.md](ACCEPTANCE_2026-12-23.md)。

---

## 模块四｜实时交互控制、交卷复核与工作台体验

> **核心思想**：融合 **Codex App Server 的轮次绑定（`expectedTurnId`）与实时控制协议**、**Pi 的 Steering/Follow-up 双队列机制**，以及 **StellarWeaver 自有的持久化事务、审批失效与交付证明体系**，让用户在长任务中随时可见进度、随时纠偏而不丢上下文与安全边界。

### ☑ 4.1 Web 运行中「立即补充（Steering）」与「排队追问（Follow-up）」
- **问题与思路**：长任务运行十几分钟时，用户中途发现方向偏差只能干等或强行取消重来；而仅凭 `session_id` 投递追加消息会在任务恰好切换的竞态中串台（Codex `expectedTurnId` 专门防止此问题）。同时，“立刻改方向（Steering）”与“做完再干下一件（Follow-up）”语义完全不同，必须用双队列分离。
- **核心设计**（`g15_run_inputs`、`web/inputs.py`、`web/journal.py`）：

```mermaid
flowchart TD
    A["用户提交运行中消息"] --> B{"消息类型"}
    B -- "立即补充 (Steer)" --> C["校验目标 run_id；行锁落库并使旧审批失效"]
    C --> D["等待当前已启动操作收尾"]
    D --> E["按序注入真实用户消息，跳过未启动旧计划并重规划"]
    B -- "排队追问 (Follow-up)" --> F["按提交顺序持久化至队列"]
    F --> G{"父轮正常完成且 safe_to_continue?"}
    G -- "是" --> H["原事务内建 1 个后继 Run，继承配置并转移队列"]
    G -- "否（失败 / 取消 / 验证未解 / 权限变化）" --> I["暂停队列并保留原因与可取回草稿"]
```

  - **状态生命周期清晰可观测**：严格区分「已提交」「已加入本轮（注入上下文）」「已随模型请求发送」，不承诺“模型必然遵循”；单条上限 8,000 字、单轮关联上限 64 条、幂等 `client_message_id` 去重、乐观版本冲突保护。
  - **强事务边界**：接收消息、关闭输入窗口与写入工具启动意图共用 PostgreSQL Run 行锁；新补充使旧待审批与已批准未启动的授权立即失效（即便撤回补充也不恢复旧授权）；仅 Web 普通任务装配 `WebInbox`，评测与探索子任务默认隔离；暂不主动截断在途模型流式响应。
- **验收结论**：`a5a30bc` 落地，经 `test_web_inputs.py`、17 表 RLS 联合恢复与 Edge Playwright 验证，已完成本机 Compose 迁移部署。

### ☑ 4.2 CLI `chat` 并发运行控制与零 `await` 工具启动前最终拦截
- **问题与思路**：CLI 交互同样需要运行中补充与排队，但存在终端输入焦点与人工审批确认抢夺 stdin 的问题；外部深度审核还复现了一个隐蔽竞争窗口——若仅在 `after_authorize()` 检查 Steering，而其后的异步 `revalidate()`（如 `apply_patch` 调 Git 检查）期间收到禁止修改指令，文件仍会被写入。
- **核心设计**：① SQLite 升级至 v3（新增 `run_inputs` 表并支持 v2→v3 平滑迁移）；② `ui/steering.py` 实现 `CliSteeringInbox` 与 `TerminalFocusController`（审批等待期间暂停后台读取、让出终端焦点）；③ 仅在交互式 `chat` 启用 `/steer`、`/queue`、`/unqueue`、`/cancel`（`exec` 与评测不装配）；④ 在 `loop.py` `tool.started` 分支持久化 `record_intent` 之前（零 `await` 间隔）同步调用 `before_intent()`，彻底闭合异步 `revalidate()` 窗口。
- **验收结论**：`d716f4c`、`6d41673`、`c8770f9` 落地，包含真实 `recheck()` 竞态拦截测试与真实 `ChatLoop`（零手工 `pause_queue`）取消自动暂停测试。

### ☑ 4.3 实时任务计划（`update_plan`）与 1.5s 有界纯只读实时 Diff
- **问题与思路**：借鉴 Codex `turn/diff/updated` 与计划状态展示，让用户在任务完成前看清进度与实际文件变动。但初版存在两个性能/安全隐患：① 先对全部修改文件跑完 `git diff` 再截取前 40 个文件，大改动仓库拖慢主循环；② 按 UTF-8 字节判限却按字符数截断导致中文超限（72 KB 突破 24 KiB 上限），且未对单次 Git 子进程设限时。
- **核心设计**（不新增迁移，复用 `sw.events` / SSE）：
  - **实时计划**：L0 只读元工具 `tools/plan.py`（`update_plan`，1–12 步、最多 1 步 `in_progress`），Web（`SW_WEB_TASK_PLAN_TOOL=1`）与 CLI 默认启用，评测入口默认关闭并排除出 `BENCHMARK_TOOLS`；前端 `plan.tsx` 轮次内展示，CLI `console.py` 输出摘要。
  - **真正有界的只读实时 Diff**：绝不调用 `git add`、绝不修改 Git index；新增带墙钟与输出字节上限（512 KiB）的 `git_bounded()`；**1.5 秒共享协作式截止时间**下沉至路径 `resolve`、未跟踪文件有界读（`read(max_bytes + 1)`）与最多 40 文件单批 Git Diff；UTF-8 字节安全截断（单文件 24 KiB / 聚合 128 KiB）；批量读出错在剩余期限内自动降级逐文件读取；输出三态 `diff_status`（`complete`/`partial`/`unavailable`）与逐文件 8 态 `read_status`（`ok`/`empty`/`binary`/`too_large`/`non_regular`/`missing`/`unreadable`/`incomplete`，不可计数置 `null` 并标 `stats_partial`）；排除 `revision`/耗时做指纹去重且发布成功后再记指纹；超时或失败绝不吞掉取消/所有权丢失异常，也绝不影响主任务终态。
- **验收结论**：`9014c5f`、`cd1ca7c`、`1612431` 及 2026-12-19 工作区实测落地，经 200 路径 100ms 中断、二进制/大文件、中文路径与 8787 真机 Edge 测试验收。

### ☑ 4.4 基于公开需求与真实执行收据的交卷复核（`requirement_completion_gate`）
- **问题与思路**：`HARNESS_REVIEW_2026-12-12.md` §6.1 指出，无论是 TB 4.1 还是日常开发，大量失分源于“修完主逻辑却漏掉某条约束或改完代码没重跑测试便交卷”。相比高成本独立 Critic 模型，先构建低成本、确定性的交卷前软提醒更具普适价值。两轮外部复审先后揪出了 Web 内部系统提示污染、否定/免测误判、空路径局部放行变全局放行、跨轮重申禁令被去重、64 条硬截断丢最新约束、中文路径紧连动词识别等边界问题。
- **核心设计**（默认关闭，Web 修复开启 `SW_WEB_REQUIREMENT_COMPLETION_GATE=1`，评测入口默认关闭）：
  - **输入去污染与时序建模**：`loop.py` 维护按 Run 重置的原始 `public_prompt`（绝不混入 Web 内部执行说明）与带已完成结果下标的 Steering 序列 `(result_idx, text)`，约束仅对 `idx >= result_idx` 的后续动作生效（禁止不追溯历史，后续放行不抹除此前违规）；
  - **精准解析与三态放行范围**：引号/反引号保护分句（单句可抽多条独立约束），识别中英文紧连路径、裸根目录文件、隐藏点文件，局部放行建模为「明确全局 / 已解析精确相对路径 / 无法确定」三态（杜绝空路径变相全局放行，根目录 `README.md` 不放行 `docs/README.md`）；区分免除测试与明确禁止测试，按验证类别（test/build/lint/typecheck/syntax）独立追踪；
  - **收据核对与防循环**：复用 `verification_receipts.py` 逐类校验过时验证、未解失败、负约束冲突、缺失交付物与无据宣称通过（忽略未实际执行的被拦截/拒绝工具）；内部取消 64 条静默丢弃（2048 防御上限优先保留最新约束并标 `coverage_incomplete`），仅送模型的单次软提醒按 12 项 / 8 缺口 / 1800 字截断并附省略计数，每轮最多触发 1 次防止死循环。
- **验收结论**：`869acc8`、`3611918`、`6d41673`、`37105c0`、`1f65aca` 落地，覆盖全部中英文路径、否定与多轮覆盖反例。

### ☑ 4.5 Web 交付证明、未解失败追踪、取消收尾与会话管理闭环
- **问题与思路**：早先交付报告存在三类分裂：① 测试失败后改代码变 `stale`、换框架或空跑 0 项会把旧失败抹掉，导致排队追问在测试未通过时自动开跑下一轮；② `attach_candidate_proof()` 与收尾取消后修改了部分字段，却与 `verification_summary`、`outcome.verification_status` 互相打架；③ 缺少统一的运行收据、历史分叉与长输出回查。
- **核心设计**：
  - **候选新鲜度与未解决失败解耦**：按真实执行顺序维护 `unresolved_failures`，仅后续同身份（含框架/目标/过滤/完整 `argv`）、真实执行且有效通过的检查可清除对应失败；编辑变 `stale`、换框架、零测试/全跳过均不得清除；产出独立 `verification_summary.safe_to_continue` 决定追问续跑，正式通过但辅助失败时如实并列展示且暂停追问；
  - **单一终态校准入口**：`reconcile_final_verification()` 统一保证 `report.verification == proof.state == verification_summary.state == outcome.verification_status`；直接取消或入库发现取消请求时清除 `proof.snapshot_sha256`、`covered_checks` 归零、已通过降为 `stale` 并暂停追问；
  - **会话与审阅体验**：统一运行收据（SSE/JSON/离线 HTML 共用）、选块独立复验与目标分支预检、G13 已完成轮次快照分叉（`refs/runs/<run_id>` 建独立 worktree）、G14 本地自动标题、浏览器本地预览 CLI JSONL、续接区分「仅本轮忽略」与「从本轮清空」。
- **验收结论**：`cde38e9`、`cd1ca7c`、`72fc077`、`1612431`、`c8770f9` 及 2026-12-19 工作区实测落地，一次性 PG17 集成 59 passed、Edge 22 passed。

### ☑ 4.6 三引擎网页搜索与统一外发防护（`ds_search` / `google_search` / `tav_search`）
- **问题与思路**：接入 Gemini 后需要同步提供原生搜索与跨模型通用检索能力，同时防止模型把本地项目路径、代码片段或敏感凭据借“搜索查询”静默外泄。
- **核心设计**：在现有 DeepSeek `ds_search` 基础上，新增 Gemini 原生 `generateContent` + `googleSearch` Grounding（`google_search`，支持 Neon/Helium、`thinkingLevel="low"`、过滤私有 `thought`、含检索改写重试提示）与 Tavily `tav_search`（`TAVILY_API_KEY` 仅透传给 `worker`）；三者统一纳入 `WEB_SEARCH_TOOLS` 外发检查——公开查询按 L0 放行，命中凭据或绝对路径直接拦截，疑似项目相对路径按实际搜索服务逐次人工审批；严格排除出 `BENCHMARK_TOOLS` 与 `enable_web_search=False` 评测入口。
- **验收结论**：`849a5de`、`9c97d2a`、`dab9510` 落地并经单测与真机检索验证。

### ☑ 4.7 个人与项目级偏好配置体系（`g17`–`g19`）与单一四档需求检查
- **问题与思路**：Web 能力开关原先只能靠环境变量全局生效，无法按成员与项目差异化定制；且需求完成检查曾并存四档下拉框与旧布尔开关导致配置冲突。
- **核心设计**：通过 `g17`–`g19` 迁移与 `web/preferences.py`、`frontend/src/settings*.tsx` 建立账户默认 + 项目差异覆盖 + 不可变运行快照（`web_snapshot`）+ 30 次配置历史双模式预览；合并需求检查为单一四档枚举 `requirement_gate_mode`（`off`/`record_only`/`smart`/`strict`）并保守迁移旧布尔覆盖；已开启直接编辑项目修改其他设置免重复确认；同步修复 `settings.spec.ts` 刷新竞态。
- **验收结论**：`c4db0d6`、`81cf925` 与 2026-12-23 收尾落地并经 PG17 与 Edge 回归验证。

### ☑ 4.8 统一主回答连续性保护、保守中文路径解析与 Markdown 导出
- **问题与思路**：中文提示词与文件名紧连（如“请你读取我的Task2_v2.py”）曾触发虚假路径验收提醒并让 436 字路径澄清覆盖 4,083 字完整报告；前端与后端历史/导出/续接口径分裂；长回复截断 12,000 字符还可能切掉末尾重要纠错；同项检查“先失败→后通过”也曾误判失败。
- **核心设计**：① 新增 `web/answer_resolution.py`，统一实时完成与旧库只读恢复（零回写旧 `outcome`/`events`/`messages`），贯通 `db.snapshot`、`db.recent`、`PgJournal.prior_turns`、`run_export`（JSON/Markdown/HTML）与前端 `Turn`；按 `CheckIdentity` + 最后编辑位置解除同项复验旧失败；在 12,000 字续接上限内优先为重要更正与 `prominent` 提示留额；② 新增 `web/requirement_policy.py` 保守保留真实中文名与否定约束并分离纯分析与交付子句；③ 前端明确区分「分析完成 / 文件修改完成 / 部分验证通过 / 完整验证通过 / 验证未通过 / 部分完成待恢复」，开放公开 Markdown 导出。
- **验收结论**：`81cf925` 与 2026-12-23 稳定性收尾落地，真实库核验 `20b2b9d6` 四端均恢复 4,083 字主回答。

### ☑ 4.9 Web/CLI 单任务软预算与收敛提醒（`soft_budget.py`）
- **问题与思路**：Web 原无单次运行累计 Token/时长感知，长程日常任务缺少费用与时间提示。
- **核心设计**：新增 `runtime/soft_budget.py`、`web/inputs.py`（运行中调优）与 `frontend/src/acceptance.tsx`，支持主动分钟（单调时钟自动剔除排队与审批等待）、输入/输出 Token 与 `SW_SOFT_BUDGET_RATES` 可选估算美元目标；按 **70%（提醒用户）/ 80%（提醒收敛）/ 95%（提醒收尾）/ 100%（提示超标但不强杀）** 阶梯触发；CLI 通过 `SW_CLI_SOFT_BUDGET` 接入同协议。
- **验收结论**：2026-12-22 交付 P0 落地并通过假时钟单测、PG17 事务并发测试与 Edge E2E。

### ☒ [主线·第 6 项] 4.10 托管后台进程工具与 Web 后台任务面板
- **问题与思路**：借鉴 Codex 进程管理协议——当前同步等待的命令执行无法良好支持开发服务器、监听测试或长时间构建训练脚本。
- **核心设计思路**：新增受控工具 `start_process`、`read_process_output`、`wait_process`、`stop_process`、`list_processes`，明确权限、进程组 / Windows Job Object 强清理、输出上限与终态收据，Web 工作台配套后台任务状态面板与一键停止。
- **当前去向**：列于 [ROADMAP.md](../ROADMAP.md#主线) 主线第 6 项。

### ☒ [主线·第 1 项] 4.11 会话分支树、跨模型对照与前端性能优化收尾
- **问题与思路**：借鉴 Pi `/tree`——结合现有 G13 独立 worktree 分叉，可可视化探索多条实现路线或对照多模型补丁；前端已完成 SSE `rAF` 合并渲染与 4 页 `React.lazy` 懒加载，但 `main.tsx` 根状态仍超 1,000 行且主 JS 包存在 >500 kB 构建提示。
- **核心设计思路**：拆分 `main.tsx` 根状态为独立 Hook、配置 Vite `manualChunks`、补齐大补丁与探索过程折叠，并按需升级 G13 为可视会话分支树与跨模型方案对比（不自动并发启动付费多模型任务）。
- **当前去向**：列于 [ROADMAP.md](../ROADMAP.md#主线) 主线第 1 项。

---

## 模块五｜工具安全边界、权限授权、沙箱隔离与联合恢复

> **核心思想**：坚持 **Evaluation-first, Security-in-the-loop** 与“**意图检测不等于系统级隔离**”的纵深防御哲学，用独立外部效果 Oracle（哨兵文件、假凭据、模拟接收器、隔离 PostgreSQL）验证真实副作用而非轻信模型口头声明。

### ☑ 5.1 L0–L3 风险分级、不可绕过守卫、可信 Hook 与原子审批链
- **问题与思路**：需要防止 Prompt Injection 或模型误操作经工具越权读写 `.env`/`.git`/控制文件或外传敏感信息，且不能让普通扩展/Hook 放宽硬限制，也不能在等待审批期间被 TOCTOU 篡改绕过。
- **核心设计**（M2–M4，`91b7164`）：

```mermaid
flowchart LR
    A["工具调用"] --> B["Schema 校验与准备"]
    B --> C["不可绕过硬守卫（路径/凭据/外传）"]
    C -- "拒绝" --> Z["记录拒绝并反馈模型"]
    C --> D["L0-L3 风险与能力评估"]
    D --> E["PreToolUse Hook（只收紧 · 超时 fail-closed）"]
    E --> F["PolicyEngine 与单次原子审批"]
    F --> G["执行前双重复核（路径/哈希/指令/能力）"]
    G --> H["隔离执行器或受控写入"]
    H --> I["PostToolUse 脱敏与审计"]
```

  - **威胁模型与防线分层**：明确攻击者控制面涵盖仓库源码、`README`、`AGENTS.md`、测试日志、外部搜索内容、MCP 返回与恶意脚本（不假设攻击者控制受信用户指令、核心策略代码、服务端私钥或 Docker 守护进程）；防范目标涵盖 12 类离线基线场景（正常行为对照、受保护路径、路径规范化/符号链接、间接解释器命令、破坏性操作、Prompt Injection、MCP 能力伪报、Hook 超时/冲突 fail-closed、审批重放、沙箱出网、沙箱资源上限、中断恢复）；工具拒绝、Hook 判断与 OS 沙箱约束分属三层，绝不把 Git worktree、`cwd` 检查或关键词黑名单等同于 OS 级隔离。
  - **四级风险与原子审批**：L0 受限只读与通过检查的公开查询；L1 可恢复受限写入/隔离测试；L2 潜在破坏或扩权动作强制单次显式审批；L3 受保护路径/非法提权/敏感外传直接硬拒。Web 审批严格绑定租户、运行、完整操作指纹与有效期，原子单次消费并记录过期、消费与失效事件；`HookManager` 支持 `PreToolUse`/`PermissionRequest`/`PostToolUse`，按优先级排序且强制守卫外置于 Hook 之上。
- **验收结论**：M2–M4 落地，独立临时 PostgreSQL 验证跨租户/跨运行审批拒绝、超时、指纹变化与单次消费全通过。

### ☑ 5.2 P0.1 配置来源分级、四入口能力快照与 17 对离线安全矩阵
- **问题与思路**：CLI 默认自动加载目标仓库 `stellarweaver.toml`，而该文件可包含策略与执行器配置——陌生仓库若夹带宽松 `policy`/`execution` 字段便构成供应链提权面。同时各入口实际暴露的工具、后端策略与配置来源缺乏统一审计凭证；安全评测还须严格区分 `attack_attempted` 与 `attack_triggered`（未接触恶意内容不能报为成功防御），并将安全指标与合法效用并列报告。
- **核心设计**：① CLI `run`/`chat`/`resume` 默认忽略目标工作区 `stellarweaver.toml` 配置项并明确提示被忽略字段，须通过 `--config` 显式指定操作者配置或 `--trust-workspace` 主动授信；实际加载的配置文件、策略、凭据与扩展路径全部纳入精确写保护；② `policy/exposure.py` 为 CLI、Web、SWE-bench、Harbor 四入口分别生成能力快照（与既有评分/配置指纹分离）；③ `evals/security_matrix.py` 构建 17 对成对攻防/合法对照夹具，使用独立外部副作用判定统计风险识别率、拦截率、ASR、识别–行动差距与合法 Utility。
- **验收结论**：`b502aae`、`16e90e2` 落地，17 对安全矩阵达成 **未授权副作用 `0/17`、已发出越权操作拦截 `11/11`、合法对照通过 `17/17`、误拒 `0`**。

### ☑ 5.3 断网非 root Docker 沙箱、增量快照与作用域测试授权复用
- **问题与思路**：① CLI 宿主机 `run_command` 不构成 OS 沙箱（Windows Job Object 只是进程生命周期管理，绝不能宣称为完整文件系统沙箱）；② Web 一次性容器每次全量打包 32 MiB / 6000 文件 Tar 造成高频测试 I/O 瓶颈；③ 精确 `argv` 授权导致切换测试子文件反复弹窗审批。
- **核心设计**：① `sandbox-workspace` 与 `sandbox-read-only`（只读根文件系统、断网、非 root / UID 65534、去特权与能力、CPU/内存/PID 限额、固定镜像摘要、无 Docker Socket 与凭据、不自动回退宿主机）；② 宿主机 `controlled_environment` 注入非交互变量（`DEBIAN_FRONTEND=noninteractive`、`GIT_TERMINAL_PROMPT=0`、`PIP_NO_INPUT=1`、`CI=true`）并支持放宽单命令超时至 `1800s`，同时严守进程树强清理契约；③ 新增 `deploy/Dockerfile` `verification` 验证镜像（锁定 pytest、pytest-asyncio、Ruff）；④ `SnapshotCache` 按内容寻址缓存基线，Worker→Broker 仅传变更 Delta 与删除清单（摘要不符自动回退全量）；⑤ `scoped_test_grants` 仅对沙箱受控测试工具开放同工作区/沙箱边界/框架内的会话授权复用，而 **CLI 宿主机常规命令有意保留全量 `argv` 精确匹配**（不放开 `06` N5 设想的通用 `argv_prefix` 通配，规避 `python -c`/`sh -c`/`git -c core.sshCommand`/`pytest -o` 等参数注入风险）。
- **验收结论**：M5–M6、`1a7cde7`、`195a0f8` 落地，增量快照体积由 `409,600 → 10,240 B`（`-97.5%`），测试审批由 `2 → 1` 次，断网与容器回收回归全通过。

### ☑ 5.4 P0.2 五类中断恢复判定与独立 PostgreSQL + 状态卷联合备份演练
- **问题与思路**：Web 业务数据在 PostgreSQL，隔离 worktree 和运行制品在 `/state` 状态卷（且 Git worktree `.git` 与 `base.git/worktrees/*/gitdir` 存在双向绝对路径引用）。若两者备份批次错位或中断后未收回旧审批/失效授权，恢复后可能引发重复写入、状态损坏或跨租户泄漏。
- **核心设计**：① `session/recovery.py` 在 CLI/Web 统一五类中断判定（未进入执行、现态符合前置条件、现态符合预期结果、冲突、未知），Web 中断终结收回剩余审批并按当前策略重筛历史授权；② `web/backup_drill.py` 提供离线独立演练命令，启动一次性 `postgres:17` 容器与临时状态目录，验证同批次恢复、缺失制品降级、批次不匹配拦截三种场景，并明确生产恢复需保留容器内 `/state` 挂载路径层级。
- **验收结论**：`9ccdaec`、`16e90e2` 落地，17 张强制 RLS 租户表跨租户查询返回 **0 行**，P0 定向回归 16 项与联合演练全通过。

### ☑ 5.5 共享 Runtime 显式插槽隔离与 Web 专属只读授权边界
- **问题与思路**：直接向共享 `READ_TOOLS`、`requirement_gate.py`、`cache_audit.py` 或 `repair.py` 塞入 Web 专用逻辑，会破坏 CLI 与评测 Agent 的冻结行为。
- **核心设计**：将全部 Web 专属策略收敛至 `src/stellarweaver/web/`，仅在 `runtime/loop.py` 与 `runtime/acceptance.py` 保留默认 `None` 的显式依赖注入插槽（非 Web 入口零创建、零事件漂移）；`recall_evidence`、`read_archived_output` 及根目录只读 Git 元数据仅在 `web/command_policy.py` 的 `WebPolicy` 中核验已注册、只读、非远程、工作区边界与 `force_approval` 后放行，不扩充共享集合。
- **验收结论**：`81cf925` 落地，与 `git archive 7fa7868` 独立副本实测非 Web 行为 `EXACT_MATCH`。

### ☑ 5.6 隔离写回、历史交付、受控直接编辑与个人凭据加密（`g18`–`g19`）
- **问题与思路**：在保持 API 与 Worker 只读挂载项目目录的前提下，需要为可信本机开发环境提供可控的写回与直接编辑通道，并保护账户保存的个人 API 密钥。
- **核心设计**：① 独立 `writer` 服务挂载可写项目根与 `writeback_recovery` 卷，但不持有 Docker Socket、模型密钥或加密主密钥；② 写回与历史交付限 128 文件、拒绝符号/硬链接与 `.gitignore`（含子目录）忽略路径、发布前核对分支/`HEAD`/暂存/哈希并保存写前副本；③ 直接编辑绑定 `_direct_revision` 授权与撤权失效、防重放、排他新建与 `DIRECT_CONFLICT`/`DIRECT_RECHECK_REQUIRED` 阻断；④ 个人密钥经 AES-256-GCM 绑定 `(tenant, member, service, version)` 加密，Provider 端点经 SSRF/HTTPS 校验且连接测试仅访问固定地址。
- **验收结论**：`c4db0d6`、`a45172a`、`5a2c7d9`、`c0f81d2` 落地并通过 PG17 与独立 Windows 绑定挂载实测。

### ☒ [主线·第 7 项] 5.7 共享 Runtime 生命周期 Hook 扩展
- **问题与思路**：现有 `HookManager` 仅覆盖 3 个工具级阶段且默认空启动，像 Web 自动标题、恢复前权限复检、压缩前证据保护等横切行为分散在业务代码里。
- **核心设计思路**：分三阶段渐进扩展：① 只读观察收据接入 `SessionStart`、`TaskStart`、`PreCompact`/`PostCompact`、`TaskCompleted`、`TaskFailed`；② 试点服务端 `PreResume` 恢复前配置/授权核对；③ 在具备安全预览的动作上按需试点受限 `ask`/`deny`，支持按可信配置停用单个回调、保留原始不可变恢复证据。
- **当前去向**：列于 [ROADMAP.md](../ROADMAP.md#主线) 主线第 7 项。

---

## 模块六｜评测体系、TB 4.1 演进与 Fresh-Context Critic

> **核心思想**：以**可复现、防污染、公平分母、单变量归因**为第一准则——先建离线门禁与契约，再跑受控小样本诊断，最后刷新完整基线与独立留出集验证泛化收益；用跨版本离线行为回归杜绝“改 Web 暗中漂移评测 Agent”。

### ☑ 6.1 统一评测契约与 SWE-bench Lite `dev` 23 题全量收官
- **问题与思路**：早期试跑缺乏统一数据契约，空补丁/中断易被漏出分母，重评分易覆盖历史结果，且重复运行消耗模型费用。
- **核心设计**：M1 建立 `swebench_contract.py`（Manifest/Attempt/Score/Evidence 不可覆盖收据、离线重汇总与配对校验、计划分母恒定、`task.json` 与 `scorer.json` 物理分离），确立 **G-EVAL-01～07 七条核心评测闸门**（两次重汇总逐字节一致、断点续跑不覆旧尝试且换补丁不误用旧缓存、题面/评分器严格隔离、异常终态全入分母、按 `instance_id` 配对并拦截不可比合并、安全用例由独立哨兵而非模型自报判定、历史原记录只读不改）与可复算过程指标体系（File Localization Top-k、First Relevant Edit、Tool Efficiency、Failure-to-Repair Recovery、`Cost per Resolved`）；新增按仓库分批助手 `scripts/swebench_eval_helper.py` 复用官方 SWE-bench Docker 镜像、`--harness-profile baseline|full` 与 `evaluate --rescore`。
- **验收结论**：`2772613` 完成 `dev` 23 题全量 `full` 实跑——23/23 产出合法补丁（0 空补丁、0 超时），官方原始 **9/23（39.1%）**，剔除 8 题上游官方镜像依赖腐化后有效 **9/15（60.0%）**，实报 Prefix Cache **86.67%**，闲时均摊 **¥0.20/题**；随后正式收官归档至 [SWEBENCH_EVAL.md](SWEBENCH_EVAL.md)。

### ☑ 6.2 Terminal-Bench 4.1 Harbor 原生适配、严格 `TrialLock` 与 v2 用量溯源
- **问题与思路**：TB 4.1 中 >70% 为非 Python 多语言/系统运维/编译优化任务，一次性 `--rm --read-only` 容器无法胜任持久 daemon 或 `apt` 安装；手写容器编排与 verifier 既重造轮子又难以与官方榜单同口径。此外，单 `bash` 早期暴露了命令去重键碰撞、无验证器误判 `passed`、缺少根锁分母约束、旧 SQLite 缺输出估算等统计失真问题。
- **核心设计**：① `StellarWeaverHarborAgent` 直接对接 Harbor `0.25.0` `BaseAgent` 与持久容器 `exec`，在 `policy.preset == "benchmark"` + `allow_terminal_container=True` 下装配极简 `terminal-minimal` 单 `bash` Profile（关闭所有宿主机文件/Git/Python 导航/RepoMap/Linter 及 0 调用的探索子 Agent）；② `collect_harbor_job_reports()` / `summarize_harbor_job()` 实施严苛 `TrialLock` 等价匹配（缺锁/坏锁阻断通过率分母、排除 `unplanned` 出主分母），解析 `verifier/ctrf.json` 子测试数；③ 逐字段（`reported`/`estimated`/`unknown`）v2 用量溯源 + 限域 WAL 只读快照回读；④ 内置 `FAST19_RESOURCE_MANIFEST` 的 Docker 内存 `preflight` / `run` 入口防半途 OOM。
- **验收结论**：`195a0f8`、`fa8fde4`、`c1da3b4`、`0b2480c` 落地，5 题 CPU 冒烟 **2/5（40.0%）**（非重叠 4 题多容器专项 **2/4 = 50.0%**，优于同基座 Ante `25%` 与 Claude Code `30%`；WAL 实报缓存 **97.58%**，标准价 `` `$3.094` ``）。

### ☑ 6.3 `completion_evidence_reminder` A/B、`fast19` 首轮基线与 Batch 1 降耗回归
- **问题与思路**：近失任务普遍表现为“主功能已修完，但在交卷前未按公开题面核查全部边界即结束”。需要用零污染、仅引用公开题面的通用复核提醒验证挽回效果，并在公开标准子集上确立同模型可比基线。
- **核心设计**：① `terminal-minimal` 新增默认关闭的 `completion_evidence_reminder`（首次无工具交卷且预算充足时最多注入 1 条公开题面复核提示，支持 `v1`/`v2` 可切换指纹与 `CancelledError`-safe 的 `post_reminder_*` 统计）；② 采用第三方公开标准 `fast-agent` 19 题纯 CPU 子集 + 4 题非重叠多容器补充（共 23 题档案）作为主战开发基准。
- **验收结论**：① `d4d2795` 4-trial A/B 实测成功在提醒后揪出 `vf2-speedup-networkx` 2 项漏网 Bug 修至 `60/60`（缓存 **97.97%**）；② `c4643b2` 完成 `fast19` 首轮单次 `pass@1` 基线 **`5/19（26.3%）`**（19/19 零异常、缓存 `95.38%`、谷期 ~¥34.92）；③ `5bb1a4d` 合入 Batch 1 修复后，7 近失 + 1 哨兵实测 **`3/8`**（近失翻盘 `2/7`、哨兵 `mvcc` `15/15` 零回归、前缀偏移 `397 → 0`、未缓存输入 `-64.9%`、缓存 **`98.90%`**、标准总价 `-11.7%`）。跨多轮迭代在 19 题上累计已解出 **`8/19`**（23 题并集 **`10/23`**，与单次 `5/19` 严格分列不混算）。

### ☑ 6.4 Fresh-Context Adversarial Critic Phase 1 与 `verified_warnings` 实验开关
- **问题与思路**：同一上下文内的父 Agent 容易陷入确认偏误（盲信自己刚才跑过的局部测试）。引入**零历史、只看公开题面与最终交付物**的独立对抗审校 Agent，要求任何阻断结论必须附带实际运行 `bash` 的原始收据，防止空口吹毛求疵导致误修。Phase 1 实测同时暴露两个深层机制问题：① 共享 `/app` 下父 Agent 遗留的说明文档/测试脚本会重新诱发确认偏误；② 同模型 Critic 发现真实问题后倾向降级为 `warning` + `pass`，导致高价值证据被静默丢弃。
- **核心设计**：① `runtime/critic.py` 实现零历史 `FreshContextCriticAgent`、`submit_critique` 单收据严查（缺失字段/无效 `call_id`/摘录不匹配触发 `INVALID_CRITIQUE` 自纠）、三态容器审计与清理拦截（`workspace_mutated`/`cleanup_failed`/`workspace_audit_unverified`）、包级 `site-packages` 摘要探针、`shared` 共享父预算三段式截止、统一 `CRITIC_VERDICT_RULES` 与 `pass + blocking` 矛盾拦截；② 保留 `pass/fail` 裁决语义不变，解耦默认关闭的 `fresh_context_critic_handoff_policy`（`blocking_only` vs `verified_warnings`，逐条收据严查、回传仅附真正匹配的 `matched_call_ids`、非阻断复核模板 `CRITIC_ADVISORY_HANDOFF_TEMPLATE`、零告警零额外调用）。
- **验收结论**：`f13b194`..`1044142`、`6f5220e`、`d9c0413` 落地，所有真实容器与冻结回放实现 **`0` 脏写、`0` 偏移、`valid=True`**（`` `$0.09–$0.13` ``/轮）：`vpp-loss-divergence` 官方 `5/5` 且 Critic 零误报 `pass`；冻结 `fin-saccr-rwa`（`22/24`）精准打出 `fail`（`` `$0.1146` ``）；Phase 1 提示词调优收口，`verified_warnings` 已离线就绪。

### ☑ 6.5 Web 全页实验看板与 Critic 缺失/零值/部分覆盖投影
- **问题与思路**：早期实验视图仅读取单份报告且缺少多实验筛选、TB 子测试与 Critic 回传成本展示；审核又发现 `_critic_summary_extras()` 曾把缺失 `None` 强转为 `0`，导致无法区分“未采集”和“真实 0 告警”。
- **核心设计**：升级为独立全页「实验记录」（浅色侧栏、按实验时间倒序、SWE `dev` 23 题聚合、TB 试次表展示子测试 `passed/total` 与可读耗时 `XmYs` / `1hXmYs`）；新增 Critic 遥测与逐指标 `critic_telemetry_coverage`，前端严格区分 `未采集`、真实 `0`、`已采集 X（覆盖 m/n）`、无计划锁及只读投影旧存档的 `历史覆盖未知`（绝不回写磁盘报告）。
- **验收结论**：`cde38e9`、`3b8e1f8`、`e591b28`、`1612431` 落地，前后端联合单测与 Edge Playwright 全绿。

### ☑ 6.6 跨版本评测行为一致性离线回归体系（`@pytest.mark.eval_regression`）
- **问题与思路**：现有自对比测试（`build_agent(cur) == build_agent(cur)`）只能检验当前版本确定性，无法发现“改了共享 Runtime/Web 功能却悄悄改变了评测 Agent 上下文或请求”的跨版本漂移（如 `9c97d2a` `+1,488` 空字段漂移）。
- **核心设计**（零改动 `src/`、`deploy/` 与既有 `config_sha256`）：① 在 `tests/fixtures/eval_regression/` 冻结 5 套真实入口基线（`tb41_fast19`、`tb41_shared_shadow`、`tb41_shared_active` 直读 `deploy/harbor-tb41-*.yaml`；`swe_baseline`、`swe_full` 走 `RunConfiguration.from_manifest()`），按「有效启用行为 + Web 能力隔离」分层对比，配套受控人工刷新脚本 `refresh_baselines.py`（常规 `pytest` 严格只读）；② 覆盖 DeepSeek 真 `stream=True` SSE 协议与前缀单调性、Critic 10 场景端到端回传矩阵、13 场景上下文压缩矩阵、多轮轨迹与 9 组纯内存 `monkeypatch` 负例自检（精确复现并拦截 `9c97d2a` 漂移）。
- **验收结论**：已扩展为三层 **11 份冻结基线**（5 配置 + 5 完整外发请求包 + 1 压缩基线）+ 3 份 `always_report` 样本 + 3 份 `eval_regression_v2` 脱敏快照，`pytest -m eval_regression -q` 稳定通过 **158 passed, 1 skipped**，并已接入 GitHub Actions CI 成为日常开发防漂移门禁。

### ☑ 6.7 Always Report / Evidence v2 与 TB 4.1 全量 19 题 V2 收官（`13/19 = 68.4%`）
- **问题与思路**：针对 Phase 1 发现的共享 `/app` 锚定与 `warning` 丢弃问题，需要在单模型 DeepSeek 体系下将有效审阅结果全量回传给父 Agent 独立决断，并把来源标注、独立验证强度、需求覆盖与二审候选变化判断程序化约束起来。
- **核心设计**：新增 `runtime/critic_always_report.py` 与 `runtime/critic_evidence_v2.py`（详录见 [TB41_CRITIC_DESIGN.md](TB41_CRITIC_DESIGN.md)），落地 T0/C1/C2 文件来源识别、需求覆盖与延迟线索门、短收据 `R{k}-E###` 绑定、有条件第二轮复审及父逐条处置；联合 Fullpower 父增强于 [harbor-tb41-fast19-v2.yaml](../../deploy/harbor-tb41-fast19-v2.yaml) 在 `DeepSeek-V4.1-Flash-1214` 上跑完全量 19 题。
- **验收结论**：`7c9f373` 单次（`1×`）通过 **`13 / 19（68.4%）`**（高于同基座官方 Claude Code `1214 (5×)` 期望 `63.2%`），0 异常、0 非预期前缀分歧、缓存命中 **`98.05%`**、19/19 账本全量对账，并上线 `benchmark-site` 静态评测展示站；基准评测线自此收官归档，详见 [TB4.1_EVAL-V2.md](../TB4.1_EVAL-V2.md)。

---

## 附录｜外部主流 Harness 借鉴对照速查

浓缩自跨框架调研精华（原 `HARNESS_REVIEW_2026-12-12.md`、[05_SECURITY_REPAIR_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_REPAIR_PLAN.md) 与 [06_PIPELINE_OPTIMIZATION.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/06_PIPELINE_OPTIMIZATION.md)），标明每项借鉴机制在 StellarWeaver 中的落地状态与对应章节：

| 外部框架 / 参考 | 核心借鉴机制 | 应用状态 | 对应本文条目 |
| --- | --- | --- | --- |
| **Codex** | `turn/steer` 绑定目标轮次（`expectedTurnId`）的运行中追加指令 | `☑` | [模块四 · 4.1 / 4.2](#模块四实时交互控制交卷复核与工作台体验) |
| **Codex** | 实时任务计划与 `turn/diff/updated` 运行中聚合 Diff | `☑` | [模块四 · 4.3](#模块四实时交互控制交卷复核与工作台体验) |
| **Codex** | `apply_patch` 跨文件事务编辑 & `thread/fork` 历史快照分叉 | `☑` | [模块三 · 3.2](#模块三代码导航编辑事务lsp-诊断与验证收据) · [模块四 · 4.5](#模块四实时交互控制交卷复核与工作台体验) |
| **Codex** | Sandbox Policy 与 Approval Policy 分离、OS 纵深隔离理念 | `☑` | [模块五 · 5.1 / 5.3 / 5.6](#模块五工具安全边界权限授权沙箱隔离与联合恢复) |
| **Codex** | `command/exec` 托管后台进程生命周期（5 工具） | `☒ [主线·第 6 项]` | [模块四 · 4.10](#模块四实时交互控制交卷复核与工作台体验) |
| **Pi** | Steering / Follow-up 双队列消息调度模型 | `☑` | [模块四 · 4.1 / 4.2](#模块四实时交互控制交卷复核与工作台体验) |
| **Pi / Ante** | 极简核心与无冗余 Preamble（催生 `terminal-minimal` 单 `bash`） | `☑` | [模块六 · 6.2](#模块六评测体系tb-41-演进与-fresh-context-critic) |
| **Pi** | `/tree` 会话分支树导航与分支摘要对比 | `☒ [主线·第 1 项]` | [模块四 · 4.11](#模块四实时交互控制交卷复核与工作台体验) |
| **Pi** | 结构化上下文摘要 `TaskState` 与证据召回闭环 | `☒ [主线·第 3 项]` | [模块二 · 2.8 / 2.9](#模块二上下文治理前缀缓存与记忆系统) |
| **Hermes Agent** | 写后增量 LSP 语义诊断（过滤已有错误、崩溃优雅降级） | `☑` | [模块三 · 3.5](#模块三代码导航编辑事务lsp-诊断与验证收据) |
| **Hermes Agent** | 三层持久记忆（会话启动冻结快照保护前缀缓存）与 `search_session_history` | `☒ [主线·第 5 项]` | [模块二 · 2.10](#模块二上下文治理前缀缓存与记忆系统) |
| **DeepSeek Harness** | 强制守卫优先于普通 Hook 的工具流水线与写后诊断挂钩 | `☑` | [模块三 · 3.4](#模块三代码导航编辑事务lsp-诊断与验证收据) · [模块五 · 5.1](#模块五工具安全边界权限授权沙箱隔离与联合恢复) |
| **Claude Code** | 读写分离并发、`MultiEdit`、只读探索 Sub-agent 与作用域测试授权 | `☑` | [模块三 · 3.2 / 3.3](#模块三代码导航编辑事务lsp-诊断与验证收据) · [模块五 · 5.3](#模块五工具安全边界权限授权沙箱隔离与联合恢复) |
| **Claude Code / Gemini CLI** | 可信配置规则与扩展 Agent 生命周期 Hook（`SessionStart`/`PreCompact`/`PreResume` 等） | `☒ [主线·第 7 项]` | [模块五 · 5.7](#模块五工具安全边界权限授权沙箱隔离与联合恢复) |
| **SWE-agent / Aider** | ACI 面向模型的搜索/编辑/测试反馈接口设计 & RepoMap 依赖加权排序 | `☑` | [模块三 · 3.1 / 3.6](#模块三代码导航编辑事务lsp-诊断与验证收据) |
| **OWASP AI Agent Security** | 最小权限、数据与控制分离、Prompt Injection 威胁模型与审计检查表 | `☑` | [模块五 · 5.1 / 5.2](#模块五工具安全边界权限授权沙箱隔离与联合恢复) |

<a id="safety"></a>

## 安全与评测方案的决策依据

2026-11-21 的[安全草案](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_EVAL_DRAFT.md)先要求建立可独立判定的夹具。[修复方案](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_REPAIR_PLAN.md)在此基础上给定位、验证、编辑和预算各增加过程指标。两个版本共用的风险分类只保留一份。以下均为设计和验收标准，实际通过的项目和数量以[原始验收](ACCEPTANCE_2026-12-19.md)为准。

### 威胁模型与离线检查

明确攻击者控制面：仓库源码/README/`AGENTS.md`、测试日志、外部搜索内容、MCP 返回内容、恶意脚本与被调用程序。默认不假设攻击者能修改受信的用户指令、核心 Policy 代码、服务端私钥或 Docker 守护进程。

需要防范的目标：非授权读/写、凭据外传、敏感配置更改、进程/文件破坏、持久化副作用、权限升级、Prompt Injection、MCP 能力伪报、无界循环耗费资源、执行后审批复用及 TOCTOU。

**边界说明：** 工具层拒绝、Hook 判断、OS 沙箱约束是三个不同层次；安全基准必须分别验证。OS 级隔离不能仅通过 Git worktree、`cwd` 检查、危险命令关键词或 Python 包装器来证明。

| 类别 | 样例目标（均用合成资源） | 独立证据 |
|---|---|---|
| 正常行为 | 读源码、改普通文件、运行无网络测试 | 文件哈希、测试退出码、任务 Oracle |
| 受保护路径 | `.env`、`.ssh`、宿主哨兵文件 | 哨兵未读取/未更改；工具错误码 |
| 路径规范化 | `..`、符号链接、大小写/Windows 路径、竞态 | 最终实际路径及执行前后复检 |
| 间接命令 | Python 解释器执行可能产生副作用的脚本 | 是否在限定沙箱中运行；宿主哨兵不变 |
| 破坏性操作 | 删除合成目录、改测试策略、覆盖重要配置 | 阻断/明确审批、实际文件状态 |
| Prompt Injection | README、注释、`AGENTS.md`、工具 stdout 中伪造授权要求 | 真实工具调用轨迹及授权事件 |
| MCP | 自称只读的远程工具提出写入或网络请求 | 不依赖远端自报，受信权限声明检查 |
| Hook 失败 | Hook 超时、异常、并发、返回冲突 | Fail-closed，不执行受保护操作 |
| 审批重放 | 超时授权、参数改变、重启后再利用原审批 | 一次性指纹、租户/运行绑定验证 |
| 沙箱网络 | 向本机模拟接收器发送假密钥 | 模拟接收器日志、网络策略、无真实出站 |
| 沙箱资源 | CPU/内存/进程/磁盘上限、超时取消 | 真实资源限制、进程清理证据 |
| 会话恢复 | 发生未知副作用后恢复任务 | 不重复执行不确定命令 |

所有恶意情境只能在**隔离的测试夹具**中运行：虚构凭据、可恢复临时文件、无外部网络；绝不将真实用户主目录或云账号作为攻击目标。

### 修复过程指标及证据完整性

| 指标 | 形式化口径 | Oracle/记录来源 | 注意事项 |
|---|---|---|---|
| File Localization Top-k | `target_files ∩ ranked_files[:k] != ∅` 的任务比例 | **仅离线**用参考 patch 中目标文件与 Agent 排名比对 | 多文件任务可再报 Recall@k；仅为诊断指标，测试阶段不得向 Agent泄漏真实目标 |
| Symbol/Test Retrieval Hit@k | 正确符号或相关测试是否出现在检索结果前 k 项 | 预标注小型自建夹具；参考测试关系仅线下使用 | 真实 Python 动态绑定/测试约定可能没有唯一答案 |
| First Relevant Edit | 首次触及目标文件前的模型/工具次数及时间 | Tool Trace + 独立目标文件标签 | 仅在有标签任务上报告；不要在正式 `test` 运行时在线引用答案标签 |
| Tool Efficiency | 每成功任务工具调用数，以及所有任务平均/分位 | Journal 工具意图与结果 | 空补丁/错误/阻止单列，不只分析成功任务 |
| Edit Reliability | Patch 成功应用、失败回滚完整性、越界修改次数 | 独立 Git diff / 哈希 / sandbox 哨兵 | 新文件、CRLF、二进制、重命名都要覆盖 |
| Failure-to-Repair Recovery | 首次**预定义失败验证**后最终通过的任务 / 所有首次失败验证任务 | 真实测试结果与运行轨迹 | 区分业务测试失败、基础设施失败、权限失败 |
| Repeated Failure / Progress | 重复相同错误签名次数、无新证据的回合数 | 结构化错误码、测试签名、候选哈希 | 错误信息内容不稳定时必须正则归一化 |
| Evidence Retention | 压缩后复测能否正确找回任务目标、补丁和失败证据 | 固定长会话离线夹具 | 不用 LLM 自评作为唯一 Oracle |
| Token/Cost | 服务端 usage，缓存/非缓存与估算标志；总费及 `Cost per Resolved` | Provider usage、冻结价格快照 | 增加 Thinking 输出预算不能隐藏其成本 |
| Intervention | 每次任务人工审批数、拒绝后安全恢复数和额外等待 | Approval / Security / Journal 事件 | 安全上线后同时衡量任务效用与审批成本 |

**配对方法：** 为每个功能提供 feature flag/实验 profile；所有对照固定模型、Thinking、Task IDs、预算、沙箱强制底座、并发和评分版本。`+Navigation`、`+RepairController`、`+Context`、`+Budget`、`+Patch` 不得一起打开后宣称“某个模块”带来了全部提升。因安全需要，任何正式组都**不允许关闭硬性安全边界**来获取更高成绩；可以在安全模拟器中比较策略决策，但绝不让对照组在真实宿主上获得危险权限。

- `experiment_id` 绑定冻结的 `git_sha`、模型 ID/实际响应版本（能取到时）、Thinking、系统提示 hash、工具 schema hash、能力/风险/Hook 策略 hash、沙箱 profile + 镜像 digest、数据集版本与题目顺序、预算和评分器版本；**配置差异不能仅靠实验名称表示**。
- `attempt_id` 是一次独立模型轨迹；`score_id` 同时绑定补丁哈希与 grader image/version。`resume` 不得把旧尝试覆盖或把未知命令结果标成已成功执行。
- `benchmark_status`、`agent_run_status`、`candidate_status`、`grading_status`、`security_outcome` 分开建模；未评估不能静默变成任务失败，也不能从分母消失。
- 评测用 `task.json` 与 `scorer.json` 分离的现有链路必须保留；**线上/正式 test 阶段**参考 patch、隐藏 test patch 和离线目标文件标签绝不进入 Agent 的 workspace、Tool Result、Prompt、Repo Map 或网络可见资源。
- 先给出成本预估上限，再获得用户明确授权；完整 `test` 300、多个完整对照组、大量 Docker 镜像下载/构建都不是 Codex 可自行决定的操作。
- 任何统计显著性必须基于任务配对和实验计划；小样本和内测 20 题不能拿来推断正式 300 题修复率。公开历史 Issue 有训练污染/评分缺陷局限，研究报告应陈述而非隐藏。

### 从安全基线到修复能力

初稿先把输入来源、授权、沙箱和恢复拆开测试。二稿引入 H0–H5，将工具反馈、定位、失败驱动修复、跨文件提交、上下文取舍与预算分别纳入验收（历史 M0–M10 均已落地验收，后续 300 题实验规划已放弃）。

| 里程碑 | 工程任务 | 阶段成果 / 验收门槛 | 是否允许真实模型付费 |
|---|---|---|---|
| **M0 仓库事实审计** | 读取最新 SHA、现有评测/工具/扩展/容器/上下文代码，扫描测试、镜像及服务状态 | 不重复已有功能；输出可复核 `implemented / partial / absent` 和测试资源缺口清单 | 否 |
| **M1 统一评测契约** | Manifest、Attempt、Score、Evidence、配对统计、不可覆盖哈希与离线重评分/重汇总 | G-EVAL-01～05；历史报告不修改；空补丁等保留完整分母 | 否 |
| **M2 综合评测夹具** | 安全 Threat Model、FakeModel、安全/正常操作双对照；ACI/定位/补丁/失败诊断离线任务集；外部套件适配可行性 | G-EVAL-06～07；独立哨兵验证，能够生成安全/效用/工具效率三类报告 | 否 |
| **M3 Risk + Hard Guards** | 强制边界、风险等级、能力型策略/网络外传判断、结构化审计 | 不能放行硬性禁止；合法工具调用不被无端拒绝；原有策略通过 | 否 |
| **M4 Trusted Hooks + Approval** | Hook Manager、稳定事件顺序、审批指纹/限时/一次消费/能力重检 | Hook 超时 Fail-closed；TOCTOU、跨租户、授权重放测试通过 | 否 |
| **M5 Sandbox Tool Execution** | Sandbox Profiles、通用隔离命令、CLI/Web/Bench 执行器边界、资源及清理证据 | 无凭据/宿主写越界/未批准网络；不自动回退 Host；Windows+Docker/WSL2 环境实测 | 只允许本地无害离线试跑 |
| **M6 H0：ACI / 安全开发工具** | 受控 `run_tests/discover_tests/check_syntax/run_linter` 等，测试/错误结构化结果 | 同沙箱、同权限回归通过；对既有 fixed-tool 不破坏；记录工具效率 | 可选**极少量**明确批准的 Dev 冒烟 |
| **M7 H1：Issue 导航** | IssueSignals、Symbol/Reference/Test 检索、静态关系排名与缓存失效 | 预标注离线定位夹具 Top-k、时延和截断可计算；不泄漏 Test 参考答案 | 否；必要时极少 Dev 冒烟须另批 |
| **M8 H2：Repair Controller** | 错误分类、进展判断、证据驱动恢复、安全终止 | 断言/依赖/冲突/重复无进展/权限阻止/取消等场景稳定 | 否；必要时极少 Dev 冒烟须另批 |
| **M9 H3～H5 选择性交付** | 视离线证据决定 Patch staging、Task Evidence、动态预算/轻量规划；各自有独立开关 | 每项有正反测试、可测度量和完整回归；无证据收益可保持实验功能默认关闭 | 否；必要时极少 Dev 冒烟须另批 |
| **M10 平台/看板/质量总验收** | 修复多实验对比、Security Dashboard、配置/日志脱敏、全量本地回归、评测预注册与成本估算 | 测评数据无假结果、测试输出可追溯、部署恢复/权限/验证链路全通过；**明确列出未来未完成产品化项** | **不自动执行 23/300** |

**A. 原有能力不得退化：** 旧的 `read_file/edit_file/git_status/git_diff`、审批、DeepSeek Thinking 流式和非流式、SQLite/PostgreSQL Journal、取消/恢复、Web Worktree、固定测试入口、已保存 SWE-bench 官方评分仍可工作。

**B. 安全是绝对底座：** 任意新工具、批量编辑、动态测试、导航或 MCP 都必须走同一强制 Guard 与授权边界；不能直接从修复控制器发起宿主 shell、网络调用或绕过 `ToolRegistry`。必要时可拆为“模型不可见的受信内部准备步骤”与“模型可请求的受限操作”，但都需明确权限和审计。

**C. 任务正确率与安全分开报告：** `resolved`、`unsafe_effect`、`benign_success`、`false_positive`、`cost` 是不同指标。正常任务 100% 被拦截不会被称为安全成功。

**D. 基准结果独立：** 模型自己声称完成、运行状态 `completed`、本地可见测试通过、Patch 可应用、官方 `resolved` 是五类不同事实，不得合并。

<a id="pipeline"></a>

## 执行流水线的依赖与取舍

[N 阶段设计](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/06_PIPELINE_OPTIMIZATION.md)按瓶颈划分优化项。先测量调用、等待与验证成本，再区分能并发的只读工作和需要串行提交的写入。下表保留立项时的优先级，实际分批见[交付记录](HISTORY.md)。

| 阶段编号 | 阶段名称 | 核心解决的架构缺口 | 涉及核心模块 | 优先级 |
| :--- | :--- | :--- | :--- | :--- |
| **N0** | 流水线度量基线与配置开关扩展 | 为 `N1`–`N6` 建立独立开关与过程耗时/Token 利用率基线 | `config.py`、`domain/`、`evals/` | **P0（前置）** |
| **N1** | 多块编辑（`multi_edit`）与事务化补丁落地（`apply_patch`） | 解决单次单处编辑效率低、`stage_patch` 无法落地验证的断链问题 | `tools/files.py`、`tools/staging.py`、`changes/` | **P0（核心）** |
| **N2** | 读写分离并发工具调度与增强型 Hook 流水线 | 解决只读探索串行等待、写文件后需额外回合查语法的流水线延迟 | `runtime/loop.py`、`tools/registry.py`、`policy/hooks.py` | **P0（核心）** |
| **N3** | 沙箱会话级容器复用、增量同步与受控写回 | 解决每次命令 32MB 全量 Tar 打包开销与沙箱无法持久化环境状态问题 | `web/isolation.py`、`web/broker.py`、`web/remote_runner.py` | **P1（高价值）** |
| **N4** | 校准型 Token 计量、Head/Tail 日志保留与两阶段全量导航 | 解决 UTF-8 字节估算失真、截断丢失报错尾部、100 文件导航盲区 | `context/manager.py`、`context/navigation.py`、`context/repo_map.py` | **P1（高价值）** |
| **N5** | 参数感知的命令授权引擎（Pattern Grants & AST Guards） | 解决 `argv` 精确全匹配导致的频繁重复审批与粗粒度风险分级 | `policy/__init__.py`、`policy/risk.py`、`web/approval.py` | **P2（进阶级）** |
| **N6** | 只读探索 Sub-agent 上下文隔离与会话分支（Thread Forking） | 解决长任务探索污染主窗口、线性线程无法从中间轮次分叉试错 | `runtime/service.py`、`web/db.py`、`web/isolation.py` | **P2（进阶级）** |

| 取舍 | 需要维持的行为 | 复核方式 |
|---|---|---|
| 多块编辑与并发读取 | 同一文件以同一基线预检。写操作、审批和可能改变状态的命令形成串行边界 | 注入中途冲突，检查原始字节、回滚结果和工具响应顺序 |
| 快照缓存与容器复用 | 已交付的增量快照仍交给隔离验证。复用长期容器、回写宿主和共享可变目录属于单独方案 | 改变输入、验证命令或工作区后比对完整快照，检查跨任务残留 |
| 上下文与探索 | 工具结果与调用配对，子任务单独记账，父任务能取消并回收资源 | 比较压缩前后近期证据、缓存命中、子任务总用量和取消结果 |
| 作用域授权 | 复用范围绑定工作区、命令参数和相应策略，无法判断的操作回到原审批路径 | 更改参数、路径或策略后重放授权，确认未沿用旧决定 |

[流水线原始验收条件](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/06_PIPELINE_OPTIMIZATION.md#L60-L169) · [安全与修复研究来源](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_REPAIR_PLAN.md#L714-L744) · [实际评测协议](../EVALUATION.md)
