"""FunASR 会话级持续识别。

功能：调用 FunASR 会话级持续识别（WebSocket 收发音频与结果）。
上游：providers/model_clients.py。
下游：providers/errors.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import json  # 标准库 json：JSON 解析与序列化

import aiohttp  # 第三方 aiohttp：异步 HTTP 客户端/服务端

from .errors import ProviderError  # 项目内：统一异常 ProviderError

# FunASR 协议的输入结束 JSON，整个会话音频关闭时才发送；句尾分段不需要发送 EOF
ASR_END = {"is_speaking": False, "is_end": True}


# 构造 WebSocket 首条配置消息，wav_name 使用 Session ID 关联识别连接
def asr_start(wav_name):
    return {
        # 2pass 表示在线增量识别与离线完整分段识别结合
        "mode": "2pass",
        "wav_name": wav_name,
        "is_speaking": True,
        # 音频消息为裸 PCM 而非 WAV 文件，采样率固定16kHz
        "wav_format": "pcm",
        "audio_fs": 16000,
        # chunk_size 和 chunk_interval 是 FunASR 约定的流式分块参数；itn 控制逆文本规范化
        "chunk_size": [5, 10, 5],
        "chunk_interval": 10,
        "itn": False,
    }


# 将 AudioInput 的会话级 PCM 队列转换为 WebSocket 二进制消息
async def send_asr_pcm(ws, audio):
    # bytearray 是可变字节数组，便于多帧追加，不需要每次拼接新的 bytes
    pending = bytearray()
    # 海象运算符 := 边取值边赋予 part；await 队列为空时暂停，None 表示会话输入结束
    while (part := await audio.get()) is not None:
        pending.extend(part)
        # 1920 字节等于 16kHz × 2字节 × 60毫秒；聚合小帧能减少网络消息数
        if len(pending) >= 1920:
            await ws.send_bytes(pending)
            pending.clear()
    # 结束前发送不足阈值的残留数据，避免丢失句尾
    if pending:
        await ws.send_bytes(pending)


class ASRClient:
    # 所有模型客户端借用应用生命周期持有的 HTTP 连接池及当前语音引擎配置
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings

    # on_segment 是同步回调，接收 JSON 字典；每轮最终文本由 Session 负责提交，不在这个函数返回
    async def stream_recognize(self, audio, session_id, on_segment):
        """持续发送会话 PCM，仅在收到输入结束标记后发送 FunASR EOF。"""
        # 异步上下文管理器负责 WebSocket 建立和退出清理；30秒间隔发送心跳，单条入站消息限制256KB
        async with self.http.ws_connect(self.settings.asr_url, heartbeat=30, max_msg_size=256 * 1024) as ws:
            # 开始 JSON 每条识别长连接只发送一次
            await ws.send_json(asr_start(session_id))
            # Event 是协程间的共享状态开关；初始未置位表示仍处于正常收音阶段
            stopping = asyncio.Event()
            # timeout(None) 创建暂时没有截止时间的超时范围，使长时间对话可以持续运行
            async with asyncio.timeout(None) as deadline:

                # 嵌套 send 协程通过闭包共享 ws、audio、stopping、deadline
                async def send():
                    await send_asr_pcm(ws, audio)
                    # 开始关闭识别输入时置位 stopping，并重新设置3秒截止时间等待最终确认
                    stopping.set()
                    deadline.reschedule(asyncio.get_running_loop().time() + 3)
                    await ws.send_json(ASR_END)

                # 结构化并发：子任务负责发音频，父协程同时收事件；退出时 TaskGroup 负责等待或取消子任务
                async with asyncio.TaskGroup() as group:
                    group.create_task(send())
                    async for message in ws:
                        # 识别结果使用文本帧 JSON，其他类型不按识别业务消息解析
                        if message.type is not aiohttp.WSMsgType.TEXT:
                            continue
                        # json.loads 把服务器 JSON 字符串解析为 Python 字典；error 字段表示服务端报错
                        event = json.loads(message.data)
                        if event.get("error"):
                            # 说明：ASR 服务返回 error 字段，本轮识别失败
                            raise ProviderError("asr_failed")
                        # is_final 是识别连接的结束确认；只有本端已发送结束信号时才正常返回
                        if event.get("is_final") is True:
                            if stopping.is_set():
                                return
                            continue
                        # 正常收音时将所有分段回调转给 Session；关闭中的残留事件不再创建业务轮次
                        if not stopping.is_set():
                            on_segment(event)
                    # 读循环提前结束且未确认 EOF，按异常连接结束处理
                    raise ProviderError("asr_closed_before_final")
