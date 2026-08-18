"""AvaStack WSL 开发环境进程主管（make dev-mock / dev-livekit-mock 的底层驱动）。

职责：
- 按 Profile 解析配置（avastack_common.config），校验为受支持的开发 Profile；
- 启动 Compose 基础设施（valkey、web 前端）与全部业务服务子进程
  （session-directory / scheduler / asr / llm / tts / voice-conversion /
  avatar / orchestrator / gateway），LiveKit Profile 额外准备并启动
  livekit-server；
- 把进程信息（PID/模块/日志路径）持久化到 .avastack-dev/state.json，
  供 status / stop / logs / reset 子命令使用；
- 提供幂等 start、状态查询、优雅停机、日志尾查与（需确认的）资源清理。

进程管理要点：
- 所有服务以独立子进程运行（start_new_session=True），stop 时按进程组
  发送 SIGTERM/SIGKILL，避免残留；
- 环境变量注入 PYTHONPATH（generated/python、libs/python、各服务 src）、
  UV 缓存/安装目录（仓库内 .uv-cache / .local/python，不污染用户环境）、
  AVASTACK_CONFIG 与 PYTHONUNBUFFERED；
- 启动后轮询全部绑定端口（含前端 5173 与 LiveKit 7880）确认就绪，
  任一服务启动失败则整体回滚（终止已启动进程并清理状态）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# 仓库根目录（本文件位于 scripts/dev/ 下，向上两级）；
# 先把手动 PYTHONPATH 指到 libs/python，以便导入 avastack_common
# （因此后面的导入带 noqa: E402 抑制“导入不在文件顶部”告警）。
ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "libs/python"))

from avastack_common.config import AppConfig, load_config  # noqa: E402

# 运行时状态目录：进程清单、日志与临时产物都落在仓库内 .avastack-dev/，
# 该目录不提交版本库（见 AGENTS.md 的忽略规则）。
STATE_DIR = ROOT / ".avastack-dev"
STATE_FILE = STATE_DIR / "state.json"
LOG_DIR = STATE_DIR / "logs"
COMPOSE_FILE = ROOT / "infra/compose/compose.yaml"
COMPOSE_PROJECT = "avastack-dev"
# 开发用的 LiveKit 服务器镜像（从中拷贝二进制到 .local/bin）。
LIVEKIT_IMAGE = "livekit/livekit-server:v1.13.1"

# 所有 Python 服务共享的 PYTHONPATH：生成桩、公共库、各服务 src。
PYTHON_PATHS = [
    ROOT / "generated/python",
    ROOT / "libs/python",
    *(path / "src" for path in sorted((ROOT / "services").iterdir()) if path.is_dir()),
]

# 开发 Profile 需要启动的业务服务清单：(服务名, 启动模块)。
# 顺序即依赖方向（先目录/调度，后业务，最后网关），与健康等待顺序一致。
SERVICE_MODULES = [
    ("session-directory", "avastack_directory.server"),
    ("scheduler", "avastack_scheduler.server"),
    ("asr", "asr_service.server"),
    ("llm", "llm_service.server"),
    ("tts", "tts_service.server"),
    ("voice-conversion", "voice_conversion_service.server"),
    ("avatar", "avastack_avatar.server"),
    ("orchestrator", "avastack_orchestrator.server"),
    ("gateway", "avastack_gateway.app"),
]


@dataclass(frozen=True, slots=True)
class ProcessRecord:
    """一条已启动服务的进程记录（name/pid/module/log），用于状态恢复与停机。"""

    name: str
    pid: int
    module: str
    log: str


def profile_path(profile: str) -> Path:
    """返回 Profile 配置文件路径；不存在的 Profile 直接退出。"""
    path = ROOT / "config/profiles" / f"{profile}.yaml"
    if not path.is_file():
        raise SystemExit(f"unknown profile: {profile}")
    return path


def read_state() -> dict[str, object] | None:
    """读取 .avastack-dev/state.json；文件缺失或损坏时返回 None。"""
    if not STATE_FILE.exists():
        return None
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # 状态文件损坏视为“无状态”，避免阻塞后续命令。
        return None


def write_state(profile: str, records: list[ProcessRecord]) -> None:
    """把当前 Profile 与进程清单持久化到 state.json（供 status/stop/logs 使用）。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "profile": profile,
        "started_at_unix_ms": int(time.time() * 1000),
        "processes": [
            {"name": item.name, "pid": item.pid, "module": item.module, "log": item.log}
            for item in records
        ],
    }
    STATE_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def pid_alive(pid: int) -> bool:
    """用信号 0 探测进程是否存活（不发送实际信号）。"""
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        # 进程不存在（或无权探测）视为不可用。
        return False


def state_records(state: dict[str, object] | None) -> list[ProcessRecord]:
    """从状态字典解析进程记录列表；结构不符时返回空列表（容忍脏数据）。"""
    if not state or not isinstance(state.get("processes"), list):
        return []
    records = []
    for item in state["processes"]:
        if not isinstance(item, dict):
            continue
        records.append(
            ProcessRecord(
                name=str(item["name"]),
                pid=int(item["pid"]),
                module=str(item["module"]),
                log=str(item["log"]),
            )
        )
    return records


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """在仓库根目录执行 docker compose 命令（固定项目名与编排文件）。"""
    if shutil.which("docker") is None:
        raise SystemExit("docker is unavailable; enable Docker Desktop WSL Integration")
    return subprocess.run(
        [
            "docker",
            "compose",
            "--project-name",
            COMPOSE_PROJECT,
            "--file",
            str(COMPOSE_FILE),
            *args,
        ],
        cwd=ROOT,
        check=check,
        text=True,
    )


async def wait_tcp(endpoint: str, *, timeout_seconds: float = 20.0) -> None:
    """轮询等待 TCP 端点可连接（服务就绪探测）。

    参数：
        endpoint: "host:port" 形式；
        timeout_seconds: 超时秒数，超时抛 RuntimeError。
    """
    host, raw_port = endpoint.rsplit(":", 1)
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    last_error: OSError | None = None
    while asyncio.get_running_loop().time() < deadline:
        try:
            # 能建立连接即视为就绪，随即关闭（不发送任何数据）。
            _, writer = await asyncio.open_connection(host, int(raw_port))
            writer.close()
            await writer.wait_closed()
            return
        except OSError as error:
            last_error = error
            await asyncio.sleep(0.1)
    raise RuntimeError(f"endpoint did not become ready: {endpoint}: {last_error}")


async def wait_ready(config: AppConfig) -> None:
    """并发等待全部依赖端点就绪（服务绑定 + 前端 5173 + 可选 LiveKit 7880）。"""
    endpoints = [
        config.services.session_directory,
        config.services.scheduler,
        config.scheduler.bindings.asr,
        config.scheduler.bindings.llm,
        config.scheduler.bindings.tts,
        config.scheduler.bindings.voice_conversion,
        config.scheduler.bindings.avatar,
        config.scheduler.bindings.orchestrator,
        config.services.gateway,
        # Vite 前端开发服务器。
        "127.0.0.1:5173",
    ]
    if config.runtime.media_backend == "livekit":
        # livekit-server 的信令端口。
        endpoints.append("127.0.0.1:7880")
    await asyncio.gather(*(wait_tcp(endpoint) for endpoint in endpoints))


def process_environment(path: Path) -> dict[str, str]:
    """构造子进程环境：继承当前环境并注入 PYTHONPATH/UV/AVASTACK_CONFIG 等。"""
    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": os.pathsep.join(str(item) for item in PYTHON_PATHS),
            # UV 缓存与 Python 安装目录都落在仓库内，保持环境干净可复现。
            "UV_CACHE_DIR": str(ROOT / ".uv-cache"),
            "UV_PYTHON_INSTALL_DIR": str(ROOT / ".local/python"),
            "AVASTACK_CONFIG": str(path),
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def launch_services(path: Path, config: AppConfig) -> list[ProcessRecord]:
    """启动 LiveKit（如需）与全部业务服务子进程，返回进程记录列表。

    每个子进程的 stdout/stderr 合并写入 .avastack-dev/logs/<name>.log，
    以独立进程组运行（start_new_session=True），便于按组终止。
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    records: list[ProcessRecord] = []
    env = process_environment(path)
    if config.runtime.media_backend == "livekit":
        # LiveKit：直接运行 .local/bin/livekit-server（由 prepare_livekit 提供）。
        binary = ROOT / ".local/bin/livekit-server"
        log_path = LOG_DIR / "livekit.log"
        log_file = log_path.open("wb", buffering=0)
        try:
            process = subprocess.Popen(
                [str(binary), "--config", str(ROOT / config.livekit.server_config_file)],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_file.close()
        records.append(ProcessRecord("livekit", process.pid, str(binary), str(log_path)))
    for name, module in SERVICE_MODULES:
        # 每个服务用 `uv run --python 3.12 python -m <module>` 启动，
        # 保证与锁定运行时的版本一致（与 doctor.sh 的版本检查对应）。
        log_path = LOG_DIR / f"{name}.log"
        log_file = log_path.open("wb", buffering=0)
        try:
            process = subprocess.Popen(
                ["uv", "run", "--python", "3.12", "python", "-m", module],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_file.close()
        records.append(ProcessRecord(name, process.pid, module, str(log_path)))
    return records


def prepare_livekit(config: AppConfig) -> None:
    """准备 LiveKit 运行环境：密钥、服务端配置文件与可执行二进制。

    密钥文件缺失时生成随机值并收紧为 0600；服务端配置使用本机 IP 且
    关闭公网 STUN（全内网）；二进制缺失时从 Docker 镜像拷贝到 .local/bin。
    """
    if config.livekit is None:
        raise SystemExit("LiveKit profile is missing livekit settings")
    key_path = ROOT / config.livekit.api_key_file
    secret_path = ROOT / config.livekit.api_secret_file
    server_path = ROOT / config.livekit.server_config_file
    key_path.parent.mkdir(parents=True, exist_ok=True)
    server_path.parent.mkdir(parents=True, exist_ok=True)
    # 首次运行生成随机 API Key/Secret（之后保持不变，避免重启后客户端失效）。
    if not key_path.exists():
        key_path.write_text(f"avastack-{secrets.token_urlsafe(12)}\n", encoding="utf-8")
    if not secret_path.exists():
        secret_path.write_text(secrets.token_urlsafe(36) + "\n", encoding="utf-8")
    key_path.chmod(0o600)
    secret_path.chmod(0o600)
    api_key = key_path.read_text(encoding="utf-8").strip()
    api_secret = secret_path.read_text(encoding="utf-8").strip()
    # 用本机 IP 作为 node_ip：纯内网环回候选，不依赖公网 STUN。
    node_ip = socket.gethostbyname(socket.gethostname())
    server_path.write_text(
        "\n".join(
            [
                "port: 7880",
                "rtc:",
                "  tcp_port: 7881",
                "  udp_port: 7882",
                "  use_external_ip: false",
                f"  node_ip: {node_ip}",
                "  enable_loopback_candidate: true",
                "  stun_servers: []",
                "room:",
                "  auto_create: false",
                "  empty_timeout: 60",
                "  departure_timeout: 10",
                "keys:",
                f"  {api_key}: {api_secret}",
                "logging:",
                "  level: info",
                "",
            ]
        ),
        encoding="utf-8",
    )
    server_path.chmod(0o600)
    binary = ROOT / ".local/bin/livekit-server"
    if not binary.exists():
        # 从 livekit 官方镜像中把二进制“拷贝”到本地（无需在 WSL 单独安装）。
        binary.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["docker", "pull", LIVEKIT_IMAGE], check=True, cwd=ROOT)
        created = subprocess.run(
            ["docker", "create", LIVEKIT_IMAGE],
            check=True,
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        container_id = created.stdout.strip()
        try:
            subprocess.run(
                ["docker", "cp", f"{container_id}:/livekit-server", str(binary)],
                check=True,
                cwd=ROOT,
            )
        finally:
            # 用完即删临时容器。
            subprocess.run(["docker", "rm", container_id], check=False, cwd=ROOT)
        binary.chmod(0o755)


def terminate_records(records: list[ProcessRecord], *, timeout: float = 8.0) -> None:
    """按进程组终止全部记录中的进程：先 SIGTERM，超时后 SIGKILL。

    参数：
        records: 进程记录列表；
        timeout: SIGTERM 后的宽限秒数。
    """
    # 先向所有存活进程组发 SIGTERM（倒序，让后启动的服务先停）。
    for record in reversed(records):
        if pid_alive(record.pid):
            try:
                os.killpg(record.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    # 等待进程自行退出。
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and any(pid_alive(item.pid) for item in records):
        time.sleep(0.1)
    # 仍未退出的强制 SIGKILL。
    for record in records:
        if pid_alive(record.pid):
            try:
                os.killpg(record.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def start(profile: str) -> None:
    """启动开发环境（幂等）：已在运行且 Profile 相同则直接返回。"""
    path = profile_path(profile)
    config = load_config(path)
    # 只允许两个受支持的开发 Profile（mock 基线，FR-013）。
    if profile not in {"dev-wsl-mock", "dev-wsl-livekit-mock"}:
        raise SystemExit(f"unsupported development profile: {profile}")
    current = read_state()
    current_records = state_records(current)
    # 幂等：同一 Profile 的所有进程都存活则视为“已就绪”，直接返回。
    if current_records and all(pid_alive(item.pid) for item in current_records):
        if current and current.get("profile") == profile:
            print("DEV SERVICES READY (already running): http://localhost:5173")
            return
        # 不同 Profile 已在运行：必须显式 dev-stop，避免混跑两套环境。
        raise SystemExit("another AvaStack development profile is running; use make dev-stop")
    # 存在残留（部分进程已死）则先清理再启动。
    if current_records:
        terminate_records(current_records)
    if config.runtime.media_backend == "livekit":
        prepare_livekit(config)
    # 基础设施（Valkey 与前端静态资源）由 Compose 提供。
    compose("up", "--detach", "--wait", "valkey", "web")
    records = launch_services(path, config)
    write_state(profile, records)
    try:
        # 全部端点就绪才算成功；失败则回滚（终止进程、删状态、停 Compose）。
        asyncio.run(wait_ready(config))
    except Exception:
        terminate_records(records)
        STATE_FILE.unlink(missing_ok=True)
        compose("down", check=False)
        raise
    print("DEV SERVICES READY: http://localhost:5173")


def status() -> int:
    """打印各服务进程存活状态；存在停止的进程返回非零。"""
    state = read_state()
    records = state_records(state)
    if not records:
        print("AvaStack development profile is stopped")
        return 1
    failed = False
    print(f"profile={state.get('profile') if state else 'unknown'}")
    for record in records:
        alive = pid_alive(record.pid)
        failed = failed or not alive
        print(f"{record.name:20} pid={record.pid:<8} {'RUNNING' if alive else 'STOPPED'}")
    return 1 if failed else 0


def stop() -> None:
    """停止全部服务进程并清理状态与 Compose 基础设施。"""
    records = state_records(read_state())
    terminate_records(records)
    STATE_FILE.unlink(missing_ok=True)
    compose("down", check=False)
    print("AvaStack development profile stopped")


def logs() -> None:
    """打印每个服务日志的最后 50 行（诊断用）。"""
    records = state_records(read_state())
    if not records:
        raise SystemExit("AvaStack development profile is stopped")
    for record in records:
        path = Path(record.log)
        print(f"==> {record.name} <==")
        if path.exists():
            print(
                "".join(path.read_text(encoding="utf-8", errors="replace").splitlines(True)[-50:])
            )


def reset() -> None:
    """清理开发资源：停服务并删除 Compose 卷/孤儿容器。

    破坏性操作：必须显式设置 CONFIRM_DEV_RESET=1 才会执行。
    """
    if os.environ.get("CONFIRM_DEV_RESET") != "1":
        raise SystemExit(
            f"refusing reset: set CONFIRM_DEV_RESET=1 to remove Compose project {COMPOSE_PROJECT}"
        )
    stop()
    compose("down", "--volumes", "--remove-orphans", check=False)
    print(f"removed development resources for Compose project {COMPOSE_PROJECT}")


def main() -> None:
    """命令行入口：解析子命令并分发（start/status/stop/logs/reset）。"""
    parser = argparse.ArgumentParser(description="AvaStack WSL development process supervisor")
    subparsers = parser.add_subparsers(dest="command", required=True)
    start_parser = subparsers.add_parser("start")
    start_parser.add_argument("--profile", default="dev-wsl-mock")
    subparsers.add_parser("status")
    subparsers.add_parser("stop")
    subparsers.add_parser("logs")
    subparsers.add_parser("reset")
    args = parser.parse_args()
    if args.command == "start":
        start(args.profile)
    elif args.command == "status":
        raise SystemExit(status())
    elif args.command == "stop":
        stop()
    elif args.command == "logs":
        logs()
    else:
        reset()


if __name__ == "__main__":
    main()
