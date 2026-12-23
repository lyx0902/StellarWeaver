# Web 工作台主回答保护与历史续接修复任务书（P0 / P1）

**交接给 Neon · 已完成实施与验收（2026-12-23）。** 目标是在不改变 CLI、SWE-bench 和 Terminal-Bench 行为的前提下，让用户看到、导出和下一轮模型接收到的主回答一致。系统验收可以补充证据，不能把一份有效报告静默换成一句无关说明，也不能把已经被证伪的结论继续当成事实。

## 0. 起点、边界与验收口径

基线是 `7fa7868` **加当前未提交的 Neon 改动**。前者用于比较非 Web 行为，后者是实施起点。先记录 `git status --short`、`git diff --stat` 及未跟踪测试，保留已有劳动。禁止整树回退、整文件覆盖、重写旧会话或刷新评测基线来消除差异。只处理下列 4 项 P0、5 项 P1。P2 暂缓，不改上下文注入频率、预算策略、统计口径之外的成本面板或系统追加调用范围。

### 两组脱敏回放样例

| 样例 | 已核实的事实 | 必须验证的结果 |
|---|---|---|
| A · 分析后被覆盖 | 第 6 次返回 4,083 字符完整审查。验收把中文前缀拼入路径，发出 `UNVERIFIED_DELIVERABLE_PATH`。第 7 次只返回 436 字符的路径澄清。旧 outcome 保存后者 | 旧数据不动，所有读取入口恢复完整审查。新分析任务不再因该路径触发追加。强制构造同类提醒时仍保留主回答 |
| B · 直接编辑续接 | 中间三轮 blocked。新一轮成功召回、编辑、验证，最终 3,381 字符。实际 `prior_turns()` 只带入 A 的 436 字符。偏好 smart、旧开关 false，未触发 gate 和主回答选择 | 新一轮发给 FakeModel 的历史含 A 的完整报告，排除失败轮次和无关澄清。B 自己的最终回答不受恢复 A 影响。另跑 gate 确实开启的样例 |
| B · 工具和缓存 | 11 次请求，7 次上报缓存，命中 364,676 / 覆盖输入 401,796。9 次前缀变化中 6 次单尾、3 次双尾。一次脚本 4,407 字符超限，缩至 2,806 后成功。Ruff 缺失，最终验证 unconfirmed | 源事件可证明的 9 次动态刷新、0 次真实前缀变化。命中率 90.76%，覆盖 7/11。超限原因明确，跳过不记通过 |

只用合成数据和离线模型复现。示例长度、索引、文件名、任务语言和固定摘要均不能写进业务判断。真实记录只读核验，不复制用户代码、提示全文、密钥或完整事件到仓库，不向 ICT 写入，不启动付费任务。

**推荐施工顺序**　先锁定 P0.4 的隔离基线，再并行设计 P0.2 的统一读取与 P0.3 的写入契约，落地 P0.1 后跑旧轮次全链路。第二批完成 P1.1–P1.5。下文复选框只在可复现的验证通过后勾选。

## 第一批 · P0

### [x] P0.4 先隔离 Web 行为，保住非 Web 基线

**问题。** 当前工作树改了 [共享策略](../src/stellarweaver/policy/__init__.py)、[主循环](../src/stellarweaver/runtime/loop.py)、[需求提取](../src/stellarweaver/runtime/requirement_gate.py) 和 [缓存审计](../src/stellarweaver/context/cache_audit.py)。[CLI](../src/stellarweaver/cli.py) 也设置 `daily_acceptance=True`。仅从 BENCHMARK_TOOLS 排除两个工具、保持 HarnessConfig 默认值或验证 YAML 摘要，都不能保证 CLI 和评测行为一致。

1. 先对照 `7fa7868` 拆出本轮共享改动，逐块把 Web 专用逻辑移至 `src/stellarweaver/web/`，保留其他人的无关修改。首选在 [execution.py](../src/stellarweaver/web/execution.py) 组装 Web 专用实例和适配器。禁止全局 monkey patch、按任务名分支、根据模型名、环境变量或 `daily_acceptance` 猜测入口。
2. [command_policy.py](../src/stellarweaver/web/command_policy.py) 限定已注册的 Web 内建 `recall_evidence`、`read_archived_output`。核对真实工具身份、只读属性、原策略禁止、强制审批、Hook、租户和 run 归属。禁用或未注册时不授予能力。保留已有只读 Git 改进、直接编辑授权、撤权和工作区互斥。共享 READ_TOOLS、BENCHMARK_TOOLS、CLI 工具 schema 与基线一致。
3. 把路径归一化、提醒决策、主回答选择、验证解释和动态尾部分类限定到 Web。共享构造器当前由 [runtime/service.py](../src/stellarweaver/runtime/service.py) 创建 Agent，重置过程会重建缓存审计器和修复控制器。须测试真实 Web 构造和重置路径，不能只在单测里手动设置字段。优先复用入口装配，避免复制整套 Agent 循环。如果确需新增共享扩展点，**先单列说明并确认**，仅允许默认无行为的显式实例依赖，非 Web 不创建、不调用、不发新增事件。不能借机修改原有默认实现。
4. 冻结非 Web 的配置序列化、模型请求序列、提示和工具列表、审批结果、验收提取、最终回答、缓存事件字段、预算及 Critic 回传。以同样模型脚本和输入对比基线及当前版本，忽略时间戳、随机 ID 等非确定字段，保留有意义的顺序和内容。不得给 CLI 或评测添加空字段补齐 Web schema。

**通过条件**　CLI 默认和显式开启需求检查、评测默认和冻结配置的行为对照均一致。Web 三种运行模式分别测试召回和归档读取，含强制审批、越权拒绝、关闭召回、普通对话不暴露不应有的工具。跨入口同进程先跑 Web 再跑 CLI，避免状态污染。

### [x] P0.2 一次确定主回答，所有读取入口复用

**现状。** [conversation.tsx](../frontend/src/conversation.tsx) 只在有事件时推断主回答。[main.tsx](../frontend/src/main.tsx) 仅给当前聚焦轮次传 events。历史列表、导出和 [PgJournal.prior_turns()](../src/stellarweaver/web/journal.py) 各自读旧 final_text，导致点开旧轮次看起来恢复，切回续接轮次又丢失。

**推荐契约。** 新增 `web/answer_resolution.py`，实现可离线调用的纯解析函数及批量读取适配。输入为当前 run 的终态、已有 outcome、按 seq 排序且按 run 隔离的必要事件和可信工具收据。统一输出以下字段，命名可沿用既有约定。

| 字段 | 含义与约束 |
|---|---|
| `final_text` | 对外唯一主回答。保留原 Markdown、换行及代码块。不得先截断再判断 |
| `answer_selection` | 版本、来源、选择原因、主回答事件 seq、提醒和后续回答 seq（存在时）、必要的内容摘要。引用仅限本轮 |
| `system_supplements` | 有序、去重的补充或初稿，标明来源、类型与是否需要突出展示。不要把历史工具原文或内部指令当作补充 |

**读取优先级与老数据恢复**

1. 新终态有有效版本化选择时，以持久化主回答为准。若事件仍在，校验同 run、seq 与内容摘要。选择记录无效或缺失时进入兼容分支。用户可见正文不依赖浏览器是否收到完整 SSE。事件清理后仍可使用已持久化正文。
2. 兼容 Neon 过渡记录。识别已有 `assistant.answer_selected` 的 `preserved_primary` / `promoted_followup` 和 `system_supplements`。旧事件只有 mode 时在对应提醒前后定位候选，按 P0.3 核对真实进展。不把“没有新字段”当成“没有主回答”。
3. 对更早的记录，按生成顺序找最后一次真实 `input.injected` 之后、`requirement_gate.reminded` 前最后一个非空且无工具调用的主 Agent 答复，以及提醒后的答复和证据。原始事件看 `tool_calls`，公开事件看 `has_tools`。排除 delta、子 Agent、标题、工具消息和系统提示。`input.accepted` 后撤回且未注入不切段。没有提醒或只有正常回答时保持原语义。
4. 只有能可靠定位来源才用 P0.3 恢复。缺事件、事件截断、多段无法归属或无可靠候选时保留可用终态正文，必要时退回既有最后有效 assistant 正文，并标明证据不足。不得靠字符长度、关键词、固定轮次号或“倒数第二条”猜测。失败、中断、撤销、补丁复验不能被恢复成成功任务。
5. 旧数据只做读取投影，不回写 `sw.events`、`sw.messages`、`sw.runs.outcome`、旧签名或用量。按已授权的 run 集合批量读取必要事件，优先过滤存在提醒的旧轮次。保留 tenant、成员权限、软删除、上下文重置及事件上限。避免历史页每轮单独查询和装载全部 delta。

**必须接入的消费者**

| 入口 | 修改位置和验收要求 |
|---|---|
| 当前轮、刷新、SSE 完结 | [db.snapshot / db.recent](../src/stellarweaver/web/db.py)、[app.py](../src/stellarweaver/web/app.py)、[前端 Turn](../frontend/src/conversation.tsx)。运行中可以流式预览，终态重新取权威结果。不能再让最后一条 assistant 消息覆盖已选主回答。延迟、重复、乱序事件不得造成结尾闪回 |
| 历史列表和旧轮切换 | `db.recent(session=…)` 与 [main.tsx](../frontend/src/main.tsx) 在没有事件时也能展示相同主回答与补充。执行过程、正文和补充避免重复渲染。保留现有 50 轮列表限制 |
| 续接与证据召回 | `PgJournal.prior_turns()` 先解析再执行既有 8 轮、用户 8,000、回答 12,000 字符限制。保留追加用户指令及其顺序，遵守 [AFTER_CONTEXT_RESET](../src/stellarweaver/web/continuation.py)。仅主回答作为历史 assistant；纠错或失败结论应进入主回答。补充和被替换草稿不重复注入。核验 `recall_evidence` 不把废弃澄清当主结论 |
| 导出与收据 | [run_export.build / render](../src/stellarweaver/web/run_export.py) 的 JSON 和 Markdown 统一输出选定正文和分离的补充，原始事件区保持原有顺序与脱敏。收据只需引用选择原因和 seq，保持旧用量原样，不复制长正文。覆盖 [run_receipt.py](../src/stellarweaver/web/run_receipt.py) 和公开字段白名单 |

**硬性断言**　对 A、B 两组分别比对聚焦详情、非聚焦历史、导出主字段、下一次实际模型请求的历史 assistant。短正文逐字一致，长正文只允许在既有上下文预算边界截取同一正文前缀。断言旧数据读取前后原始记录摘要相同，接口不能向其他账户暴露正文。


### [x] P0.3 用实际证据决定主回答，保留真实纠错

[当前主循环](../src/stellarweaver/runtime/loop.py) 的 `_substantive_progress_counts` 按工具名和 ok 计数，`_select_final_answer` 据此二选一。运行成功与验证成功有区别。新写入和 P0.2 旧记录必须共用同一套判定规则。

**实施步骤**

1. 系统确实注入验收提醒时，记录前一个非空、无工具调用、已完成的主回答 seq 和当前工具结果边界。保留触发来源。一次提醒后的多次模型、工具和重试属于同一段，不能只看最后一次请求。实际注入用户追加指令立即终止旧段，优先回应用户。正常轮次不得新增模型调用。
2. 新增 Web 证据分类函数，优先复用 [verification_receipts.py](../src/stellarweaver/runtime/verification_receipts.py) 与 [acceptance.py](../src/stellarweaver/runtime/acceptance.py) 已有判定。使用 operation_id 去重并结合候选版本、目标路径和执行时间。仅对候选之后产生的有效收据计入变化。新建、删除、修改按操作类型、前后摘要、实际发布状态核对，补丁逐文件核验。相同内容替换、撤销、回滚、冲突和结果不明均不算成功编辑。
3. 对命令和测试区分未执行、只读元数据、跳过、零测试、执行失败、过期、清理未确认、有效通过。仅目标匹配且实际执行的验证才能改变结论。测试失败可构成推翻证据，不能因工具状态为 error 而忽略。正文纠错无工具证据时，使用明确的纠错信息或保守并列展示，不靠语言关键词自动丢弃一方。
4. 在 Web 正常完成路径中先决策，再生成最终验收、报告、持久化 outcome 和公开事件。参考 [PgJournal.finish_run](../src/stellarweaver/web/journal.py)。选择事件要可追溯，重试不重复追加。预算耗尽、断流、空答、拒绝、取消和中断的分支必须单独覆盖。可以展示最后有效候选并标明任务未完成，不能改变运行状态、写入事实、计费或续接资格。
5. 页面保持一份主回答。普通澄清默认折叠为“系统验收补充”，有效替换后旧答折叠为“验收前初版”。存在矛盾或未完成操作时突出显示最新证据与限制。所有入口统一消费解析结果，禁止前端维护第二套独立裁决。

| 追加段实际结果 | 选取规则 |
|---|---|
| 无工具或只有列表、读取、Git 查询，后续仅说明路径 | 完整原答为主，纯澄清折叠 |
| Linter 未安装、空测试、无效参数、同内容编辑 | 不因 ok、退出码 0 或执行次数晋升；新限制若影响旧结论，正文明确标注 |
| 真实修改且新报告描述最新产物 | 采用完整新报告，原答保留为初稿。仅一句“好了”不能吞掉原有仍有效分析 |
| 原答声称通过，追加验证失败 | 失败结论必须在正文可见且随历史续接。完整纠错可晋升，否则生成明确更正摘要并保留有用分析。错误通过声明不可独立出现为主结论 |
| 只读后发现原结论错误，或新旧无法自动判定 | 突出并列两个版本和疑点，保留最新纠正，不能将纠正只藏在折叠区。不得为选择答案另调模型 |
| 实质修改后返回空白、断流或超时 | 不晋升空答。保留有用内容并标注修改后的实际状态及未验证部分，继续保留失败状态 |
| 用户在验收期间实际追加新要求 | 重新分段，新要求的正常回应优先。已撤回、未注入的输入不触发此逻辑 |

**反例测试**　使用 [现有专项测试](../tests/unit/test_web_ergonomics_p0_p2.py) 中的 FakeModel 扩展上表，另测多工具单轮、连续失败后恢复、仅改空白、先验证后编辑导致验证过期、执行后清理失败、重复事件和模型长度续写。不要只测私有选择函数，必须含 Web 入口到 PG 持久化再到下一轮请求的一条完整链路。

### [x] P0.1 中文路径纠偏不破坏真实名称和禁止修改约束

现有 [路径提取](../src/stellarweaver/runtime/requirement_gate.py) 中 `_CJK_ASCII_PATH_SPLIT_RE` 会剥离所有中文前缀。真实反例为“请不要修改 中文API.py”，提供修改该文件的合成收据后，旧版报告 `NEGATIVE_CONSTRAINT_VIOLATION`，当前版错误通过。该检查属于事后验收，不能代替文件权限和写入前冲突检查。

- 仅在 Web 请求解释层构造候选。保留原 token、引号、反引号、空格及自然语言边界。显式引用路径和已分隔的完整合法文件名优先。绝不按“连续中文 + ASCII”直接截掉中文，也不把 `测试`、`分析` 等可能属于文件名的词机械删除。
- 只有明确粘连的请求引导词才生成备选。按完整原路径、合法工作区内的原始观测、同轮读取/修改收据、明确引导词拆分进行消歧。删除后原文件可能不存在，创建前新文件也不存在。缺少磁盘命中不能排除合法原名。不得跨工作区搜索，不触碰受保护目录，沿用原始路径安全判定。
- 对禁止修改、限制目录和例外授权采用保守语义。不能缩小禁止范围或扩大豁免范围。歧义时保留原始候选，避免误报通过。不得把解释结果直接用于自动选择写入路径。
- 按子句识别读入对象和交付对象。纯审查、解读不凭文件名生成交付缺口。混合“读 A 并修改 B”保留 B；“分析后写报告”“review and optimize”“不要修改 A，只改 B”保留实际要求。用户追加、否定和显式撤销保留顺序。主动 gate 与最终验收使用同一解析结果，覆盖 smart、strict 和仅记录模式。

| 例句 | 断言 |
|---|---|
| 请你读取我的Task2_v2.py，看看哪里还能优化提升 | 识别输入文件，零虚假交付提醒 |
| 请你帮我看一下需求分析.py | 保留中文文件名，不产生交付要求 |
| 请保存 报告2026.md；请修改 版本v2.py；请创建 资料src/app.py | 三个路径原样保留，包括目录名 |
| 请不要修改 中文API.py | 修改中文原名时报告违规；只修改另一个 API.py 时不误判同名 |
| 请读取 A.py 并创建 B.md | A 作为输入，B 作为交付；未产出 B 时 smart 可触发一次提醒 |
| 同时存在 中文API.py 与 API.py，或路径带引用、空格、嵌套目录 | 引用优先，冲突时不擅自改写，保留原有越界和链接保护 |

## 第二批 · P1

### [x] P1.1 四档配置只保留一个用户入口

当前 [settings.tsx](../frontend/src/settings.tsx) 的独立下拉框和能力明细里的旧布尔值可相互矛盾。[execution.py](../src/stellarweaver/web/execution.py) 优先处理旧 false，导致选择 smart 实际为 off。

- 在 [preferences.py](../src/stellarweaver/web/preferences.py) 统一解析请求值、实际值与限制原因。设置页仅保留 `off / record_only / smart / strict` 下拉框，隐藏旧布尔控件。旧字段只做兼容输入或内部派生值，不给共享 HarnessConfig 增加字段。
- 在默认值填充前识别字段是否真实存在。无旧偏好且部署允许时默认 smart。旧显式 false、旧 false 与默认填入的 smart 同时存在且无法区分用户意图时保守迁移为 off。旧 true 且没有新字段映射 smart。展示迁移后的真实值，用户显式重选并保存时清理冲突的旧覆盖。已保存新版取单一来源，不能再次被旧默认值压回 off。
- 账户、项目、继承、固定值、预设切换、历史还原、版本冲突及撤权都走相同规范化。把 [settingsSystem.tsx](../frontend/src/settingsSystem.tsx) 诊断、项目范围编辑、API 校验、Worker 和 [run_settings](../src/stellarweaver/web/run_receipt.py) 对齐。保留部署硬限制及只读、普通对话约束。修改检查策略不得重新授权直接编辑。
- 提交时冻结实际策略和来源，旧排队任务遵循原快照，后续保存不追溯更改。诊断显示“希望使用 / 实际生效 / 原因”，公开事件允许显示模式枚举，禁止回显内部提示。
- off 无主动 gate；record_only 只记录；smart 只提醒高置信度缺口；strict 在允许的预算、状态下提醒所有真实缺口。保持每轮最多一次需求提醒，最终被动验收独立。分别验证 evaluated、reminded、answer_selected 与模型请求数，不能用“未追加”推断 smart 生效。

### [x] P1.2 正确识别连续动态尾部

- 在 Web 审计适配层标记本次构造的动态消息来源，参考 [loop.py 中的上下文构造](../src/stellarweaver/runtime/loop.py) 和 [manager.py](../src/stellarweaver/context/manager.py)。只承认末尾连续的工具证据、修复反馈和预算建议。不可把相似的用户内容、历史总结或固定 system 提示抹掉。
- 用前后两个快照分别确定动态后缀起点，再比对稳定部分。模型、工具 schema、固定指令或已存在历史内容变化、稳定历史被截短仍报非预期。稳定前缀完整保留且只发生动态后缀替换、删除、重排或其位置被合法新历史占用，才算尾部刷新。纯追加不额外报错，压缩和重试保持已有处理。旧事件证据不足时保留原值，不能仅凭最后一条是 system 猜测来源。
- 保留原始首次差异位置、前缀计数和用量。第 9–11 次旧消息数 26/28/31，一致数 24/26/29，前条为修复反馈，后条为工具证据。合成双尾复现后应全部识别为正常刷新。另测 0、1、2、3 条、仅删除、真实中段改写与模型变更。只改分类，不重排模型输入、不改缓存策略。

### [x] P1.3 跳过验证不能算通过

- Web 统一归一化工具结果，再供应修复诊断、主回答选择、最终验收和收据。参照 [repair.py](../src/stellarweaver/runtime/repair.py) 现有 `exit_code == 0` 分支，确保跳过判断在成功判定和清除历史失败之前完成。别只改前端标签。
- 已执行且有效通过、失败、跳过、零测试、未运行、超时、取消、结果不明必须可区分。`ruff_not_installed` 保留跳过原因，诊断可用 `CHECK_SKIPPED`，不得消除已有失败、晋升补充或制造验证通过证明。不要将 `supplemental_only` 视为完整必需验证。
- 检查实际执行脚本的 `SW_WEB_RUNNER_IMAGE`，区别于 broker、API 和宿主机。若维护 Web 专用 runner，可固定兼容版本的 Ruff 并在无网络容器实测。若镜像共享或无法提供 Ruff，提前提示不可用并避免无效审批。不得为此变更 CLI 依赖、评测镜像或在用户项目安装包。两条分支都测。


### [x] P1.4 Python 沙箱超限给出可执行的反馈

- [SnippetArgs](../src/stellarweaver/tools/development.py) 的 `code` 当前上限为 4,096 字符。[ToolRegistry._dispatch](../src/stellarweaver/tools/registry.py) 在 prepare 前校验参数。Web 必须在能够看到结构化错误的位置处理，单独包装 prepare 捕获不到超长输入。同时覆盖 JSON Schema 和 Pydantic 校验路径。
- 只对已注册 Web `run_python_snippet` 的 code 长度错误增强说明。从实际 schema 获取上限，长度按校验器的字符口径统计。保留 `INVALID_ARGUMENTS`、调用 ID 和原始审计语义。只公开安全的字段名、长度、上限及修正建议，禁止记录或回显脚本正文、异常原文、凭证或完整参数。
- 模型工具返回和用户界面均可读到“code 长度为 4407，最多 4096 字符。请缩短，或拆成能独立执行的验证步骤。”不要自动裁剪、拆分执行、提高上限或发送审批。无效 JSON、错误类型、超时字段越界不得误报为脚本过长。
- 验收 4,095、4,096、4,097、4,407、多字节字符和重试 2,806 的样例。超长请求没有执行器调用和审批记录，修正后按原有权限审批及执行，且模型下一次输入包含有用的修正信息。

### [x] P1.5 交付提示与真实能力一致

[execution.py](../src/stellarweaver/web/execution.py) 在范围提示后还会拼接通用历史交付引导。[command_policy.py](../src/stellarweaver/web/command_policy.py) 的错误建议和 [conversation.tsx](../frontend/src/conversation.tsx) 旧错误文案也要核对。统一从本轮实际模式、会话隔离状态、账户权限、部署能力和快照可用性派生提示，与 [app.py](../src/stellarweaver/web/app.py) 及前端按钮条件一致，不能只看项目最新偏好。

| 真实能力 | 合理引导 |
|---|---|
| 直接编辑，收到成功写入回执 | 已写原目录，可在 IDE 或 Git 查看，无历史文件交付入口 |
| 直接编辑未改动、冲突、发布中断或结果未知 | 准确提示未改动或待核对，不能宣称写入成功或自动回滚 |
| 隔离会话且有交付权限及有效快照 | 指向可用的历史交付或普通写回。旧隔离会话即使项目已切直接编辑，仍按原会话判断 |
| 禁用写回、非所有者、无快照、只读或普通对话 | 只推荐实际可见的查看、下载差异等操作，无对应能力则不承诺按钮 |

测试实际提交给 FakeModel 的提示、未登记命令返回及用户界面三个出口。直接编辑样例不得再收到“通过历史文件交付获取副本”的指令。不得过滤或篡改已经保存的历史回答。

## 交付验收与回归

### 必做的端到端测试

1. **历史 A → 三轮 blocked → B。** 用临时 PostgreSQL 写入合成旧事件，保留错误的 436 字符 outcome。先读详情和历史列表，再导出 JSON、Markdown，最后通过 Web Worker 发起 history 续接。捕获 FakeModel 第一个请求的 messages，按角色和 seq 检查完整审查仅出现一次，旧澄清不得占用主答位置。记录每个入口主正文的长度和 SHA-256，不打印正文。刷新、切换轮次后再验一次。
2. **新任务实际走 gate。** 分别构造 smart 高置信度遗漏、strict 纯澄清、补测失败、真实修改后新报告、空答及中途用户纠正。查配置快照、gate 事件、选择记录、最终验收、PG outcome、收据、导出和下一轮请求。检查 only-record、off 和纯分析无额外模型调用。正常无提醒时不强求产生选择事件。
3. **隔离与故障。** 覆盖 `history`、`fresh` 仅本轮忽略、`reset` 从本轮清空及其下一轮。跨租户、其他成员、已删除会话、超长正文、同会话多条相同文本、无事件、SSE 重放及截断、真实用户追加和撤回各有断言。不能通过历史恢复重新引入已清空内容。
4. **真实工具边界的离线回放。** 使用临时项目与独立恢复目录，验证 direct 授权初开需确认、普通设置保存免重复确认、撤权旧请求失效，Auto 和修改模式审批规则保持。测试召回成功、脚本超长后恢复、Ruff 缺失、双尾刷新分类及交付引导。文件哈希用临时项目的前后内容计算。
5. **非 Web 对照。** 对照 `7fa7868` 在项目外的独立基线副本运行相同离线输入，覆盖 CLI 三个 daily_acceptance 入口涉及的解析、无工具答复、提醒后补答、只读权限与缓存事件。保留 [评测回归说明](EVALUATION.md) 规定的旧快照和 v2 样本。比较工具集合、请求和回答，任何未经解释的差异都阻止宣称隔离完成。

### 测试落点和建议命令

- 单测沿用现有 [专项用例](../tests/unit/test_web_ergonomics_p0_p2.py)、[收据](../tests/unit/test_web_run_receipt.py)、[偏好](../tests/unit/test_web_preferences.py)、[命令策略](../tests/unit/test_web_command_policy.py)。将断言“共享 READ_TOOLS 必须扩充”改为“Web 已注册工具可用、共享集合与基线一致”，保留或增强原有实际行为断言。新增直接验证线上故障的反例，不能弱化旧断言换通过。
- 集成测试参考 [本机账户](../tests/integration/test_web_local_accounts.py)、[偏好 PG](../tests/integration/test_web_preferences_pg.py)。按用例将 `STELLARWEAVER_TEST_DATABASE_DSN`、`STELLARWEAVER_LOCAL_TEST_DSN`、`STELLARWEAVER_WRITEBACK_TEST_DSN` 绑定到一次性测试资源，按原测试角色和权限隔离。禁止使用在用工作台数据库。浏览器在 [现有设置测试](../frontend/tests/settings.spec.ts) 旁补本次 P0/P1 的最小回归，采用独立端口和假模型。
- 在仓库根目录执行。Windows 临时目录放仓库外，避免依赖非 Git 工作区的用例误读仓库。命令以本地已有虚拟环境为例。

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -m pytest -q tests/unit/test_web_ergonomics_p0_p2.py tests/unit/test_web_run_receipt.py tests/unit/test_web_preferences.py tests/unit/test_web_command_policy.py tests/unit/test_group2_requirement_gate.py tests/unit/test_eval_isolation_parity.py
& $python -m pytest -q tests/unit
& $python -m pytest -q -m eval_regression
& $python tests/fixtures/eval_regression/refresh_baselines.py
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\mypy.exe src
npm --prefix frontend run build
git diff --check
```

以下集成和浏览器验证只在一次性测试环境准备好后运行，另补本轮新建的集成测试文件。逐条检查退出码，必要用例被 skip 视为未验收。禁止带 `--update-baselines`，不跑真实评测。

```powershell
& $python -m pytest -q -rs tests/integration/test_web_local_accounts.py tests/integration/test_web_preferences_pg.py
Push-Location frontend
try { npm run test:e2e } finally { Pop-Location }
```

### 完工回报

- 按 P0.1–P0.4、P1.1–P1.5 逐项交付改动位置、修复前失败证据、修复后结果与仍有限制。新旧历史链路单列比对表，附有效模式、模型调用数、主答摘要、补充数量、下一轮历史摘要及截断原因。标明实测、离线回放或静态检查。
- 更新 [ACCEPTANCE.md](ACCEPTANCE.md) 中过强的“零改动”和“旧回答已恢复”结论，按实际验证记录范围、跳过项与原因。按需同步 [USAGE.md](USAGE.md)、[ARCHITECTURE.md](ARCHITECTURE.md)、[DATABASE.md](DATABASE.md) 的设置迁移、主回答字段和历史解析规则。保留已有历史记录。
- 列出共享代码对照和冻结基线结果，说明是否有尚未确认的共享改动。验证失败先保留现场，禁止清理用户数据。若要回退，仅撤销本批 Web 改动，保留既有设置、旧事件和原始 outcome，避免补写旧历史。
- 本任务书不包含 P2、正式评测、自动提交推送或在用环境重部署。是否发布由项目所有者另行决定。

