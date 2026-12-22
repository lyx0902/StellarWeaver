# StellarWeaver 文档导航

首次使用请从[快速开始与离线演示](../README.md#快速开始)进入。按需选择下列资料。

## 使用和维护

| 要解决的问题 | 阅读入口 |
|---|---|
| 如何从 CLI 或 Web 发起任务、审批修改、检查补丁与恢复会话？ | [使用指南](USAGE.md) |
| 如何在本机启动工作台、配置模型与登录？ | [Compose 部署](USAGE.md#本机-compose) |
| 工具能访问哪些文件，哪些动作需要授权？ | [安全边界](SECURITY.md) |
| 浏览器、API、Worker 和 Agent 如何协同？ | [架构与调用链](ARCHITECTURE.md) |
| 如何迁移、备份和恢复状态？ | [数据库](DATABASE.md) |

## 评测与复现

- [评测指南](EVALUATION.md)包含离线回归、Harbor 配置与 SWE 评分流程。
- 阅读 Terminal-Bench 4.1 时，先看[子集与分母](TB4.1_SUBSET.md)，再对照[首轮记录](TB4.1_EVAL.md)和[第二轮收官报告](TB4.1_EVAL-V2.md)。审查机制见[Critic 设计](archive/TB41_CRITIC_DESIGN.md)，逐题轨迹见[公开站点说明](../benchmark-site/README.md)。
- [SWE-bench Lite 报告](SWEBENCH_EVAL.md)记录开发集结果、历史试跑和实验设计。

## 参与开发

[贡献指南](../CONTRIBUTING.md) · [当前验收](ACCEPTANCE.md) · [Web 与 CLI 交付任务书](WEB_CLI_DELIVERY_IMPLEMENTATION_PLAN.md) · [路线图](ROADMAP.md) · [历史归档](archive/README.md)
