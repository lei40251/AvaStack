# AvaStack 会话目录服务（Session Directory）容器镜像
# 说明：目录服务保存会话公开状态（依赖外部 Valkey/Redis，见 config/storage.realtime_url），
# 镜像仅含 Python 运行时与应用源码。
# 基础镜像：官方 Python 3.12 slim（与 pyproject.toml 的 requires-python 一致）
FROM python:3.12-slim AS runtime
# 创建非 root 运行用户 avastack（固定 UID 10001），遵循最小权限原则
RUN useradd --create-home --uid 10001 avastack
# 统一工作目录
WORKDIR /app
# 仅拷贝应用源码（src/ 下为 avastack_directory 包）
COPY src ./src
# 切换为非 root 用户运行
USER 10001:10001
# 设置 PYTHONPATH 指向源码目录，使 `python -m avastack_directory.server` 可直接导入包
ENV PYTHONPATH=/app/src
# 启动命令：以模块方式运行目录 gRPC 服务（运行期读取 AVASTACK_CONFIG/AVASTACK_BIND 环境变量）
CMD ["python", "-m", "avastack_directory.server"]

