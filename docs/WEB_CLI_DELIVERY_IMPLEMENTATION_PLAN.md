# Web 工作台与 CLI 工程交付改进任务书

2026-12-21 立项 · 原始基线 `master @ 0af6432` · 2026-12-22 复核 `7f03ff2` 及工作区改动 · Web 优先，CLI 同步验证语义

[项目路线图](ROADMAP.md) · [验收总账](ACCEPTANCE.md) · [TB4.1 V2 收官报告](TB4.1_EVAL-V2.md) · [评测隔离回归](EVALUATION.md)

### 2026-12-22 源码交付索引

| 范围 | 已接入位置 | 回归证据 |
|---|---|---|
| P0.1、P0.3 | [日常验收](../src/stellarweaver/runtime/acceptance.py)、[主循环](../src/stellarweaver/runtime/loop.py)、[事务收尾](../src/stellarweaver/web/journal.py) | [收据、时序和假模型](../tests/unit/test_product_acceptance.py)、[CLI 恢复](../tests/unit/test_session_cli.py) |
| P0.2 | [工作台视图](../frontend/src/acceptance.tsx)、[检查器](../frontend/src/inspector.tsx)、[CLI 展示](../src/stellarweaver/ui/console.py) | [浏览器交互](../frontend/tests/acceptance.spec.ts) |
| P0.4 | [软预算](../src/stellarweaver/runtime/soft_budget.py)、[运行中控制](../src/stellarweaver/web/inputs.py) | [真实事务和版本冲突](../tests/integration/test_web_inputs.py) |
| P0.5a、P0.5b | [收据与公开投影](../src/stellarweaver/web/run_receipt.py)、[导出](../src/stellarweaver/web/run_export.py) | [收据兼容](../tests/unit/test_web_run_receipt.py)、长记录截断集成测试 |

新功能采用入口显式启用。Web 项目和 CLI 开启验收，软预算目标默认为空。保留原有预检配置，最终计算独立执行。后续 G5 重建与健康检查已有[验收记录](ACCEPTANCE.md)，未核实运行中的镜像是否包含本次核查时仍在变化的全部源码。

### 2026-12-22 进度核对

勾选表示已找到对应实现或明确的历史交付记录。未勾选项按本任务书的验收条件跟进。本轮为静态核查，未重跑测试。全仓工程加固使用另一套优先级编号，以下仅统计与本计划直接对应的部分。

| 任务 | 当前状态 | 剩余工作 |
|---|---|---|
| P0.1–P0.5 | 已实施，保留原验收记录 | 新增召回接线后需回归 Web 项目任务启动 |
| P1.1 | 摘要、召回工具和 Web 项目注册已接入 | 补齐 CLI 注册、真实调用、历史隔离与双窗口回放 |
| P1.2 | 已有重复失败和流式复读检测 | 仍需识别没有新信息的重复工具行为 |
| P1.3 | 已有任务级用量与预算 | 仍需阶段互斥计时、分发起方计价和对账 |
| P1.4 | 已有部分 V2 指标 | 仍需补齐工作台看板的五组统计及归档复算 |
| P1.5 | 部分完成 | 仍需对齐计划工具开关、状态与导出统计 |
| P2.1–P2.4 | 暂缓或待独立立项 | 本轮未发现满足整项验收条件的新交付 |

## 1. 目标和决策

用户完成一次开发任务后，应能从同一份记录回答四个问题。

1. 最终生效的要求有哪些，运行中补充的限制是否纳入了验收？
2. 哪些检查真正运行过，分别验证了什么，失败是否已经解决？
3. 最后交付的文件是否仍然对应那次验证，哪些内容需要重新检查？
4. 这轮花了多少时间和 Token，下一步继续、补验还是停止？

首批只解决前三个问题。沿用现有计划、Diff、工具审批、沙箱复验、会话历史与运行收据。以确定性计算为主，默认不增加模型请求。TB4.1 的证据设计可借鉴，容器 Bash 工具、评测提示、双轮 Critic 和评测专用预算不进入日常任务。

### 1.1 收官数据怎样影响优先级

| 已核对的事实 | 日常产品决策 |
|---|---|
| 26 份允许回传的报告全部送达，但 24 条阻断级发现只展示了 13 条 | 摘要要显示省略数量，严重缺口排在普通证据之前，并保留可定位的证据引用 |
| 25 条声明修复中只有 3 条收据通过严格验证，15 条被判为早于最后编辑，7 条引用无效 | 优先核对操作身份、编辑顺序和候选快照。收据不足时显示未确认，不推断修复失败 |
| 19 题有 8 题确认最终版本与已审版本一致，5 题审后有变化，6 题无法确认 | 将检查当时的结果和对当前版本的适用性分开保存 |
| Critic 占标准价估算费用的 48.95%，HOF 二审有 153 次 Checkpoint 被拒绝 | 暂缓 Web 原生 Critic。优先做低成本收敛、重复行为检测与分阶段用量统计 |

这些数字来自一次固定子集实验，用于确定工程问题的顺序。不能据此预估日常任务通过率或宣称新增能力的净收益。

### 1.2 立项时的基线与已知差异

| 入口 | 已有能力及可复用实现 | 待补缺口 |
|---|---|---|
| Web 项目会话 | [execution.py](../src/stellarweaver/web/execution.py) 注册计划、任务证据、需求复核与 WebInbox。[delivery.py](../src/stellarweaver/web/delivery.py) 已按快照、检查身份、正式命令和辅助检查计算交付状态 | 需求明细、最终有效性、导出与用户可操作的缺口提示尚未连通 |
| Web 检查器 | [inspector.tsx](../frontend/src/inspector.tsx) 已展示运行中检查、过期、未解决失败、复验与交接。[plan.tsx](../frontend/src/plan.tsx) 已显示任务计划 | 计划由模型更新，不能充当验收凭据。保留现有验证详情，新增验收视图引用它 |
| CLI | [cli.py](../src/stellarweaver/cli.py) 的 `exec`、`chat` 默认启用计划。`chat` 已接入 [CliSteeringInbox](../src/stellarweaver/ui/steering.py) 与排队追问，`resume` 按恢复入口配置注册工具 | 统一验证摘要，复核恢复时的工具暴露、追加指令与审批边界。不要重做交互收件箱 |
| 共享 Runtime | [requirement_gate.py](../src/stellarweaver/runtime/requirement_gate.py) 已处理追加约束、路径、豁免、未解决失败和无依据的通过声明 | 当前一次性提醒会限制后续复核。结束时需要对最新输入与产物再做一次无副作用计算 |
| 实验看板 | [terminal_experiments.py](../src/stellarweaver/web/terminal_experiments.py) 和 [experiment.tsx](../frontend/src/experiment.tsx) 已支持部分 V2 耗时及候选状态 | 补充发现展示率、处置收据和提交效率，缺少历史数据时保持未知 |

基线核查时，本机 Worker 的任务计划、需求复核、任务证据、测试失败提醒、管线指标及预算引导开关均为 1，修复控制器为 `feedback`。但 [run_receipt.py](../src/stellarweaver/web/run_receipt.py) 设置 `ENFORCE_RUN_BUDGET=False`，已有累计预算引导在 Web 不生效。不能据开关值判定模型实际收到了提示。

当时本机 API 和 Worker 的版本标识是 `local-uncommitted`。抽查 Worker 中的 `runtime/loop.py`、`runtime/requirement_gate.py` 和 `web/terminal_experiments.py`，文件摘要与 `27fbead` 一致，前端缺少两个 V2 看板字段。实施前重新核对部署版本，验收时记录实际构建提交。不要将当时的容器状态视为最新源码的运行结果。

## 2. 实施顺序与交付边界

下列编号限本文使用。先交付可独立验收的第一批。第二至第四批分别排期，P2 不随首批自动实施。

| 批次 | 任务 | 用户可见成果 | 依赖和成本边界 |
|---|---|---|---|
| 1 · 交付可信度 | P0.1 → P0.3 → P0.5a → P0.2 | CLI 不再误报验证通过。Web 能从需求定位检查、识别过期结果、导出验收记录 | 优先复用已有提醒，不增加后台模型。用户主动继续处理才按正常任务计费 |
| 2 · 预算和运行效率 | P0.5b → P0.4 → P1.2 → P1.3 | 运行状态、软预算、重复行为提醒、阶段用量 | 先有可核对计量，再给提示。费用缺价时保持未知 |
| 3 · 长程与恢复 | P1.1、P1.5 | 压缩后能找回任务约束与证据，CLI 恢复语义一致 | 依赖第一批稳定的证据引用和第二批用量观测 |
| 4 · 已有成果与体验 | P1.4，按需拆出 P2.2、P2.3 | 历史实验专项分析，后续再做跨会话检索和分支对比 | P1.4 可用归档独立并行推进，禁止启动新评测 |
| 单独评估 | P2.1、P2.4 | 可选审查、后台进程管理 | 需独立设计预算、权限和清理机制，本期暂缓 |

与 [ROADMAP.md](ROADMAP.md) 对照，B3 提前到第二批，A4 的确定性召回并入第三批，B1、B4 的相关部分留到第四批。按此次收官决定，A1 的付费对照与 A3 的在线试验暂停。后续维护路线图时一并校正「零误修」及 Critic 净增益的表述，沿用收官报告的证据边界。

### 2.1 跨入口约束

- 从 Web 和 CLI 的构造路径显式传入日常验收策略。覆盖 Web 项目执行、CLI `exec`、`chat`、`resume`，共享构造器的缺省行为保持原样。仅判断 `profile != terminal-minimal` 不足以隔离 SWE-bench。
- 先检查 [service.py](../src/stellarweaver/runtime/service.py) 的 `build_agent` 和直接构造 `Agent` 的位置。优先使用可选策略对象或回调，不向共用 `HarnessConfig` 平铺默认字段。不得改变评测配置序列化、工具顺序、系统提示、上下文预算、事件行为和 Critic 调用条件。
- 保留 `Delivery.report()` 与 `reconcile_final_verification()` 对 Web 交付状态的裁决。任何摘要不得提升正式验证等级、绕过 `safe_to_continue`、自动批准操作或改变排队追问资格。
- Web 无项目聊天不生成虚构的代码验收。项目只读分析可以展示受限的证据和待确认项，不主动要求修改或运行命令。撤销、独立复验沿用各自流程，只关联对应的补丁版本。
- 首批不依赖新数据库表。优先使用现有事件、收据和交付报告。新增字段须可选、可裁剪、可兼容旧数据。若后续需要索引或迁移，另列向后兼容和回滚方案。

## 3. 第一批实施明细

### P0.1 统一有效验证的判断

**目标**　命令执行成功、某项检查通过、当前交付物已验证三个概念分别表达。

代码入口为 [verification_receipts.py](../src/stellarweaver/runtime/verification_receipts.py)、[loop.py](../src/stellarweaver/runtime/loop.py) 的 `Agent._finish`、[delivery.py](../src/stellarweaver/web/delivery.py) 及 [console.py](../src/stellarweaver/ui/console.py)。

- [x] 先将核查时的三个内存反例固定为测试。仅有 `git status` 成功、pytest 全部跳过、pytest 确实通过，在当前普通入口的结束摘要中都可能为 `passed`。前两种情况下，要求运行 pytest 的需求复核已能识别证据不足。
- [x] 使用 `parse_tool_receipt`、`CheckIdentity` 和 `classify_delivery_check`。按工具、工作目录、参数、框架、目标、选择器及关键字识别检查。保留允许的等价复验规则，不以日志包含某个词或最后一条退出码替代收据。
- [x] 记录 `operation_id`、事件序号、是否实际执行、退出码、测试计数、跳过、清理确认、编辑代次与证据覆盖范围。优先使用已有结构化结果。测试计数在日志裁剪前取得。未采集的值保存为未知。
- [x] 按真实执行顺序归并。失败 A 后通过 B，A 仍未解决。编辑不会清除失败，只有后续同一检查或明确覆盖它的有效复验才能解除。零测试伴随真实收集错误按失败处理。
- [x] CLI 在写入最终事件前形成一致摘要，使终端、JSONL、SQLite 回放读到同一结论。Web 复用正式命令集合、辅助检查和隔离清理规则，不把 CLI 的宽松证据升级成沙箱正式验证。
- [x] CLI 已有 [RunOutcome](../src/stellarweaver/domain/__init__.py) 的 `verification_status` 仅有三值。保留其形状，增加独立明细，禁止把新枚举直接写入旧字段。Web 的扩展状态继续按既有协议输出。

| 场景 | CLI 兼容值 | 新明细或界面说明 |
|---|---|---|
| 仅查看目录、查询 Git 状态、无有效验证 | `not_run` | 未执行验证 |
| 真正执行并通过，范围与版本匹配，无未解决失败 | `passed` | 列出实际范围，局部检查不代表全项目 |
| 有未解决的真实验证失败 | `failed` | 保留失败检查与最近一次相关证据 |
| 全部跳过、零测试、缺少身份或关键证据 | `not_run` | 分别展示已跳过或未确认 |
| 曾通过但最后修改后未复验 | `not_run` | 已过期，保留原始通过结果 |
| 超时、取消、被拒绝或未执行 | 无其他有效结论时为 `not_run` | 另列中止原因，不清除既有失败，不把取消显示成通过 |

**验收边界**　CLI 能识别文件工具产生的编辑。如果外部命令可能改写仓库且无法核对版本，应降低确认等级并解释原因。禁止为生成摘要重新执行测试或扫描无限制的目录。

### P0.3 交付前提醒与终态验收分离

- [x] [主循环](../src/stellarweaver/runtime/loop.py)保留一次性提醒，结束时按实际注入的指令和操作重新计算验收。[Web 事务收尾](../src/stellarweaver/web/journal.py)以交付报告和最终状态校准验收结果。

**目标**　保留一次性提醒，但最终状态始终对应最后一条已接纳指令和最后一次有效编辑。

1. 在 [loop.py](../src/stellarweaver/runtime/loop.py) 中将 `_maybe_run_requirement_completion_gate` 内的纯计算与提醒投递拆开。复用 `extract_public_requirements`、`evaluate_completion_gate`、`TaskEvidence`。不复用 TB 的 Bash 专用 `terminal_verification_gate`。
2. 只从用户原始任务和本轮已注入的追加指令提取要求，保留来源顺序和生效区间。历史证据、工具输出、系统提醒、尚未晋升的追问及模型自拟计划不能成为用户要求。后续放宽限制不能抹去之前已发生的违规。
3. 在模型准备结束时沿用原有提醒条件与次数限制。优先指出未解决失败、无依据的通过声明、修改后未复验和明确遗漏。与测试失败提醒去重，不改变用户禁止运行测试、拒绝、取消、审批失效的处理。
4. 在 `_drain_steering(closing=True)` 完成并确认没有新指令后，执行最后一次纯计算。若晚到指令重新打开了采样，则作废旧的预览。最终计算不能发模型请求、写入模拟用户消息、运行工具或重开任务。
5. 在 [journal.py](../src/stellarweaver/web/journal.py) 的 `PgJournal.finish_run` 中用 `Delivery.report()` 的最终快照和最终运行状态核对结果。沿用原有事务、认领令牌和取消收尾顺序。收尾发生中断时，最终记录只能保留真实状态或未知，不给出成功结论。
6. 区分 `candidate_edit_sha256` 的编辑集合摘要与 `final_sha256` 的交付快照摘要。只有相同算法、作用域和采集时点可比较的证据才能支持版本确认。路径存在只能支持“文件存在”，不能支持“功能正确”。

提供终态结论时，允许出现“任务结束，测试通过，仍有一项需人工确认”。`CompletionGateReport.passed` 当前表示未发现已知缺口，不能绕过 `coverage_incomplete`、自由文本未知项或缺失证据直接宣布全部验收完成。

### P0.5a 终态收据、公开投影和导出

**目标**　浏览器、刷新后的历史记录、导出和 CLI 可依据同一份结构化结果复核。以下为建议契约，字段名在实现时可按仓库约定调整。

| 层次 | 最小字段 | 约束 |
|---|---|---|
| 运行身份 | `schema_version`、`run_id`、`revision`、`phase` | 预览与最终分开，按运行和版本去重 |
| 要求 | `id`、`source_index`、`kind`、`label`、`status`、`reason_code` | 只投影允许展示的摘要。自然语言审美、业务正确性等保留人工确认 |
| 验证证据 | `operation_id`、`event_seq`、`scope`、`observed`、`freshness` | 只引用当前用户有权读取的本轮操作。原始观察与当前有效性分离 |
| 交付版本 | `candidate_id`、`snapshot_scope`、`coverage_incomplete` | 无快照时允许空值，不能用时间或文件名冒充摘要 |
| 完整性 | `total`、`shown`、`omitted`、`gap_codes`、`events_truncated` | 截断前计数。区分未采集、零项、截断和无权限 |

建议增加 `acceptance.finalized` 终态事件，在既有 `run.receipt` 中仅放可选摘要，明细由授权事件或已有报告读取。`requirement_gate.evaluated` 与 `requirement_gate.reminded` 继续表达过程。历史记录无该事件时显示“未采集”，不自动按今天的代码重写旧结论。

- [x] 在 [app.py](../src/stellarweaver/web/app.py)、[run_receipt.py](../src/stellarweaver/web/run_receipt.py) 和 [run_export.py](../src/stellarweaver/web/run_export.py) 维护一致的字段白名单。现有需求复核事件导出可能只剩空对象，增加该反例。
- [x] 覆盖 `read_run_receipt` 的事件选择与 20,000 条上限。不能让长任务末尾的最终事件被前段事件挤掉。可按运行单独查询最后一条已提交的终态事件，仍保留截断标识。
- [x] 证据由服务端校验租户、项目、运行和访问权限。摘要不包含原始推理、密钥、主机绝对路径或完整日志。界面点击定位已有检查或授权归档，找不到引用时显示不可用。
- [x] 缺口排序采用未解决失败、过期验证、未覆盖要求、人工确认、已完成。先为严重项保留短说明与引用，再分配其他内容。超出上限时提示剩余条数，不能留下一条没有证据定位的“已验证”结论。

### P0.2 工作台任务验收视图与 CLI 摘要

代码入口为 [api.ts](../frontend/src/api.ts)、[main.tsx](../frontend/src/main.tsx)、[conversation.tsx](../frontend/src/conversation.tsx)、[inspector.tsx](../frontend/src/inspector.tsx)、[runReceipt.tsx](../frontend/src/runReceipt.tsx) 和 [console.py](../src/stellarweaver/ui/console.py)。

- [x] 在右侧检查器增加“验收”入口，保留原有 Diff、验证和收据。会话结束后显示简明摘要，不自动打开侧栏，不改变用户当前选择。
- [x] 运行时只展示已产生的证据，明确标注“进行中”。任务计划仍由 `plan.updated` 驱动。示例“计划 5/5，验收 3 项有证据、1 项待复验、1 项需人工确认”。
- [x] 点击要求可定位命令、测试范围、原始结果、证据过期原因和对应改动。复用既有“在独立工作区复验完整补丁”操作，仅在有合适补丁、权限和复验条件时出现。
- [x] “继续处理缺口”生成可编辑的跟进草稿，用户确认后才发送。禁止自动追加付费任务、扩大权限、绕过退役模型保护或恢复暂停队列。
- [x] 切换会话、历史分叉、重连、重复事件及乱序返回时按 `run_id` 和事件序号选择结果。旧轮次的收据不能覆盖当前轮次。移动端沿用已有检查器布局，支持键盘访问。
- [x] CLI 人类可读模式在结束时追加简短验收摘要，包含有效检查、未完成项和下一步，JSONL 只增加结构化事件，不混入终端文本。避免重复打印模型最终回答。

## 4. 第二批实施明细

### P0.5b 计量基础与运行收据

- [x] 先对齐现有 `run.settings`、`model.*`、`exploration.*`、工具、输入、审批与终态事件。用运行、请求、探索和操作身份去重，重播不增加消耗。实报、估算、未知三类分列，已有部分实报时不把未知补成零。
- [x] 扩展运行收据的构建版本、有效工具与设置摘要、模型响应标识、计划更新次数、拒绝和取消数、最后编辑时点、检查覆盖、重试与压缩信息。服务端没有提供的模型指纹显示未采集。
- [x] 复用 [runReceipt.tsx](../frontend/src/runReceipt.tsx) 的配置、用量和错误详情，摘要默认折叠。运行时仅随真实事件增量更新，保持 SSE 重连和终态读取一致。
- [x] 第一版只显示有可靠来源的计数和时间。单次请求 Token 缺失、缓存字段缺失、重试后成功、输出续写和探索子任务都要有独立测试。

### P0.4 单任务软预算与收敛提醒

- [x] [软预算](../src/stellarweaver/runtime/soft_budget.py)已接入时间、输入、输出和费用目标，支持扣除审批等待、CLI 恢复和提醒去重。
- [x] Web 支持初始目标和[运行中调整](../src/stellarweaver/web/inputs.py)，包含运行锁、权限校验、版本冲突和审计。[浏览器用例](../frontend/tests/acceptance.spec.ts)覆盖调整流程。

**策略**　Web 使用独立的可选软预算，保持现有周额度、审批 TTL、单命令超时和取消语义。不得把 `ENFORCE_RUN_BUDGET` 整体打开。CLI 保留既有硬限制和 `wall_clock_convergence_reminder`，同一阈值只提示一次。

| 阈值建议 | 用户可见行为 | 主 Agent 行为 |
|---|---|---|
| 未配置 | 仅显示已用资源 | 不注入预算提示 |
| 70% | 状态栏显示接近目标 | 不增加请求 |
| 80% | 点明最先达到阈值的资源 | 下一个正常请求前提醒收敛，优先交付和必要验证 |
| 95% | 提示预留收尾时间 | 尚有正常请求时给一次收尾提示，多阈值同时跨越只取最高档 |
| 100% | 显示已超过目标，可调整或按现有入口停止 | 不强杀任务，不额外发起请求，不绕过硬限制 |

1. 时间可选 15、30、60、120 分钟或自定义，另支持输入、输出 Token 和费用目标。未设目标的维度不参与阈值。仅在能够确定模型、币种、价格版本和适用时段时展示费用估算，缺少价格时该维度不可判定。
2. 主动执行时长排除排队与人工审批等待，同时展示总经过时间。用单调时钟累计运行片段，恢复时从已持久化的累计值续算。不能跨进程比较单调时钟原始值。
3. Web 的任务目标随运行保存，运行中调整需要复用身份校验、运行锁、版本冲突检测和审计事件。预算调整不改变权限，也不写入用户追加指令。按钮不得复活已结束任务。
4. 提示只放在已闭合工具事务的安全边界，用户追加指令和取消优先。禁止在待审批、待完成工具组或最后一次回复之后插入。避免修改稳定系统前缀，已提示档位要能跨重连和恢复去重。
5. 验收使用假时钟和脚本模型，覆盖等待、阈值跳跃、动态调低、恢复、无价格、未知用量和预算未设。未配置时模型请求内容、次数与基线一致。

### P1.2 重复行为识别

- [x] 既有能力已核对。[主循环](../src/stellarweaver/runtime/loop.py)处理连续相同工具失败，[流式接收](../src/stellarweaver/providers/streaming.py)检测生成文本复读。
- [ ] 对同版本、同参数、同结果的读取、验证和拒绝做滑动窗口判定，覆盖变更、轮询和追加指令的豁免，先记录命中与误报。

在 [repair.py](../src/stellarweaver/runtime/repair.py) 与 [task_evidence.py](../src/stellarweaver/runtime/task_evidence.py) 已有重复失败和证据追踪之上，额外识别相同参数、相同候选版本、相同结果且没有新信息的重复读取、验证和工具拒绝。建议试验初值为最近 6 次中至少 4 次相同，每组最多一次轻提示。

文件或环境变化、不同测试选择器、新用户指令、明确轮询、等待构建和后台服务状态变化必须打断或豁免重复判定。只记录必要摘要，不能将敏感参数明文写入公开事件。先离线统计命中与误报，再启用提醒。不得将正常审批拒绝改写为可自动重试的工具故障。

### P1.3 分阶段耗时与费用账本

[运行收据](../src/stellarweaver/web/run_receipt.py)已汇总请求和探索次数，[软预算](../src/stellarweaver/runtime/soft_budget.py)已区分主动时间与审批等待。[Harbor 价格计算](../src/stellarweaver/evals/harbor_pricing.py)属于评测链路。以下四项仍需 Web 和 CLI 的分阶段证据。

- [ ] 以运行时间线为主，在任一时刻只向一个互斥阶段归账。阶段包括主模型、工具执行、探索等待、验证与补修、人工等待、其他与未归属。并行工作量另外列示，各工具耗时之和不得直接作为任务总耗时。
- [ ] 每个模型请求只归属一个发起方，主 Agent、探索子 Agent、辅助服务分别计费。标题生成等异步任务只有具备明确关联时才列入附属用量，禁止重复叠加到已包含子项的总计。
- [ ] 标注阶段的采集覆盖、失败请求估算、计价依据和未归属差额。缺失开始或结束事件时显示部分数据。对账展示总时长、阶段并集和差额，按采集精度声明容差。
- [ ] 以串行、并行、重试、取消和截断样本验证。新增统计不得改变原周额度的使用量写入或扣减。

## 5. 第三、第四批及暂缓项

### P1.1 证据优先的长程上下文

- [x] 日常入口通过 `daily_acceptance` 设置 `evidence_priority`。[上下文摘要](../src/stellarweaver/context/manager.py)已扩展补丁、多文件编辑、测试、语法和静态检查等工具记录。
- [x] [确定性召回](../src/stellarweaver/context/recall.py)已有分类、排序、有界摘录、来源标识和省略计数。[专项用例](../tests/unit/test_audit_p0_p1_fixes.py)覆盖压缩摘要、直接检索及手动注册工具。
- [x] [Web 项目入口](../src/stellarweaver/web/execution.py)在非普通聊天模式注册 `recall_evidence`，数据源为当前 Agent 的 `messages`。
- [ ] 用实际项目会话验证压缩后调用、跨轮来源覆盖和普通聊天隔离。[PgJournal.prior_turns](../src/stellarweaver/web/journal.py)仅恢复有限的用户可见对话。需区分已注入消息和未载入的历史工具记录，并验证召回不会将运行时提醒误标为用户约束。
- [ ] CLI 三入口接入受限历史源。覆盖当前分支、忽略历史、清空、撤权和删除边界，区分用户要求、系统提示和过期证据。
- [ ] 补齐当前有效约束、未解决失败、候选版本与适用检查的关联，以及已完成探索的引用。
- [ ] 完成 32k / 64k 同轨迹回放与异常回退验证。现有专项用例使用 2,800 Token 窗口和手动传入的消息列表。

复用 [manager.py](../src/stellarweaver/context/manager.py)、[continuation.py](../src/stellarweaver/web/continuation.py)、[output_archive.py](../src/stellarweaver/web/output_archive.py) 和 CLI 的 [SessionStore](../src/stellarweaver/session/store.py)。

1. 从已持久化事实提取有界任务状态，依次保留当前目标与有效限制、未解决失败、最新交付版本和适用检查、已完成探索的引用。普通长日志进入现有归档，保留来源标识。
2. 先做受限的确定性召回，必要时只向日常入口暴露 `recall_evidence`、`search_task_history`。按当前用户和当前分支的可见范围检索。遵守忽略历史、清空边界、撤权和删除。旧证据不匹配时只能作为历史观察，不能授权工具或证明当前版本通过。
3. 在 32k、64k 两档合成窗口中回放相同轨迹，比较关键约束留存率、有效证据召回、无关内容占用、压缩次数和前缀变化。超窗或索引异常时回退到原有压缩逻辑。首版不引入向量库和额外模型。

### P1.5 CLI 交互与恢复一致性

- [x] [CLI 三入口](../src/stellarweaver/cli.py)均接入日常验收与软预算，均有注册表和模型资源清理路径。`chat` 已有追加指令、排队和审批焦点控制。
- [x] [本地恢复](../src/stellarweaver/session/store.py)对中断的命令、通过命令授权的工具和未确认只读的远程操作保留未知状态，不自动重放。已有[恢复一致性测试](../tests/unit/test_cli_recovery_consistency.py)与[追加及取消测试](../tests/unit/test_cli_steering.py)。
- [ ] 核对三入口有效工具清单与禁用计划的行为。`exec`、`chat` 有默认启用和显式覆盖逻辑，`resume` 直接依据配置注册，需验证预期差异和恢复后的权限。
- [ ] 统一 `/status`、终端摘要、Markdown 和 JSONL 的验收及软预算统计。当前 `/status` 主要显示上轮请求、工具、Token 和硬限制。

核对 `exec`、`chat`、`resume` 三条构造路径的有效工具、计划开关和验收策略。保留 `/plan` 只读模式与 `update_plan` 进度工具的语义区别。复用现有 `/steer`、追问队列和审批焦点控制。恢复时重新确认工作区与命令权限，不能复用已经失效的审批或自动重放中断工具。

在 `/status`、结束摘要、Markdown 导出和 JSONL 回放中展示同源统计。以 [test_cli_steering.py](../tests/unit/test_cli_steering.py)、[test_cli_recovery_consistency.py](../tests/unit/test_cli_recovery_consistency.py) 和 [test_session_cli.py](../tests/unit/test_session_cli.py) 为回归入口，覆盖禁用计划、切换会话、非交互输入、审批中追加及取消。

### P1.4 实验看板补齐 Evidence v2 指标

- [x] 已有工作台发布与展示基础，包括按试次统计回传、发现数、候选变化类别、父复核与准入耗时及旧账本兼容。
- [ ] 补齐按轮次的送达率、发现展示和处置率、最终版本分布、判定与官方结果交叉表、Checkpoint 与提交效率。按下表逐项复算，并覆盖缺失及混合协议样本。独立 `benchmark-site` 的轨迹展示不计入工作台交付。

使用 [terminal_experiments.py](../src/stellarweaver/web/terminal_experiments.py) 的发布模型与公开投影，核对 [experiment_records.py](../src/stellarweaver/web/experiment_records.py)、[experiment.tsx](../frontend/src/experiment.tsx) 和前端类型。只发布统计、可公开原因码与来源覆盖，禁止从浏览器读取原始运行目录、私有消息或模型推理。已有发布物不覆盖，按需生成可回滚的新版本。

| 离线验收项 | 本次 Fast19 V2 对照值 |
|---|---|
| 初审、复审和回传 | 19 + 8 轮，实际回传 26/27，允许回传的报告送达 26/26 |
| 展示与处置 | 44/68 条展示，Blocking 展示 13/24，修复验证 3/25 |
| 最终版本 | 一致 8，变化 5，未知 6 |
| 最后一轮判定对照官方通过 / 失败 | pass 为 10/3，fail 为 0/2，inconclusive 为 3/1 |
| 协议效率 | Checkpoint 拒绝 159/189，最终提交尝试 162 次，成功提交 26 轮 |

以上数字只用于归档复算，禁止写入生产判断。测试使用脱敏样本并包含无 Critic、旧协议、部分缺失与混合账本。缺少明细时展示“未采集”，不得凭总数补算缺失字段。保留历史排序、分组和权限边界。

### P2 独立立项条件

| 编号 | 范围 | 开始前要解决的问题 |
|---|---|---|
| P2.1 | Web 原生 Critic 继续暂缓 | 若重新立项，仅考虑用户主动触发、冻结候选、隔离只读视图、独立费用与时间上限，先验证收据与回传覆盖 |
| P2.2 | 受控项目记忆和跨会话检索 | 明确租户隔离、记忆来源、审核与删除、过期重验和历史清空语义 |
| P2.3 | 会话树与跨模型对比 | 保持分叉快照、补丁和模型选择可追溯，不自动启动多模型任务 |
| P2.4 | 后台进程与任务面板 | 先设计权限、终止进程组、Windows Job Object、输出上限、恢复及清理证明 |

## 6. 首批最低验收矩阵

| 编号 | 合成场景 | 必须满足 |
|---|---|---|
| V01 | 仅执行 `git status`，最终回复声称测试通过 | CLI 不报通过，启用复核时指出缺少有效测试 |
| V02 | 全跳过、零测试、零测试伴导入错误、有效通过 | 前两者未确认或跳过，第三种失败，最后一种按实际范围通过 |
| V03 | A 失败 → B 通过 → 编辑 → A 同范围通过 | B 不清除 A，编辑不清除失败，最后一次有效 A 才解除 |
| V04 | 验证后再次修改、命令执行期间文件变化、快照缺失 | 过期与未知分别呈现，原始结果保留，不能显示当前已验证 |
| V05 | 仅局部测试通过、仍缺正式命令，或正式通过但辅助检查仍失败 | 标明覆盖差异，既有自动追问暂停和补丁交接约束不被放宽 |
| V06 | 用户禁止测试、免测、后续放宽限制或明确新增验证要求 | 按时间区间处理。豁免不冒充通过，历史违规不被抹掉 |
| V07 | 提醒之后编辑、追加要求、结束锁竞争、追问排队 | 重新计算最终验收。按原协议接纳或拒绝，不能静默丢失或把下一轮指令提前计入 |
| V08 | 审批拒绝、取消、Worker 中断、恢复时工作区已变 | 终态不误报通过，不重放有副作用的操作，不重复发送提醒 |
| V09 | 无项目聊天、只读问答、主观视觉要求、覆盖不完整 | 不发起代码验证，不用文件存在推断主观要求已完成 |
| V10 | 长输出、多缺口、事件超过收据读取上限、无效引用 | 缺口计数与裁剪一致，证据可定位或明确不可用，最终摘要仍可读取 |
| V11 | SSE 重连、刷新、乱序、分叉、旧记录没有验收事件 | 不重复、不串轮、不把历史未知显示为零缺口 |
| V12 | 跨租户请求、伪造操作 ID、受保护路径、敏感输出 | 服务端拒绝或安全省略，导出和公开事件不泄露内容 |
| V13 | CLI 正常、JSONL、回放与恢复 | 验证语义一致，旧消费者可解析，终端文本不混入 JSONL |
| V14 | TB4.1 与 SWE-bench 冻结样本 | 工具、提示、指纹、预算、回传与已有行为回归通过，未新增日常事件或工具 |

### 6.1 测试入口

以下命令供实施后从仓库根目录执行。任务书本身不代表功能已经交付或测试已经通过。新增测试应纳入对应套件，使用 FakeModel、脚本执行器、临时工作区和脱敏样本。不要运行真实模型或重新启动 Harbor 作业。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_product_acceptance.py tests/unit/test_group1_verification_receipts.py tests/unit/test_group2_requirement_gate.py tests/unit/test_requirement_completion_gate.py
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_web_run_receipt.py tests/unit/test_live_plan_and_diff.py tests/unit/test_cli.py tests/unit/test_cli_steering.py tests/unit/test_cli_recovery_consistency.py tests/unit/test_session_cli.py
.\.venv\Scripts\python.exe -m pytest -q tests/unit
.\.venv\Scripts\python.exe -m pytest -m eval_regression -q
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m mypy src
npm --prefix frontend run build
```

集成测试仅使用已迁移的独立测试数据库，`STELLARWEAVER_TEST_DATABASE_DSN` 不得指向在用工作台。Playwright 使用隔离的假模型服务和夹具，检查 `SW_WEB_E2E_BASE_URL` 没有指向在用实例。修复模式用例按测试配置启用 `SW_WEB_E2E_REPAIR`。未满足前提而跳过的用例应单列，不能记为已通过。

```powershell
.\.venv\Scripts\python.exe -m pytest -q -rs tests/integration/test_web_inputs.py tests/integration/test_web_recovery_consistency.py
npm --prefix frontend run test:e2e -- tests/acceptance.spec.ts tests/live-plan-diff.spec.ts tests/run-inputs.spec.ts tests/workbench-parity.spec.ts
```

新增验收面板 E2E 覆盖 V04、V07、V09–V12，在新文件创建后将其加入命令。看板批次另跑 [test_experiment_records.py](../tests/unit/test_experiment_records.py) 和 [experiment-dashboard.spec.ts](../frontend/tests/experiment-dashboard.spec.ts)。出现评测快照差异时先定位入口泄漏，不通过刷新冻结基线消除差异。

## 7. 交付、灰度与回滚

首批建议拆成四个可独立复核的提交。每个提交包含相应回归测试。

| 顺序 | 交付内容 | 进入下一步的条件 |
|---|---|---|
| 1 | P0.1 收据与 CLI 摘要 | V01–V05、V13、V14，含修复前能复现的反例 |
| 2 | P0.3 终态计算与版本核对 | V03–V09、V14，证明末次复核没有增加模型调用 |
| 3 | P0.5a 事件、投影、收据与导出 | V07–V13，核对浏览器公开数据与导出一致 |
| 4 | P0.2 验收面板、交互与使用说明 | 前端构建、隔离 E2E、首批矩阵全量复查及评测隔离门禁 |

- [ ] 初期只记录结果，与既有交付状态对照。差异必须能通过收据、范围或版本解释。之后启用只读 UI，最后开放用户主动复验和跟进。预算提醒、行为纠偏与召回使用独立的入口级开关。
- [x] P0 实施结果已写入 [ACCEPTANCE.md](ACCEPTANCE.md)，用户操作已写入 [USAGE.md](USAGE.md)，并已同步 [ROADMAP.md](ROADMAP.md)。
- [x] [验收总账](ACCEPTANCE.md)已记录后续 G5 重建、四个服务健康状态与健康检查端点验活。
- [ ] 关联当前源码、发布版本与生效配置，补齐触发样本、通过与跳过项、界面截图和导出样例。
- [ ] 发布前检查活动任务和队列，避免中断运行。部署后核对 API、Worker 和前端版本，验证旧轮次与新增轮次。发生误判、越权、不可恢复的排队异常或评测差异时，关闭新增策略与展示或回退相应提交，保留原始记录与验证历史。
- [x] 第一批已有[浏览器用例](../frontend/tests/acceptance.spec.ts)验证从终态摘要定位过期检查、查看命令与生成可编辑草稿。无需付费基准复跑，也不以所有任务都显示绿色为目标。
