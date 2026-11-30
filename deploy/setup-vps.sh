#!/usr/bin/env bash
# Menyiapkan VPS Ubuntu/Debian untuk backend SuaraKu: Docker, firewall, folder model, dan file env.
# Pemakaian (dari root repo, sebagai root atau via sudo):
#   sudo bash deploy/setup-vps.sh            # CPU saja
#   sudo bash deploy/setup-vps.sh --gpu      # sekaligus pasang NVIDIA Container Toolkit
set -euo pipefail

WITH_GPU=0
[[ "${1:-}" == "--gpu" ]] && WITH_GPU=1
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MODEL_DIR="${SUARAKU_MODEL_DIR:-/opt/suaraku/model-data}"

if [[ $EUID -ne 0 ]]; then
  echo "Jalankan dengan sudo." >&2
  exit 1
fi

echo "==> Memasang Docker Engine + Compose plugin"
if ! command -v docker >/dev/null 2>&1; then
  apt-get update
  apt-get install -y ca-certificates curl
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker
docker compose version

if [[ $WITH_GPU -eq 1 ]]; then
  echo "==> Memasang NVIDIA Container Toolkit (driver NVIDIA harus sudah terpasang)"
  if ! command -v nvidia-smi >/dev/null 2>&1; then
    echo "nvidia-smi tidak ditemukan. Pasang driver NVIDIA dulu (mis. 'ubuntu-drivers install'), reboot, lalu ulangi." >&2
    exit 1
  fi
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt-get update
  apt-get install -y nvidia-container-toolkit
  nvidia-ctk runtime configure --runtime=docker
  systemctl restart docker
fi

echo "==> Membuka firewall untuk SSH, HTTP, dan HTTPS (port 8000 tidak dibuka ke publik)"
if command -v ufw >/dev/null 2>&1; then
  ufw allow OpenSSH
  ufw allow 80/tcp
  ufw allow 443/tcp
  ufw allow 443/udp
  ufw --force enable
fi

echo "==> Menyiapkan folder model persisten di $MODEL_DIR"
mkdir -p "$MODEL_DIR/Models"
[[ -f "$MODEL_DIR/folder_info.json" ]] || echo '{}' > "$MODEL_DIR/folder_info.json"

for pair in "Server/.env.example:Server/.env" "deploy/.env.example:deploy/.env"; do
  src="$REPO_DIR/${pair%%:*}"; dst="$REPO_DIR/${pair##*:}"
  if [[ ! -f "$dst" ]]; then
    cp "$src" "$dst"
    chmod 600 "$dst"
    echo "    Dibuat $dst — isi nilainya sebelum menjalankan container."
  fi
done

cat <<MSG

Selesai. Langkah berikutnya:
  1. Arahkan record DNS A domain backend ke IP VPS ini.
  2. Edit deploy/.env (SUARAKU_API_DOMAIN, SUARAKU_MODEL_DIR) dan Server/.env (MIDTRANS_SERVER_KEY, origin frontend).
  3. Salin model yang sudah mendapat izin ke $MODEL_DIR (folder_info.json + Models/<grup>/...).
  4. cd deploy && docker compose up -d --build
     (GPU: docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build)
  5. curl https://DOMAIN-BACKEND/health  -> harus berisi "status": "ok"
MSG
