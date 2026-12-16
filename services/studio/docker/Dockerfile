# 镜像构建说明：基础环境、依赖安装和源码复制按下列原有顺序执行
# 选定构建基础镜像，后续层在此环境中安装或复制文件
FROM python:3.12-slim-bookworm
# 设置后续构建指令和容器命令的默认工作目录
WORKDIR /app
# 先复制依赖清单，便于复用后续安装层缓存
COPY requirements/base.txt ./requirements.txt
# 安装当前服务锁定版本的 Python 依赖，安装源和版本保持原值
RUN pip install --no-cache-dir -r requirements.txt
# 将当前构建上下文中的服务源码复制到镜像内
COPY *.py ./studio/
# 按包复制 Studio 功能模块
COPY api/ ./studio/api/
COPY avatar/ ./studio/avatar/
COPY diagnostics/ ./studio/diagnostics/
COPY media/ ./studio/media/
COPY providers/ ./studio/providers/
COPY renderer/ ./studio/renderer/
COPY rtc/ ./studio/rtc/
COPY session/ ./studio/session/
COPY sip/ ./studio/sip/
# 复制内置演示视频等运行素材
COPY assets/ ./studio/assets/
# 复制浏览器页面与交互脚本
COPY web/ ./studio/web/
# 设置容器运行环境；无缓冲日志便于采集，其他变量按对应服务用途生效
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# 声明容器内服务端口；宿主机是否发布及绑定地址由 Compose 决定
EXPOSE 29400
# 以 exec 形式启动主进程，使容器停止信号直接传给服务
ENTRYPOINT ["python", "-m", "studio"]
