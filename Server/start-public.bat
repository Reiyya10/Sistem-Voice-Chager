@echo off
rem Nyalakan server RVC + Cloudflare Tunnel dan daftarkan URL-nya ke Netlify.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-public.ps1"
