"""会话快照、轮次查询和诊断文件导出。"""

import asyncio
import json
import re
import tempfile
import zipfile

from aiohttp import web


class DiagnosticsAPI:
    def __init__(self, settings, sessions, capture_writers, get_session):
        self.settings = settings
        self.sessions = sessions
        self.capture_writers = capture_writers
        self.get_session = get_session

    # 返回当前轮次快照与会话状态，供前端轮询处理进度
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
        turn = session.current_turn
        view = turn.trace.snapshot(live=True) if turn else {}
        if session.echo is not None:
            view["echo_suppressed_frames"] = session.echo.suppressed_frames
        return web.json_response(
            {
                **view,
                "auto": session.auto_mode,
                "busy": session.busy,
                "capture_ended": session.capture_ended,
                "saved_turn": session.last_saved_turn,
            }
        )

    # 已落盘的诊断在 WebRTC 会话结束后仍可下载。
    # 只接受固定长度的十六进制会话 ID，再构造诊断目录路径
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
            archive = tempfile.TemporaryFile()
            try:
                with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                    for path, name in files:
                        bundle.write(path, name)
                length = archive.tell()
                archive.seek(0)
                return archive, length
            except BaseException:
                archive.close()
                raise

        # 请求取消时让打包线程完成，随后关闭它返回的临时文件。
        packing = asyncio.create_task(asyncio.to_thread(pack))
        try:
            archive, length = await asyncio.shield(packing)
        except asyncio.CancelledError:
            # 打包等待被取消时，回收后台任务随后返回的临时归档文件
            def cleanup(task):
                if not task.cancelled() and task.exception() is None:
                    task.result()[0].close()

            packing.add_done_callback(cleanup)
            raise
        try:
            response = web.StreamResponse(
                headers={
                    "Content-Type": "application/zip",
                    "Content-Length": str(length),
                    "Content-Disposition": f'attachment; filename="studio-{identifier}.zip"',
                    "Cache-Control": "no-store",
                }
            )
            await response.prepare(request)
            while chunk := await asyncio.to_thread(archive.read, 256 * 1024):
                await response.write(chunk)
            await response.write_eof()
            return response
        finally:
            archive.close()
