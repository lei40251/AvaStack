import os
import secrets
from pathlib import Path


directory = Path("/demo-secrets")
secret_file = directory / "turn_secret"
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
os.chown("/data", 1000, 1000)
