# 后续路线图

当前交互与执行主链路已完成 CLI M0–M5、工作台 G0–G11、Harness M0–M10、**N 阶段（Batch 1–3）与上下文三项优化**，以及 **Harness Phase 1–3a、Web Compose 开关同步、TB 4.1 19 题首轮基线（`5/19 = 26.3%`）、Batch 1 工程降耗回归（`3/8`，缓存 `98.90%`、`0` 前缀偏移、`-64.9%` 未缓存输入）及 Fresh-Context Adversarial Critic Phase 1（`f13b194` / `0206fc2` / `dcbd9e6`）与 `shadow` 诊断实测**。 [当前实现与验收](HARNESS_ACCEPTANCE.md#当前实现进度核对) · [历史开发进度](archive/PROGRESS.md)

## 推进计划阶段清单

| 阶段 / 优先级 | 任务内容 | 状态与验收口径 |
| --- | --- | --- |
| **已归档** | SWE-bench Lite `dev` 23 题全量收官 | **已收官存档**：完成 6 仓库分批 `full` 实跑与官方评分，23/23 产出合法补丁（原始 **9/23 = 39.1%**，剔除 8 题上游镜像腐化后 **9/15 = 60.0%**，均摊 ¥0.20/题）。因官方镜像依赖腐化与私有白盒测试过拟合，**不再推进 `test` 300 题或进一步消融**；完整归因与历史记录已归档至 [SWEBenchLiteEval.md](SWEBenchLiteEval.md)。 |
| **已完成** | Phase 1–3a、TB 4.1 冒烟与 A/B、19 题首轮基线及 Batch 1 工程降耗回归 | **已完成**：完成 5 题冒烟 **2/5**、4-trial `completion_evidence_reminder` A/B（`vf2` 修至 `60/60`）与 `fast-agent` 19 题公开子集首轮单次 `pass@1` 基线 **`5/19 (26.3%)`**（`19/19` 零异常、谷期估计 `¥34.92`）。随后落地 Batch 1 离线修复（`terminal-minimal` 单事务工具去重投影、一次性 `model_note`、`PrefixCacheAuditor` 摘要化与 `v1/v2` 指纹），经 **7 近失 + 1 哨兵** 实测验证 **`3/8`**（近失 `2/7` 翻盘、哨兵 `15/15` 零回归、前缀偏移 `397 → 0`、工具消息均重 `-57.4%`、压缩 `5 → 2`、未缓存输入 **`-64.9%`**、缓存 **`98.90%`**、总费 **`-11.7%`**；两轮跨提交累计 **`7/19`** 独立解出、23 题并集 **`9/23`**，明确非单次 `pass@1`），并冻结提醒文案调优（停止无收益 `v1` 补跑）。详见 [TerminalBench4.1Eval.md](TerminalBench4.1Eval.md) 与 [TB4.1Subset23.md](TB4.1Subset23.md)。 |
| **下一步 · P0（路线 A）** | 按需在 `5bb1a4d` 谷期刷新 **TB 4.1 `fast-agent` 19 题**主基线 | 38 个预拉镜像与 `delete: false` 本地环境已就绪。按需在夜间谷期用 [harbor-tb41-fast19.yaml](../deploy/harbor-tb41-fast19.yaml) 重跑 19 题获取更新后总分（受益于 `-64.9%` 未缓存输入，预计谷期总费压至 **~¥28–¥32**），仍与 4 题专项及 7+1 回归分开独立汇报。 |
| **进行中 · P1** | Fresh-Context Adversarial Critic 判据校准与 `active` 翻盘验证 | **Phase 1 + `shared` 共享预算已合入（`dcbd9e6`）**：完成容器包级探针预检与 `limited`/`shared + shadow` 诊断（`valid=True`、`0` 脏写；`session-window-debug` 独立复现了未发射 session 被回收和全局水位偏离设计约束两个反例，归档候选 `events.py:72`，逐项因果及修复效果待验证，当轮被降级为 `warning`）。下一步统一主动审校与超时总结判级及提示词级独立来源约束并拦截 `pass + blocking`，先用 `shared + shadow` 验证稳定给出带收据 `fail`（配 `mvcc` 防误报对照），再测 `shared + active` 交接与补修；长程降本可选再测 `telecom` / `photonic` 压缩阈值。 |
| **可选 · P2** | Terminal-Bench 4.1 63 题无 GPU 全量复核（按需） | 待 19 题新基线稳态后按预算决定是否扩展至 63 题无 GPU 全量跑榜。 |

评测体系配置参数与命令行参考见 [EVALUATION.md](EVALUATION.md)，23 题档案与同模型标杆见 [TB4.1Subset23.md](TB4.1Subset23.md)。

## 评测完成后的延迟实现项（Post-Eval Backlog）

以下高价值架构灵感来自外部同类 Agent 实操对比（如 `RuoCun`），为避免评测期破坏稳定性或引入基准污染，**统一延后至 19 题基准实测完成后推进**：

- **Web `ArchiveRead` 已接入**。当前实现覆盖运行内已留存的命令标准输出和标准错误。更通用的上下文归档及其他入口仍可单独评估。 [工作台验收](HARNESS_ACCEPTANCE.md#web-工作台五项改进2026-12-02)
- **`fork_agent`（继承父前缀的缓存共享子代理）**：重构 `ExplorationAgent` 及未来独立 `Reviewer` 子代理，采用深拷贝父消息前缀（修复未闭合 `tool_calls`、兼容 `reasoning_content`）并在尾部追加子任务提示的方案，使子代理首轮即可命中 ~99% Prefix Cache，破解冷启动 0% 缓存成本瓶颈。
- **托管后台 Shell 轮询与带证据校验的项目经验记忆（仅日常 Web/CLI 工作台）**：为长耗时构建/本地服务增加带终态收据的异步轮询工具，并探索显式开关下的受控经验记忆（每条绑定适用条件、测试证据与源文件指纹校验；**严格禁止在基准评测模式开启**）。

## 架构与工作台后续演进

- **线程历史轮次分叉（`N6-a`）已接入**。在有快照收据的已完成项目轮次上可以创建独立线程，以历史文件快照为起点开始新对话。
- **前端流式与状态架构优化**：在 SSE 接收层合并高频 `assistant.delta` 减少重渲染，将根组件状态拆分为独立 Hook，并支持大补丁 Diff 折叠与探索子 Agent 过程的折叠展示。
- **应用验证与交付闭环**：演练 IDE 应用补丁后回传验证证据、PostgreSQL 与状态卷的联合备份恢复，以及在隔离环境管理开发服务与页面验证证据。
- **扩展与生产部署**：评估 Web 运行时 MCP 接入的信任与生命周期边界，验收实际组织 OIDC 身份源、HTTPS 与跨平台部署。
- **Web 原生 Critic 暂缓**。 [工作台验收](HARNESS_ACCEPTANCE.md#web-工作台五项改进2026-12-02)
