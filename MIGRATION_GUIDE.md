# Laptop Migration Guide — Antigravity & AI Accounting Demo

Use [export_migration.ps1](file:///c:/git/ai-accounting/scripts/export_migration.ps1) and [import_migration.ps1](file:///c:/git/ai-accounting/scripts/import_migration.ps1) (backed by [migrate_env.py](file:///c:/git/ai-accounting/scripts/migrate_env.py)) to move your full Antigravity chat history, MCP setup, and PostgreSQL 19 / Python 3.15 project stack to a new Windows laptop cleanly.

> **Security Warning:** The exported migration ZIP contains sensitive secrets (`.env`, TLS private keys in `certs/`, PostgreSQL dumps with password hashes & Fernet-encrypted integration secrets, and full chat transcripts). Copy it over a private encrypted channel or encrypted drive, and delete temporary transfer copies after verifying the new laptop.

---

## 1. On Your Old Laptop (Export)

Open PowerShell in `C:\git\ai-accounting`:

- **Standard Export** (project, `.env`, certs, fresh PostgreSQL 19 `accounting` + `n8n` dumps, processed archive, and all Antigravity chats + config; new laptop pulls Ollama models cleanly):
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\export_migration.ps1
  ```
- **Offline / Air-Gapped Export** (also archives the `ai-accounting_ollama_data` Docker volume containing `qwen2.5:3b` and `gemma3:4b` into a sibling `.ollama.tar.gz`):
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\export_migration.ps1 -IncludeOllamaModels
  ```

The bundle lands in `C:\git\ai-accounting\migration_exports\ai-accounting-migration_<TIMESTAMP>.zip` (+ `.sha256`).

Optional integrity check before copying:
```powershell
python .\scripts\migrate_env.py verify --bundle .\migration_exports\ai-accounting-migration_<TIMESTAMP>.zip
```

---

## 2. On Your New Laptop (Prerequisites)

1. Install **Docker Desktop** (WSL 2 enabled) and start it.
2. Install **Python 3.12+** (ensure `python` is in `PATH`).
3. Install **Antigravity** (and **keep it closed** before running the import so live SQLite DBs do not conflict).
4. Copy the `.zip`, `.zip.sha256` (and `.ollama.tar.gz` + `.sha256` if used) into a temporary folder on the new laptop (for example `C:\transfer\`). Also copy `scripts\migrate_env.py` and `scripts\import_migration.ps1` alongside it (or extract just the `scripts\` folder from the ZIP).

---

## 3. On Your New Laptop (Import)

Run in PowerShell (with Antigravity **closed**):

- Same path (`C:\git\ai-accounting` if a `D:` drive exists, otherwise defaults to `C:\git\ai-accounting`):
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\import_migration.ps1 -BundleZip "C:\transfer\ai-accounting-migration_<TIMESTAMP>.zip"
  ```
- Custom target path (for example `C:\Projects\ai-accounting`):
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\import_migration.ps1 -BundleZip "C:\transfer\ai-accounting-migration_<TIMESTAMP>.zip" -TargetProjectDir "C:\Projects\ai-accounting"
  ```

### What `import_migration.ps1` Automates
1. Verifies the bundle **SHA-256** checksum and prevents path traversal.
2. Checks that Antigravity is closed (backs up any prior `%USERPROFILE%\.gemini` files first).
3. Restores all Antigravity chats (`conversations/*.db`), summaries, brain artifacts, global `config.json`, plugins, and `mcp_config.json` — automatically remapping paths and VS Code `file:///` project URIs if your username or folder path changed.
4. Restores the project workspace, updates hardcoded folder paths in helper `.ps1` scripts, and builds `mcp-postgres-ro\.venv`.
5. Installs `certs\ca.crt` into the Windows Current User Trusted Root CA store (`certutil`).
6. Creates/restores `ai-accounting_ollama_data`, starts **PostgreSQL 19**, losslessly restores both `accounting` and `n8n` databases over TLS, re-applies `accounting_ro` read-only permissions, detects GPU availability, and builds/starts all 11 containers.

---

## 4. Verify & Resume Work

1. Open **Antigravity** and open your restored project folder (`File -> Open Folder`). Your previous conversations and artifacts appear in history.
2. Start / open the dashboard via [start_demo.bat](file:///c:/git/ai-accounting/start_demo.bat) (or `https://localhost`, `https://n8n.localhost`, `https://mail.localhost`).
3. Confirm in `https://localhost` that your existing users (`admin`, `sara`), parsed invoices, rules, and `n8n` workflows are intact, then securely delete `C:\transfer\ai-accounting-migration_*` and old removable copies.
