"""AvaStack 公共网关（Gateway）服务包。

本包实现平台唯一面向浏览器的 HTTP 控制平面（FastAPI），负责鉴权、租户与
Pipeline 策略、Session 资源分配、SDP 转发、SSE 事件桥接与幂等关闭。
详见 app.py 中的 create_app 与各路由处理函数。
"""