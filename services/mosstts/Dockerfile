# 镜像构建说明：基础环境、依赖安装和源码复制按下列原有顺序执行
# 选定构建基础镜像，后续层在此环境中安装或复制文件
FROM xavatar-studio/studio:0.1.1
# 设置后续构建指令和容器命令的默认工作目录
WORKDIR /opt/moss
# 先复制依赖清单，便于复用后续安装层缓存
COPY requirements.txt .
# 仅从只读 wheels 挂载安装，启用哈希校验；不会从包索引补充依赖
RUN --mount=type=bind,source=wheels,target=/wheels,ro \
    pip install --no-cache-dir --no-index --find-links=/wheels --require-hashes -r requirements.txt
# 复制 MOSS ONNX 推理和文本规范化运行时代码
COPY runtime/ /opt/moss/runtime/
# 将当前构建上下文中的服务源码复制到镜像内
COPY server.py .
# 从 Compose 额外上下文复制共享 TTS 协议与音频工具
COPY --from=tts_common /tts_common.py .
# 设置容器运行环境；无缓冲日志便于采集，其他变量按对应服务用途生效
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# 声明容器内服务端口；宿主机是否发布及绑定地址由 Compose 决定
EXPOSE 50000
# 以 exec 形式启动主进程，使容器停止信号直接传给服务
ENTRYPOINT ["python", "/opt/moss/server.py"]
