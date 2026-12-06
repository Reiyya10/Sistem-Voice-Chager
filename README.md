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

### 1. Netlify (tampilan, akun, pembayaran)

Situs di-build otomatis dari GitHub (`netlify.toml`: `npm run build`, publish `dist`, Node 22,
function di `netlify/functions/`). Di **Site configuration > Environment variables** isi:

| Variabel | Isi |
|---|---|
| `MIDTRANS_SERVER_KEY` | `SB-Mid-server-...` dari dashboard Midtrans **Sandbox** (Settings > Access Keys). Tandai *secret*. |
| `MIDTRANS_SIGNATURE_SECRET_KEY` | Signature Secret Key di tab **Payment** pada Access Keys; digunakan untuk memvalidasi notifikasi. Tandai *secret*. |
| `RVC_REGISTER_SECRET` | Kunci acak ≥16 karakter, **sama** dengan di `Server/.env`. Tandai *secret*. |

Jangan isi `VITE_API_URL` maupun `VITE_RVC_URL`. Setelah mengubah variabel:
**Deploys > Trigger deploy > Clear cache and deploy site**. Cek `https://URL-NETLIFY/api/health`.

Dashboard Midtrans Sandbox (Settings > Configuration):

- **Payment Notification URL**: `https://URL-NETLIFY/api/payments/midtrans/notification`
- **Finish Redirect URL**: `https://URL-NETLIFY/#/langganan`
- Aktifkan **QRIS**, **GoPay**, dan **Bank Transfer** di Settings > Payment Methods (Sandbox).

**QRIS dan GoPay** dibuat lewat Midtrans Core API; kode QR tampil langsung di aplikasi dan
status dicek otomatis tiap 3 detik. QR dapat diunduh, lalu untuk menguji Sandbox klik
**Salin URL QR**, buka [simulator Midtrans](https://simulator.sandbox.midtrans.com/v2/qris/index),
tempel URL, lalu klik *Pay*. GoPay juga dapat dilanjutkan lewat tautan aplikasinya.
**Virtual Account** memakai halaman Snap Midtrans. Premium aktif setelah Midtrans mengonfirmasi
pembayaran; Sandbox tidak menarik uang sungguhan.

### 2. Server RVC (laptop Windows + Cloudflare Tunnel)

RVC butuh Python, PyTorch, GPU dan model ±4 GB, jadi tidak bisa berjalan di Netlify. Server
dijalankan di laptop lalu dibuka ke internet; web Netlify otomatis memakai alamatnya.

1. Sekali saja: `Server\setup.bat` dan `winget install Cloudflare.cloudflared`.
2. Salin `Server/.env.example` ke `Server/.env`, isi `RVC_REGISTER_SECRET` (sama dengan Netlify).
3. Setiap kali ingin RVC online: jalankan **`Server\start-public.bat`**. Skrip menyalakan
   `run.bat`, membuka Cloudflare Tunnel, lalu mendaftarkan URL `https://....trycloudflare.com`
   ke Netlify (`/api/rvc/url`). Tidak perlu deploy ulang walau URL tunnel berubah.
4. Biarkan kedua jendela terbuka. RVC hanya tersedia selama laptop dan tunnel menyala.

Server RVC tidak menyimpan akun: login dan status Premium diperiksa ke Netlify melalui
`SUARAKU_AUTH_URL`. Catatan: quick tunnel Cloudflare memutus request HTTP yang lebih dari
100 detik, jadi untuk konversi file panjang gunakan audio yang lebih pendek atau GPU.

**Alternatif server Linux (Docker):**

    docker build -f Server/Dockerfile -t suaraku-api .
    docker run -d --name suaraku-api --restart unless-stopped -p 127.0.0.1:8000:8000       --env-file Server/.env -v /path/model-data:/model-data:ro suaraku-api

Pasang reverse proxy HTTPS (meneruskan WebSocket `/live`), lalu daftarkan alamatnya sekali:

    curl -X POST https://URL-NETLIFY/api/rvc/url -H "Authorization: Bearer RVC_REGISTER_SECRET"       -H "Content-Type: application/json" -d "{\"url\":\"https://URL-SERVER-RVC\"}"

### Development lokal

`npm run dev` memproksikan `/api` (akun & pembayaran) ke situs Netlify yang sudah ter-deploy
(ubah dengan `DEV_ACCOUNT_API` di `.env`) dan `/rvc` ke server Python di port 8000. Jadi akun
yang sama berlaku di dev, situs live, dan server RVC. Jalankan `Serverun.bat` untuk RVC lokal.

File bobot model dan database sengaja tidak disertakan di Git. Salin hanya model yang
memang kamu miliki atau sudah mendapat izin, beserta metadata izinnya.
