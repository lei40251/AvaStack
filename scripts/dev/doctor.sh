#!/usr/bin/env bash
# doctor.sh：AvaStack 开发环境自检脚本（make doctor 的入口）。
# 只做“检查 + 报告”，绝不修改任何主机设置；存在阻塞性问题时以非零码退出。
# 检查项覆盖：仓库位置、WSL2 内核、必备命令、锁定 Python 3.12、Docker 可达性、
# Compose 插件、端口占用、GPU 可见性、可用内存与磁盘空间（FR-013 无 GPU 基线）。
set -uo pipefail

# 定位仓库根目录（脚本位于 <root>/scripts/dev/ 下，向上两级）。
project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# 阻塞性失败计数：任何 FAIL 都会在结尾导致 exit 1。
failures=0

# 三个报告函数：PASS/WARN/FAIL；WARN 不阻塞，FAIL 计入 failures。
pass() { printf 'PASS  %s\n' "$1"; }
warn() { printf 'WARN  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; failures=$((failures + 1)); }

printf 'AvaStack development doctor\n'
printf 'project=%s\n' "$project_root"

# 仓库必须位于 WSL Linux 文件系统：/mnt/* 是 Windows 挂载盘，
# 文件 IO 性能与 inotify 行为都不满足开发要求。
case "$project_root" in
  /mnt/*) fail "repository must be stored in the WSL Linux filesystem" ;;
  *) pass "repository is in the WSL Linux filesystem" ;;
esac

# 运行内核必须是 WSL2 兼容内核（/proc/version 含 microsoft 标识）。
if grep -qi microsoft /proc/version 2>/dev/null; then
  pass "running under WSL2-compatible kernel: $(uname -r)"
else
  fail "supported personal development baseline requires WSL2"
fi

# 必备命令检查：git / make / uv / python3。
for command_name in git make uv python3; do
  if command -v "$command_name" >/dev/null 2>&1; then
    pass "$command_name=$(command -v "$command_name")"
  else
    fail "required command is missing: $command_name"
  fi
done

# 锁定 Python 3.12 运行时：用 uv 在仓库内缓存目录里跑一段版本断言
# （与 supervisor.py 启动服务时 `uv run --python 3.12` 保持一致）。
if env UV_CACHE_DIR="$project_root/.uv-cache" \
    UV_PYTHON_INSTALL_DIR="$project_root/.local/python" \
    uv run --python 3.12 python -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12))' \
    >/dev/null 2>&1; then
  pass "locked Python 3.12 runtime is available"
else
  fail "run make bootstrap-dev to install the locked Python 3.12 runtime"
fi

# Docker Desktop 可达性；若 docker 组已配置但当前会话未刷新，给出专门提示。
if docker version >/dev/null 2>&1; then
  pass "Docker Desktop daemon is reachable"
else
  if getent group docker 2>/dev/null | grep -Eq "[:,]${USER}(,|$)" &&
      ! id -nG 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
    fail "docker group membership is configured but this session is stale; restart WSL/Codex"
  else
    fail "Docker Desktop WSL Integration is not reachable"
  fi
fi

# Docker Compose 插件（供 dev-mock 启动 valkey/web）。
if docker compose version >/dev/null 2>&1; then
  pass "Docker Compose plugin is available"
else
  fail "Docker Compose plugin is unavailable"
fi

# 开发环境占用的端口清单：Compose(8080/5173/16379) 与各服务 gRPC 端口。
ports=(8080 5173 50051 50052 50053 50101 50102 50103 50104 50105 50110 16379)
for port in "${ports[@]}"; do
  if ss -H -ltnu "sport = :$port" 2>/dev/null | grep -q .; then
    fail "port $port is already in use"
  else
    pass "port $port is available"
  fi
done

# GPU：默认 Profile（dev-wsl-mock）必须是无 GPU 的确定性环境（FR-013），
# 因此“可见 GPU”只是告警而非错误。
if command -v nvidia-smi >/dev/null 2>&1; then
  warn "GPU is visible but dev-wsl-mock must not request it"
else
  pass "no NVIDIA runtime is required by the default profile"
fi

# 可用内存（/proc/meminfo 的 MemAvailable，单位 KiB -> GiB）。
available_kb="$(awk '/MemAvailable/ {print $2}' /proc/meminfo)"
available_gb=$((available_kb / 1024 / 1024))
if (( available_gb >= 4 )); then
  pass "available memory=${available_gb}GiB"
else
  warn "available memory=${available_gb}GiB; 4GiB or more is recommended"
fi

# 仓库所在文件系统的剩余磁盘空间（df -Pk 第 2 行第 4 列，单位 KiB -> GiB）。
disk_kb="$(df -Pk "$project_root" | awk 'NR==2 {print $4}')"
disk_gb=$((disk_kb / 1024 / 1024))
if (( disk_gb >= 5 )); then
  pass "free disk=${disk_gb}GiB"
else
  fail "free disk=${disk_gb}GiB; at least 5GiB is required"
fi

# 汇总：有任何 FAIL 则以非零码退出（供 make doctor 判断成败）。
if (( failures > 0 )); then
  printf 'Doctor failed with %d blocking issue(s). No host settings were changed.\n' "$failures"
  exit 1
fi

printf 'Doctor passed. No host settings were changed.\n'
