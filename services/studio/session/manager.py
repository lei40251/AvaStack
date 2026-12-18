"""同一事件循环内共享的会话容量、租期和回收入口。"""

import asyncio

from .lifecycle import Session


class SessionLimitReached(Exception):
    pass


class SessionManager:
    def __init__(self, limit):
        if limit < 1:
            raise ValueError("会话上限必须为正整数")
        self.limit = limit
        self._sessions = {}
        self._leases = {}
        self._closing = {}

    def create(
        self,
        connect,
        providers,
        settings,
        *,
        auto=False,
        direct=False,
        video=True,
        lease_seconds=None,
    ):
        # 检查、创建和占用名额之间不让出事件循环，满载时不创建底层连接。
        if len(self._sessions) >= self.limit:
            raise SessionLimitReached
        if direct and not video:
            raise ValueError("直驱模式需要视频轨")
        session = Session(
            connect(), providers, settings, auto=auto, direct=direct, video=video
        )
        self._sessions[session.id] = session
        if lease_seconds is not None:
            self._leases[session.id] = asyncio.get_running_loop().call_later(
                lease_seconds, self._start_close, session.id
            )
        return session

    def get(self, identifier):
        if identifier not in self._closing:
            return self._sessions.get(identifier)

    def __contains__(self, identifier):
        # 正在写入最后一轮诊断的会话仍占用名额，暂不能下载归档。
        return identifier in self._sessions

    def _start_close(self, identifier):
        session = self._sessions.get(identifier)
        if session is None:
            return None
        if identifier not in self._closing:
            timer = self._leases.pop(identifier, None)
            if timer:
                timer.cancel()
            self._closing[identifier] = asyncio.create_task(self._release(session))
        return self._closing[identifier]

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
            await asyncio.shield(task)

    async def close_all(self):
        await asyncio.gather(
            *(self.close(key) for key in list(self._sessions)), return_exceptions=True
        )
