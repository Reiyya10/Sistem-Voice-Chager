<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PricingCard from '../components/PricingCard.vue'
import { plans, store, toast, rupiah, apiPurchasePremium, apiChargePremium, apiMidtransStatus } from '../store'
const router = useRouter()
const route = useRoute()
const chosen = ref(null), paying = ref(false)
const paymentMethod = ref('qris')
const paymentMethods = [
  { id: 'qris', name: 'QRIS', description: 'Scan kode QR dengan aplikasi e-wallet / m-banking apa pun', icon: 'fa-qrcode' },
  { id: 'gopay', name: 'GoPay', description: 'Scan QR atau buka langsung aplikasi GoPay', icon: 'fa-wallet' },
  { id: 'bank_transfer', name: 'Virtual Account', description: 'Pilih bank di halaman pembayaran Midtrans', icon: 'fa-building-columns' },
]
const SIMULATOR = {
  qris: 'https://simulator.sandbox.midtrans.com/v2/qris/index',
  gopay: 'https://simulator.sandbox.midtrans.com/v2/gopay/index',
}
const pendingOrderId = ref('')
const paymentStatus = ref('')
const checkingPayment = ref(false)
// Transaksi QRIS/GoPay yang sedang ditampilkan di aplikasi
const qr = ref(null)
const now = ref(Date.now())
let pollTimer = null
let clockTimer = null

const remaining = computed(() => {
  if (!qr.value?.expiry_time) return ''
  // expiry_time Midtrans: "YYYY-MM-DD HH:mm:ss" dalam WIB (UTC+7)
  const end = Date.parse(qr.value.expiry_time.replace(' ', 'T') + '+07:00')
  if (!Number.isFinite(end)) return ''
  const left = Math.max(0, Math.floor((end - now.value) / 1000))
  return `${String(Math.floor(left / 60)).padStart(2, '0')}:${String(left % 60).padStart(2, '0')}`
})

function pick(p) {
  if (!store.loggedIn) { toast('Masuk dulu untuk berlangganan.'); return router.push('/masuk') }
  chosen.value = p
}

async function pay() {
  paying.value = true
  try {
    if (paymentMethod.value === 'bank_transfer') {
      const payment = await apiPurchasePremium(chosen.value.months, paymentMethod.value)
      window.location.assign(payment.redirect_url)
      return
    }
    const payment = await apiChargePremium(chosen.value.months, paymentMethod.value)
    qr.value = { ...payment, planName: chosen.value.name }
    chosen.value = null
    paymentStatus.value = 'pending'
    startPolling(payment.order_id)
  } catch (e) {
    toast(e.message)
    if (!store.loggedIn) router.push('/masuk')
  } finally {
    paying.value = false
  }
}

function startPolling(orderId) {
  stopPolling()
  pendingOrderId.value = orderId
  clockTimer = setInterval(() => (now.value = Date.now()), 1000)
  pollTimer = setInterval(() => checkPayment(true), 3000)
}

function stopPolling() {
  clearInterval(pollTimer)
  clearInterval(clockTimer)
  pollTimer = clockTimer = null
}

function closeQr() {
  qr.value = null
  stopPolling()
  if (pendingOrderId.value) toast('Pembayaran belum selesai. Kamu bisa memeriksa statusnya lagi di halaman ini.')
}

async function copyQrUrl() {
  try {
    await navigator.clipboard.writeText(qr.value.qr_url)
    toast('URL gambar QR disalin. Tempel di simulator Midtrans Sandbox.')
  } catch {
    toast('Gagal menyalin. Klik kanan gambar QR lalu salin alamat gambar.')
  }
}

function downloadQr() {
  if (!qr.value?.qr_data_url) return
  const link = document.createElement('a')
  link.href = qr.value.qr_data_url
  link.download = `${qr.value.order_id}-qr.png`
  link.click()
}

async function checkPayment(silent = false) {
  if (!pendingOrderId.value || checkingPayment.value) return
  checkingPayment.value = true
  try {
    const payment = await apiMidtransStatus(pendingOrderId.value)
    paymentStatus.value = payment.status
    if (payment.status === 'paid') {
      stopPolling()
      qr.value = null
      pendingOrderId.value = ''
      toast('Pembayaran berhasil. Premium sudah aktif.')
      await router.replace({ path: '/akun' })
    } else if (payment.status === 'failed') {
      stopPolling()
      qr.value = null
      pendingOrderId.value = ''
      toast('Pembayaran gagal atau kedaluwarsa. Silakan coba lagi.')
      await router.replace({ path: '/langganan' })
    } else if (!silent) {
      toast('Pembayaran menunggu konfirmasi Midtrans.')
    }
  } catch (e) {
    if (!silent) toast(e.message)
  } finally {
    checkingPayment.value = false
  }
}

onMounted(() => {
  const orderId = route.query.order_id
  if (typeof orderId !== 'string') return
  pendingOrderId.value = orderId
  checkPayment()
})
onBeforeUnmount(stopPolling)
</script>
<template>
  <div class="wrap py-10">
    <h1 class="text-center text-4xl font-bold">Aktifkan Model RVC Premium</h1>
    <p class="mt-2 text-center text-slate-400">Akun baru menggunakan paket Gratis. Aktifkan Premium untuk menggunakan model RVC, dengan pilihan masa aktif 1 bulan atau 1 tahun.</p>
    <div class="mt-10 grid gap-6 md:grid-cols-2"><PricingCard v-for="p in plans" :key="p.id" :plan="p" :yearly="p.months === 12" :current="store.premium" @pick="pick" /></div>
    <p class="mt-6 text-center text-sm text-slate-400"><i class="fa-solid fa-shield-halved"></i> Pembayaran menggunakan Midtrans Sandbox; transaksi tidak menarik uang sungguhan.</p>

    <div v-if="pendingOrderId && !qr" class="mx-auto mt-6 max-w-lg rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-center" role="status">
      <p>{{ paymentStatus === 'pending' ? 'Pembayaran menunggu konfirmasi Midtrans.' : 'Status pembayaran sedang diperiksa.' }}</p>
      <button class="btn-ghost mt-3" :disabled="checkingPayment" @click="checkPayment()">
        {{ checkingPayment ? 'Memeriksa...' : 'Periksa status pembayaran' }}
      </button>
    </div>

    <!-- Pilih metode -->
    <div v-if="chosen" class="fixed inset-0 z-50 flex items-end justify-center bg-black/60 md:items-center md:p-6" @click.self="chosen = null">
      <div role="dialog" aria-modal="true" aria-label="Selesaikan Pembayaran" class="w-full max-w-lg space-y-4 rounded-t-2xl bg-slate-900 p-6 md:rounded-2xl">
        <h2 class="text-xl font-bold">Selesaikan Pembayaran</h2>
        <p>Paket {{ chosen.name }}</p>
        <p class="flex justify-between border-t border-slate-700 pt-3 font-bold"><span>Total</span><span>{{ rupiah(chosen.monthly) }}</span></p>
        <fieldset class="space-y-2">
          <legend class="mb-2 font-semibold">Pilih metode pembayaran</legend>
          <label v-for="method in paymentMethods" :key="method.id"
            class="flex cursor-pointer items-center gap-3 rounded-xl border p-3 transition"
            :class="paymentMethod === method.id ? 'border-violet-400 bg-violet-500/10' : 'border-slate-700 hover:border-slate-500'">
            <input v-model="paymentMethod" type="radio" name="payment-method" :value="method.id" class="accent-violet-500">
            <i class="fa-solid w-5 text-center text-violet-300" :class="method.icon"></i>
            <span class="flex-1">
              <span class="block font-semibold">{{ method.name }}</span>
              <span class="block text-sm text-slate-400">{{ method.description }}</span>
            </span>
          </label>
        </fieldset>
        <button class="btn-primary w-full" :disabled="paying" @click="pay"><i class="fa-solid fa-lock"></i> {{ paying ? 'Memproses...' : 'Bayar ' + rupiah(chosen.monthly) }}</button>
      </div>
    </div>

    <!-- QR QRIS / GoPay -->
    <div v-if="qr" class="fixed inset-0 z-50 flex items-end justify-center bg-black/70 md:items-center md:p-6">
      <div role="dialog" aria-modal="true" :aria-label="`Bayar dengan ${qr.payment_type === 'gopay' ? 'GoPay' : 'QRIS'}`" class="w-full max-w-md space-y-4 rounded-t-2xl bg-slate-900 p-6 text-center md:rounded-2xl">
        <div class="flex items-center justify-between">
          <h2 class="text-xl font-bold"><i class="fa-solid" :class="qr.payment_type === 'gopay' ? 'fa-wallet' : 'fa-qrcode'"></i> {{ qr.payment_type === 'gopay' ? 'GoPay' : 'QRIS' }}</h2>
          <button class="text-slate-400 hover:text-white" aria-label="Tutup" @click="closeQr"><i class="fa-solid fa-xmark text-xl"></i></button>
        </div>
        <p class="text-slate-300">{{ qr.planName }} · <span class="font-bold text-white">{{ rupiah(qr.amount) }}</span></p>
        <div v-if="qr.qr_data_url || qr.qr_url" class="mx-auto w-64 rounded-xl bg-white p-3">
          <img :src="qr.qr_data_url || qr.qr_url" alt="Kode QR pembayaran" class="h-full w-full" />
        </div>
        <p v-if="remaining" class="text-sm text-slate-400">Berlaku <span class="font-mono text-amber-300">{{ remaining }}</span></p>
        <p class="text-sm text-slate-300"><i class="fa-solid fa-circle-notch fa-spin text-violet-300"></i> Menunggu pembayaran… halaman ini otomatis diperbarui.</p>
        <a v-if="qr.payment_type === 'gopay' && qr.deeplink_url" :href="qr.deeplink_url" class="btn-green block w-full" target="_blank" rel="noopener">Buka aplikasi GoPay</a>
        <div v-if="qr.qr_url" class="rounded-xl border border-sky-500/30 bg-sky-500/10 p-3 text-left text-sm text-sky-100">
          <p class="font-semibold"><i class="fa-solid fa-flask"></i> Mode Sandbox</p>
          <p class="mt-1">QR ini tidak bisa dibayar dengan aplikasi asli. Untuk menguji: salin URL QR, buka simulator Midtrans, tempel URL-nya, lalu klik <em>Pay</em>.</p>
          <div class="mt-2 flex flex-wrap gap-2">
            <button class="btn-ghost px-3 py-1 text-sm" @click="copyQrUrl"><i class="fa-regular fa-copy"></i> Salin URL QR</button>
            <button v-if="qr.qr_data_url" class="btn-ghost px-3 py-1 text-sm" @click="downloadQr"><i class="fa-solid fa-download"></i> Unduh QR</button>
            <a :href="SIMULATOR[qr.payment_type]" target="_blank" rel="noopener" class="btn-ghost px-3 py-1 text-sm"><i class="fa-solid fa-up-right-from-square"></i> Buka simulator</a>
          </div>
        </div>
        <p v-else-if="qr.payment_type === 'gopay'" class="text-sm text-slate-300">Lanjutkan pembayaran melalui aplikasi GoPay. Status pembayaran akan diperbarui otomatis.</p>
        <button class="btn-primary w-full" :disabled="checkingPayment" @click="checkPayment()">{{ checkingPayment ? 'Memeriksa...' : 'Saya sudah bayar' }}</button>
      </div>
    </div>
  </div>
</template>
