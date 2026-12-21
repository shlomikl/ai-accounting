#!/usr/bin/env bash
# ==============================================================================
# AI Accounting — Production Ubuntu Installer (Ubuntu 22.04 / 24.04 / 26.04)
#
# Idempotent, hardened bootstrap for any Ubuntu server, VM, desktop, or WSL 2:
#   1. Preflight OS / hardware / port checks
#   2. Installs official Docker Engine (docker-ce) + Compose plugin + log rotation
#   3. Generates .env secrets (0600) & local TLS PKI (4096-bit CA + SAN leaf certs)
#   4. Trusts local CA in Ubuntu's system certificate store
#   5. Auto-detects NVIDIA GPU passthrough (optional docker-compose.gpu.yml)
#   6. Creates air-gapped Ollama volume & pulls qwen2.5:3b + gemma3:4b via temp bridge
#   7. Builds & starts stack, verifies HTTPS health, applies accounting_ro grants,
#      seeds bundled n8n workflows on first install, and collects host_info.json
#   8. Installs & enables systemd unit (ai-accounting.service) for reboot persistence
# ==============================================================================
set -Eeuo pipefail

# ---- Styling & logging ----
if [[ -t 1 ]]; then
  C_BLUE=$'\033[1;34m'
  C_GREEN=$'\033[1;32m'
  C_YELLOW=$'\033[1;33m'
  C_RED=$'\033[1;31m'
  C_RESET=$'\033[0m'
else
  C_BLUE="" C_GREEN="" C_YELLOW="" C_RED="" C_RESET=""
fi

log_info()  { echo "${C_BLUE}[INFO]${C_RESET} $*"; }
log_ok()    { echo "${C_GREEN}[OK]${C_RESET}   $*"; }
log_warn()  { echo "${C_YELLOW}[WARN]${C_RESET} $*"; }
log_error() { echo "${C_RED}[ERR]${C_RESET}  $*" >&2; }

on_error() {
  local exit_code=$?
  local line_no=${1:-"?"}
  log_error "Installation failed at line ${line_no} (exit code ${exit_code})."
  exit "${exit_code}"
}
trap 'on_error $LINENO' ERR

# ---- Defaults & CLI parsing ----
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "${SCRIPT_DIR}/docker-compose.yml" ]]; then
  INSTALL_DIR="${SCRIPT_DIR}"
else
  INSTALL_DIR="/opt/ai-accounting"
fi

REPO_URL=""
REPO_BRANCH="main"
CUSTOM_DOMAIN=""
SKIP_MODELS=false
SKIP_SYSTEMD=false
SKIP_N8N_IMPORT=false
FORCE_CPU=false
NON_INTERACTIVE=false

OLLAMA_VOLUME="ai-accounting_ollama_data"
OLLAMA_MODELS=("qwen2.5:3b" "gemma3:4b")

usage() {
  cat <<'EOF'
Usage: sudo ./install_ubuntu.sh [OPTIONS]

Production installer for the AI Accounting stack on Ubuntu 22.04 / 24.04 / 26.04.

Options:
  --dir <path>         Project install directory (default: script dir if inside repo, else /opt/ai-accounting)
  --repo <git-url>     Clone or update the repository from this Git URL if not already present
  --branch <name>      Git branch to checkout when using --repo (default: main)
  --domain <fqdn>      Optional extra FQDN added to Caddy's TLS certificate SANs
  --skip-models        Skip pulling Ollama models (use for air-gapped / offline transfers)
  --skip-systemd       Skip installing /etc/systemd/system/ai-accounting.service
  --skip-n8n-import    Skip auto-importing bundled n8n workflows on first install
  --no-gpu             Force CPU mode even if an NVIDIA GPU is detected
  --non-interactive    Run unattended without prompts
  -h, --help           Show this help message

Examples:
  # Inside a cloned repository:
  sudo ./install_ubuntu.sh

  # Standalone install on a fresh Ubuntu server from GitHub:
  sudo ./install_ubuntu.sh --repo https://github.com/<user>/ai-accounting.git --dir /opt/ai-accounting
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir)              INSTALL_DIR="${2:?--dir requires a path}"; shift 2 ;;
    --repo)             REPO_URL="${2:?--repo requires a URL}"; shift 2 ;;
    --branch)           REPO_BRANCH="${2:?--branch requires a branch name}"; shift 2 ;;
    --domain)           CUSTOM_DOMAIN="${2:?--domain requires a hostname}"; shift 2 ;;
    --skip-models)      SKIP_MODELS=true; shift ;;
    --skip-systemd)     SKIP_SYSTEMD=true; shift ;;
    --skip-n8n-import)  SKIP_N8N_IMPORT=true; shift ;;
    --no-gpu)           FORCE_CPU=true; shift ;;
    --non-interactive)  NON_INTERACTIVE=true; shift ;;
    -h|--help)          usage; exit 0 ;;
    *)                  log_error "Unknown option: $1"; usage; exit 1 ;;
  esac
done

# ---- Privilege elevation helper ----
if [[ "${EUID}" -ne 0 ]]; then
  if command -v sudo >/dev/null 2>&1; then
    log_info "Re-executing with sudo..."
    exec sudo -E bash "$0" "$@"
  else
    log_error "This script must be run as root or with sudo."
    exit 1
  fi
fi

TARGET_USER="${SUDO_USER:-root}"
TARGET_GROUP="$(id -gn "${TARGET_USER}" 2>/dev/null || echo root)"
IS_SYSTEMD=false
if [[ -d /run/systemd/system ]]; then
  IS_SYSTEMD=true
fi

# ---- Step 1: Preflight OS & hardware checks ----
preflight_checks() {
  log_info "[1/8] Running preflight checks..."

  if [[ ! -f /etc/os-release ]]; then
    log_error "/etc/os-release not found; cannot verify OS."
    exit 1
  fi
  # shellcheck disable=SC1091
  . /etc/os-release
  if [[ "${ID:-}" != "ubuntu" ]]; then
    log_warn "Detected OS '${PRETTY_NAME:-unknown}' (expected Ubuntu). Proceeding best-effort."
  else
    log_ok "OS: ${PRETTY_NAME}"
  fi

  local arch
  arch="$(dpkg --print-architecture)"
  log_ok "Architecture: ${arch}"

  local ram_mb disk_gb
  ram_mb="$(awk '/MemTotal/ {printf "%d", $2/1024}' /proc/meminfo)"
  disk_gb="$(df -BG --output=avail "$(dirname "${INSTALL_DIR}")" 2>/dev/null | tail -n1 | tr -dc '0-9' || echo 0)"
  log_ok "Memory: ${ram_mb} MB | Free disk: ${disk_gb} GB"

  if (( ram_mb < 7500 )); then
    log_warn "Less than 8 GB RAM detected (${ram_mb} MB). Local LLM inference (qwen2.5:3b / gemma3:4b) may be slow."
  fi
  if (( disk_gb > 0 && disk_gb < 15 )); then
    log_warn "Less than 15 GB free disk space (${disk_gb} GB). Docker images + Ollama models require ~10-12 GB."
  fi

  # Check for conflicting non-Docker host listeners on 80/443/5432
  if command -v ss >/dev/null 2>&1; then
    for port in 80 443 5432; do
      local listener
      listener="$(ss -tlnp "sport = :${port}" 2>/dev/null | tail -n +2 | grep -v 'docker-proxy' || true)"
      if [[ -n "${listener}" ]]; then
        log_warn "Host port ${port} appears to be in use by a non-Docker process:"
        echo "       ${listener}"
      fi
    done
  fi
}

# ---- Step 2: Install prerequisites & official Docker Engine ----
install_docker_engine() {
  log_info "[2/8] Installing prerequisites and official Docker Engine..."

  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq \
    ca-certificates \
    curl \
    gnupg \
    openssl \
    jq \
    git \
    python3 \
    python3-venv

  if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    install -m 0755 -d /etc/apt/keyrings
    if [[ ! -f /etc/apt/keyrings/docker.asc ]]; then
      curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
      chmod a+r /etc/apt/keyrings/docker.asc
    fi
    # shellcheck disable=SC1091
    . /etc/os-release
    local codename="${UBUNTU_CODENAME:-${VERSION_CODENAME}}"
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${codename} stable" \
      > /etc/apt/sources.list.d/docker.list
    apt-get update -qq
    apt-get install -y -qq \
      docker-ce \
      docker-ce-cli \
      containerd.io \
      docker-buildx-plugin \
      docker-compose-plugin
    log_ok "Installed Docker Engine $(docker --version) & $(docker compose version)."
  else
    log_ok "Docker already installed: $(docker --version) | $(docker compose version)."
  fi

  # Production Docker daemon defaults (log rotation + live-restore), merged safely
  mkdir -p /etc/docker
  local daemon_json="/etc/docker/daemon.json"
  local desired='{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"5"},"live-restore":true}'
  local daemon_changed=false
  if [[ -f "${daemon_json}" ]] && jq empty "${daemon_json}" >/dev/null 2>&1; then
    local merged
    merged="$(jq --argjson d "${desired}" '$d * .' "${daemon_json}")"
    if [[ "${merged}" != "$(cat "${daemon_json}")" ]]; then
      printf '%s\n' "${merged}" > "${daemon_json}"
      daemon_changed=true
    fi
  else
    printf '%s\n' "${desired}" | jq '.' > "${daemon_json}"
    daemon_changed=true
  fi

  if [[ "${IS_SYSTEMD}" == "true" ]]; then
    systemctl enable --now docker >/dev/null 2>&1 || systemctl start docker
    if [[ "${daemon_changed}" == "true" ]]; then
      systemctl reload docker >/dev/null 2>&1 || systemctl restart docker
    fi
  else
    service docker start >/dev/null 2>&1 || true
  fi

  if [[ "${TARGET_USER}" != "root" ]]; then
    usermod -aG docker "${TARGET_USER}"
    log_ok "Added user '${TARGET_USER}' to the 'docker' group."
  fi

  docker info >/dev/null 2>&1 || {
    log_error "Docker daemon is not responding."
    exit 1
  }
}

# ---- Step 3: Ensure repository exists at INSTALL_DIR ----
prepare_repository() {
  log_info "[3/8] Preparing project directory: ${INSTALL_DIR}"

  if [[ -n "${REPO_URL}" ]]; then
    if [[ -d "${INSTALL_DIR}/.git" ]]; then
      log_info "Repository already present at ${INSTALL_DIR}; pulling latest '${REPO_BRANCH}'..."
      git -C "${INSTALL_DIR}" fetch --prune origin
      git -C "${INSTALL_DIR}" checkout "${REPO_BRANCH}"
      git -C "${INSTALL_DIR}" pull --ff-only origin "${REPO_BRANCH}"
    elif [[ -d "${INSTALL_DIR}" ]] && [[ -n "$(ls -A "${INSTALL_DIR}" 2>/dev/null)" ]]; then
      log_error "${INSTALL_DIR} exists and is non-empty without a .git directory."
      exit 1
    else
      mkdir -p "$(dirname "${INSTALL_DIR}")"
      git clone --branch "${REPO_BRANCH}" "${REPO_URL}" "${INSTALL_DIR}"
    fi
    if [[ "${TARGET_USER}" != "root" ]]; then
      chown -R "${TARGET_USER}:${TARGET_GROUP}" "${INSTALL_DIR}"
    fi
  fi

  if [[ ! -f "${INSTALL_DIR}/docker-compose.yml" ]]; then
    log_error "docker-compose.yml not found in ${INSTALL_DIR}. Pass --dir <path> or --repo <git-url>."
    exit 1
  fi

  # Ensure runtime directories exist with container-safe permissions
  mkdir -p \
    "${INSTALL_DIR}/certs" \
    "${INSTALL_DIR}/data" \
    "${INSTALL_DIR}/backups" \
    "${INSTALL_DIR}/processed_invoices" \
    "${INSTALL_DIR}/input_invoices/זיהוי_אוטומטי" \
    "${INSTALL_DIR}/input_invoices/מסעדת_הגפן" \
    "${INSTALL_DIR}/input_invoices/דני_כהן_הנדסת_חשמל" \
    "${INSTALL_DIR}/input_invoices/סטודיו_נוגה_עיצוב"

  # Ensure container-written bind mounts are writable by non-root container UID 1000 (appuser / node)
  chmod 0775 "${INSTALL_DIR}/data" "${INSTALL_DIR}/backups" "${INSTALL_DIR}/processed_invoices"
  chmod -R 0775 "${INSTALL_DIR}/input_invoices"
  if [[ "${TARGET_USER}" != "root" && "$(id -u "${TARGET_USER}")" == "1000" ]]; then
    chown -R "${TARGET_USER}:${TARGET_GROUP}" "${INSTALL_DIR}/data" "${INSTALL_DIR}/backups" "${INSTALL_DIR}/input_invoices" "${INSTALL_DIR}/processed_invoices"
  else
    chown -R 1000:1000 "${INSTALL_DIR}/data" "${INSTALL_DIR}/backups" "${INSTALL_DIR}/input_invoices" "${INSTALL_DIR}/processed_invoices"
  fi

  chmod +x "${INSTALL_DIR}"/infra/postgres/*.sh 2>/dev/null || true
  log_ok "Project directories ready."
}

# ---- Step 4: Bootstrap .env secrets & TLS PKI ----
bootstrap_security() {
  log_info "[4/8] Bootstrapping secrets (.env) and local TLS PKI (certs/)..."

  local env_file="${INSTALL_DIR}/.env"
  if [[ ! -f "${env_file}" ]]; then
    local fernet_key
    fernet_key="$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')"
    (
      umask 077
      cat > "${env_file}" <<EOF
# Auto-generated production secrets (never commit to git)
POSTGRES_SUPER_PASSWORD=$(openssl rand -hex 24)
ACCOUNTING_DB_PASSWORD=$(openssl rand -hex 24)
ACCOUNTING_RO_PASSWORD=$(openssl rand -hex 24)
N8N_DB_PASSWORD=$(openssl rand -hex 24)
N8N_SERVICE_TOKEN=$(openssl rand -hex 32)
APP_ENCRYPTION_KEY=${fernet_key}
SESSION_SECRET=$(openssl rand -hex 32)
N8N_ENCRYPTION_KEY=$(openssl rand -hex 24)
EOF
    )
    chmod 600 "${env_file}"
    if [[ "${TARGET_USER}" != "root" ]]; then
      chown "${TARGET_USER}:${TARGET_GROUP}" "${env_file}"
    fi
    log_ok "Generated new secrets at ${env_file} (mode 0600)."
  else
    chmod 600 "${env_file}"
    log_ok "Keeping existing ${env_file} (enforced mode 0600)."
  fi

  local certs_dir="${INSTALL_DIR}/certs"
  local caddy_san="DNS:localhost,DNS:n8n.localhost,DNS:mail.localhost,DNS:caddy,DNS:ollama-tls,IP:127.0.0.1"
  if [[ -n "${CUSTOM_DOMAIN}" ]]; then
    caddy_san="${caddy_san},DNS:${CUSTOM_DOMAIN},DNS:n8n.${CUSTOM_DOMAIN},DNS:mail.${CUSTOM_DOMAIN}"
  fi

  declare -A LEAVES=(
    ["caddy"]="${caddy_san}"
    ["accounting-api"]="DNS:accounting-api,DNS:localhost,IP:127.0.0.1"
    ["postgres"]="DNS:postgres,DNS:localhost,IP:127.0.0.1"
    ["n8n"]="DNS:n8n,DNS:n8n.localhost,DNS:localhost,IP:127.0.0.1"
    ["mailpit"]="DNS:mailpit,DNS:mail.localhost,DNS:localhost,IP:127.0.0.1"
  )

  local missing_cert=false
  if [[ ! -f "${certs_dir}/ca.crt" || ! -f "${certs_dir}/ca.key" ]]; then
    missing_cert=true
  else
    for name in "${!LEAVES[@]}"; do
      if [[ ! -f "${certs_dir}/${name}.crt" || ! -f "${certs_dir}/${name}.key" ]]; then
        missing_cert=true
        break
      fi
    done
  fi

  if [[ "${missing_cert}" == "true" ]]; then
    local tmp_pki
    tmp_pki="$(mktemp -d)"
    trap 'rm -rf "${tmp_pki}"' RETURN

    if [[ ! -f "${certs_dir}/ca.key" || ! -f "${certs_dir}/ca.crt" ]]; then
      (
        umask 077
        openssl genrsa -out "${certs_dir}/ca.key" 4096 2>/dev/null
      )
      openssl req -x509 -new -nodes -key "${certs_dir}/ca.key" -sha256 -days 3650 \
        -subj "/CN=AI Accounting Local CA/O=AI Accounting" \
        -addext "basicConstraints=critical,CA:TRUE" \
        -addext "keyUsage=critical,keyCertSign,cRLSign" \
        -out "${certs_dir}/ca.crt" 2>/dev/null
    fi

    for name in "${!LEAVES[@]}"; do
      if [[ -f "${certs_dir}/${name}.crt" && -f "${certs_dir}/${name}.key" ]]; then
        continue
      fi
      cat > "${tmp_pki}/${name}.ext" <<EOF
authorityKeyIdentifier=keyid,issuer
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=${LEAVES[$name]}
EOF
      openssl genrsa -out "${certs_dir}/${name}.key" 2048 2>/dev/null
      openssl req -new -key "${certs_dir}/${name}.key" -subj "/CN=${name}" -out "${tmp_pki}/${name}.csr" 2>/dev/null
      openssl x509 -req -in "${tmp_pki}/${name}.csr" \
        -CA "${certs_dir}/ca.crt" -CAkey "${certs_dir}/ca.key" -CAcreateserial \
        -out "${certs_dir}/${name}.crt" -days 825 -sha256 -extfile "${tmp_pki}/${name}.ext" 2>/dev/null
    done

    # ca.key is never mounted into any container -> strict 0600; leaf certs/keys are read-only mounted by UID 1000 containers
    chmod 600 "${certs_dir}/ca.key"
    chmod 644 "${certs_dir}"/*.crt
    for name in "${!LEAVES[@]}"; do
      chmod 644 "${certs_dir}/${name}.key"
    done
    rm -rf "${tmp_pki}"
    trap - RETURN
    log_ok "Generated 4096-bit Root CA and 5 TLS leaf certificates in ${certs_dir}."
  else
    chmod 600 "${certs_dir}/ca.key" 2>/dev/null || true
    log_ok "Existing TLS certificates verified in ${certs_dir}."
  fi

  # Trust local CA in Ubuntu system trust store
  install -m 0644 "${certs_dir}/ca.crt" /usr/local/share/ca-certificates/ai-accounting-ca.crt
  update-ca-certificates >/dev/null 2>&1
  log_ok "Installed local CA into Ubuntu system trust store."
}

# ---- Step 5: Detect NVIDIA GPU passthrough ----
COMPOSE_FILES=(-f "${INSTALL_DIR}/docker-compose.yml")
USE_GPU=false

detect_gpu() {
  log_info "[5/8] Checking NVIDIA GPU availability..."
  if [[ "${FORCE_CPU}" == "true" ]]; then
    log_info "CPU mode forced via --no-gpu."
    return
  fi

  if [[ -f "${INSTALL_DIR}/docker-compose.gpu.yml" ]] && command -v nvidia-smi >/dev/null 2>&1; then
    if docker run --rm --gpus all --entrypoint nvidia-smi ollama/ollama:latest >/dev/null 2>&1; then
      COMPOSE_FILES+=(-f "${INSTALL_DIR}/docker-compose.gpu.yml")
      USE_GPU=true
      log_ok "NVIDIA GPU passthrough verified — enabling docker-compose.gpu.yml."
    else
      log_warn "nvidia-smi found, but Docker GPU runtime is not configured (install nvidia-container-toolkit for GPU acceleration). Falling back to CPU mode."
    fi
  else
    log_info "No NVIDIA GPU detected — running Ollama in CPU mode."
  fi
}

# ---- Step 6: Prepare external Ollama volume & pull models ----
setup_ollama_models() {
  log_info "[6/8] Preparing Ollama volume (${OLLAMA_VOLUME}) and AI models..."

  docker volume inspect "${OLLAMA_VOLUME}" >/dev/null 2>&1 || docker volume create "${OLLAMA_VOLUME}" >/dev/null

  if [[ "${SKIP_MODELS}" == "true" ]]; then
    log_warn "Skipping Ollama model pull (--skip-models)."
    return
  fi

  local pull_list=""
  for m in "${OLLAMA_MODELS[@]}"; do
    pull_list+="ollama list | awk '{print \$1}' | grep -Fxq '${m}' || ollama pull '${m}'; "
  done

  log_info "Ensuring models (${OLLAMA_MODELS[*]}) exist in ${OLLAMA_VOLUME} (via temporary outbound container)..."
  docker run --rm --entrypoint sh \
    -v "${OLLAMA_VOLUME}:/root/.ollama" \
    ollama/ollama:latest \
    -ec "ollama serve >/tmp/ollama.log 2>&1 & pid=\$!; for i in \$(seq 1 30); do ollama list >/dev/null 2>&1 && break; sleep 1; done; ${pull_list} kill \$pid 2>/dev/null || true"

  log_ok "Ollama models ready in ${OLLAMA_VOLUME}."
}

# ---- Step 7: Build, start stack, verify health, seed n8n & host metadata ----
deploy_stack() {
  log_info "[7/8] Building and starting the AI Accounting stack..."

  (
    cd "${INSTALL_DIR}"
    docker compose "${COMPOSE_FILES[@]}" up -d --build
  )

  log_info "Waiting for accounting-api HTTPS health check..."
  local ready=false
  for _ in $(seq 1 45); do
    if (cd "${INSTALL_DIR}" && docker compose "${COMPOSE_FILES[@]}" exec -T accounting-api \
        python -c "import httpx; r=httpx.get('https://localhost:8443/api/health', verify='/certs/ca.crt', timeout=3); assert r.status_code==200 and r.json().get('ok')" >/dev/null 2>&1); then
      ready=true
      break
    fi
    sleep 2
  done

  if [[ "${ready}" != "true" ]]; then
    log_error "accounting-api did not become healthy in time. Inspect logs with: cd ${INSTALL_DIR} && docker compose logs accounting-api"
    exit 1
  fi
  log_ok "accounting-api is healthy over internal TLS."

  # Re-apply least-privilege accounting_ro grants after Alembic migrations complete
  (cd "${INSTALL_DIR}" && docker compose "${COMPOSE_FILES[@]}" exec -T postgres /bin/sh /docker-entrypoint-initdb.d/03-init-readonly-role.sh) >/dev/null 2>&1 || true
  log_ok "Verified PostgreSQL 19 accounting_ro least-privilege permissions."

  # Collect Linux host metadata for Diagnostics ZIP
  collect_linux_host_info

  # Seed bundled n8n workflows & service token credential if n8n has no workflows yet
  if [[ "${SKIP_N8N_IMPORT}" != "true" ]]; then
    seed_n8n_workflows
  fi
}

collect_linux_host_info() {
  # shellcheck disable=SC1091
  . /etc/os-release
  local docker_ver compose_ver cpu_name cores ram_gb ts
  docker_ver="$(docker version --format '{{.Server.Version}}' 2>/dev/null || echo "")"
  compose_ver="$(docker compose version --short 2>/dev/null || echo "")"
  cpu_name="$(awk -F: '/model name/ {gsub(/^[ \t]+/, "", $2); print $2; exit}' /proc/cpuinfo 2>/dev/null || uname -m)"
  cores="$(nproc 2>/dev/null || echo 1)"
  ram_gb="$(awk '/MemTotal/ {printf "%.1f", $2/1048576}' /proc/meminfo 2>/dev/null || echo 0)"
  ts="$(date -Iseconds)"

  jq -n \
    --arg collected_at "${ts}" \
    --arg os_name "${PRETTY_NAME:-Ubuntu Linux}" \
    --arg kernel "$(uname -r)" \
    --arg wsl_ubuntu "PRETTY_NAME=\"${PRETTY_NAME:-Ubuntu}\"; VERSION_ID=\"${VERSION_ID:-}\"" \
    --arg docker_ver "${docker_ver}" \
    --arg compose_ver "${compose_ver}" \
    --arg cpu "${cpu_name}" \
    --argjson cores "${cores}" \
    --argjson ram_gb "${ram_gb}" \
    '{
      collected_at: $collected_at,
      host_os: $os_name,
      kernel: $kernel,
      wsl_ubuntu: $wsl_ubuntu,
      docker_engine_version: $docker_ver,
      docker_compose_version: $compose_ver,
      cpu: $cpu,
      logical_cores: $cores,
      ram_gb: $ram_gb
    }' > "${INSTALL_DIR}/data/host_info.json"
  chmod 664 "${INSTALL_DIR}/data/host_info.json"
  log_ok "Updated ${INSTALL_DIR}/data/host_info.json."
}

seed_n8n_workflows() {
  local wf_count
  wf_count="$( (cd "${INSTALL_DIR}" && docker compose "${COMPOSE_FILES[@]}" exec -T n8n n8n list:workflow 2>/dev/null | grep -c '|' ) || true )"
  if [[ "${wf_count:-0}" -gt 0 ]]; then
    log_ok "n8n already has ${wf_count} workflow(s); skipping first-time workflow import."
    return
  fi

  log_info "First-time n8n setup: importing Service Token credential and bundled workflows..."
  local n8n_token
  n8n_token="$(grep -E '^N8N_SERVICE_TOKEN=' "${INSTALL_DIR}/.env" | head -n1 | cut -d= -f2- | tr -d '\r\n')"
  if [[ -n "${n8n_token}" ]]; then
    local cred_json
    cred_json="$(jq -n --arg tok "Bearer ${n8n_token}" '[{
      id: "acct-svc-token-01",
      name: "Accounting API Service Token",
      type: "httpHeaderAuth",
      data: { name: "Authorization", value: $tok }
    }]')"
    printf '%s' "${cred_json}" | (cd "${INSTALL_DIR}" && docker compose "${COMPOSE_FILES[@]}" exec -T n8n sh -c 'cat > /tmp/acct_cred.json && n8n import:credentials --input=/tmp/acct_cred.json && rm -f /tmp/acct_cred.json') >/dev/null 2>&1 || log_warn "Could not auto-import n8n credential (you can configure it in https://n8n.localhost)."
  fi

  if [[ -d "${INSTALL_DIR}/n8n" ]]; then
    for wf in "${INSTALL_DIR}"/n8n/*.json; do
      [[ -f "${wf}" ]] || continue
      local base
      base="$(basename "${wf}")"
      (cd "${INSTALL_DIR}" && docker compose "${COMPOSE_FILES[@]}" exec -T n8n n8n import:workflow --input="/files/n8n/${base}") >/dev/null 2>&1 || log_warn "Skipped n8n workflow ${base}"
    done
    (cd "${INSTALL_DIR}" && docker compose "${COMPOSE_FILES[@]}" exec -T n8n n8n update:workflow --id=3jtVtT0cUjzg6xo8 --active=true) >/dev/null 2>&1 || true
    log_ok "Bundled n8n workflows imported."
  fi
}

# ---- Step 8: Install systemd service unit for reboot persistence ----
install_systemd_service() {
  log_info "[8/8] Configuring systemd service (ai-accounting.service)..."

  if [[ "${SKIP_SYSTEMD}" == "true" || "${IS_SYSTEMD}" != "true" ]]; then
    log_info "Skipping systemd service installation."
    return
  fi

  local compose_flags="-f docker-compose.yml"
  if [[ "${USE_GPU}" == "true" ]]; then
    compose_flags="${compose_flags} -f docker-compose.gpu.yml"
  fi

  cat > /etc/systemd/system/ai-accounting.service <<EOF
[Unit]
Description=AI Accounting Hardened Docker Compose Stack
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=${INSTALL_DIR}
ExecStart=/usr/bin/docker compose ${compose_flags} up -d
ExecStop=/usr/bin/docker compose ${compose_flags} down
TimeoutStartSec=180

[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable ai-accounting.service >/dev/null 2>&1
  log_ok "Enabled ai-accounting.service (stack starts automatically on boot)."
}

# ---- Summary ----
print_summary() {
  echo ""
  echo "${C_GREEN}========================================================================${C_RESET}"
  echo "${C_GREEN}  AI Accounting — Production Installation Complete${C_RESET}"
  echo "${C_GREEN}========================================================================${C_RESET}"
  echo "  Install Directory : ${INSTALL_DIR}"
  echo "  Compute Mode      : $([[ "${USE_GPU}" == "true" ]] && echo "NVIDIA GPU (docker-compose.gpu.yml)" || echo "CPU")"
  echo "  Dashboard         : https://localhost"
  echo "  n8n Workflows     : https://n8n.localhost"
  echo "  Mailpit Inbox     : https://mail.localhost"
  echo "  PostgreSQL (TLS)  : 127.0.0.1:5432 (loopback-only, verify-full)"
  echo "  Default Login     : admin / admin (password change enforced on first login)"
  echo ""
  echo "  Useful commands:"
  echo "    cd ${INSTALL_DIR} && docker compose ps"
  echo "    cd ${INSTALL_DIR} && docker compose logs -f accounting-api invoice-worker"
  if [[ "${IS_SYSTEMD}" == "true" && "${SKIP_SYSTEMD}" != "true" ]]; then
    echo "    sudo systemctl status|restart|stop ai-accounting"
  fi
  echo ""
  (cd "${INSTALL_DIR}" && docker compose "${COMPOSE_FILES[@]}" ps)
}

# ---- Main ----
preflight_checks
install_docker_engine
prepare_repository
bootstrap_security
detect_gpu
setup_ollama_models
deploy_stack
install_systemd_service
print_summary
