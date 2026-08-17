#!/usr/bin/env bash
set -uo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
failures=0

pass() { printf 'PASS  %s\n' "$1"; }
warn() { printf 'WARN  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; failures=$((failures + 1)); }

printf 'XAvatar Next development doctor\n'
printf 'project=%s\n' "$project_root"

case "$project_root" in
  /mnt/*) fail "repository must be stored in the WSL Linux filesystem" ;;
  *) pass "repository is in the WSL Linux filesystem" ;;
esac

if grep -qi microsoft /proc/version 2>/dev/null; then
  pass "running under WSL2-compatible kernel: $(uname -r)"
else
  fail "supported personal development baseline requires WSL2"
fi

for command_name in git make uv python3; do
  if command -v "$command_name" >/dev/null 2>&1; then
    pass "$command_name=$(command -v "$command_name")"
  else
    fail "required command is missing: $command_name"
  fi
done

if env UV_CACHE_DIR="$project_root/.uv-cache" \
    UV_PYTHON_INSTALL_DIR="$project_root/.local/python" \
    uv run --python 3.12 python -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12))' \
    >/dev/null 2>&1; then
  pass "locked Python 3.12 runtime is available"
else
  fail "run make bootstrap-dev to install the locked Python 3.12 runtime"
fi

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

if docker compose version >/dev/null 2>&1; then
  pass "Docker Compose plugin is available"
else
  fail "Docker Compose plugin is unavailable"
fi

ports=(8080 5173 50051 50052 50053 50101 50102 50103 50104 50105 50110 16379)
for port in "${ports[@]}"; do
  if ss -H -ltnu "sport = :$port" 2>/dev/null | grep -q .; then
    fail "port $port is already in use"
  else
    pass "port $port is available"
  fi
done

if command -v nvidia-smi >/dev/null 2>&1; then
  warn "GPU is visible but dev-wsl-mock must not request it"
else
  pass "no NVIDIA runtime is required by the default profile"
fi

available_kb="$(awk '/MemAvailable/ {print $2}' /proc/meminfo)"
available_gb=$((available_kb / 1024 / 1024))
if (( available_gb >= 4 )); then
  pass "available memory=${available_gb}GiB"
else
  warn "available memory=${available_gb}GiB; 4GiB or more is recommended"
fi

disk_kb="$(df -Pk "$project_root" | awk 'NR==2 {print $4}')"
disk_gb=$((disk_kb / 1024 / 1024))
if (( disk_gb >= 5 )); then
  pass "free disk=${disk_gb}GiB"
else
  fail "free disk=${disk_gb}GiB; at least 5GiB is required"
fi

if (( failures > 0 )); then
  printf 'Doctor failed with %d blocking issue(s). No host settings were changed.\n' "$failures"
  exit 1
fi

printf 'Doctor passed. No host settings were changed.\n'
