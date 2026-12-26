# StellarWeaver v1.0.1

本次更新简化了 Windows 本机工作台的首次安装和日常启停。CLI 与评测 Agent 的运行逻辑保持不变，沿用 v1.0.0 的数据库结构。

## 从零开始

1. 安装 Git for Windows，启动 Docker Desktop（Linux 容器，Compose 2.24.4+）。下载本页的 `stellarweaver-1.0.1.tar.gz`，核对 `SHA256SUMS` 后解压，在含 `scripts` 的根目录打开 PowerShell。
2. 执行 `.\scripts\setup.ps1`，选择「离线体验」自动创建示例项目，或选择「日常开发」「增强开发」「自定义」。首次构建需要联网下载依赖，离线体验无需模型密钥。
3. 服务就绪后在浏览器注册首个本机账号，选择初始项目并提交任务。默认地址为 `http://127.0.0.1:8787/`。

向导生成数据库密码、内部令牌、管理员身份与凭据主密钥。请限制两个 env 文件的访问权限，另行保管 `SW_WORKBENCH_SETTINGS_KEY`。宿主项目写回和直接编辑默认关闭。启用写回后，Writer 可写入项目所在的上级目录，仅适用于可信本机项目。

## 已有用户

- 日常管理可使用 `.\scripts\start.ps1`、`.\scripts\status.ps1` 和 `.\scripts\stop.ps1`。有任务、审批或写入尚未完成时，停止脚本会拒绝停机。
- 已有手动部署无需重新初始化。升级前先排空任务、[备份并验证](https://github.com/lyx0902/StellarWeaver/blob/v1.0.1/docs/DATABASE.md#备份与恢复)，保留配置、原镜像、项目名和数据卷，按[部署指南](https://github.com/lyx0902/StellarWeaver/blob/v1.0.1/docs/USAGE.md#本机-docker-compose-部署)重建应用。需要回退时可切回原镜像和配置。
- 手动部署新增两个模板。DeepSeek 读取 `STELLARWEAVER_API_KEY`，Gemini 读取 `GEMINI_API_KEY`。在 `workbench.compose.env` 指定相应的 `SW_WORKBENCH_PROVIDER`，默认 `fake` 使用模拟模型。
- CLI 用户可在 Python 3.12+ 的虚拟环境中安装 `stellarweaver-1.0.1-py3-none-any.whl`，执行 `stellarweaver --version` 和 `stellarweaver doctor --offline`。Windows 部署脚本随源码包提供。

## 验收范围

已在独立 Windows 环境验证空库安装、浏览器注册、模拟任务、重启后历史恢复、中文路径、专用验证镜像和忙碌拒停。未使用真实模型密钥进行在线调用。详见[安装向导](https://github.com/lyx0902/StellarWeaver/blob/v1.0.1/docs/USAGE.md#windows-首次启动向导)和[验收记录](https://github.com/lyx0902/StellarWeaver/blob/v1.0.1/docs/ROADMAP.md)。
