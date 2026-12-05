# 镜像构建说明：基础环境、依赖安装和源码复制按下列原有顺序执行
# 选定构建基础镜像，后续层在此环境中安装或复制文件
FROM python:3.12-slim-bookworm
# 安装当前服务锁定版本的 Python 依赖，安装源和版本保持原值
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.7.0+cpu \
    && pip install --no-cache-dir transformers==4.51.3
# 设置容器运行环境；无缓冲日志便于采集，其他变量按对应服务用途生效
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1
# 以 exec 形式启动主进程，使容器停止信号直接传给服务
ENTRYPOINT ["python", "/opt/qwen/server.py"]
