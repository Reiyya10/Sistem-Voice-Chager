// Klien untuk server RVC (folder Server/).
// Urutan alamat: VITE_RVC_URL (saat build) -> /rvc (dev, diproksikan Vite ke port 8000)
// -> alamat yang didaftarkan Server/start-public.ps1 ke Netlify (/api/rvc/url).
const API = (import.meta.env.VITE_API_URL || '/api').replace(/\/+$/, '')
const configuredBase = (import.meta.env.VITE_RVC_URL || '').replace(/\/+$/, '')
let basePromise = null
let BASE = configuredBase || (import.meta.env.DEV ? '/rvc' : '')

async function rvcBase(refresh = false) {
  if (BASE && !refresh) return BASE
  if (configuredBase || import.meta.env.DEV) return BASE
  if (!basePromise || refresh) {
    basePromise = fetch(API + '/rvc/url', { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : {}))
      .then((data) => { BASE = data.url || ''; return BASE })
      .catch(() => '')
      .finally(() => { basePromise = null })
  }
  return basePromise
}

async function rvcFetch(path, options) {
  const base = await rvcBase()
  if (!base) throw new Error('Server RVC belum online. Pemilik situs perlu menjalankan Server\\start-public.bat.')
  try {
    return await fetch(base + path, options)
  } catch (error) {
    // Alamat tunnel mungkin sudah berganti: ambil alamat terbaru lalu coba sekali lagi.
    const fresh = await rvcBase(true)
    if (fresh && fresh !== base) return fetch(fresh + path, options)
    throw error
  }
}

const coverAssets = import.meta.glob('../../Server/Models/**/cover.png', { eager: true, query: '?url', import: 'default' })

export async function rvcStatus() {
  try {
    const r = await rvcFetch('/health', { cache: 'no-store' })
    return r.ok ? await r.json() : null
  } catch {
    return null
  }
}

export async function rvcHealth() { return Boolean(await rvcStatus()) }

export async function rvcModels() {
  let r
  try { r = await rvcFetch('/models') } catch (error) { throw new Error(error.message.startsWith('Server RVC') ? error.message : 'Server RVC tidak dapat dihubungi. Pastikan server RVC sedang online.') }
  if (!r.ok) throw new Error('Gagal memuat daftar model')
  return r.json()
}

export function rvcModelCoverUrl(modelId) {
  const [group, character] = modelId.split('/')
  return coverAssets[`../../Server/Models/${group}/${character}/cover.png`] || ''
}

export async function rvcLiveUrl() {
  const base = await rvcBase(true)
  if (!base) throw new Error('Server RVC belum online.')
  const url = new URL(base, window.location.href)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  url.pathname = `${url.pathname.replace(/\/$/, '')}/live`
  return url.toString()
}

export async function rvcConvert(blob, modelId, settings = {}) {
  const fd = new FormData()
  fd.append('audio', blob, 'input.wav')
  fd.append('model_id', modelId)
  fd.append('pitch', String(settings.pitch ?? 0))
  fd.append('input_gain_db', String(settings.inputGainDb ?? 0))
  fd.append('output_gain_db', String(settings.outputGainDb ?? 0))
  fd.append('chunk_seconds', String(settings.chunkSeconds ?? 30))
  fd.append('index_influence', String(settings.indexInfluence ?? 0.85))
  fd.append('rms_mix_rate', String(settings.rmsMixRate ?? 0.25))
  fd.append('consonant_protection', String(settings.consonantProtection ?? 0.35))
  fd.append('device', String(settings.device ?? 'auto'))
  fd.append('silent_threshold', String(settings.silentThreshold ?? 0.00001))
  fd.append('silence_front', String(settings.silenceFront ?? 1))
  fd.append('rvc_quality', String(settings.rvcQuality ?? 1))
  let r
  const token = settings.accessToken
  try {
    r = await rvcFetch('/convert', {
      method: 'POST',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: fd,
    })
  } catch (error) {
    throw new Error(error.message?.startsWith('Server RVC') ? error.message : 'Tidak dapat menghubungi server RVC. Pastikan server RVC sedang online lalu coba lagi.')
  }
  if (!r.ok) {
    const body = await r.text()
    let message = `Konversi gagal (${r.status})`
    try {
      const error = JSON.parse(body)
      if (typeof error.detail === 'string') message = error.detail
      else if (body) message = body
    } catch {
      if (body) message = body
    }
    throw new Error(message)
  }
  const result = await r.blob()
  if (!result.size) throw new Error('Server RVC mengirim hasil audio kosong.')
  return result
}
