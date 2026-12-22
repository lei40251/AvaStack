"""下行媒体轨、音频帧构造与普通播放。

功能：StudioTrack：下行媒体轨、音频帧构造与普通播放。
上游：api/app.py、sip/media.py。
下游：renderer/protocol.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
from audioop import max as pcm_peak  # 标准库 audioop：PCM 音频算术
from audioop import mul  # 标准库 audioop：PCM 音频算术
from fractions import Fraction  # 标准库 fractions：精确分数换算

from aiortc import MediaStreamTrack  # 第三方 aiortc：WebRTC 协议实现
from av import AudioFrame, VideoFrame  # 第三方 PyAV：FFmpeg 音视频编解码

from ..renderer.protocol import (  # 项目内：渲染协议常量/采样率
    PAIR_FPS,
    PCM_CHUNK_BYTES,
    STREAM_VIDEO_FPS,
    VIDEO_CATCHUP_SLOTS,
)

DIRECT_VIDEO_LATE_SLOTS = 2


class StudioTrack(MediaStreamTrack):
    """按固定节拍发送媒体，等待回复时发送静音或黑帧。"""

    # 继承 aiortc 的 MediaStreamTrack，为送到浏览器或 SIP 的下行音频/视频各创建一个实例
    def __init__(self, session, kind, sample_rate=22050, *, gain=1.0):
        # super 调用父类构造函数，初始化轨道标识等 aiortc 所需状态
        super().__init__()
        self.session = session
        self.echo = getattr(session, "echo", None)
        self.kind = kind
        self.gain = gain
        # 音频时间基使用实际采样率，视频使用标准 90 kHz RTP 时钟
        self.rate = sample_rate if kind == "audio" else 90000
        # 有实时渲染流时按配对时隙播放；否则共享普通 Playback，按已经合成的帧读取
        self.output_stream = session.direct_stream or getattr(session, "reply_stream", None)
        # 流式视频每秒 20 帧，沿用 40 ms 音画配对；音频每秒 50 帧。
        video_fps = STREAM_VIDEO_FPS if self.output_stream is not None else PAIR_FPS
        # step 表示每帧时间戳增量；音频每20ms出一帧，视频使用配置的每秒帧数
        self.step = self.rate // (50 if kind == "audio" else video_fps)
        # pts 是媒体时间轴位置，不是实际系统时间；next_at 是下一帧预计发送的事件循环时间
        self.pts = 0
        self.next_at = None
        # 这些状态只属于当前轨道，用于记录每轮首帧、读取音频偏移、保留上一张画面及累计重复画面
        self.last_turn = None
        self.voiced_video_turn = None
        self.audio_index = 0
        self.direct_tick = 0
        self.video_catchup_slots = VIDEO_CATCHUP_SLOTS
        self.direct_video_slot = -1
        self.direct_video_hold = 0
        self.direct_last_video = None
        self.direct_idle_video = None

    # 将裸 PCM 字节封装为 aiortc/PyAV AudioFrame，每帧单声道有符号16位
    def audio_frame(self, data):
        frame = AudioFrame(format="s16", layout="mono", samples=self.step)
        frame.sample_rate = self.rate
        # 应用播报音量增益，同时按实际峰值限制扩大倍数，避免超过16位可表示范围而削波
        if data and self.gain != 1.0:
            data = mul(data, 2, min(self.gain, 30000 / max(1, pcm_peak(data, 2))))
        # ljust 将短帧补零到20ms，末尾不足的样本作为静音保持时间轴连续
        pcm = data.ljust(self.step * 2, b"\0")
        # 回声参考使用最终实际送进下行轨的 PCM（包含增益和补零），便于识别端匹配自己播报的声音
        if self.echo is not None:
            self.echo.remember(pcm, self.rate)
        frame.planes[0].update(pcm.ljust(frame.planes[0].buffer_size, b"\0"))
        return frame

    # aiortc 每次需要下一帧时调用 recv，注意这是拉取模式，不是主动无限推送
    async def recv(self):
        if self.output_stream is not None:
            return await self.recv_stream_frame()
        clock = asyncio.get_running_loop()
        now = clock.time()
        # 每帧间隔为媒体步长/采样时钟；晚于预定时刻时按当前时间继续
        interval = self.step / self.rate
        self.next_at = now if self.next_at is None else max(self.next_at + interval, now)
        await asyncio.sleep(max(0, self.next_at - now))

        # 根据共享播放对象的起始时刻计算经过时间，以及当前音频是否已经播完
        output = self.session.playback
        elapsed = clock.time() - output.starts if output else -1
        # 同一 Playback 同时控制音频与视频，音频结束事件决定本轮播放是否仍活跃
        active = output is not None and 0 <= elapsed and not output.audio_done.is_set()
        # 轮次变化时重置本轨读取下标并记录本轮媒体首帧
        if active and self.last_turn != output.trace.identifier:
            self.last_turn = output.trace.identifier
            self.audio_index = 0
            output.trace.mark(f"media.{self.kind}_first_frame")

        # 音频默认静音；活跃回复中按当前字节偏移读取可用 PCM
        if self.kind == "audio":
            data = b""
            if active:
                available = len(output.pcm) - self.audio_index
                # 流式缓冲不足且尚未结束时暂不推进读取位置，留待后续数据补齐
                if available >= self.step * 2 or output.finished:
                    data = output.pcm[self.audio_index : self.audio_index + self.step * 2]
                    self.audio_index += len(data)
                    # 合成已结束且最后一块已读取，置位 audio_done Event 让 Conversation 继续收尾
                    if output.finished and self.audio_index >= len(output.pcm):
                        output.audio_done.set()
                else:
                    # 缓冲暂时不足时补静音，保留尚未读取的 PCM。
                    output.underrun_frames += 1
            frame = self.audio_frame(data)
        elif active:
            # 视频用实际经过秒数 ×帧率换算帧索引，循环素材取余，普通视频最后维持末帧
            index = int(elapsed * output.video.fps)
            count = len(output.video.frames)
            index = index % count if output.video.loop else min(index, count - 1)
            frame = output.video.frames[index]
        # 无活跃对话时优先返回头像待机图；否则生成 YUV 黑色占位画面
        elif self.session.idle_video is not None:
            frame = self.session.idle_video
        else:
            frame = VideoFrame(480, 270, "yuv420p")
            for plane, fill in zip(frame.planes, (16, 128, 128)):
                plane.update(bytes([fill]) * plane.buffer_size)
        # 为每帧设置 PTS 与时间基，用 Fraction 保持精确有理数供编码器生成 RTP 时间戳
        frame.pts = self.pts
        frame.time_base = Fraction(1, self.rate)
        self.pts += self.step
        return frame

    # 实时 Renderer 模式基于共享 origin 和40ms配对时隙，而非分别累计音视频的独立时钟
    async def recv_stream_frame(self):
        clock = asyncio.get_running_loop()
        stream = self.output_stream
        now = clock.time()
        if stream.origin is None:
            stream.origin = now
        # interval 是本轨的发送周期；audio 布尔值选择音频或视频的节拍与缓存策略
        interval = self.step / self.rate
        audio = self.kind == "audio"
        # 只移动视频发送时刻，音视频仍使用相同的媒体时隙。
        phase = stream.origin + (0 if audio else stream.video_delay)
        # 使用当前单调时间计算应在的 tick，限制追赶幅度；事件循环延迟时可跳过过期时隙
        catchup = int(self.session.direct_stream is None) if audio else self.video_catchup_slots
        tick = max(self.direct_tick, int((now - phase) / interval) - catchup)
        await asyncio.sleep(max(0, phase + tick * interval - now))
        # 音频一组配对含两帧，视频20fps从25组配对时钟换算出对应 slot
        slot = tick // 2 if audio else tick * PAIR_FPS // STREAM_VIDEO_FPS
        pair = stream.pairs.get(slot)
        # 仅在原声直驱中尝试取稍早但尚未展示的配对，减轻晚到造成的画面冻结
        if not audio and self.session.direct_stream is not None and (pair is None or pair[1] is None):
            # 轻微迟到的口型仍可播放，避免连续重复同一张画面。
            earliest = max(self.direct_video_slot + 1, slot - DIRECT_VIDEO_LATE_SLOTS)
            for candidate in range(slot - 1, earliest - 1, -1):
                late_pair = stream.pairs.get(candidate)
                if late_pair is not None and late_pair[1] is not None:
                    slot, pair = candidate, late_pair
                    stream.late_video_frames += 1
                    break
        # 对话流的配对第三项保存所属 RenderedReply；直驱只有 PCM/画面，不关联文字轮次
        reply = pair[2] if pair and self.session.direct_stream is None else None
        trace = reply.trace if reply is not None else None
        if trace and self.last_turn != trace.identifier:
            if not audio:
                # 新轮首帧缺失时只能回退到待机画面，不能沿用上轮口型。
                self.direct_last_video = self.direct_idle_video
            self.last_turn = trace.identifier
            trace.mark(f"media.{self.kind}_first_frame")
        # 首个有声配对分别记录音频实际读取对应半帧和视频首次读取不早于目标配对的事件
        if reply is not None and reply.voiced_slot is not None:
            if audio and tick == reply.voiced_slot * 2 + reply.voiced_half:
                trace.mark("media.audio_first_voiced_pair")
            if (not audio and pair[1] is not None and slot >= reply.voiced_slot
                    and self.voiced_video_turn != trace.identifier):
                self.voiced_video_turn = trace.identifier
                trace.mark("media.video_first_voiced_pair")
        if audio:
            # 同一配对里的音频前后半段按 tick 奇偶拆成两个20ms下行帧
            offset = tick % 2 * PCM_CHUNK_BYTES
            pcm = pair[0][offset : offset + PCM_CHUNK_BYTES] if pair else b""
            frame = self.audio_frame(pcm)
        # 及时返回本时隙画面并更新已显示位置；也缓存最后一张待机素材
        elif pair and pair[1] is not None:
            frame = pair[1]
            self.direct_video_slot = slot
            self.direct_video_hold = 0
            self.direct_last_video = frame
            if reply is None and self.session.direct_stream is None:
                self.direct_idle_video = frame
        # 如果 Renderer 暂时没返回需要的画面，则继续发送最近一张，记录重复次数；音频独立前进
        elif self.direct_last_video is not None and (
            self.session.direct_stream is not None
            or (stream.reply is not None and self.last_turn == stream.reply.trace.identifier)
        ):
            # 仍按当前时隙发帧，Renderer 恢复后直接播放新配对。
            frame = self.direct_last_video
            stream.held_video_frames += 1
            if self.session.direct_stream is not None:
                self.direct_video_hold += 1
                stream.longest_video_hold = max(stream.longest_video_hold, self.direct_video_hold)
        elif self.direct_idle_video is not None:
            frame = self.direct_idle_video
        # 新轮尚无画面时优先使用之前待机/预取的头像，再回退至黑色占位帧
        elif getattr(self.session, "idle_video", None) is not None:
            self.direct_last_video = None
            frame = self.session.idle_video
        else:
            frame = VideoFrame(320, 180, "yuv420p")
            for plane, fill in zip(frame.planes, (16, 128, 128)):
                plane.update(bytes([fill]) * plane.buffer_size)
        # 用 tick 与时间步长计算媒体时间戳，视频发送滞后不改变 PTS 的共享时轴关系
        frame.pts = tick * self.step
        frame.time_base = Fraction(1, self.rate)
        self.direct_tick = tick + 1
        return frame
