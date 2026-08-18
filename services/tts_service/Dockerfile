# ============================================================================
# avastack-tts-service 镜像：仅打包"纯 mock 核心"，不含传输适配与依赖安装。
# ----------------------------------------------------------------------------
# 设计要点：
#   - 镜像只复制 src 目录，把 tts_service 包放进容器；
#   - 传输适配层（gRPC servicer）由部署镜像提供，本镜像不拉取任何
#     网络依赖，因此构建既快又可离线复现；
#   - 默认命令只是导入包并打印包名，用于验证镜像内容物完整。
# ============================================================================

# 基础镜像：官方精简版 Python 3.12（与 pyproject 的版本区间一致）。
FROM python:3.12-slim

# 工作目录：后续 COPY/CMD 的基准路径。
WORKDIR /app
# 仅复制源码目录；不复制测试、锁文件或虚拟环境。
COPY src /app/src

# 创建非 root 运行用户（固定 uid 10001），遵循最小权限原则。
RUN useradd --create-home --uid 10001 appuser
# 以非 root 用户运行容器内进程。
USER appuser
# 把 /app/src 加入模块搜索路径，使 `import tts_service` 可直接生效。
ENV PYTHONPATH=/app/src

# The transport adapter is supplied by the deployment image; this image only
# contains the pure mock core and has no network/package installation step.
# （译文）传输适配层由部署镜像提供：本镜像只包含纯 mock 核心，
# 没有任何网络/包安装步骤。
# 默认命令：导入 tts_service 并打印包名，作为镜像自检（smoke check）。
CMD ["python", "-c", "import tts_service; print(tts_service.__name__)"]

