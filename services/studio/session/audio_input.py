"""上行音频采集、直驱与持续识别。

功能：上行音频采集、原声直驱与持续识别输入。
上游：session/session.py。
下游：providers/errors.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import logging  # 标准库 logging：日志记录

from aiortc.mediastreams import MediaStreamError  # 第三方 aiortc：WebRTC 协议实现
from av import AudioResampler  # 第三方 PyAV：FFmpeg 音视频编解码

from ..providers.errors import ProviderError  # 项目内：统一异常 ProviderError

LOG = logging.getLogger(__name__)
# 预留一个位置给会话结束标记
BUFFERED_FRAMES = 100


class AudioInput:
    """每条连接独享一个重采样器和一条可选的会话级 ASR 队列。"""

    # 星号后面的 direct 必须用关键字传参，如 AudioInput(direct=True)
    def __init__(self, *, direct=False):
        # 统一转换为 ASR 和 Renderer 所需的16kHz 单声道有符号16位 PCM
        self.resampler = AudioResampler(format="s16", layout="mono", rate=16000)
        # A if 条件 else B 是条件表达式；直驱不使用 ASR 队列
        # 对话最多缓冲100个音频块，第101个位置专门预留给 None 结束标记
        self.asr_audio_queue = None if direct else asyncio.Queue(maxsize=BUFFERED_FRAMES + 1)
        self.asr_input_ended = False

    # 持续读取浏览器音频帧，重采样后交给输入处理流程
    # async def 定义异步协程；track 是 WebRTC 或 SIP 提供的音频轨
    async def receive(self, session, track):
        # 原声直驱跳过语音识别与对话流程，直接由 Renderer 消费音频帧
        if session.direct_stream is not None:
            await self.receive_direct(session, track)
            return
        try:
            while True:
                # await 等待下一帧时事件循环可以继续执行其他连接、识别和回传任务
                frame = await track.recv()
                # 一次重采样可能产生零个或多个输出帧，逐个取出 PyAV 的音频缓冲区
                for output in self.resampler.resample(frame):
                    # s16 每个有效样本2字节；切片去掉缓冲末尾的对齐填充
                    data = bytes(output.planes[0])[: output.samples * 2]
                    if not data:
                        continue
                    # 识别任务消费过慢时结束输入，避免积压导致内存无限增长，同时保留队列终止位置
                    if self.asr_audio_queue.qsize() >= BUFFERED_FRAMES:
                        raise ProviderError("asr_backpressure")
                    # 根据已经播出的音频参考消除可匹配的回声，再将剩余 PCM 立即送入识别队列
                    self.asr_audio_queue.put_nowait(session.echo.filter(data))
        # 音轨关闭时结束仍在等待终稿的分段
        except MediaStreamError:
            if session.current_turn is not None:
                session.current_turn.end("track_closed")
        except (ValueError, RuntimeError) as error:
            # ProviderError 字符串里是业务错误码；其他采集故障统一使用 capture_failed
            if session.current_turn is not None:
                reason = str(error) if isinstance(error, ProviderError) else "capture_failed"
                session.current_turn.end(reason)
        # finally 在正常退出、异常和取消时都会执行，以实际采集结束状态通知 ASR
        finally:
            session.capture_ended = True
            self.end_asr_input()

    # 原声直驱由 DirectStream 自行管理采集、发送 PCM 和接收音画配对
    async def receive_direct(self, session, track):
        session.direct_stream.state = "connecting"
        try:
            await session.direct_stream.run(
                session.providers.http, session.settings.direct_render_url, track, self.resampler
            )
        except MediaStreamError:
            pass
        except Exception as error:
            session.direct_stream.state = "failed"
            # 说明：会话 %s 的直驱 Renderer 流已结束：%s
            LOG.warning("Direct Renderer stream for session %s ended: %s", session.id, error)
        finally:
            # 输出累计收包量、重复画面及输入断续次数，供定位卡顿
            LOG.info(
                "Direct session %s ended: pairs=%d held=%d longest_hold=%d idle_input=%d",
                session.id,
                session.direct_stream.received,
                session.direct_stream.held_video_frames,
                session.direct_stream.longest_video_hold,
                session.direct_stream.idle_input_pairs,
            )
            # 丢弃缓存中的图像引用释放内存；failed 状态需要保留给诊断
            session.direct_stream.pairs.clear()
            session.capture_ended = True
            if session.direct_stream.state != "failed":
                session.direct_stream.state = "closed"

    # 关闭整个 Session 的音频输入；该结束操作可重复调用
    def end_asr_input(self):
        if self.asr_audio_queue is not None and not self.asr_input_ended:
            self.asr_input_ended = True
            # None 是队列哨兵，发送任务读到后发完剩余 PCM 并向 FunASR 发送 EOF
            self.asr_audio_queue.put_nowait(None)

    # 此长期后台任务在会话接入时启动，把 Session 的分段处理方法传给识别客户端当回调
    async def stream_input(self, session):
        try:
            await session.providers.asr.stream_recognize(
                self.asr_audio_queue, session.id, session.on_asr_segment
            )
        # 识别长连接意外关闭时，结束尚未完成的分段，并取消音频采集任务
        except Exception as error:
            LOG.warning("FunASR stream for session %s ended: %s", session.id, type(error).__name__)
            session.capture_ended = True
            if session.asr_turn and session.asr_turn.recording:
                session.asr_turn.end("asr_stream_closed")
            if session.audio_capture_task and not session.audio_capture_task.done():
                session.audio_capture_task.cancel()
