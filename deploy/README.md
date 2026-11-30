# Deploy backend SuaraKu ke VPS Linux

Frontend berjalan di Netlify; backend FastAPI/RVC berjalan di VPS terpisah memakai Docker.
Caddy di depan backend membuat sertifikat HTTPS otomatis dan meneruskan WebSocket `/live`.

## Kebutuhan VPS
- Ubuntu 22.04/24.04 atau Debian 12, minimal 2 vCPU, RAM 4 GB (8 GB+ disarankan), disk 30 GB+.
- GPU NVIDIA (CUDA) disarankan untuk konversi RVC yang cepat dan wajib untuk Live yang lancar.
- Domain/subdomain dengan record A ke IP VPS. Tanpa domain sendiri, pakai sslip.io,
  misalnya `api.203-0-113-10.sslip.io` untuk IP `203.0.113.10`.
- Port 80 dan 443 terbuka (dibutuhkan Let's Encrypt).

## Langkah
1. Clone repo di VPS lalu jalankan skrip setup dari root repo:

       git clone https://github.com/Reiyya10/Sistem-Voice-Chager.git /opt/suaraku/app
       cd /opt/suaraku/app
       sudo bash deploy/setup-vps.sh          # tambahkan --gpu jika VPS punya GPU NVIDIA

2. Isi `deploy/.env` (`SUARAKU_API_DOMAIN`, `SUARAKU_MODEL_DIR`) dan `Server/.env`
   (`MIDTRANS_SERVER_KEY` Sandbox, `SUARAKU_FRONTEND_URL`, `SUARAKU_ALLOWED_ORIGINS`).
   `SUARAKU_ALLOWED_ORIGINS` berisi origin tanpa path, tanpa `/#/`, dan tanpa trailing slash,
   dipisah koma. Untuk uji preview saat ini dan produksi:

       SUARAKU_ALLOWED_ORIGINS=https://morpvoice.netlify.app,https://6b0cecd51fd028bad57e8e3d--morpvoice.netlify.app

   URL Deploy Preview berubah setiap deploy, jadi untuk pemakaian stabil cukup pakai
   `https://morpvoice.netlify.app`.

3. Salin model yang **dimiliki atau sudah mendapat izin pemiliknya** ke `SUARAKU_MODEL_DIR`
   (default `/opt/suaraku/model-data`) dengan struktur `folder_info.json` + `Models/<grup>/model_info.json`
   + file `.pth`/`.index`. Setiap model wajib punya `owner` dan `consent_verified: true`
   (lihat `Server/README.md`). Contoh dari komputer lokal:

       rsync -avz ./model-data/ user@IP-VPS:/opt/suaraku/model-data/

4. Jalankan container:

       cd deploy
       docker compose up -d --build
       # GPU: docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build

   Database SQLite tersimpan di volume Docker `suaraku-data` (`/data/suaraku.db`) dan tetap ada
   saat container dibuat ulang. Sertifikat HTTPS tersimpan di volume `caddy-data`.

5. Cek backend:

       curl https://DOMAIN-BACKEND/health

   Respons harus berisi `"status": "ok"`. Pastikan juga `rvc_installed: true`, `models` > 0,
   dan (bila memakai GPU) `gpu_available: true`.

## Menghubungkan frontend Netlify
Set `VITE_API_URL` dan `VITE_RVC_URL` ke `https://DOMAIN-BACKEND` (tanpa trailing slash) di
environment variables Netlify, lalu deploy ulang frontend. Di Midtrans Sandbox, atur Payment
Notification URL ke `https://DOMAIN-BACKEND/payments/midtrans/notification`.

## Perawatan
- Log: `docker compose logs -f api`
- Update kode: `git pull && docker compose up -d --build`
- Setelah mengubah model atau `Server/.env`: `docker compose restart api` (env: `up -d` ulang)
- Backup database: `docker compose cp api:/data/suaraku.db ./suaraku-backup.db`
