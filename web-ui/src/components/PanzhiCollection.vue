<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { RefreshCw } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { http } from '@/lib/http'
import { formatDateTime } from '@/i18n'

type Phase = 'idle' | 'running' | 'login' | 'verification' | 'failed' | 'paused' | 'completed'
type Scope = 'recent' | 'full'
type LoginState = 'guest' | 'unconfirmed' | 'confirmed' | 'required' | 'expired' | 'failed'
type RequiredAction = 'login' | 'verification'
type CollectionSettings = { use_account: boolean; enabled: boolean; interval_minutes: number }
type Report = {
  stage: Phase; message: string; started_at: number
  finished_at: number; discovered: number; rechecked: number; added: number; updated: number
  unchanged: number; skipped: number; errors: string[]
}
type FullProgress = { with_account: boolean; stage: Phase; processed: number; discovered: number; added: number; updated: number; message: string }
type LastRun = {
  scope: Scope; stage: Phase; started_at: number; finished_at: number
  discovered: number; message: string; reason: string | null; with_account: boolean
}
type Status = CollectionSettings & {
  phase: Phase; login_state: LoginState; required_action?: RequiredAction | null
  schedule_blocked: boolean; running: boolean; pause_requested: boolean; scope: Scope | null
  recent: Report | null; full: FullProgress | null; last: Report | null; last_run: LastRun | null
}

const emit = defineEmits<{ collected: [] }>()
const { t } = useI18n()
const status = ref<Status | null>(null)
const busy = ref(false)
const refreshError = ref('')
const actionError = ref('')
const path = '/api/collectors/panzhi'
const requiredAction = computed<RequiredAction | null>(() => {
  const current = status.value
  if (!current) return null
  if (current.required_action) return current.required_action
  if (current.phase === 'verification' || current.phase === 'login') return current.phase
  if (current.use_account && ['required', 'expired', 'failed'].includes(current.login_state)) return 'login'
  return null
})
const guestNeedsLogin = computed(() => !status.value?.use_account && requiredAction.value === 'login')
const startDisabled = computed(() => busy.value || !status.value || status.value.running)
const recentReport = computed(() => status.value?.recent ?? status.value?.last)
const recentErrors = computed(() => recentReport.value?.errors.filter(message =>
  message !== recentReport.value?.message && message !== status.value?.last_run?.message) ?? [])
const lastRunTime = computed(() => {
  const run = status.value?.last_run
  const timestamp = run?.finished_at || run?.started_at
  return timestamp ? formatDateTime(new Date(timestamp * 1000), { dateStyle: 'medium', timeStyle: 'medium' }) : ''
})
let timer: ReturnType<typeof setInterval> | undefined
let sequence = 0

function apply(next: Status) {
  const previous = status.value
  status.value = next
  const previousRecent = next.recent?.started_at === previous?.recent?.started_at ? previous?.recent : null
  const recentChanged = next.recent && (next.recent.added > (previousRecent?.added ?? 0) || next.recent.updated > (previousRecent?.updated ?? 0))
  if (recentChanged || next.last?.finished_at !== previous?.last?.finished_at || next.full?.processed !== previous?.full?.processed) emit('collected')
}

async function refresh() {
  if (busy.value) return
  const request = ++sequence
  try {
    const next = await http(path)
    if (request === sequence) {
      apply(next)
      refreshError.value = ''
    }
  } catch (err) {
    if (request === sequence) refreshError.value = (err as Error).message
  }
}

async function submit(...request: Parameters<typeof http>) {
  if (busy.value) return
  const revision = ++sequence
  busy.value = true
  actionError.value = ''
  try {
    const next = await http(...request)
    if (revision === sequence) {
      apply(next)
      refreshError.value = ''
    }
  } catch (err) {
    if (revision === sequence) actionError.value = (err as Error).message
  } finally {
    if (revision === sequence) {
      busy.value = false
      if (actionError.value) void refresh()
    }
  }
}

function run(scope: Scope) {
  if (startDisabled.value) return
  void submit(path + '/run', { method: 'POST', params: { recent: scope === 'recent' } })
}

function runLabel(scope: Scope) {
  const current = status.value
  const recoveryScope = current?.phase === 'idle' ? 'recent' : current?.last_run?.scope ?? 'recent'
  if (current && !current.running && scope === recoveryScope) {
    const labels = { scope: t('accountMonitor.collection.scope.' + scope) }
    if (requiredAction.value === 'verification') return t('accountMonitor.collection.verifyAndRun', labels)
    if (current.use_account && (requiredAction.value === 'login' || current.login_state === 'unconfirmed')) {
      const retryLogin = current.login_state === 'expired' || current.login_state === 'failed'
      return t(retryLogin ? 'accountMonitor.collection.retryLogin' : 'accountMonitor.collection.signInAndRun', labels)
    }
    if (current.phase === 'failed') return t('accountMonitor.collection.retryRun', labels)
    if (current.phase === 'paused') return t('accountMonitor.collection.resumeRun', labels)
  }
  if (scope === 'recent') return t('accountMonitor.collection.recentRun')
  if (current?.full && current.full.stage !== 'completed' && current.full.with_account === current.use_account) {
    return t('accountMonitor.collection.resumeFull')
  }
  return t('accountMonitor.collection.fullRun')
}

function configure(settings: Partial<CollectionSettings>) {
  void submit(path, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings),
  })
}

function changeEnabled(event: Event) {
  if (!status.value) return
  const checkbox = event.target as HTMLInputElement
  const enabled = checkbox.checked
  checkbox.checked = status.value.enabled
  configure({ enabled })
}

onMounted(() => {
  void refresh()
  timer = setInterval(refresh, 4000)
})
onUnmounted(() => {
  clearInterval(timer)
  ++sequence
})
</script>

<template>
  <section class="app-surface space-y-2 p-4">
    <h2 class="font-semibold">{{ t('accountMonitor.collection.title') }}</h2>
    <div v-if="status" class="flex flex-wrap items-center gap-4">
      <label class="flex items-center gap-2 text-sm">
        {{ t('accountMonitor.collection.modeLabel') }}
        <select class="rounded border bg-background p-1" :value="status.use_account ? 'account' : 'guest'" :disabled="busy || status.running" @change="configure({ use_account: ($event.target as HTMLSelectElement).value === 'account' })">
          <option value="guest">{{ t('accountMonitor.collection.mode.guest') }}</option>
          <option value="account">{{ t('accountMonitor.collection.mode.account') }}</option>
        </select>
      </label>
      <label class="flex items-center gap-2 text-sm">
        <input type="checkbox" :checked="status.enabled" :disabled="busy" @change="changeEnabled">
        {{ t('accountMonitor.collection.auto') }}
      </label>
      <select class="rounded border bg-background p-1 text-sm" :aria-label="t('accountMonitor.collection.interval')" :value="status.interval_minutes" :disabled="busy" @change="configure({ interval_minutes: Number(($event.target as HTMLSelectElement).value) })">
        <option v-for="minutes in [...new Set([5, 10, 30, 60, status.interval_minutes])].sort((a,b) => a-b)" :key="minutes" :value="minutes">
          {{ t('accountMonitor.collection.minutes', { minutes }) }}
        </option>
      </select>
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <Button size="sm" :disabled="startDisabled" @click="run('recent')">
        <RefreshCw class="size-4" :class="{ 'animate-spin': status?.scope === 'recent' }" />
        {{ runLabel('recent') }}
      </Button>
      <Button size="sm" variant="outline" :disabled="startDisabled" @click="run('full')">
        {{ runLabel('full') }}
      </Button>
      <Button v-if="status?.running" size="sm" variant="outline" :disabled="busy || status.pause_requested" @click="submit(path + '/pause', { method: 'POST' })">
        {{ t(status.pause_requested ? 'accountMonitor.collection.pausing' : 'accountMonitor.collection.pause') }}
      </Button>
    </div>
    <div v-if="status" class="space-y-1 text-sm" role="status">
      <p>
        <strong>{{ t('accountMonitor.collection.currentState') }}</strong> · {{ t('accountMonitor.collection.phase.' + status.phase) }}
        <span v-if="status.scope"> · {{ t('accountMonitor.collection.scope.' + status.scope) }}</span>
      </p>
      <p v-if="status.use_account" class="text-muted-foreground">{{ t('accountMonitor.collection.loginState.' + status.login_state) }}</p>
      <p v-if="guestNeedsLogin" class="text-muted-foreground">{{ t('accountMonitor.collection.switchForLogin') }}</p>
      <p v-else-if="status.running && requiredAction" class="text-muted-foreground">{{ t('accountMonitor.collection.browserAction.' + requiredAction) }}</p>
      <p v-if="status.schedule_blocked && status.enabled" class="text-muted-foreground">{{ t('accountMonitor.collection.schedulePaused') }}</p>
      <p v-if="status.last_run && lastRunTime" class="text-muted-foreground">
        {{ t('accountMonitor.collection.lastRun', { time: lastRunTime, scope: t('accountMonitor.collection.scope.' + status.last_run.scope), stage: t('accountMonitor.collection.phase.' + status.last_run.stage), discovered: status.last_run.discovered }) }}
      </p>
      <p v-else-if="!status.running" class="text-muted-foreground">{{ t('accountMonitor.collection.neverRun') }}</p>
      <p v-if="status.last_run?.message" :class="status.last_run.stage === 'failed' ? 'text-destructive' : 'text-muted-foreground'">
        <strong v-if="status.last_run.stage === 'failed'">{{ t('accountMonitor.collection.failureReason') }} · </strong>{{ status.last_run.message }}
      </p>
    </div>
    <div v-if="recentReport" class="space-y-1 text-sm">
      <p><strong>{{ t('accountMonitor.collection.recentTitle') }}</strong> · {{ t('accountMonitor.collection.phase.' + recentReport.stage) }}</p>
      <p class="text-muted-foreground">
        {{ t('accountMonitor.collection.recentProgress', { ...recentReport, failures: recentReport.errors.length }) }}
      </p>
      <p v-if="recentReport.message && recentReport.message !== status?.last_run?.message" class="text-muted-foreground">{{ recentReport.message }}</p>
      <ul v-if="recentErrors.length" class="text-destructive">
        <li v-for="(message, i) in recentErrors" :key="i">{{ message }}</li>
      </ul>
    </div>
    <div v-if="status?.full" class="space-y-1 text-sm">
      <p><strong>{{ t('accountMonitor.collection.inventoryTitle') }}</strong> · {{ t('accountMonitor.collection.phase.' + status.full.stage) }}</p>
      <p class="text-muted-foreground">{{ t('accountMonitor.collection.progress', status.full) }}</p>
      <p v-if="status.full.message && status.full.message !== status.last_run?.message" class="text-muted-foreground">{{ status.full.message }}</p>
    </div>
    <p v-if="actionError || refreshError" class="text-sm text-destructive" role="alert">{{ actionError || refreshError }}</p>
  </section>
</template>
