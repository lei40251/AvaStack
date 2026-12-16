# 离线交付准备

仓库根目录下的 `delivery/` 用于存放另行准备的交付材料，当前仓库仅保留说明，不附带历史镜像归档、抓包或测试报告。

交付需要按目标配置准备：

- 项目源码、Compose 配置和启动脚本，使用方式见 [项目 README](../README.md)
- Compose 实际引用的镜像；导出前通过 `docker compose ... config --images` 核对标签，以 `docker image save` 归档，目标机器以 `docker load` 导入
- `models/` 中目标服务需要的完整模型及来源、版本和哈希清单
- 源码重建所需的离线依赖，特别是 MeloTTS、MOSS 的 `wheels/`
- 目标环境自己的 HTTPS、TURN、LLM 配置与凭据
- 启用 Renderer 时所需的运行时、权重和人像素材

Demo 使用本地 Qwen，基础部署也可配置已有兼容 LLM。不要将当前 Demo 的数据卷、会话明文媒体、凭据或本机虚拟环境作为发布内容。

交付前记录源码版本、镜像摘要及模型校验值，在目标环境重新运行依赖检查和完整会话测试，见 [测试入口](testing.md)。
