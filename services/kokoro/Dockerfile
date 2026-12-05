# 镜像构建说明：基础环境、依赖安装和源码复制按下列原有顺序执行
# 选定构建基础镜像，后续层在此环境中安装或复制文件
FROM python:3.12-slim-bookworm
# 设置后续构建指令和容器命令的默认工作目录
WORKDIR /opt/kokoro
# 安装系统音频与并行计算运行库，随后清理包索引以减小镜像
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    libgomp1 espeak-ng libsndfile1 \
    && rm -rf /var/lib/apt/lists/*
# 安装当前服务锁定版本的 Python 依赖，安装源和版本保持原值
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.7.0+cpu \
    && pip install --no-cache-dir \
      aiohttp==3.14.3 av==15.1.0 numpy==2.2.6 kokoro==0.9.4 "misaki[zh]==0.9.4" \
      sentencepiece==0.2.1 soundfile==0.13.1
# 将当前构建上下文中的服务源码复制到镜像内
COPY server.py .
# 从 Compose 额外上下文复制共享 TTS 协议与音频工具
COPY --from=tts_common /tts_common.py .
# 设置容器运行环境；无缓冲日志便于采集，其他变量按对应服务用途生效
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1
# 声明容器内服务端口；宿主机是否发布及绑定地址由 Compose 决定
EXPOSE 50000
# 以 exec 形式启动主进程，使容器停止信号直接传给服务
ENTRYPOINT ["python", "/opt/kokoro/server.py"]
