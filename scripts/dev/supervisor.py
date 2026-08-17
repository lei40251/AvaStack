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

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "libs/python"))

from xavatar_common.config import AppConfig, load_config  # noqa: E402

STATE_DIR = ROOT / ".xavatar-dev"
STATE_FILE = STATE_DIR / "state.json"
LOG_DIR = STATE_DIR / "logs"
COMPOSE_FILE = ROOT / "infra/compose/compose.yaml"
COMPOSE_PROJECT = "xavatar-next-dev"
LIVEKIT_IMAGE = "livekit/livekit-server:v1.13.1"

PYTHON_PATHS = [
    ROOT / "generated/python",
    ROOT / "libs/python",
    *(path / "src" for path in sorted((ROOT / "services").iterdir()) if path.is_dir()),
]

SERVICE_MODULES = [
    ("session-directory", "xavatar_directory.server"),
    ("scheduler", "xavatar_scheduler.server"),
    ("asr", "asr_service.server"),
    ("llm", "llm_service.server"),
    ("tts", "tts_service.server"),
    ("voice-conversion", "voice_conversion_service.server"),
    ("avatar", "xavatar_avatar.server"),
    ("orchestrator", "xavatar_orchestrator.server"),
    ("gateway", "xavatar_gateway.app"),
]


@dataclass(frozen=True, slots=True)
class ProcessRecord:
    name: str
    pid: int
    module: str
    log: str


def profile_path(profile: str) -> Path:
    path = ROOT / "config/profiles" / f"{profile}.yaml"
    if not path.is_file():
        raise SystemExit(f"unknown profile: {profile}")
    return path


def read_state() -> dict[str, object] | None:
    if not STATE_FILE.exists():
        return None
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def write_state(profile: str, records: list[ProcessRecord]) -> None:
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
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def state_records(state: dict[str, object] | None) -> list[ProcessRecord]:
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
    host, raw_port = endpoint.rsplit(":", 1)
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    last_error: OSError | None = None
    while asyncio.get_running_loop().time() < deadline:
        try:
            _, writer = await asyncio.open_connection(host, int(raw_port))
            writer.close()
            await writer.wait_closed()
            return
        except OSError as error:
            last_error = error
            await asyncio.sleep(0.1)
    raise RuntimeError(f"endpoint did not become ready: {endpoint}: {last_error}")


async def wait_ready(config: AppConfig) -> None:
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
        "127.0.0.1:5173",
    ]
    if config.runtime.media_backend == "livekit":
        endpoints.append("127.0.0.1:7880")
    await asyncio.gather(*(wait_tcp(endpoint) for endpoint in endpoints))


def process_environment(path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": os.pathsep.join(str(item) for item in PYTHON_PATHS),
            "UV_CACHE_DIR": str(ROOT / ".uv-cache"),
            "UV_PYTHON_INSTALL_DIR": str(ROOT / ".local/python"),
            "XAVATAR_CONFIG": str(path),
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def launch_services(path: Path, config: AppConfig) -> list[ProcessRecord]:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    records: list[ProcessRecord] = []
    env = process_environment(path)
    if config.runtime.media_backend == "livekit":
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
    if config.livekit is None:
        raise SystemExit("LiveKit profile is missing livekit settings")
    key_path = ROOT / config.livekit.api_key_file
    secret_path = ROOT / config.livekit.api_secret_file
    server_path = ROOT / config.livekit.server_config_file
    key_path.parent.mkdir(parents=True, exist_ok=True)
    server_path.parent.mkdir(parents=True, exist_ok=True)
    if not key_path.exists():
        key_path.write_text(f"xavatar-{secrets.token_urlsafe(12)}\n", encoding="utf-8")
    if not secret_path.exists():
        secret_path.write_text(secrets.token_urlsafe(36) + "\n", encoding="utf-8")
    key_path.chmod(0o600)
    secret_path.chmod(0o600)
    api_key = key_path.read_text(encoding="utf-8").strip()
    api_secret = secret_path.read_text(encoding="utf-8").strip()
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
            subprocess.run(["docker", "rm", container_id], check=False, cwd=ROOT)
        binary.chmod(0o755)


def terminate_records(records: list[ProcessRecord], *, timeout: float = 8.0) -> None:
    for record in reversed(records):
        if pid_alive(record.pid):
            try:
                os.killpg(record.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and any(pid_alive(item.pid) for item in records):
        time.sleep(0.1)
    for record in records:
        if pid_alive(record.pid):
            try:
                os.killpg(record.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def start(profile: str) -> None:
    path = profile_path(profile)
    config = load_config(path)
    if profile not in {"dev-wsl-mock", "dev-wsl-livekit-mock"}:
        raise SystemExit(f"unsupported development profile: {profile}")
    current = read_state()
    current_records = state_records(current)
    if current_records and all(pid_alive(item.pid) for item in current_records):
        if current and current.get("profile") == profile:
            print("DEV SERVICES READY (already running): http://localhost:5173")
            return
        raise SystemExit("another XAvatar development profile is running; use make dev-stop")
    if current_records:
        terminate_records(current_records)
    if config.runtime.media_backend == "livekit":
        prepare_livekit(config)
    compose("up", "--detach", "--wait", "valkey", "web")
    records = launch_services(path, config)
    write_state(profile, records)
    try:
        asyncio.run(wait_ready(config))
    except Exception:
        terminate_records(records)
        STATE_FILE.unlink(missing_ok=True)
        compose("down", check=False)
        raise
    print("DEV SERVICES READY: http://localhost:5173")


def status() -> int:
    state = read_state()
    records = state_records(state)
    if not records:
        print("XAvatar development profile is stopped")
        return 1
    failed = False
    print(f"profile={state.get('profile') if state else 'unknown'}")
    for record in records:
        alive = pid_alive(record.pid)
        failed = failed or not alive
        print(f"{record.name:20} pid={record.pid:<8} {'RUNNING' if alive else 'STOPPED'}")
    return 1 if failed else 0


def stop() -> None:
    records = state_records(read_state())
    terminate_records(records)
    STATE_FILE.unlink(missing_ok=True)
    compose("down", check=False)
    print("XAvatar development profile stopped")


def logs() -> None:
    records = state_records(read_state())
    if not records:
        raise SystemExit("XAvatar development profile is stopped")
    for record in records:
        path = Path(record.log)
        print(f"==> {record.name} <==")
        if path.exists():
            print(
                "".join(path.read_text(encoding="utf-8", errors="replace").splitlines(True)[-50:])
            )


def reset() -> None:
    if os.environ.get("CONFIRM_DEV_RESET") != "1":
        raise SystemExit(
            f"refusing reset: set CONFIRM_DEV_RESET=1 to remove Compose project {COMPOSE_PROJECT}"
        )
    stop()
    compose("down", "--volumes", "--remove-orphans", check=False)
    print(f"removed development resources for Compose project {COMPOSE_PROJECT}")


def main() -> None:
    parser = argparse.ArgumentParser(description="XAvatar WSL development process supervisor")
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
