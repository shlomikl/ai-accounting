"""Idempotent security bootstrap: generates .env secrets and local CA + TLS certificates."""
import base64
import os
import secrets
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
CERTS_DIR = ROOT / "certs"


def ensure_env():
    if ENV_PATH.exists():
        print(f"[OK] {ENV_PATH} already exists; keeping existing secrets.")
        return
    fernet_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    lines = [
        "# Auto-generated local secrets (never commit to git)",
        f"POSTGRES_SUPER_PASSWORD={secrets.token_hex(24)}",
        f"ACCOUNTING_DB_PASSWORD={secrets.token_hex(24)}",
        f"ACCOUNTING_RO_PASSWORD={secrets.token_hex(24)}",
        f"N8N_DB_PASSWORD={secrets.token_hex(24)}",
        f"N8N_SERVICE_TOKEN={secrets.token_hex(32)}",
        f"APP_ENCRYPTION_KEY={fernet_key}",
        f"SESSION_SECRET={secrets.token_hex(32)}",
        f"N8N_ENCRYPTION_KEY={secrets.token_hex(24)}",
    ]
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[CREATED] {ENV_PATH}")


LEAVES = {
    "caddy": "DNS:localhost,DNS:n8n.localhost,DNS:mail.localhost,DNS:caddy,DNS:ollama-tls,IP:127.0.0.1",
    "accounting-api": "DNS:accounting-api,DNS:localhost,IP:127.0.0.1",
    "postgres": "DNS:postgres,DNS:localhost,IP:127.0.0.1",
    "n8n": "DNS:n8n,DNS:n8n.localhost,DNS:localhost,IP:127.0.0.1",
    "mailpit": "DNS:mailpit,DNS:mail.localhost,DNS:localhost,IP:127.0.0.1",
}


def ensure_certs():
    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    needed = ["ca.crt", "ca.key"] + [f"{k}.{ext}" for k in LEAVES for ext in ("crt", "key")]
    if all((CERTS_DIR / f).exists() for f in needed):
        print(f"[OK] All certificates already exist in {CERTS_DIR}")
        return

    cmds = [
        "set -e",
        "apk add --no-cache -q openssl",
        "if [ ! -f /certs/ca.key ] || [ ! -f /certs/ca.crt ]; then "
        "openssl genrsa -out /certs/ca.key 4096 && "
        "openssl req -x509 -new -nodes -key /certs/ca.key -sha256 -days 3650 "
        "-subj '/CN=AI Accounting Demo Local CA/O=AI Accounting Demo' "
        "-addext 'basicConstraints=critical,CA:TRUE' "
        "-addext 'keyUsage=critical,keyCertSign,cRLSign' "
        "-out /certs/ca.crt; fi",
    ]
    for name, san in LEAVES.items():
        cmds.append(
            f"cat > /tmp/{name}.ext << 'EOF'\n"
            f"authorityKeyIdentifier=keyid,issuer\n"
            f"basicConstraints=CA:FALSE\n"
            f"keyUsage=critical,digitalSignature,keyEncipherment\n"
            f"extendedKeyUsage=serverAuth\n"
            f"subjectAltName={san}\n"
            f"EOF\n"
            f"openssl genrsa -out /certs/{name}.key 2048 && "
            f"openssl req -new -key /certs/{name}.key -subj '/CN={name}' -out /tmp/{name}.csr && "
            f"openssl x509 -req -in /tmp/{name}.csr -CA /certs/ca.crt -CAkey /certs/ca.key -CAcreateserial "
            f"-out /certs/{name}.crt -days 825 -sha256 -extfile /tmp/{name}.ext"
        )
    # Postgres requires strict permissions (644 on crt, 644 here and copied/chown'd to 600 inside container)
    cmds.append("chmod 644 /certs/*.crt /certs/*.key")

    script = "\n".join(cmds)
    res = subprocess.run(
        [
            "docker", "run", "--rm",
            "-v", f"{CERTS_DIR}:/certs",
            "alpine:3.20", "sh", "-c", script,
        ],
        capture_output=True, text=True, timeout=120,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Certificate generation failed:\n{res.stdout}\n{res.stderr}")
    print(f"[CREATED] CA and {len(LEAVES)} TLS leaf certificates in {CERTS_DIR}")


if __name__ == "__main__":
    ensure_env()
    ensure_certs()
