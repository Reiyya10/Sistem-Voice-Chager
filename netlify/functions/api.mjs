// Backend akun dan pembayaran SuaraKu untuk Netlify Functions.
// Padanan endpoint /auth/* dan /payments/midtrans/* dari Server/main.py,
// dengan data disimpan di Netlify Blobs (bukan SQLite).
// Konversi RVC tetap berjalan di server Python terpisah (lihat README).
import { createHash, pbkdf2Sync, randomBytes, randomUUID, timingSafeEqual } from 'node:crypto'
import { getStore } from '@netlify/blobs'

const PLANS = { 1: { amount: 49000, days: 30 }, 12: { amount: 499000, days: 365 } }
const DAY_MS = 24 * 60 * 60 * 1000

class HttpError extends Error {
  constructor(status, detail) { super(detail); this.status = status; this.detail = detail }
}

const json = (status, data) => new Response(JSON.stringify(data), {
  status,
  headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
})

const env = (name) => (globalThis.Netlify?.env.get(name) ?? process.env[name] ?? '').trim()
const db = () => getStore({ name: 'suaraku', consistency: 'strong' })
const sha256 = (text) => createHash('sha256').update(text).digest('hex')
const userKey = (email) => `users/${sha256(email)}`
const sessionKey = (token) => `sessions/${sha256(token)}`
const paymentKey = (orderId) => `payments/${sha256(orderId)}`

// Format hash sama dengan versi Python: "<salt>$<pbkdf2-sha256 hex>"
function hashPassword(password, salt = randomBytes(16).toString('hex')) {
  return `${salt}$${pbkdf2Sync(password, salt, 120000, 32, 'sha256').toString('hex')}`
}

function verifyPassword(password, stored) {
  const [salt, expected] = String(stored || '').split('$')
  if (!salt || !expected) return false
  const actual = Buffer.from(hashPassword(password, salt).split('$')[1], 'hex')
  const wanted = Buffer.from(expected, 'hex')
  return actual.length === wanted.length && timingSafeEqual(actual, wanted)
}

function isPremium(user) {
  const until = Date.parse(user.premium_until || '')
  return Number.isFinite(until) && until > Date.now()
}

function accountPayload(user) {
  const premium = isPremium(user)
  return {
    id: user.id,
    name: user.name,
    email: user.email,
    premium,
    premium_until: premium ? user.premium_until : null,
  }
}

async function createSession(email) {
  const token = randomBytes(32).toString('base64url')
  await db().setJSON(sessionKey(token), { email, created_at: new Date().toISOString() })
  return token
}

function bearerToken(req) {
  const header = req.headers.get('authorization') || ''
  return header.startsWith('Bearer ') ? header.slice(7).trim() : ''
}

async function currentUser(req) {
  const token = bearerToken(req)
  if (!token) throw new HttpError(401, 'Silakan masuk untuk melanjutkan.')
  const session = await db().get(sessionKey(token), { type: 'json' })
  const user = session && await db().get(userKey(session.email), { type: 'json' })
  if (!user) throw new HttpError(401, 'Sesi tidak valid atau sudah berakhir.')
  return user
}

async function readForm(req) {
  try { return await req.formData() } catch { throw new HttpError(400, 'Data formulir tidak valid.') }
}

const field = (form, name) => String(form.get(name) ?? '')

// ---------- Auth ----------

async function register(req) {
  const form = await readForm(req)
  const name = field(form, 'name').trim()
  const email = field(form, 'email').trim().toLowerCase()
  const password = field(form, 'password')
  if (name.length < 2) throw new HttpError(400, 'Nama minimal 2 karakter.')
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) throw new HttpError(400, 'Format email tidak valid.')
  if (password.length < 8) throw new HttpError(400, 'Password minimal 8 karakter.')

  const now = new Date()
  const user = {
    id: randomUUID(),
    name,
    email,
    password_hash: hashPassword(password),
    premium_until: null,
    created_at: now.toISOString(),
    applied_orders: [],
  }
  const { modified } = await db().setJSON(userKey(email), user, { onlyIfNew: true })
  if (!modified) throw new HttpError(409, 'Email sudah terdaftar.')
  return json(200, { token: await createSession(email), user: accountPayload(user) })
}

async function login(req) {
  const form = await readForm(req)
  const email = field(form, 'email').trim().toLowerCase()
  const user = email && await db().get(userKey(email), { type: 'json' })
  if (!user || !verifyPassword(field(form, 'password'), user.password_hash)) {
    throw new HttpError(401, 'Email atau password salah.')
  }
  return json(200, { token: await createSession(email), user: accountPayload(user) })
}

async function logout(req) {
  const token = bearerToken(req)
  if (token) await db().delete(sessionKey(token))
  return json(200, { status: 'logged_out' })
}

// ---------- Midtrans Sandbox ----------

function midtransServerKey() {
  const key = env('MIDTRANS_SERVER_KEY')
  if (!key) throw new HttpError(503, 'Midtrans Sandbox belum dikonfigurasi di server.')
  if (!key.startsWith('SB-Mid-server-')) {
    throw new HttpError(503, 'MIDTRANS_SERVER_KEY harus menggunakan Server Key Sandbox.')
  }
  return key
}

async function midtransRequest(method, path, payload) {
  const auth = Buffer.from(`${midtransServerKey()}:`).toString('base64')
  const base = path.startsWith('/snap/') ? 'https://app.sandbox.midtrans.com' : 'https://api.sandbox.midtrans.com'
  let response
  try {
    response = await fetch(base + path, {
      method,
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', Authorization: `Basic ${auth}` },
      body: payload === undefined ? undefined : JSON.stringify(payload),
      signal: AbortSignal.timeout(20000),
    })
  } catch {
    throw new HttpError(502, 'Tidak dapat menghubungi Midtrans Sandbox.')
  }
  if (!response.ok) {
    const rejection = await response.json().catch(() => null)
    const providerCode = rejection && (typeof rejection.status_code === 'string' || typeof rejection.status_code === 'number')
      ? String(rejection.status_code).slice(0, 40)
      : ''
    const messages = [
      typeof rejection?.status_message === 'string' ? rejection.status_message : '',
      ...(Array.isArray(rejection?.error_messages)
        ? rejection.error_messages.filter((message) => typeof message === 'string')
        : []),
    ]
    const detail = messages.join('; ').replace(/\s+/g, ' ').slice(0, 300)
    console.warn('Midtrans Sandbox returned HTTP', response.status, {
      status_code: providerCode || undefined,
      message: detail || undefined,
    })
    const reason = [
      `Midtrans Sandbox menolak permintaan (HTTP ${response.status}${providerCode ? `, kode ${providerCode}` : ''})`,
      detail,
    ].filter(Boolean).join(': ')
    throw new HttpError(502, reason)
  }
  const result = await response.json().catch(() => null)
  if (!result || typeof result !== 'object' || Array.isArray(result)) {
    throw new HttpError(502, 'Respons Midtrans Sandbox tidak valid.')
  }
  return result
}

async function midtransQrDataUrl(url) {
  let qrUrl
  try { qrUrl = new URL(url) } catch { throw new HttpError(502, 'URL kode QR Midtrans Sandbox tidak valid.') }
  if (qrUrl.protocol !== 'https:' || qrUrl.host !== 'api.sandbox.midtrans.com' || qrUrl.username || qrUrl.password) {
    throw new HttpError(502, 'URL kode QR Midtrans Sandbox tidak valid.')
  }

  const auth = Buffer.from(`${midtransServerKey()}:`).toString('base64')
  let response
  try {
    response = await fetch(qrUrl, {
      headers: { Accept: 'image/png', Authorization: `Basic ${auth}` },
      signal: AbortSignal.timeout(20000),
    })
  } catch {
    throw new HttpError(502, 'Tidak dapat mengambil gambar QR dari Midtrans.')
  }
  if (!response.ok) {
    console.warn('Midtrans QR endpoint returned HTTP', response.status)
    throw new HttpError(502, 'Gagal mengambil gambar QR dari Midtrans.')
  }

  const contentType = (response.headers.get('content-type') || '').split(';')[0]
  const image = Buffer.from(await response.arrayBuffer())
  if (contentType !== 'image/png' || image.length > 1024 * 1024) {
    throw new HttpError(502, 'Respons gambar QR Midtrans tidak valid.')
  }
  return `data:${contentType};base64,${image.toString('base64')}`
}

function validMidtransSignature(payload, serverKey) {
  const { order_id, status_code, gross_amount, signature_key } = payload
  if ([order_id, status_code, gross_amount, signature_key].some((v) => v === undefined || v === null)) return false
  const expected = Buffer.from(createHash('sha512').update(`${order_id}${status_code}${gross_amount}${serverKey}`).digest('hex'))
  const actual = Buffer.from(String(signature_key))
  return actual.length === expected.length && timingSafeEqual(actual, expected)
}

const midtransPaid = (r) => r.transaction_status === 'settlement'
  || (r.transaction_status === 'capture' && r.fraud_status === 'accept')

// Perpanjang Premium tepat satu kali per order, aman bila notifikasi dan
// pengecekan status datang bersamaan (conditional write dengan ETag).
async function grantPremium(email, orderId, days) {
  for (let attempt = 0; attempt < 8; attempt++) {
    const entry = await db().getWithMetadata(userKey(email), { type: 'json' })
    if (!entry) throw new HttpError(404, 'Pengguna transaksi tidak ditemukan.')
    const user = entry.data
    user.applied_orders = Array.isArray(user.applied_orders) ? user.applied_orders : []
    if (user.applied_orders.includes(orderId)) return user
    const existing = Date.parse(user.premium_until || '')
    const start = Number.isFinite(existing) && existing > Date.now() ? existing : Date.now()
    user.premium_until = new Date(start + days * DAY_MS).toISOString()
    user.applied_orders.push(orderId)
    const { modified } = await db().setJSON(userKey(email), user, { onlyIfMatch: entry.etag })
    if (modified) return user
  }
  throw new HttpError(503, 'Server sibuk memperbarui akun. Coba periksa lagi sebentar.')
}

async function applyMidtransStatus(payment, result) {
  if (result.order_id !== payment.order_id || result.currency !== 'IDR') {
    throw new HttpError(502, 'Status transaksi Midtrans tidak cocok.')
  }
  const paidAmount = Number(result.gross_amount)
  if (!Number.isFinite(paidAmount)) throw new HttpError(502, 'Nominal transaksi Midtrans tidak valid.')
  if (paidAmount !== payment.amount) throw new HttpError(502, 'Nominal transaksi Midtrans tidak cocok.')

  let status = payment.status
  let user
  if (status !== 'paid') {
    if (midtransPaid(result)) {
      const days = PLANS[payment.months]?.days
      if (!days) throw new HttpError(500, 'Paket pembayaran tidak valid.')
      user = await grantPremium(payment.email, payment.order_id, days)
      status = 'paid'
    } else if (['deny', 'cancel', 'expire'].includes(result.transaction_status)) {
      status = 'failed'
    } else if (status !== 'failed') {
      status = 'pending'
    }
    if (status !== payment.status) {
      await db().setJSON(paymentKey(payment.order_id), { ...payment, status })
    }
  }
  user ||= await db().get(userKey(payment.email), { type: 'json' })
  return { status, user: accountPayload(user) }
}

async function refreshMidtransPayment(orderId, email) {
  const payment = await db().get(paymentKey(orderId), { type: 'json' })
  if (!payment || (email && payment.email !== email)) throw new HttpError(404, 'Transaksi tidak ditemukan.')
  if (payment.status === 'paid') {
    const user = await db().get(userKey(payment.email), { type: 'json' })
    return { status: 'paid', user: accountPayload(user) }
  }
  const result = await midtransRequest('GET', `/v2/${encodeURIComponent(orderId)}/status`)
  return applyMidtransStatus(payment, result)
}

function frontendUrl(req) {
  const configured = env('SUARAKU_FRONTEND_URL') || env('URL') || new URL(req.url).origin
  const url = configured.replace(/\/+$/, '')
  if (!/^https?:\/\/[^/]+/.test(url)) throw new HttpError(503, 'SUARAKU_FRONTEND_URL belum dikonfigurasi dengan benar.')
  return url
}

async function createPayment(req) {
  const form = await readForm(req)
  const months = Number(field(form, 'months'))
  const paymentMethod = field(form, 'payment_method')
  const plan = PLANS[months]
  if (!plan) throw new HttpError(400, 'Pilih paket 1 bulan atau 1 tahun.')
  if (paymentMethod && !['qris', 'gopay', 'bank_transfer'].includes(paymentMethod)) {
    throw new HttpError(400, 'Pilih metode pembayaran QRIS, GoPay, atau Virtual Account.')
  }
  const user = await currentUser(req)
  midtransServerKey()

  const orderId = `suara-${randomUUID().replaceAll('-', '')}`
  const payment = {
    order_id: orderId,
    email: user.email,
    months,
    plan: `${months}_month`,
    amount: plan.amount,
    status: 'pending',
    provider: 'midtrans',
    created_at: new Date().toISOString(),
  }
  await db().setJSON(paymentKey(orderId), payment)

  try {
    const payload = {
      transaction_details: { order_id: orderId, gross_amount: plan.amount },
      item_details: [{ id: `premium-${months}`, price: plan.amount, quantity: 1, name: `SuaraKu Premium ${months} bulan` }],
      customer_details: { first_name: user.name, email: user.email },
      callbacks: { finish: `${frontendUrl(req)}/#/langganan?order_id=${encodeURIComponent(orderId)}` },
    }
    if (paymentMethod) payload.enabled_payments = [paymentMethod]
    const result = await midtransRequest('POST', '/snap/v1/transactions', payload)
    let checkout
    try { checkout = new URL(result.redirect_url) } catch { checkout = null }
    if (!checkout || checkout.protocol !== 'https:' || checkout.host !== 'app.sandbox.midtrans.com') {
      throw new HttpError(502, 'URL pembayaran Midtrans Sandbox tidak valid.')
    }
    return json(201, { order_id: orderId, redirect_url: checkout.toString() })
  } catch (error) {
    await db().setJSON(paymentKey(orderId), { ...payment, status: 'failed' })
    throw error
  }
}

// QRIS / GoPay langsung di aplikasi (Midtrans Core API Sandbox):
// server membuat transaksi, frontend menampilkan gambar QR dan tautan GoPay.
async function chargePayment(req) {
  const form = await readForm(req)
  const months = Number(field(form, 'months'))
  const paymentType = field(form, 'payment_type')
  const plan = PLANS[months]
  if (!plan) throw new HttpError(400, 'Pilih paket 1 bulan atau 1 tahun.')
  if (!['qris', 'gopay'].includes(paymentType)) throw new HttpError(400, 'Metode harus QRIS atau GoPay.')
  const user = await currentUser(req)
  midtransServerKey()

  const orderId = `suara-${randomUUID().replaceAll('-', '')}`
  const payment = {
    order_id: orderId,
    email: user.email,
    months,
    plan: `${months}_month`,
    amount: plan.amount,
    status: 'pending',
    provider: 'midtrans',
    payment_type: paymentType,
    created_at: new Date().toISOString(),
  }
  await db().setJSON(paymentKey(orderId), payment)

  try {
    const payload = {
      payment_type: paymentType,
      transaction_details: { order_id: orderId, gross_amount: plan.amount },
      item_details: [{ id: `premium-${months}`, price: plan.amount, quantity: 1, name: `SuaraKu Premium ${months} bulan` }],
      customer_details: { first_name: user.name, email: user.email },
      custom_expiry: { expiry_duration: 15, unit: 'minute' },
    }
    if (paymentType === 'qris') payload.qris = { acquirer: 'gopay' }
    else payload.gopay = { enable_callback: true, callback_url: `${frontendUrl(req)}/#/langganan?order_id=${encodeURIComponent(orderId)}` }

    const result = await midtransRequest('POST', '/v2/charge', payload)
    if (String(result.status_code) !== '201') {
      console.warn('Midtrans charge rejected', result.status_code, result.status_message)
      throw new HttpError(502, `Midtrans menolak transaksi: ${result.status_message || 'tidak diketahui'}.`)
    }
    const actions = Array.isArray(result.actions) ? result.actions : []
    const action = (name) => {
      const url = actions.find((a) => a?.name === name)?.url
      try {
        const parsed = new URL(url)
        return parsed.protocol === 'https:' ? parsed.toString() : ''
      } catch { return '' }
    }
    const qrUrl = action('generate-qr-code') || action('generate-qr-code-v2')
    const deeplinkUrl = action('deeplink-redirect')
    if (paymentType === 'qris' && !qrUrl) throw new HttpError(502, 'Midtrans tidak mengirim kode QR.')
    if (paymentType === 'gopay' && !qrUrl && !deeplinkUrl) {
      throw new HttpError(502, 'Midtrans tidak mengirim instruksi pembayaran GoPay.')
    }
    return json(201, {
      order_id: orderId,
      payment_type: paymentType,
      amount: plan.amount,
      qr_url: qrUrl,
      qr_data_url: qrUrl ? await midtransQrDataUrl(qrUrl) : '',
      deeplink_url: deeplinkUrl,
      expiry_time: result.expiry_time || null,
    })
  } catch (error) {
    await db().setJSON(paymentKey(orderId), { ...payment, status: 'failed' })
    throw error
  }
}

async function paymentStatus(req) {
  const user = await currentUser(req)
  const orderId = new URL(req.url).searchParams.get('order_id') || ''
  if (!orderId) throw new HttpError(400, 'Order ID tidak valid.')
  return json(200, await refreshMidtransPayment(orderId, user.email))
}

async function midtransNotification(req) {
  const payload = await req.json().catch(() => null)
  if (!payload || typeof payload !== 'object' || !validMidtransSignature(payload, midtransServerKey())) {
    throw new HttpError(403, 'Notifikasi pembayaran Midtrans tidak valid.')
  }
  if (typeof payload.order_id !== 'string' || !payload.order_id) {
    throw new HttpError(400, 'Order ID notifikasi tidak valid.')
  }
  const result = await refreshMidtransPayment(payload.order_id)
  return json(200, { status: result.status })
}

// ---------- Alamat server RVC ----------
// Alamat Cloudflare Tunnel berubah setiap kali dijalankan, jadi disimpan di Blobs
// dan bisa diperbarui tanpa build ulang. Hanya pemegang RVC_REGISTER_SECRET yang boleh mengubah.

const RVC_URL_KEY = 'config/rvc-url'

async function getRvcUrl() {
  const saved = await db().get(RVC_URL_KEY, { type: 'json' })
  const url = saved?.url || env('RVC_URL') || env('VITE_RVC_URL')
  return json(200, { url: url ? url.replace(/\/+$/, '') : null, updated_at: saved?.updated_at || null })
}

async function setRvcUrl(req) {
  const secret = env('RVC_REGISTER_SECRET')
  if (!secret || secret.length < 16) throw new HttpError(503, 'RVC_REGISTER_SECRET belum diatur di Netlify (minimal 16 karakter).')
  const given = Buffer.from(bearerToken(req))
  const wanted = Buffer.from(secret)
  if (given.length !== wanted.length || !timingSafeEqual(given, wanted)) throw new HttpError(403, 'Kunci pendaftaran server RVC salah.')
  const body = await req.json().catch(() => null)
  let url
  try { url = new URL(String(body?.url || '')) } catch { url = null }
  if (!url || url.protocol !== 'https:' || url.search || url.hash) throw new HttpError(400, 'URL server RVC harus HTTPS tanpa query.')
  const clean = url.toString().replace(/\/+$/, '')
  await db().setJSON(RVC_URL_KEY, { url: clean, updated_at: new Date().toISOString() })
  return json(200, { url: clean })
}

// ---------- Router ----------

const routes = {
  'GET /health': async () => json(200, { status: 'ok', service: 'suaraku-netlify-api' }),
  'POST /auth/register': register,
  'POST /auth/login': login,
  'GET /auth/account': async (req) => json(200, accountPayload(await currentUser(req))),
  'POST /auth/logout': logout,
  'GET /rvc/url': getRvcUrl,
  'POST /rvc/url': setRvcUrl,
  'POST /payments/midtrans/create': createPayment,
  'POST /payments/midtrans/charge': chargePayment,
  'GET /payments/midtrans/status': paymentStatus,
  'POST /payments/midtrans/notification': midtransNotification,
}

export default async (req) => {
  const path = new URL(req.url).pathname.replace(/^\/api/, '').replace(/\/+$/, '') || '/'
  const handler = routes[`${req.method} ${path}`]
  if (!handler) return json(404, { detail: 'Endpoint tidak ditemukan.' })
  try {
    return await handler(req)
  } catch (error) {
    if (error instanceof HttpError) return json(error.status, { detail: error.detail })
    console.error(error)
    return json(500, { detail: 'Terjadi kesalahan pada server.' })
  }
}

export const config = { path: '/api/*' }
