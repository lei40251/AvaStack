"""会话快照、轮次查询和诊断文件导出。

功能：提供会话快照、轮次列表/导出、诊断 ZIP 下载等接口。
上游：api/app.py（注册路由）；浏览器诊断接口请求。
下游：无项目内导入（使用注入的 settings / sessions / capture_writers）。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import json  # 标准库 json：JSON 解析与序列化
import re  # 标准库 re：正则表达式
import tempfile  # 标准库 tempfile：临时文件/目录
import zipfile  # 标准库 zipfile：ZIP 打包

from aiohttp import web  # 第三方 aiohttp：异步 HTTP 客户端/服务端


class DiagnosticsAPI:
    # 保存共享会话表、抓包写入器和会话查找函数，诊断 API 不直接创建媒体对象
    def __init__(self, settings, sessions, capture_writers, get_session):
        self.settings = settings
        self.sessions = sessions
        self.capture_writers = capture_writers
        self.get_session = get_session

    # 返回当前轮次快照与会话状态，供前端轮询处理进度
    # 根据当前模式返回实时内存快照；直驱只有音画统计，对话包含正在进行的 Turn
    async def trace(self, request):
        session = self.get_session(request)
        if session.direct_stream is not None:
            stream = session.direct_stream
            return web.json_response(
                {
                    "mode": "direct",
                    "state": stream.state,
                    "pairs": stream.received,
                    "buffered_pairs": len(stream.pairs),
                    "dropped_pairs": stream.dropped,
                    "held_video_frames": stream.held_video_frames,
                    "longest_video_hold": stream.longest_video_hold,
                    "late_video_frames": stream.late_video_frames,
                    "idle_input_pairs": stream.idle_input_pairs,
                    "input_ready": stream.live_input_pairs >= 3,
                }
            )
        # 尚未开轮时返回空字典；已有轮次可通过 snapshot(live=True) 获取字幕与阶段耗时
        turn = session.current_turn
        view = turn.trace.snapshot(live=True) if turn else {}
        if session.echo is not None:
            view["echo_suppressed_frames"] = session.echo.suppressed_frames
        return web.json_response(
            {
                **view,
                "auto": True,
                "busy": session.busy,
                "capture_ended": session.capture_ended,
                "saved_turn": session.last_saved_turn,
            }
        )

    # 已落盘的诊断在 WebRTC 会话结束后仍可下载。
    # 只接受固定长度的十六进制会话 ID，再构造诊断目录路径
    # 校验 URL ID 字符串格式再构造日志路径，防止路径越界
    def diagnostic_directory(self, request):
        identifier = request.match_info["session"]
        if not re.fullmatch("[0-9a-f]{32}", identifier):
            raise web.HTTPNotFound()
        return self.settings.data_dir / identifier

    # 在线程中读取最近保存的轮次摘要，避免文件操作阻塞事件循环
    async def turn_list(self, request):
        directory = self.diagnostic_directory(request)

        def read():
            paths = sorted(directory.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
            turns = []
            for path in paths[:30]:
                record = json.loads(path.read_text(encoding="utf-8"))
                turns.append({key: record.get(key) for key in ("turn", "status", "started_utc_ms")})
            return turns

        return web.json_response(await asyncio.to_thread(read))

    # 校验轮次标识并以附件返回已保存的单轮诊断 JSON
    async def export_turn(self, request):
        directory = self.diagnostic_directory(request)
        turn = request.match_info["turn"]
        if not re.fullmatch("[0-9a-f]{32}", turn):
            raise web.HTTPNotFound()
        path = directory / (turn + ".json")
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{turn}.json"'})

    # 以白名单收集 RTC 文件及合法轮次 JSON，跳过符号链接
    def session_files(self, directory):
        files = []
        for name in ("media.pcapng", "offer.sdp", "answer.sdp", "signaling.jsonl", "manifest.json"):
            path = directory / "rtc" / name
            if path.is_file() and not path.is_symlink():
                files.append((path, "rtc/" + name))
        for path in sorted(directory.glob("*.json")):
            if re.fullmatch("[0-9a-f]{32}", path.stem) and path.is_file() and not path.is_symlink():
                files.append((path, "turns/" + path.name))
        return files

    # 区分连接活跃、后台写入未完成和可下载状态
    # 只有连接和写入线程都停止、且文件存在时才返回可下载状态
    async def capture_status(self, request):
        directory = self.diagnostic_directory(request)
        active = request.match_info["session"] in self.sessions
        writer = self.capture_writers.get(request.match_info["session"])
        pending = bool(writer and writer.thread.is_alive())
        files = await asyncio.to_thread(self.session_files, directory)
        return web.json_response(
            {
                "active": active,
                "pending": pending,
                "available": bool(files) and not active and not pending,
                "capture": any(name == "rtc/media.pcapng" for _, name in files),
            }
        )

    # 确认会话与写入线程均已结束后，在线程中打包并分块发送诊断 ZIP
    # 导出会话时先确认采集与后台写入已结束，避免压缩半写完的诊断文件
    async def export_session(self, request):
        directory = self.diagnostic_directory(request)
        identifier = request.match_info["session"]
        writer = self.capture_writers.get(identifier)
        if identifier in self.sessions or (writer and writer.thread.is_alive()):
            raise web.HTTPConflict(text="请先断开会话，等待诊断保存完成后下载")

        # 将白名单内的文件写入临时 ZIP，失败时立即关闭临时文件
        def pack():
            files = self.session_files(directory)
            if not files:
                raise web.HTTPNotFound(text="该会话暂无已保存的诊断文件")
            # TemporaryFile 是临时文件对象，ZIP 打包不会将所有明文媒体一次性放进内存
            archive = tempfile.TemporaryFile()
            try:
                # with 保证压缩文件关闭索引；bundle.write 按白名单指定的归档文件名写入
                with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                    for path, name in files:
                        bundle.write(path, name)
                # tell 获取压缩文件当前字节长度，再 seek(0) 回到开头准备 HTTP 下载
                length = archive.tell()
                archive.seek(0)
                return archive, length
            except BaseException:
                archive.close()
                raise

        # 请求取消时让打包线程完成，随后关闭它返回的临时文件。
        # to_thread 将压缩工作交给线程，create_task 保留可等待引用；shield 防止请求取消时丢失文件句柄
        packing = asyncio.create_task(asyncio.to_thread(pack))
        try:
            archive, length = await asyncio.shield(packing)
        except asyncio.CancelledError:
            # 打包等待被取消时，回收后台任务随后返回的临时归档文件
            # 取消请求后延迟注册清理函数，线程打包完成时会关闭其返回的临时文件
            def cleanup(task):
                if not task.cancelled() and task.exception() is None:
                    task.result()[0].close()

            packing.add_done_callback(cleanup)
            raise
        try:
            # StreamResponse 先发送下载文件名、类型和大小，再按块写入响应正文
            response = web.StreamResponse(
                headers={
                    "Content-Type": "application/zip",
                    "Content-Length": str(length),
                    "Content-Disposition": f'attachment; filename="studio-{identifier}.zip"',
                    "Cache-Control": "no-store",
                }
            )
            await response.prepare(request)
            # 海象运算符边读取256KiB数据边判断是否已到文件末尾；读取交给线程，写入由异步 HTTP 处理
            while chunk := await asyncio.to_thread(archive.read, 256 * 1024):
                await response.write(chunk)
            await response.write_eof()
            return response
        # 无论下载成功或客户端中途断开，最终关闭临时 ZIP
        finally:
            archive.close()
