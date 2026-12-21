# AI Accounting — On-Premise Invoice Automation Platform

An on-premise, security-hardened invoice ingestion, OCR/LLM extraction, Israeli VAT & allocation-number validation, human-in-the-loop review, and accounting-software export platform.

---

## Project Overview

**AI Accounting** automates supplier invoice intake for Israeli accounting firms and bookkeeping teams while keeping **100% of sensitive financial documents on-premise** (zero external AI API calls, zero per-invoice cloud cost).

### How It Works (End-to-End Flow)
1. **Ingest:** Bookkeepers or clients submit PDFs and invoice photos via the web dashboard (drag & drop), hot folder (`input_invoices/` watched by **n8n**), **Email** (IMAP / Microsoft Graph), or **WhatsApp**.
2. **Extract:** A parallel PostgreSQL-backed worker pool (`invoice-worker`) extracts text from PDFs or runs Hebrew+English **Tesseract OCR**, sends structured extraction prompts to local **Ollama** (`qwen2.5:3b`), and automatically falls back to **Vision** (`gemma3:4b`) for difficult scans.
3. **Validate:** Deterministic Python rules verify Israeli VAT rates (17% / 18%), arithmetic totals, 9-digit company/dealer IDs (`ח.פ.` / `ע.מ.`), Israel Invoice Model allocation-number (`מספר הקצאה`) thresholds, duplicate hashes, and automatic client matching (`לכבוד`).
4. **Review & Approve:** Invoices with exceptions trigger instant email alerts and appear in the RTL web dashboard (`https://localhost`) with a split-screen PDF viewer, inline editing, and full audit trail.
5. **Export & Archive:** Approved invoices export directly to **Rivhit Online**, **Hashavshevet Cloud (WizCloud)**, or Excel/TXT batches, and source files are locked read-only (`0444`) for 7-year statutory retention (local disk or S3/MinIO).

### Tech Stack
| Layer | Technology |
|---|---|
| **Backend & Workers** | FastAPI, Python 3.15, SQLAlchemy 2, Alembic, `pypdf`, Tesseract OCR (`heb+eng`) |
| **Local AI Inference** | Ollama (`qwen2.5:3b` text/OCR + `gemma3:4b` vision fallback) on an air-gapped network |
| **Database & Backups** | PostgreSQL 19 (TLS `verify-full`, `scram-sha-256`) + scheduled SHA-256 `pg_dump` sidecar |
| **Orchestration & Mail** | n8n (folder watcher, daily summary, email/WhatsApp triggers) + Mailpit (STARTTLS) |
| **Ingress & Security** | Caddy 2.8 (TLS 1.2/1.3, HSTS, load balancing), local 4096-bit CA, Argon2id, CSRF, read-only `docker-socket-proxy` |
| **AI DB Inspection** | Local stdio MCP server (`mcp-postgres-ro`) using least-privilege `accounting_ro` role |

---

## Key Capabilities

- **Dual-Model Local AI + Hebrew OCR:** Extracts PDF text (`pypdf`) and scanned images via Hebrew+English Tesseract OCR (`heb+eng`), runs structured JSON extraction on **`qwen2.5:3b`** (via local Ollama), and automatically falls back to **`gemma3:4b`** vision when text/OCR is insufficient.
- **Deterministic Israeli Accounting Validation:**
  - Date-effective Israeli VAT rules (17% / 18%) and arithmetic tolerance checks.
  - Israeli Invoice Model allocation number (`מספר הקצאה`) threshold enforcement.
  - 9-digit company/dealer ID (`ח.פ.` / `ע.מ.`) checksum validation, duplicate detection, and automatic customer matching from `לכבוד`.
- **Human-in-the-Loop RTL Dashboard (`https://localhost`):**
  - Drag-and-drop uploads, side-by-side PDF/image review modal, inline editing, dynamic PostgreSQL-backed AI prompt rules (`llm_rules`), RBAC (`admin` / `bookkeeper`), audit trail, and one-click Diagnostics ZIP export.
- **Accounting Software Integrations & Channels:**
  - Direct connectors for **Rivhit Online API**, **Hashavshevet Cloud (WizCloud API)**, Excel/TXT batch export, and a built-in demo simulator.
  - Direct invoice ingestion from **Email (IMAP / Microsoft Graph)**, **WhatsApp (Meta Cloud / Twilio / Evolution / Webhook)**, and hot-folder watching via **n8n**.
- **Production Scaling & Compliance:**
  - Load-balanced stateless `accounting-api` replicas (×2) behind Caddy, PostgreSQL `FOR UPDATE SKIP LOCKED` parallel `invoice-worker` pool (×2), scheduled SHA-256 verified `pg_dump` + archive backups (`pg-backup`), 7-year read-only archiving (`local` or S3/MinIO), and optional Managed PostgreSQL HA override.
- **Read-Only PostgreSQL MCP Server (`mcp-postgres-ro/`):**
  - Connects strictly over `127.0.0.1:5432` with TLS `verify-full` and least-privilege `accounting_ro` role for safe AI-assisted SQL inspection.

---

## Architecture

```text
Browser / Client (HTTPS :443, HTTP :80 -> redirect)
        │
        ▼
  caddy-proxy (Caddy 2.8, TLS 1.2/1.3, HSTS)
   ├── https://localhost       ──► accounting-api (×2, FastAPI / Python 3.15, UID 1000)
   ├── https://n8n.localhost   ──► n8n-demo (Workflow Dispatcher)
   ├── https://mail.localhost  ──► mailpit (Local TLS Web Inbox & STARTTLS SMTP)
   └── https://ollama-tls:11435 ─► ollama-local (qwen2.5:3b + gemma3:4b, internal air-gapped net)
                                        │
        ┌───────────────────────────────┴───────────────────────────────┐
        ▼                                                               ▼
  invoice-worker (×2, OCR + LLM)                              postgres-db (PostgreSQL 19)
        │                                                      ├── accounting DB (accounting_app / accounting_ro)
        └──────────────► PostgreSQL TLS verify-full ◄──────────├── n8n DB (n8n_app)
                                                               └── pg-backup (scheduled pg_dump + SHA-256)
```

- **Defense-in-Depth Networking:** Only `caddy-proxy` exposes ports `127.0.0.1:80` and `127.0.0.1:443`; `postgres-db` exposes `127.0.0.1:5432` (loopback-only, mandatory `hostssl` + `scram-sha-256`). `ollama_net`, `db_net`, and `ops_net` (`docker-socket-proxy` read-only) are internal Docker networks with no internet egress.

---

## Quick Start — Ubuntu (Production Recommended)

Works on any **Ubuntu 22.04 / 24.04 / 26.04** server, VM, desktop, or WSL 2 instance.

### Option 1: Clone & Install
```bash
git clone https://github.com/shlomikl/ai-accounting.git
cd ai-accounting
sudo ./install_ubuntu.sh
```

### Option 2: Standalone Install on a Fresh Ubuntu Server
```bash
sudo ./install_ubuntu.sh --repo https://github.com/shlomikl/ai-accounting.git --dir /opt/ai-accounting
```

#### What `install_ubuntu.sh` Automates
1. Runs preflight OS, RAM, disk, and port checks.
2. Installs official **Docker Engine (`docker-ce`)** + Compose plugin and configures JSON log rotation (`10m × 5`) + `live-restore`.
3. Generates `.env` secrets (`0600`) and a 4096-bit local CA + SAN leaf TLS certificates (`certs/`), then trusts `ca.crt` in Ubuntu's system CA store.
4. Auto-detects NVIDIA GPU passthrough (`docker-compose.gpu.yml`) or falls back cleanly to CPU mode.
5. Creates the external `ai-accounting_ollama_data` volume and pulls `qwen2.5:3b` and `gemma3:4b` via a temporary outbound container (keeping `ollama-local` air-gapped).
6. Builds and starts the stack, verifies HTTPS `/api/health`, applies `accounting_ro` grants, imports bundled `n8n` workflows on first install, and enables `ai-accounting.service` in `systemd`.

#### Installer Options
```text
--dir <path>         Install directory (default: repo root or /opt/ai-accounting)
--repo <git-url>     Clone or pull repo automatically
--branch <name>      Git branch (default: main)
--domain <fqdn>      Add custom FQDN SANs to Caddy's TLS certificate
--skip-models        Skip pulling Ollama models (air-gapped/offline transfer)
--skip-systemd       Skip installing /etc/systemd/system/ai-accounting.service
--skip-n8n-import    Skip first-time n8n workflow import
--no-gpu             Force CPU mode even if an NVIDIA GPU is present
--non-interactive    Run unattended (cloud-init / Ansible / CI)
```

---

## Quick Start — Windows (WSL 2 + Native Ubuntu Docker Engine)

1. Install Ubuntu in WSL 2 (`wsl --install -d Ubuntu`) and run `sudo ./install_ubuntu.sh` inside Ubuntu at `/mnt/c/git/ai-accounting`.
2. Trust the local CA in Windows so Chrome/Edge open without certificate warnings (one-time):
   ```powershell
   .\install_ca.bat
   ```
3. Start the stack and open browser tabs:
   ```powershell
   .\start_demo.bat
   ```
4. Reset transactional demo data (optional `-Preload` / `-ResetAll`):
   ```powershell
   .\reset_demo.bat
   ```

---

## Service URLs & First Login

| Service | URL | Notes |
|---|---|---|
| **Accounting Dashboard** | `https://localhost` | Default login: `admin` / `admin` *(forced password change on first login)* |
| **n8n Automation** | `https://n8n.localhost` | Invoice hot-folder dispatcher, daily summary & channel triggers |
| **Mailpit Inbox** | `https://mail.localhost` | Local TLS web inbox for instant exception alerts & daily summaries |
| **PostgreSQL 19** | `127.0.0.1:5432` | Loopback-only, TLS `verify-full`, `scram-sha-256` |

---

## Operations & Maintenance

### Service Management (Ubuntu `systemd`)
```bash
sudo systemctl status ai-accounting
sudo systemctl restart ai-accounting
cd /opt/ai-accounting && docker compose logs -f accounting-api invoice-worker
```

### Database Backup & Restore
Automated encrypted `pg_dump` backups + processed-invoice archives run daily via `pg-backup` into `backups/` with `.sha256` checksums.

- **Manual backup (Windows/WSL):** `.\scripts\backup_db.ps1`
- **Manual backup (Ubuntu):** `docker compose exec -T pg-backup /bin/sh /usr/local/bin/backup.sh`
- **Restore dump (Windows/WSL):**
  ```powershell
  .\scripts\restore_db.ps1 -DumpFile C:\git\ai-accounting\backups\accounting_<TIMESTAMP>.dump -Database accounting
  ```

### Managed Cloud PostgreSQL (Optional HA Mode)
See [.env.production.example](.env.production.example) and [docker-compose.managed-db.yml](docker-compose.managed-db.yml) to connect to AWS RDS, Azure Flexible Server, GCP Cloud SQL, or Neon with `sslmode=verify-full`.

---

## Repository Structure

```text
ai-accounting/
├── install_ubuntu.sh              # Production Ubuntu 22.04/24.04/26.04 installer
├── docker-compose.yml             # Core 11-container hardened stack
├── docker-compose.gpu.yml         # NVIDIA GPU acceleration override for Ollama
├── docker-compose.managed-db.yml  # Managed external PostgreSQL override
├── .env.production.example        # Production scaling & managed-DB env reference
├── accounting-api/                # FastAPI app, Alembic migrations, OCR/LLM worker & RTL SPA
├── config/config.yaml             # Default VAT, allocation thresholds, Ollama & category config
├── infra/
│   ├── caddy/Caddyfile            # TLS ingress, API load balancing & internal Ollama TLS proxy
│   └── postgres/                  # TLS entrypoint, DB init, pg_hba hardening, accounting_ro & backup.sh
├── n8n/                           # Bundled n8n workflow JSONs (invoice, summary, email, WhatsApp)
├── mcp-postgres-ro/               # Read-only PostgreSQL MCP server (TLS verify-full)
├── scripts/                       # Security bootstrap, backup/restore, WSL & laptop migration tools
├── demo_samples/                  # Synthetic Hebrew sample invoices for testing
├── SYSTEM_DESIGN.md               # Full HLD/LLD & security specification
├── DEMO_GUIDE.md                  # Hebrew demo walkthrough & feature guide
└── MIGRATION_GUIDE.md             # Full laptop/environment migration guide
```

---

## Documentation

- [SYSTEM_DESIGN.md](SYSTEM_DESIGN.md) — Complete system architecture, security controls, database schema, and API reference.
- [DEMO_GUIDE.md](DEMO_GUIDE.md) — Hebrew operations & demo script.
- [MIGRATION_GUIDE.md](MIGRATION_GUIDE.md) — Exporting, verifying, and migrating the full environment across machines.
- [mcp-postgres-ro/README.md](mcp-postgres-ro/README.md) — Read-only PostgreSQL MCP server setup & available tools.
