import fs from 'node:fs'
import path from 'node:path'
import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

const certDir = path.resolve('certs')
const keyPath = path.join(certDir, 'localhost-key.pem')
const certPath = path.join(certDir, 'localhost.pem')
const https = fs.existsSync(keyPath) && fs.existsSync(certPath)
  ? { key: fs.readFileSync(keyPath), cert: fs.readFileSync(certPath) }
  : undefined

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  // Akun & pembayaran saat dev memakai Netlify Function yang sudah ter-deploy,
  // sehingga akun yang sama berlaku untuk dev, situs live, dan server RVC.
  const accountApi = (env.DEV_ACCOUNT_API || 'https://voice-changer-1227eb.netlify.app').replace(/\/+$/, '')
  return {
    base: './',
    plugins: [vue(), tailwindcss()],
    server: {
      host: '0.0.0.0',
      https,
      proxy: {
        '/api': { target: accountApi, changeOrigin: true, secure: true },
        '/rvc': {
          target: 'http://127.0.0.1:8000',
          changeOrigin: true,
          rewrite: (requestPath) => requestPath.replace(/^\/rvc/, ''),
          ws: true,
        },
      },
    },
  }
})
