# 工程归档

这里保留交付时的取舍、测量与已知限制。查当前功能请从[文档首页](../README.md)进入，待办及优先级见[路线图](../ROADMAP.md)。

| 想查什么 | 首选记录 |
|---|---|
| 何时交付、对应哪个提交 | [开发时间线](HISTORY.md) · [CLI V1 的 25 条要求](HISTORY.md#cli-v1) · [Web G0–G5 约束](HISTORY.md#web-v1) |
| 为什么这样设计 | [六模块设计沿革（截至 2026-12-23）](DESIGN_HISTORY.md) · [Web/CLI 交付](DESIGN_HISTORY.md#delivery) · [主回答裁决](DESIGN_HISTORY.md#continuity) |
| 如何复核早期工程结果 | [第一期验收（11-21 至 12-19）](ACCEPTANCE_2026-12-19.md) · [跨版本回归的两轮复审](ACCEPTANCE_2026-12-19.md#eval-regression) |
| 如何复核收官版本 | [第二期验收（12-20 至 12-23）](ACCEPTANCE_2026-12-23.md) · [V01–V14](ACCEPTANCE_2026-12-23.md#delivery-tests) · [直接编辑与写回](ACCEPTANCE_2026-12-23.md#settings) |
| Critic 的独立性、回传和复审 | [设计与故障注入](TB41_CRITIC_DESIGN.md) · [三题小试](TB4.1_EVAL.md#54-always-report全结果回传--条件二审3-题真实模型小试归档2026-12-20) |
| 实验成绩、逐题归因与成本 | [SWE-bench Lite dev](SWEBENCH_EVAL.md) · [TB4.1 V1](TB4.1_EVAL.md) · [V2 收官报告](../TB4.1_EVAL-V2.md) · [23 题档案](../TB4.1_SUBSET.md) |

**制品范围**　`.validation/workbench-experiment/reports/` 下的 JSON 只在保留实验制品的本机可查。仓库提供 [Fast19 脱敏索引](../../benchmark-site/public/data/index.json)，未随仓库发布完整工作区、原始会话或所有批次的报告。

<a id="sources"></a>

## 原稿与现行位置

下列链接固定到各组整理前的提交。完整克隆可用 `git show 96a6725:docs/archive/01_CLI.md` 读取原文。查本轮精简前的任意归档文件可用 `git show 137c695:docs/archive/HISTORY.md`，替换文件名即可。

### 早期方案与评审（`47f21b2`）

| 原稿 | 去向与历史状态 |
|---|---|
| [StellarWeaver_Harness_Roadmap.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/StellarWeaver_Harness_Roadmap.md) | Phase 1–4 见[第一期验收](ACCEPTANCE_2026-12-19.md)。当时跳过四工具扩展和轻量 PTY。 |
| [HARNESS_P0_P2_PROJECT_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/HARNESS_P0_P2_PROJECT_PLAN.md) | 权限与恢复 P0.1–P0.2 见[安全验收](ACCEPTANCE_2026-12-19.md#recovery)。 |
| [HARNESS_REVIEW_2026-12-12.md](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/HARNESS_REVIEW_2026-12-12.md) | 交互、实时计划与 Diff 见[交互验收](ACCEPTANCE_2026-12-19.md#interaction)，外部对照见[设计沿革](DESIGN_HISTORY.md)。 |
| `HARNESS_STABILITY_P1_NEON_2026-12-17.md` | 现有 Git 引用未查到同名原稿。九项 P1.0–P1.2 修复以[第一期复审记录](ACCEPTANCE_2026-12-19.md)为准。 |

[N 阶段原案](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/archive/06_HARNESS_N_STAGE_PLAN.md)、[旧版 23 题清单](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/TB4.1Subset23.md)与[早期阶段清单](https://github.com/lyx0902/StellarWeaver/blob/47f21b2f870dfa4fea8a9c8a119416c9477b6a46/docs/ROADMAP.md)可在同一提交查阅。旧 A/B/C 编号仅适用于[当期路线图](https://github.com/lyx0902/StellarWeaver/blob/27fbead4052272b2639fda72becbf188b8119e82/docs/ROADMAP.md)。原始映射见[12 月 19 日处置表](https://github.com/lyx0902/StellarWeaver/blob/137c695c6f605578de9e2af3c6bc557305842652/docs/archive/HISTORY.md#L251-L263)。

### 早期归档与 Critic 任务书（`96a6725`）

| 原稿 | 保留内容与去向 |
|---|---|
| [01_CLI.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/01_CLI.md) | [CLI 规范及 V1 逐条核对](HISTORY.md#cli-v1) |
| [02_WEB_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/02_WEB_PLAN.md) | [Web G0–G5 方案](HISTORY.md#web-v1) |
| [03_SWEBENCH_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/03_SWEBENCH_PLAN.md) | [SWE 实验与未执行消融的说明](SWEBENCH_EVAL.md) |
| [04_GAP_AUDIT.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/04_GAP_AUDIT.md) | [11 月 20 日差距审查摘要](HISTORY.md) |
| [05_SECURITY_EVAL_DRAFT.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_EVAL_DRAFT.md) | [安全评测草案](DESIGN_HISTORY.md#safety) |
| [05_SECURITY_REPAIR_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_REPAIR_PLAN.md) | [安全与证据驱动修复](DESIGN_HISTORY.md#safety) |
| [06_PIPELINE_OPTIMIZATION.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/06_PIPELINE_OPTIMIZATION.md) | [执行流水线 N0–N6](DESIGN_HISTORY.md#pipeline) |
| [07_ACCEPTANCE.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/07_ACCEPTANCE.md) | [原始验收证据](ACCEPTANCE_2026-12-19.md) |
| [07_DETAILS.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/07_DETAILS.md) | [六模块设计与外部对照](DESIGN_HISTORY.md) |
| [07_SUMMARY.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/07_SUMMARY.md) | [已落地总账](HISTORY.md) |
| [PROGRESS.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/PROGRESS.md) | [分阶段进度](HISTORY.md) |
| [TB41_CRITIC_ALWAYS_REPORT_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/TB41_CRITIC_ALWAYS_REPORT_PLAN.md) | [Always Report 初版](TB41_CRITIC_DESIGN.md) |
| [TB41_CRITIC_POST_PILOT_IMPLEMENTATION_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/TB41_CRITIC_POST_PILOT_IMPLEMENTATION_PLAN.md) | [小试后 Evidence v2 方案](TB41_CRITIC_DESIGN.md#evidence-v2) |

[原文档首页](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/README.md) · [旧归档目录](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/README.md) · [当前文档导航](../README.md)

### 工程交付与连续性

| 版本 | 原稿 | 现行位置 |
|---|---|---|
| `81cf925` | [WEB_CLI_DELIVERY_IMPLEMENTATION_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/81cf925c225b923e9933d8084d307d21a5e2a7d6/docs/WEB_CLI_DELIVERY_IMPLEMENTATION_PLAN.md) | [交付设计](DESIGN_HISTORY.md#delivery)、[逐项验收](ACCEPTANCE_2026-12-23.md#delivery-tests)和 §4.9 软预算 |
| `81cf925` | [WEB_ANSWER_CONTINUITY_P0_P1_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/81cf925c225b923e9933d8084d307d21a5e2a7d6/docs/WEB_ANSWER_CONTINUITY_P0_P1_PLAN.md) | [七类裁决与样例](DESIGN_HISTORY.md#continuity)及[复测](ACCEPTANCE_2026-12-23.md#continuity-tests) |
| `87aad5b` | [ACCEPTANCE.md](https://github.com/lyx0902/StellarWeaver/blob/87aad5beeb9844adeb8e4d7a6bc6a4f248e19aa7/docs/ACCEPTANCE.md) | [第一期门禁复审](ACCEPTANCE_2026-12-19.md#eval-regression)及[第二期验收](ACCEPTANCE_2026-12-23.md)，稳定性收尾见 `137c695` 增补 |
| `87aad5b` | [TB4.1_EVAL.md](https://github.com/lyx0902/StellarWeaver/blob/87aad5beeb9844adeb8e4d7a6bc6a4f248e19aa7/docs/TB4.1_EVAL.md) · [SWEBENCH_EVAL.md](https://github.com/lyx0902/StellarWeaver/blob/87aad5beeb9844adeb8e4d7a6bc6a4f248e19aa7/docs/SWEBENCH_EVAL.md) | [TB4.1 V1](TB4.1_EVAL.md) · [SWE-bench](SWEBENCH_EVAL.md) |
| `137c695` | [archive/WEB_DELIVERY_AND_CONTINUITY_DESIGN.md](https://github.com/lyx0902/StellarWeaver/blob/137c695c6f605578de9e2af3c6bc557305842652/docs/archive/WEB_DELIVERY_AND_CONTINUITY_DESIGN.md) | 合并版任务书拆入设计沿革 §3.6–3.8、§4.7–4.9、§5.5 与第二期验收 |

交付任务书中 P1.1 对应[归档时的路线图](https://github.com/lyx0902/StellarWeaver/blob/137c695c6f605578de9e2af3c6bc557305842652/docs/ROADMAP.md)第 3 项（召回与紧窗口回放），P1.2 对应第 2 项（无新信息的重复行为），P1.3–P1.5 对应第 4 项（分阶段费用、看板指标与 CLI 恢复统计）。P2.1 Web 原生 Critic 当时暂缓。
