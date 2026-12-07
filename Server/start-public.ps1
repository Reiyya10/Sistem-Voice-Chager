# Menyalakan server RVC, membukanya ke internet lewat Cloudflare Tunnel,
# lalu mendaftarkan URL tunnel ke situs Netlify agar web langsung memakainya.
# Jalankan lewat start-public.bat. Tutup jendela ini untuk mematikan tunnel.
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Set-Location $PSScriptRoot

function Stop-WithMessage($message) {
    Write-Host ""
    Write-Host "GAGAL: $message" -ForegroundColor Red
    Read-Host "Tekan Enter untuk menutup"
    exit 1
}

# 1. Baca Server\.env
if (-not (Test-Path '.env')) { Stop-WithMessage "Server\.env belum ada. Salin dari .env.example lalu isi." }
foreach ($line in Get-Content '.env') {
    if ($line -match '^\s*#' -or $line -notmatch '=') { continue }
    $name, $value = $line -split '=', 2
    [Environment]::SetEnvironmentVariable($name.Trim(), $value.Trim(), 'Process')
}
$site = "$env:SUARAKU_SITE_URL".TrimEnd('/')
$secret = "$env:RVC_REGISTER_SECRET"
if (-not $env:SUARAKU_AUTH_URL) { Stop-WithMessage "SUARAKU_AUTH_URL di Server\.env masih kosong." }
if (-not $site) { Stop-WithMessage "SUARAKU_SITE_URL di Server\.env masih kosong." }
if ($secret.Length -lt 16 -or $secret -like 'GANTI*') { Stop-WithMessage "RVC_REGISTER_SECRET di Server\.env belum diisi (minimal 16 karakter)." }

# 2. Cari cloudflared
$cloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (-not $cloudflared) {
    foreach ($candidate in @("${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe", "$env:ProgramFiles\cloudflared\cloudflared.exe", "$PSScriptRoot\cloudflared.exe")) {
        if (Test-Path $candidate) { $cloudflared = $candidate; break }
    }
}
if (-not $cloudflared) { Stop-WithMessage "cloudflared belum terpasang. Jalankan: winget install Cloudflare.cloudflared  lalu buka ulang terminal." }

# 3. Nyalakan server RVC bila belum aktif
function Test-Health($url) {
    try { return (Invoke-RestMethod -Uri "$url/health" -TimeoutSec 5).status -eq 'ok' } catch { return $false }
}
if (-not (Test-Health 'http://127.0.0.1:8000')) {
    Write-Host "Menyalakan server RVC (jendela baru)..."
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', 'run.bat' -WorkingDirectory $PSScriptRoot
    $deadline = (Get-Date).AddMinutes(3)
    while (-not (Test-Health 'http://127.0.0.1:8000')) {
        if ((Get-Date) -gt $deadline) { Stop-WithMessage "Server RVC tidak merespons di http://127.0.0.1:8000/health. Lihat jendela run.bat." }
        Start-Sleep -Seconds 2
    }
}
Write-Host "Server RVC aktif di http://127.0.0.1:8000" -ForegroundColor Green

# 4. Buka Cloudflare quick tunnel
$log = Join-Path $env:TEMP "suaraku-cloudflared.log"
Remove-Item $log -ErrorAction SilentlyContinue
Write-Host "Membuka Cloudflare Tunnel..."
$tunnel = Start-Process -FilePath $cloudflared -ArgumentList 'tunnel', '--no-autoupdate', '--url', 'http://127.0.0.1:8000', '--logfile', $log -PassThru -WindowStyle Hidden
$publicUrl = $null
$deadline = (Get-Date).AddSeconds(60)
while (-not $publicUrl) {
    if ($tunnel.HasExited) { Stop-WithMessage "cloudflared berhenti. Lihat log: $log" }
    if ((Get-Date) -gt $deadline) { $tunnel.Kill(); Stop-WithMessage "URL tunnel tidak muncul. Lihat log: $log" }
    if (Test-Path $log) {
        $match = Select-String -Path $log -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' | Select-Object -First 1
        if ($match) { $publicUrl = $match.Matches[0].Value }
    }
    Start-Sleep -Seconds 1
}
Write-Host "URL tunnel: $publicUrl"

# Tunggu DNS tunnel siap
$deadline = (Get-Date).AddSeconds(60)
while (-not (Test-Health $publicUrl)) {
    if ((Get-Date) -gt $deadline) {
        if (-not $tunnel.HasExited) { $tunnel.Kill() }
        Stop-WithMessage "URL tunnel tidak merespons di $publicUrl/health. Server RVC belum dapat diakses dari internet."
    }
    Start-Sleep -Seconds 3
}

# 5. Daftarkan URL ke Netlify
try {
    $body = @{ url = $publicUrl } | ConvertTo-Json
    Invoke-RestMethod -Method Post -Uri "$site/api/rvc/url" -Headers @{ Authorization = "Bearer $secret" } -ContentType 'application/json' -Body $body | Out-Null
} catch {
    $tunnel.Kill()
    Stop-WithMessage "Gagal mendaftarkan URL ke $site ($($_.Exception.Message)). Pastikan RVC_REGISTER_SECRET di Netlify sama dengan Server\.env dan situs sudah di-deploy ulang."
}

Write-Host ""
Write-Host "=============================================================" -ForegroundColor Green
Write-Host " RVC ONLINE untuk $site" -ForegroundColor Green
Write-Host " Server publik: $publicUrl" -ForegroundColor Green
Write-Host " Biarkan jendela ini dan jendela run.bat tetap terbuka." -ForegroundColor Green
Write-Host "=============================================================" -ForegroundColor Green
Write-Host "Tekan Ctrl+C atau tutup jendela untuk mematikan tunnel."
try { Wait-Process -Id $tunnel.Id } finally { if (-not $tunnel.HasExited) { $tunnel.Kill() } }
