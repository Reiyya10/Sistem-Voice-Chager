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

Frontend adalah static site dan dapat di-deploy ke Netlify. File `netlify.toml` sudah
mengatur **Build command** `npm run build`, **Publish directory** `dist`, dan Node.js 22.
Hubungkan repo Git di Netlify (**Add new site > Import an existing project**) dan biarkan
**Base directory** kosong karena `package.json` berada di root repo. Tambahkan environment
variables berikut di **Site configuration > Environment variables**:

    VITE_API_URL=https://URL-BACKEND
    VITE_RVC_URL=https://URL-BACKEND

Keduanya harus menunjuk ke backend HTTPS publik tanpa trailing slash. `VITE_API_URL`
dipakai untuk akun dan pembayaran; `VITE_RVC_URL` untuk model, konversi, dan WebSocket
Live. Nilai `VITE_*` masuk ke bundle frontend dan dapat dilihat publik, jadi jangan
taruh password, token rahasia, atau Midtrans Server Key di sana. Vite proxy pada
`vite.config.js` hanya aktif saat development. Deploy ulang setelah mengubah environment
variables. Router menggunakan URL hash (`/#/...`), jadi tidak perlu aturan rewrite SPA.

Panduan lengkap VPS (Docker Compose + HTTPS otomatis dengan Caddy, opsi GPU) ada di
`deploy/README.md`.

Backend FastAPI/RVC harus berjalan terpisah di server Linux yang mendukung Docker,
WebSocket, dan penyimpanan persisten. Netlify/Vercel hanya menayangkan frontend dan tidak
menjalankan backend RVC ini. Dari root repo, buat image backend dengan:

    docker build -f Server/Dockerfile -t suaraku-api .

Jalankan container dengan volume persisten untuk database `/data` dan mount folder model
yang berisi `folder_info.json` serta `Models/` ke `/model-data`. Atur variabel backend
berdasarkan `Server/.env.example`: `MIDTRANS_SERVER_KEY` (Sandbox), `SUARAKU_FRONTEND_URL`,
`SUARAKU_ALLOWED_ORIGINS`, `SUARAKU_DB`, dan `SUARAKU_MODEL_ROOT`. Simpan Server Key hanya
di pengaturan environment/secret milik host, jangan di Git atau variabel `VITE_*`.

Contoh pada server Linux: salin file contoh menjadi `Server/.env`, isi variabelnya di
server, lalu jalankan container berikut. Ganti path model dengan direktori berisi
metadata dan model yang telah mendapat izin:

    docker run -d --name suaraku-api --restart unless-stopped -p 127.0.0.1:8000:8000 \
      --env-file Server/.env \
      -v suaraku-data:/data \
      -v /path/di/server/model-data:/model-data:ro \
      suaraku-api

Pasang reverse proxy HTTPS di depan backend; pastikan proxy tersebut meneruskan WebSocket
untuk `/live`. Server harus dapat diakses publik agar Netlify dan notifikasi Midtrans dapat
menghubunginya.

Di dashboard Midtrans Sandbox, atur **Payment Notification URL** ke
`https://URL-BACKEND/payments/midtrans/notification`. Premium baru diaktifkan setelah
backend memverifikasi signature dan status transaksi ke Midtrans. Atur juga **Finish
Redirect URL** ke `https://URL-FRONTEND/#/langganan` agar aplikasi dapat memeriksa status
setelah pengguna kembali dari pembayaran. URL `https://URL-BACKEND/health` harus merespons
sebelum frontend dipakai.

File bobot model dan database sengaja tidak disertakan di Git. Salin hanya model yang
memang kamu miliki atau sudah mendapat izin, beserta metadata izinnya, ke penyimpanan
server. Konversi RVC penuh memerlukan resource besar; CPU dapat berjalan lebih lambat,
sedangkan Live RVC sebaiknya memakai server dengan GPU yang kompatibel. Transaksi
Midtrans tetap di Sandbox dan tidak menarik pembayaran nyata.
