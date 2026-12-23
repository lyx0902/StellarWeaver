# 工程归档

| 查阅目的 | 资料 |
|---|---|
| 按时间查找全局阶段成果、提交、CLI 25 项验收、G0–G19 与稳定性收官 | [开发历史](HISTORY.md) |
| 按模块理解截至 2026-12-19 的设计取舍、安全夹具、修复指标和流水线约束 | [设计沿革](DESIGN_HISTORY.md) |
| 追溯 Web/CLI 工程交付、软预算、主回答连续性与 P0/P1 加固设计 | [Web/CLI 交付与连续性设计](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md) |
| 检查截至 2026-12-19 的第一周期逐批原始验收与已知限制 | [第一周期验收（2026-10-25 – 12-19）](ACCEPTANCE_2026-12-19.md) |
| 检查 2026-12-20 至 12-23 第二周期逐批验收与稳定性收尾证据 | [第二周期验收（2026-12-20 – 12-23）](ACCEPTANCE_2026-12-23.md) |
| 追溯三题小试、独立审查、二审与 Fast19 V2 的 Critic 设计实证 | [Critic 设计](TB41_CRITIC_DESIGN.md) |
| 查阅已收官的历史基准实验记录（TB4.1 V1 1017 基线、SWE-bench Lite `dev` 23 题） | [TB4.1 V1 评测记录](TB4.1_EVAL.md) · [SWE-bench Lite 报告](SWEBENCH_EVAL.md) |

TB4.1 V2 正式收官成绩单与 23 题基准档案暂留在上层目录：[TB4.1_EVAL-V2.md](../TB4.1_EVAL-V2.md) · [TB4.1_SUBSET.md](../TB4.1_SUBSET.md)。执行命令请查[使用说明](../USAGE.md)和[评测指南](../EVALUATION.md)，历史规划中的命令和配置以当时的版本为准。

<a id="sources"></a>

## 原稿与现行位置

左列固定到整理前的提交 `96a6725`。离线可在仓库根目录用 `git show 96a6725:docs/archive/01_CLI.md` 查阅同版原文，替换冒号后的文件路径即可。

| 原文 | 保留内容与去向 |
|---|---|
| [01_CLI.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/01_CLI.md) | [CLI 规范及 V1 逐条核对](HISTORY.md) |
| [02_WEB_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/02_WEB_PLAN.md) | [Web G0–G5 方案](HISTORY.md) |
| [03_SWEBENCH_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/03_SWEBENCH_PLAN.md) | [SWE 实验与消融设计](SWEBENCH_EVAL.md) |
| [04_GAP_AUDIT.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/04_GAP_AUDIT.md) | [11 月 20 日差距审计](HISTORY.md) |
| [05_SECURITY_EVAL_DRAFT.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_EVAL_DRAFT.md) | [安全评测草案](DESIGN_HISTORY.md#safety) |
| [05_SECURITY_REPAIR_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/05_SECURITY_REPAIR_PLAN.md) | [安全与证据驱动修复](DESIGN_HISTORY.md#safety) |
| [06_PIPELINE_OPTIMIZATION.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/06_PIPELINE_OPTIMIZATION.md) | [执行流水线 N0–N6](DESIGN_HISTORY.md#pipeline) |
| [07_ACCEPTANCE.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/07_ACCEPTANCE.md) | [原始验收证据](ACCEPTANCE_2026-12-19.md) |
| [07_DETAILS.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/07_DETAILS.md) | [六模块设计与外部对照](DESIGN_HISTORY.md) |
| [07_SUMMARY.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/07_SUMMARY.md) | [已落地总账](HISTORY.md) |
| [PROGRESS.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/PROGRESS.md) | [分阶段进度](HISTORY.md) |
| [TB41_CRITIC_ALWAYS_REPORT_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/TB41_CRITIC_ALWAYS_REPORT_PLAN.md) | [Always Report 初版](TB41_CRITIC_DESIGN.md) |
| [TB41_CRITIC_POST_PILOT_IMPLEMENTATION_PLAN.md](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/TB41_CRITIC_POST_PILOT_IMPLEMENTATION_PLAN.md) | [小试后 Evidence v2 方案](TB41_CRITIC_DESIGN.md#evidence-v2) |
| `docs/WEB_CLI_DELIVERY_IMPLEMENTATION_PLAN.md`（提交 `81cf925`） | [Web/CLI 工程交付与软预算设计](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md#delivery) |
| `docs/WEB_ANSWER_CONTINUITY_P0_P1_PLAN.md`（提交 `81cf925`） | [Web 主回答保护与 P0/P1 加固设计](WEB_DELIVERY_AND_CONTINUITY_DESIGN.md#continuity) |
| `docs/ACCEPTANCE.md`（2026-12-20 – 12-23） | [第二周期验收（2026-12-20 – 12-23）](ACCEPTANCE_2026-12-23.md) |
| `docs/TB4.1_EVAL.md` · `docs/SWEBENCH_EVAL.md` | 原样迁入本目录：[TB4.1_EVAL.md](TB4.1_EVAL.md) · [SWEBENCH_EVAL.md](SWEBENCH_EVAL.md) |

[原文档首页](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/README.md) · [旧归档目录](https://github.com/lyx0902/StellarWeaver/blob/96a67259bdb3eee12997b617196178dfec622318/docs/archive/README.md) · [当前文档导航](../README.md)
