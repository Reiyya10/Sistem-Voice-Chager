# SuaraKu - AI Voice Changer (Vue 3 + Tailwind CSS)

Project tugas IPPL. Vue 3 (Composition API), Vue Router (hash mode, 8 route), Tailwind CSS v4, Font Awesome.
Pembayaran memakai Midtrans Sandbox (mode uji), bukan transaksi produksi.
Efek suara browser tersedia gratis. Model RVC memerlukan akun Premium aktif selama
1 bulan atau 1 tahun. Kredit dan watermark tidak digunakan.

## Menjalankan
    npm install
    npm run dev        # buka http://localhost:5173
    npm run build      # hasil di folder dist/

Pilih model AI (RVC) melalui tab **Model AI (RVC)** pada halaman Karakter.
Perekaman tidak berhenti otomatis. Tab **Live** memakai efek browser seperti biasa,
atau mengirim audio ke model RVC per potongan 6 detik bila model RVC dipilih.
RVC Live membutuhkan server yang sudah dimulai ulang dan dapat tertinggal bila inferensi
lebih lambat daripada audio yang masuk.

## Route
/  /voice-changer  /karakter  /rekaman  /tentang  /masuk  /langganan  /akun (perlu login)

## Struktur
src/components : AppHeader, AppFooter, HeroSection, CharacterCard, CharacterModal, VoiceRecorder,
                 AudioPlayer, EffectSlider, PricingCard, ConfirmDialog, ToastNotification
src/views      : 8 halaman
src/store.js   : state (plan, credits, karakter terpilih)

## Upload ke GitHub
    git init && git add . && git commit -m "Initial commit: SuaraKu"
    git branch -M main
    git remote add origin https://github.com/USERNAME/suaraku.git
    git push -u origin main

## Deploy ke Netlify dan server backend

Aplikasi dibagi menjadi dua bagian:

| Bagian | Berjalan di | Isi |
|---|---|---|
| Tampilan + akun + pembayaran | Netlify | `dist/` dan Netlify Function `netlify/functions/api.mjs` (`/api/*`), data di Netlify Blobs |
| Konversi RVC + Live RVC | Server Python terpisah (`Server/`) | FastAPI + model RVC + GPU, diakses lewat HTTPS publik |

RVC tidak bisa dijalankan di Netlify karena membutuhkan Python, PyTorch, GPU, model sekitar 4 GB,
dan WebSocket. Server RVC tidak menyimpan akun; ia menanyakan status Premium ke Netlify
melalui `SUARAKU_AUTH_URL`.

### 1. Netlify

`netlify.toml` sudah mengatur build `npm run build`, publish `dist`, dan Node.js 22.
Function di `netlify/functions/` ikut ter-deploy otomatis. Di **Site configuration >
Environment variables** isi:

    MIDTRANS_SERVER_KEY=SB-Mid-server-...     (tandai "Contains secret values")
    VITE_RVC_URL=https://URL-SERVER-RVC        (tanpa / di akhir)

Jangan isi `VITE_API_URL` agar akun dan pembayaran memakai `/api` milik Netlify.
`SUARAKU_FRONTEND_URL` opsional; bila kosong dipakai alamat situs Netlify. Setelah mengubah
variabel, jalankan **Deploys > Trigger deploy > Clear cache and deploy site**.
Cek `https://URL-NETLIFY/api/health`, yang harus merespons `"status":"ok"`.

Di dashboard Midtrans Sandbox atur:

- **Payment Notification URL**: `https://URL-NETLIFY/api/payments/midtrans/notification`
- **Finish Redirect URL**: `https://URL-NETLIFY/#/langganan`

Akun dan transaksi tersimpan di Netlify Blobs (store `suaraku`). Akun dari `Server/suaraku.db`
lama tidak dipindahkan otomatis, jadi pengguna perlu mendaftar ulang.

### 2. Server RVC

Isi `Server/.env` (lihat `Server/.env.example`):

    SUARAKU_AUTH_URL=https://URL-NETLIFY/api
    SUARAKU_ALLOWED_ORIGINS=https://URL-NETLIFY

**Di laptop (Windows):** jalankan `Serverun.bat` (otomatis membaca `Server\.env`), lalu buka
ke internet dengan Cloudflare Tunnel:

    winget install Cloudflare.cloudflared
    cloudflared tunnel --url http://localhost:8000

Masukkan alamat `https://....trycloudflare.com` yang muncul ke `VITE_RVC_URL` di Netlify lalu
deploy ulang. Alamat ini berubah setiap kali tunnel dijalankan ulang; gunakan named tunnel
dengan domain sendiri agar alamatnya tetap. RVC hanya tersedia selama laptop dan tunnel menyala.

**Di server Linux (Docker):**

    docker build -f Server/Dockerfile -t suaraku-api .
    docker run -d --name suaraku-api --restart unless-stopped -p 127.0.0.1:8000:8000       --env-file Server/.env       -v /path/di/server/model-data:/model-data:ro       suaraku-api

Pasang reverse proxy HTTPS yang meneruskan WebSocket `/live`. URL `https://URL-SERVER-RVC/health`
harus merespons sebelum fitur RVC dipakai.

### Development lokal

`npm run dev` memproksikan `/api` ke server Python di port 8000, yang masih memiliki endpoint
akun dan pembayaran berbasis SQLite. Untuk development, kosongkan `SUARAKU_AUTH_URL` di
`Server/.env` agar login lokal dan pengecekan Premium memakai database yang sama.

File bobot model dan database sengaja tidak disertakan di Git. Salin hanya model yang
memang kamu miliki atau sudah mendapat izin, beserta metadata izinnya, ke penyimpanan
server. Transaksi Midtrans tetap di Sandbox dan tidak menarik pembayaran nyata.
