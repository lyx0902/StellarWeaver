# Web/CLI 工程交付、主回答连续性与可靠性设计归档

本归档合并了 2026-12-21 至 2026-12-23 期间两份已实施收官的工程设计任务书，完整保留其设计边界、裁决规则与验收矩阵；逐批验收证据见 [ACCEPTANCE_2026-12-23.md](ACCEPTANCE_2026-12-23.md)，现行操作与架构说明见 [USAGE.md](../USAGE.md) 与 [ARCHITECTURE.md](../ARCHITECTURE.md)，尚未实施的长期演进尾项统一收口至 [ROADMAP.md](../ROADMAP.md)。

- **原稿一**：`docs/WEB_CLI_DELIVERY_IMPLEMENTATION_PLAN.md`（2026-12-21 立项，覆盖统一有效验证、终态验收、单任务软预算、运行收据与 P1 演进）
- **原稿二**：`docs/WEB_ANSWER_CONTINUITY_P0_P1_PLAN.md`（2026-12-22 立项，覆盖共享隔离 P0.4、统一主回答解析 P0.2/P0.3、保守中文路径 P0.1 与 P1.1–P1.5 日常加固）

---

<a id="delivery"></a>

## 一、Web/CLI 工程交付与软预算设计（原任务书一）

### 1.1 目标与数据驱动取舍

日常开发任务结束后，同一份记录应能回答四个问题：① 最终生效的要求（含运行中补充）是什么；② 哪些检查真正执行过且失败是否已解；③ 最终交付物是否仍对应那次验证；④ 消耗了多少时间与 Token。依据 TB4.1 V2 收官实证（24 条 blocking 仅展示 13 条、25 条修复声明仅 3 条通过严格收据核验、Critic 占费 48.95%），明确**暂缓 Web 原生 Critic**，优先做确定性零额外模型成本的验收证据链、单任务软预算与低成本收敛。

### 1.2 已落地核心设计（P0.1–P0.5）

| 编号 | 设计与落地位置 | 核心边界与不变量 |
| --- | --- | --- |
| **P0.1** | 统一有效验证判定：[verification_receipts.py](../../src/stellarweaver/runtime/verification_receipts.py)、[loop.py](../../src/stellarweaver/runtime/loop.py)、[delivery.py](../../src/stellarweaver/web/delivery.py) | 严格区分「命令退出码 0」「局部检查通过」「当前交付物已验证」。按工具、工作目录、框架、目标与选择器识别 `CheckIdentity`；编辑不清除旧失败，仅同检查有效复验可解除；全跳过、零测试或仅运行 `git status` 在 CLI 保持 `verification_status="not_run"`。 |
| **P0.3** | 交付前提醒与终态验收分离：[acceptance.py](../../src/stellarweaver/runtime/acceptance.py)、[journal.py](../../src/stellarweaver/web/journal.py) | 拆离过程一次性提醒与终态无副作用纯计算（`final_acceptance()`）；仅以用户原始任务与本轮已注入补充提取要求；在确认无新追加指令后按最新编辑代次与 `Delivery.report()` 校准终态。 |
| **P0.5a / P0.5b** | 终态事件、投影、收据与导出：[app.py](../../src/stellarweaver/web/app.py)、[run_receipt.py](../../src/stellarweaver/web/run_receipt.py)、[run_export.py](../../src/stellarweaver/web/run_export.py) | 新增 `acceptance.finalized`（长任务超 20,000 事件上限时单独补查末条已提交事件），不新增数据库表；实报、估算、未知三类用量分列不互相补零；历史旧记录不追溯补写。 |
| **P0.2** | 工作台验收视图与 CLI 摘要：[acceptance.tsx](../../frontend/src/acceptance.tsx)、[inspector.tsx](../../frontend/src/inspector.tsx)、[console.py](../../src/stellarweaver/ui/console.py) | 检查器新增「验收」入口定位检查与过期原因；「继续处理缺口」仅生成可编辑跟进草稿，由用户确认后发送；CLI JSONL 只追加结构化事件不混终端文本。 |
| **P0.4** | 单任务软预算与收敛提醒：[soft_budget.py](../../src/stellarweaver/runtime/soft_budget.py)、[inputs.py](../../src/stellarweaver/web/inputs.py) | 支持主动分钟（单调时钟扣除排队与人工审批等待）、输入/输出 Token 与 `SW_SOFT_BUDGET_RATES` 可选美元目标；按 **70%（用户提醒）/ 80%（收敛提醒）/ 95%（收尾提醒）/ 100%（提示超标但不强杀）** 阶梯触发，跨多档只报最高档；Web 支持运行中加锁调优，CLI 通过 `SW_CLI_SOFT_BUDGET` 传入。 |

### 1.3 最低验收矩阵（V01–V14，已覆盖验证）

- **V01–V05（验证语义与新鲜度）**：仅 `git status` 不报通过；全跳过/零测试归未确认或跳过、零测试伴导入错误判失败；A 失败 → B 通过 → 编辑 → 同范围 A 通过才解除失败；验证后编辑/并发变更/快照缺失标过期或未知；局部通过不放宽正式命令约束。
- **V06–V09（需求边界与入口隔离）**：免测豁免按时间区间生效且不抹除历史违规；提醒后编辑或晚到指令触发终态重算；取消/中断/拒批不误报通过且不重放有副作用操作；无项目聊天、纯只读问答与主观要求不触发代码验证。
- **V10–V14（鲁棒性、安全与评测隔离）**：超 20,000 事件仍可读终态验收；SSE 重连/乱序/分叉不串轮；跨租户与伪造操作 ID 被服务端拒绝；CLI 终端/JSONL/恢复语义一致；TB4.1 与 SWE-bench 冻结样本零泄漏。

### 1.4 剩余 P1 尾项去向

原任务书中尚未闭环的 P1 尾项（P1.1 CLI 召回与 32k/64k 回放、P1.2 无新信息重复行为滑动窗口检测、P1.3 互斥分阶段耗时与分发起方费用账本、P1.4 工作台看板补齐五组 V2 指标、P1.5 CLI `resume` 与 `/status` 统计统一）已全部吸收至 [ROADMAP.md](../ROADMAP.md#主线) 第 2–4 项；P2.1 Web 原生 Critic 继续暂缓。

---

<a id="continuity"></a>

## 二、Web 主回答保护、共享隔离与 P0/P1 加固设计（原任务书二）

### 2.1 背景与两组脱敏回放样例

2026-12-22 真实 ICT 直接编辑会话暴露了两类典型问题：① **样例 A（分析后主回答被覆盖）**：第 6 轮生成 4,083 字完整审查报告，但中文路径提取把“请你读取我的Task2_v2.py”整体误判为交付路径触发 `UNVERIFIED_DELIVERABLE_PATH`，第 7 轮 436 字路径澄清覆盖了最终 `outcome`；② **样例 B（直接编辑续接）**：后续三轮因 `recall_evidence` 不在只读放行集合而被 `OPERATION_UNSUPPORTED` 阻断；放行后新一轮虽成功编辑落盘，但历史续接只拿到 A 的 436 字澄清，且出现双尾动态系统消息误报缓存分叉、4,407 字符 `run_python_snippet` 报错不够明确、Ruff 缺失跳过被误判成功等问题。

### 2.2 架构隔离与 P0/P1 落地汇总（已 100% 完工）

- **P0.4 共享隔离**：恢复 [policy/\_\_init\_\_.py](../../src/stellarweaver/policy/__init__.py)、[cache_audit.py](../../src/stellarweaver/context/cache_audit.py)、[requirement_gate.py](../../src/stellarweaver/runtime/requirement_gate.py)、[repair.py](../../src/stellarweaver/runtime/repair.py) 与 [registry.py](../../src/stellarweaver/tools/registry.py) 为纯共享默认语义；仅在 `loop.py` 与 `acceptance.py` 保留默认 `None` 的显式依赖插槽；Web 专用只读工具授权（`recall_evidence`、`read_archived_output`）迁入 [command_policy.py](../../src/stellarweaver/web/command_policy.py)，校验已注册、`read_only=True`、非远程、工作区边界与 `force_approval`。
- **P0.2 & P0.3 统一主回答解析与证据裁决（[answer_resolution.py](../../src/stellarweaver/web/answer_resolution.py)）**：实时完成与历史旧记录读取共用同一裁决函数，贯通 `db.snapshot`、`db.recent`、`PgJournal.prior_turns`、`run_export`（JSON/Markdown/HTML）与前端 `Turn`（移除前端第二套裁决）。旧库仅做只读投影，永不回写 `sw.runs.outcome`、`sw.events` 或 `sw.messages`。

| 系统提醒后的追加段实际结果 | 统一选取规则 |
| --- | --- |
| 无工具或仅列表/读取/Git 查询，后续仅说明路径 | 保留完整原答为主回答，纯澄清折叠为系统补充 |
| Linter 跳过、零测试、无效参数或同内容空编辑 | 不晋升为主回答；若影响原通过宣称则突出标注限制 |
| 真实文件修改且新报告描述最新产物 | 晋升完整新报告，旧答折叠为初版；简短“好了”不吞掉原有有效分析 |
| 原答声称通过，追加验证出现真实失败 | 失败结论必须正文可见并随历史续接（后续同一检查同版本有效复验通过可解除旧失败） |
| 只读复核发现原结论有误或新旧无法自动判定 | 突出并列展示两个版本与更正，绝不将纠错藏进折叠区 |
| 实质修改后断流、超时或返回空答 | 绝不晋升空答，保留有用内容并标注未验证状态与原失败状态 |
| 验收期间用户实际追加新指令 | 立即切段，优先回应用户新要求 |

- **P0.1 保守中文路径与意图解析（[requirement_policy.py](../../src/stellarweaver/web/requirement_policy.py)）**：保留 `报告2026.md`、`中文API.py`、`版本v2.py`、`资料src/app.py` 等真实中文名，仅剥离明确自然语言引导词；否定约束（“不要修改 中文API.py”）严格保守不缩窄范围；按子句拆分“读 A 并改 B”与纯分析任务，主动门禁与终态验收共用同一解析结果。
- **P1.1–P1.5 日常体验加固**：
  - **P1.1**：[preferences.py](../../src/stellarweaver/web/preferences.py) 与 [settings.tsx](../../frontend/src/settings.tsx) 合并为单一四档 `requirement_gate_mode`（`off`/`record_only`/`smart`/`strict`），隐藏旧布尔开关并保守迁移旧 `false` 为 `off`；已开启直接编辑项目修改其他配置免重复弹窗。
  - **P1.2**：`WebPrefixCacheAuditor`（[runtime_adapters.py](../../src/stellarweaver/web/runtime_adapters.py)）识别末尾连续多条动态系统块（工具证据、修复反馈、预算建议）为 `ephemeral_tail_refresh`。
  - **P1.3**：`WebRepairController` 将跳过与零测试归为 `CHECK_SKIPPED` 且不清除已有失败；修复 [isolation.py](../../src/stellarweaver/web/isolation.py) 在 `sandbox-workspace` 下将 `/app/.venv/bin` 纳入 `PATH` 以离线调用内置 `ruff`/`pytest`。
  - **P1.4**：[command_policy.py](../../src/stellarweaver/web/command_policy.py) 在 `tool.finished` 落盘前前置拦截超长 `run_python_snippet`（>4,096 字符），以同一份安全中文 `ToolResult` 完成落盘与返回，不回显正文、不触发审批并消除二次幂等 `SessionError`。
  - **P1.5**：按本轮真实能力分流交付提示，直接编辑模式禁止诱导使用「历史文件交付」。

### 2.3 2026-12-23 稳定性收尾延伸

在以上 P0/P1 基础上，紧接着完成了收官稳定性加固（详见 [ACCEPTANCE_2026-12-23.md](ACCEPTANCE_2026-12-23.md#web-工作台稳定性收尾2026-12-23)）：新增 [model_recovery.py](../../src/stellarweaver/web/model_recovery.py) 与 [modelWait.tsx](../../frontend/src/modelWait.tsx) 提供等待计时、429 限流提示、主模型单轮累计 6 次重试 / 连续 5 次失败保护及失败本地执行摘要；在 12,000 字符续接上限内优先保留重要更正与 `prominent` 提示；补齐同项检查同版本“先失败 → 后通过”覆盖解除、前端完成态与验证态分层展示、Markdown 公开导出与 `settings.spec.ts` 刷新竞态修复。
