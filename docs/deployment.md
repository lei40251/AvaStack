# 离线交付准备

统一 Docker Demo 另需 Wav2Lip INT8 模型、默认头像和 S3FD 权重。在联网构建机上准备好本地 Qwen CPU 镜像、Studio 基础镜像与 xavatar 源码，执行[头像制作准备与镜像构建](../README.md#docker-头像制作)。运行机器只需导入镜像并挂载模型和可写头像库，无需生成器源码。

```bash
# 联网构建机，在项目根目录执行
bash bin/demo prepare-avatar
bash bin/demo build studio wav2lip
bash bin/demo config --images | sort -u | xargs docker image save -o demo-images.tar

# 目标机另行复制模型目录与部署配置，准备本机 .env
docker image load -i demo-images.tar
bash bin/demo prepare-avatar /path/to/s3fd-619a316812.pth
bash bin/demo up -d --no-build --pull never --wait studio
```

S3FD 文件位于 `DEMO_MODEL_DIR/s3fd.pth`，校验值见 [s3fd.py](../services/studio/avatar/s3fd.py)。不要随镜像分发用户上传的头像。

仓库根目录下的 `delivery/` 用于存放另行准备的交付材料，当前仓库仅保留说明，不附带历史镜像归档、抓包或测试报告。

正式与 Demo 对话均使用 FunASR 1.4.29 2pass（`xavatar-studio/funasr:1.4.29-2pass`）。联网构建机可执行 `docker compose -f compose.yaml -f compose.funasr-source.yaml build funasr`，再随其他镜像导出。

交付需要按目标配置准备：

- 项目源码、Compose 配置和启动脚本，使用方式见 [项目 README](../README.md)
- Compose 实际引用的镜像；导出前通过 `docker compose ... config --images` 核对标签，以 `docker image save` 归档，目标机器以 `docker load` 导入
- `models/` 中目标服务需要的完整模型及来源、版本和哈希清单
- 源码重建所需的离线依赖，特别是 MeloTTS、MOSS 的 `wheels/`
- 目标环境自己的 HTTPS、TURN、LLM 配置与凭据
- 启用 Renderer 时所需的运行时、权重和人像素材

Demo 使用本地 Qwen，基础部署也可配置已有兼容 LLM。不要将当前 Demo 的数据卷、会话明文媒体、凭据或本机虚拟环境作为发布内容。

交付前记录源码版本、镜像摘要及模型校验值，在目标环境重新运行依赖检查和完整会话测试，见 [测试入口](testing.md)。
