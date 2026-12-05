# 本地 Qwen 的 OpenAI 兼容 SSE 接口，仅提供演示需要的流式生成
# 模型从挂载目录加载且不启用远程代码；非阻塞锁限制同时推理一个请求，生成线程与 HTTP 输出协作
"""OpenAI-compatible streaming endpoint for the Compose demo."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty
from threading import Lock, Thread

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, TextIteratorStreamer

MODEL_PATH = "/models/qwen"
MODEL_NAME = "qwen2.5-0.5b-instruct"
torch.set_num_threads(int(os.environ.get("OMP_NUM_THREADS", "3")))
tokenizer = AutoTokenizer.from_pretrained(MODEL_PATH, local_files_only=True, trust_remote_code=False)
model = AutoModelForCausalLM.from_pretrained(
    MODEL_PATH, local_files_only=True, trust_remote_code=False, torch_dtype=torch.float32
).eval()
lock = Lock()


class Handler(BaseHTTPRequestHandler):
    """为本机 Demo 提供 OpenAI 兼容的流式回复端点。"""

    # 序列化 JSON 并设置长度和类型，再写入 HTTP 响应
    def write_json(self, code, value):
        payload = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    # 处理健康检查路由，对其他路径返回未找到
    def do_GET(self):
        if self.path == "/healthz":
            return self.write_json(200, {"model": MODEL_NAME, "ready": True})
        self.write_json(404, {"error": "not_found"})

    # 按 SSE 的 data 行和空行分隔写出事件，并立即刷新输出缓冲
    def event(self, value):
        line = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        self.wfile.write(("data: " + line + "\n\n").encode())
        self.wfile.flush()

    # 校验推理请求及资源限制，获取工作锁后处理并确保释放
    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.write_json(404, {"error": "not_found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16_384:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            messages = body["messages"]
            if not body.get("stream") or body.get("model") != MODEL_NAME:
                raise ValueError
            if not isinstance(messages, list) or not messages:
                raise ValueError
            if not all(isinstance(row, dict) and row.get("role") in ("system", "user", "assistant")
                       and isinstance(row.get("content"), str) for row in messages):
                raise ValueError
            tokens = min(32, max(1, int(body.get("max_tokens", 32))))
        except (KeyError, TypeError, ValueError):
            return self.write_json(400, {"error": "invalid_request"})
        if not lock.acquire(blocking=False):
            return self.write_json(503, {"error": "busy"})
        try:
            self.respond(messages, tokens)
        finally:
            lock.release()

    # 应用聊天模板并启动生成线程，将模型增量转换为兼容的 SSE 事件
    def respond(self, messages, tokens):
        messages = [dict(row) for row in messages]
        if messages[0]["role"] == "system":
            messages[0]["content"] += " 请只回复一句话，控制在二十个汉字以内。"
        inputs = tokenizer.apply_chat_template(
            messages, tokenize=True, return_tensors="pt", return_dict=True, add_generation_prompt=True
        )
        streamer = TextIteratorStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True, timeout=35)
        errors = []

        # 在推理模式下执行模型生成，异常时记录错误并结束 streamer
        def generate():
            try:
                with torch.inference_mode():
                    model.generate(**inputs, streamer=streamer, max_new_tokens=tokens, do_sample=False)
            except Exception as error:
                errors.append(type(error).__name__)
                streamer.end()

        generation = Thread(target=generate, daemon=True)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        generation.start()
        try:
            for part in streamer:
                if part:
                    self.event({"choices": [{"delta": {"content": part}}]})
            if errors:
                self.event({"error": "model_generate_failed"})
            else:
                self.event("[DONE]")
        except Empty:
            self.event({"error": "model_timeout"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            generation.join()


print("Local Qwen ready", flush=True)
ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
