# =============================================================================
# 镜像：avastack-voice-conversion-service（语音转换模拟核心）
# -----------------------------------------------------------------------------
# 该镜像只打包"纯模拟核心"（voice_conversion_service 包），不含任何传输
# 适配层（gRPC / WebRTC）。传输适配由部署镜像提供，因此本镜像：
#   * 不安装任何 Python 包（无 pip / 网络步骤）；
#   * 不暴露网络端口，仅作为可导入的库镜像使用。
# =============================================================================

# 基础镜像：Python 3.12 精简版（不含编译工具链，保持镜像体积小）。
FROM python:3.12-slim

# 工作目录：容器内统一放在 /app 下。
WORKDIR /app
# 只拷贝源码树到 /app/src（与下方 PYTHONPATH 保持一致）。
COPY src /app/src

# 创建非 root 运行用户（uid 10001）并以该用户运行，降低容器逃逸风险。
RUN useradd --create-home --uid 10001 appuser
USER appuser
# 把 /app/src 加入 Python 模块搜索路径，使 import voice_conversion_service 可用。
ENV PYTHONPATH=/app/src

# The transport adapter is supplied by the deployment image; this image only
# contains the pure mock core and has no network/package installation step.
CMD ["python", "-c", "import voice_conversion_service; print(voice_conversion_service.__name__)"]

