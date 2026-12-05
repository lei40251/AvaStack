# 一次性初始化演示卷：保留已有 TURN 密钥，并据此生成 coturn 配置
# 初始化容器以 root 运行，将三个数据卷的所有者交给 Studio 使用的 UID/GID 1000
import os
import secrets
from pathlib import Path


directory = Path("/demo-secrets")
secret_file = directory / "turn_secret"
# 重复初始化时复用已有共享密钥，避免运行中的 Studio 和 coturn 凭据失配
if not secret_file.exists():
    secret_file.write_text(secrets.token_hex(32) + "\n", encoding="ascii")

secret = secret_file.read_text(encoding="ascii").strip()
(directory / "turnserver.conf").write_text(
    "listening-port=3478\n"
    "realm=xavatar-studio.localhost\n"
    "fingerprint\n"
    "use-auth-secret\n"
    f"static-auth-secret={secret}\n"
    "no-tls\n"
    "no-dtls\n"
    "no-cli\n"
    "no-tcp-relay\n"
    "no-multicast-peers\n"
    "min-port=49160\n"
    "max-port=49179\n"
    "log-file=stdout\n",
    encoding="ascii",
)
for data_dir in ("/data", "/data-moss", "/data-kokoro"):
    os.chown(data_dir, 1000, 1000)
