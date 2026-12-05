# 镜像构建说明：基础环境、依赖安装和源码复制按下列原有顺序执行
# 构建渲染镜像使用的已授权运行时基础镜像
ARG RENDERER_BASE=xavatar-studio/wav2lip-runtime:licensed
# 选定构建基础镜像，后续层在此环境中安装或复制文件
FROM ${RENDERER_BASE}
# 设置后续构建指令和容器命令的默认工作目录
WORKDIR /srv
# 将当前构建上下文中的服务源码复制到镜像内
COPY service.py .
# 声明容器内服务端口；宿主机是否发布及绑定地址由 Compose 决定
EXPOSE 8080
# 以 exec 形式启动主进程，使容器停止信号直接传给服务
ENTRYPOINT ["python", "/srv/service.py"]
