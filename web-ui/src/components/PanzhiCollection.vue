<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { RefreshCw } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { http } from '@/lib/http'
import { formatDateTime } from '@/i18n'

type Report = {
  finished_at: number; discovered: number; rechecked: number; added: number; updated: number
  unchanged: number; skipped: number; errors: string[]
}
type FullProgress = { with_account: boolean; login_confirmed: boolean; stage: 'login' | 'paused' | 'reading' | 'verification' | 'incomplete' | 'complete'; processed: number; discovered: number; added: number; updated: number; message: string }
type Status = { use_account: boolean; pause_requested: boolean; full: FullProgress | null; scope: 'full' | 'recent' | null; enabled: boolean; interval_minutes: number; running: boolean; last: Report | null }

const emit = defineEmits<{ collected: [] }>()
const { t } = useI18n()
const status = ref<Status | null>(null)
const busy = ref(false)
const error = ref('')
const path = '/api/collectors/panzhi'
let timer: ReturnType<typeof setInterval> | undefined
let sequence = 0

function apply(next: Status) {
  const previous = status.value
  status.value = next
  if (next.last?.finished_at !== previous?.last?.finished_at || next.full?.processed !== previous?.full?.processed) emit('collected')
}

async function refresh() {
  if (busy.value) return
  const request = ++sequence
  try {
    const next = await http(path)
    if (request === sequence) { apply(next); error.value = '' }
  } catch (err) {
    if (request === sequence) error.value = (err as Error).message
  }
}

async function submit(settings?: { enabled: boolean; interval_minutes: number }, login = false) {
  ++sequence
  busy.value = true
  error.value = ''
  try {
    apply(settings
      ? await http(path, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(settings) })
      : await http(path + (login ? '/run?login=true' : '/run'), { method: 'POST' }))
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function pauseFull() {
  ++sequence
  busy.value = true
  error.value = ''
  try { apply(await http(path + '/pause', { method: 'POST' })) }
  catch (err) { error.value = (err as Error).message }
  finally { busy.value = false }
}

function configure(enabled: boolean, minutes: number) {
  void submit({ enabled, interval_minutes: minutes })
}

onMounted(() => {
  void refresh()
  timer = setInterval(refresh, 4000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="app-surface space-y-2 p-4">
    <div class="flex flex-wrap items-center gap-4">
      <h2 class="font-semibold">{{ t('accountMonitor.collection.title') }}</h2>
      <Button size="sm" variant="outline" :disabled="busy || status?.running || !status" @click="submit()">
        <RefreshCw class="size-4" :class="{ 'animate-spin': status?.running || busy }" />
        {{ t(status?.use_account ? 'accountMonitor.collection.accountRun' : status?.full && status.full.stage !== 'complete' ? 'accountMonitor.collection.resume' : 'accountMonitor.collection.fullRun') }}
      </Button>
      <Button v-if="status && !status.use_account" size="sm" variant="outline" :disabled="busy || status.running" @click="submit(undefined, true)">{{ t('accountMonitor.collection.accountRun') }}</Button>
      <Button v-if="status?.running && status.scope === 'full'" size="sm" variant="outline" :disabled="busy || status.pause_requested" @click="pauseFull">{{ t('accountMonitor.collection.pause') }}</Button>
      <label v-if="status" class="flex items-center gap-2 text-sm">
        <input type="checkbox" :checked="status.enabled" :disabled="busy" @change="configure(($event.target as HTMLInputElement).checked, status.interval_minutes)">
        {{ t('accountMonitor.collection.auto') }}
      </label>
      <select v-if="status" class="rounded border bg-background p-1 text-sm" :aria-label="t('accountMonitor.collection.interval')" :value="status.interval_minutes" :disabled="busy" @change="configure(status.enabled, Number(($event.target as HTMLSelectElement).value))">
        <option v-for="minutes in [...new Set([5, 10, 30, 60, status.interval_minutes])].sort((a,b) => a-b)" :key="minutes" :value="minutes">
          {{ t('accountMonitor.collection.minutes', { minutes }) }}
        </option>
      </select>
    </div>
    <div v-if="status?.full" class="space-y-1 text-sm" role="status">
      <p><strong>{{ t('accountMonitor.collection.' + status.full.stage) }}</strong> · {{ t('accountMonitor.collection.progress', { ...status.full }) }}</p>
      <p v-if="status.full.with_account" class="text-muted-foreground">{{ t(status.full.login_confirmed ? 'accountMonitor.collection.loginConfirmed' : 'accountMonitor.collection.loginUnconfirmed') }}</p>
      <p v-if="status.full.message" class="text-muted-foreground">{{ status.full.message }}</p>
    </div>
    <p v-if="status?.running && status.scope === 'recent'" role="status" class="text-sm">{{ t('accountMonitor.collection.running') }}</p>
    <p v-if="status?.last" class="text-sm text-muted-foreground" role="status">
      {{ t('accountMonitor.collection.result', { ...status.last, failures: status.last.errors.length, time: formatDateTime(new Date(status.last.finished_at * 1000).toISOString()) }) }}
    </p>
    <ul v-if="status?.last?.errors.length" class="text-sm text-destructive">
      <li v-for="(message, i) in status.last.errors" :key="i">{{ message }}</li>
    </ul>
    <p v-if="error" class="text-sm text-destructive" role="alert">{{ error }}</p>
  </section>
</template>
