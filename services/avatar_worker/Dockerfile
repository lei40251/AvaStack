# =============================================================================
# 镜像：avastack-avatar-worker（Avatar Worker 运行时）
# -----------------------------------------------------------------------------
# 该镜像只打包 avastack_avatar 应用源码（src）；gRPC / 媒体依赖（grpcio、
# aiortc、av、avastack-common 等）由部署镜像在构建时安装——本 Dockerfile
# 刻意保持"无包安装步骤"，因此也不存在网络访问。
# =============================================================================

# 多阶段构建的第一（也是唯一）阶段：Python 3.12 精简运行镜像。
FROM python:3.12-slim AS runtime
# 创建非 root 运行用户（uid 10001），提升容器安全性。
RUN useradd --create-home --uid 10001 avastack
# 统一工作目录。
WORKDIR /app
# 只拷贝应用源码到 /app/src（与下方 PYTHONPATH 对齐）。
COPY src ./src
# 以非 root 用户运行。
USER 10001:10001
# 把 /app/src 加入模块搜索路径，使 python -m avastack_avatar.server 可用。
ENV PYTHONPATH=/app/src
# 容器启动命令：以模块方式运行 Avatar Worker 的 gRPC 服务进程。
CMD ["python", "-m", "avastack_avatar.server"]

