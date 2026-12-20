"""同一事件循环内共享的会话容量、租期和回收入口。

功能：管理会话容量上限、租期定时器与回收。
上游：api/app.py、api/webrtc.py、sip/signaling.py。
下游：session/session.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环

from .session import Session  # 项目内：会话类 Session


# 容量不足使用自定义异常，HTTP 和 SIP 入口分别将它转换为对应错误响应
class SessionLimitReached(Exception):
    pass


class SessionManager:
    # 三个字典分别存活跃会话、可选租期计时器、已启动的异步关闭 Task
    def __init__(self, limit):
        if limit < 1:
            raise ValueError("会话上限必须为正整数")
        self.limit = limit
        self._sessions = {}
        self._leases = {}
        self._closing = {}

    # connect 是延迟创建底层连接的工厂函数，在容量检查通过后才调用
    def create(self, connect, providers, settings, *, direct=False, video=True, lease_seconds=None):
        # 检查、创建和占用名额之间不让出事件循环，满载时不创建底层连接。
        if len(self._sessions) >= self.limit:
            raise SessionLimitReached
        if direct and not video:
            raise ValueError("直驱模式需要视频轨")
        # 构造 Session 后以随机 ID 为键登记，后续业务请求以同一 ID 查询
        session = Session(connect(), providers, settings, direct=direct, video=video)
        self._sessions[session.id] = session
        # 租期计时器到期后进入统一关闭入口
        if lease_seconds is not None:
            self._leases[session.id] = asyncio.get_running_loop().call_later(lease_seconds, self._start_close, session.id)
        return session

    # 正在清理中的会话不再对新的业务查询暴露
    def get(self, identifier):
        if identifier not in self._closing:
            return self._sessions.get(identifier)

    # __contains__ 是 Python 特殊方法，允许通过 identifier in manager 查询
    def __contains__(self, identifier):
        # 正在写入最后一轮诊断的会话仍占用名额，暂不能下载归档。
        return identifier in self._sessions

    # 同一会话重复关闭时返回现有 Task，防止多个请求同时触发相同的清理
    def _start_close(self, identifier):
        session = self._sessions.get(identifier)
        if session is None:
            return None
        if identifier not in self._closing:
            # dict.pop(key, None) 删除现有租期句柄并取出旧值，不存在时返回 None
            timer = self._leases.pop(identifier, None)
            if timer:
                timer.cancel()
            self._closing[identifier] = asyncio.create_task(self._release(session))
        return self._closing[identifier]

    # 等待 Session 完成底层资源关闭，finally 始终释放会话容量和关闭任务记录
    async def _release(self, session):
        try:
            await session.close()
        finally:
            self._sessions.pop(session.id, None)
            self._closing.pop(session.id, None)

    async def close(self, identifier):
        # DELETE、断线、超时可能同时发生，共享清理任务，调用方取消不影响释放。
        task = self._start_close(identifier)
        if task is not None:
            # shield 保护共享释放任务，某个 HTTP 或 SIP 等待者取消时底层关闭仍会完成
            await asyncio.shield(task)

    # 先复制会话 ID 列表，再并发关闭，因为每个关闭任务都会修改原字典
    async def close_all(self):
        await asyncio.gather(*(self.close(key) for key in list(self._sessions)), return_exceptions=True)
