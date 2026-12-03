<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { Bell, ListFilter, Play, Plus } from 'lucide-vue-next'
import { useI18n } from 'vue-i18n'
import { getAllTasks } from '@/api/tasks'
import {
  archiveMonitoringPlan, evaluateMonitoringPlan, getRuleFields, listGameAccounts, listMonitoringPlans,
  listPlanMatches, listPlanVersions, saveMonitoringPlan,
} from '@/api/accountMonitor'
import { useAuth } from '@/composables/useAuth'
import { emptyPlanFilters, filtersToRule, restorePlanFilters, ruleToFilters } from '@/lib/planFilters'
import { splitTerms } from '@/lib/gameAccountFilters'
import CurrentPlanCandidates from '@/components/CurrentPlanCandidates.vue'
import PlanQuickFilters from '@/components/PlanQuickFilters.vue'
import AccountRuleEditor from '@/components/AccountRuleEditor.vue'
import AccountNotificationPanel from '@/components/AccountNotificationPanel.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { formatDateTime } from '@/i18n'
import type { Task } from '@/types/task'
import type {
  AccountRule, GameAccount, MatchOutcome, MatchPage, MatchResult, MonitoringPlan, PlanVersion, RuleField, UnknownPolicy,
} from '@/types/accountMonitor'

const { t, te } = useI18n()
const selectClass = 'h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
const outcomeClass: Record<MatchOutcome, string> = {
  match: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200',
  no_match: 'bg-muted text-muted-foreground',
  review: 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200',
}
const policies: UnknownPolicy[] = ['review', 'reject', 'accept']
const pageSize = 25

const plans = ref<MonitoringPlan[]>([])
const tasks = ref<Task[]>([])
const fields = ref<RuleField[]>([])
const accounts = ref<GameAccount[]>([])
const selectedId = ref<number | null>(null)
const selectedPlan = computed(() => plans.value.find((plan) => plan.id === selectedId.value))
const loading = ref(false)
const error = ref('')
const notice = ref('')

const editorOpen = ref(false)
const editedId = ref<number | null>(null)
const name = ref('')
const taskId = ref<number | null>(null)
const unknownPolicy = ref<UnknownPolicy>('review')
const rule = ref<AccountRule | null>(null)
const quickFilters = ref(emptyPlanFilters())
const preferredSkins = ref('')
const preferredNames = computed(() => [...new Set(splitTerms(preferredSkins.value))])
const editorMode = ref<'quick' | 'advanced'>('quick')
const submittedRule = computed(() => {
  const current = editorMode.value === 'quick' ? filtersToRule(quickFilters.value) : rule.value
  return current?.type === 'and' && !current.children.length ? null : current
})
const canUseQuick = computed(() => editorMode.value === 'quick' || (rule.value && ruleToFilters(rule.value) !== null))
const { username } = useAuth()
const draftFlags = reactive<Record<string, boolean>>({})
const draftError = ref(false)
const originalDraft = ref('')
const draftVersion = ref<number | null>(null)
const versionChanged = computed(() => editedId.value !== null && draftVersion.value !== plans.value.find(p => p.id === editedId.value)?.version)
let lastStored: string | null = null

function draftKey(id: number | null) {
  return `monitor:plan-draft:v1:${encodeURIComponent(username.value ?? '')}:${id ?? 'new'}`
}

function readDraft(id: number | null) {
  const key = draftKey(id)
  try {
    const raw = localStorage.getItem(key)
    draftFlags[key] = !!raw
    return raw
  } catch {
    draftError.value = true
    return null
  }
}

function clearDraft(id: number | null, expected: string | null) {
  const key = draftKey(id)
  try {
    if (localStorage.getItem(key) === expected) localStorage.removeItem(key)
    draftFlags[key] = localStorage.getItem(key) !== null
  } catch { draftError.value = true }
}

const draftText = computed(() => JSON.stringify({
  name: name.value, taskId: taskId.value, preferredSkins: preferredSkins.value, policy: unknownPolicy.value, version: draftVersion.value,
  ...(editorMode.value === 'quick' ? { mode: 'quick', filters: quickFilters.value } : { mode: 'advanced', rule: rule.value }),
}))

watch(draftText, text => {
  if (!editorOpen.value) return
  if (text === originalDraft.value) {
    clearDraft(editedId.value, lastStored)
    lastStored = null
    return
  }
  const key = draftKey(editedId.value)
  try {
    localStorage.setItem(key, text)
    lastStored = text
    draftFlags[key] = true
    draftError.value = false
  } catch { draftError.value = true }
}, { flush: 'sync' })

function onStorage(event: StorageEvent) {
  if (event.key === null || event.key === draftKey(null)) readDraft(null)
  for (const plan of plans.value) if (event.key === null || event.key === draftKey(plan.id)) readDraft(plan.id)
}

function switchMode() {
  if (editorMode.value === 'quick') {
    rule.value = filtersToRule(quickFilters.value)
    editorMode.value = 'advanced'
  } else if (rule.value) {
    const filters = ruleToFilters(rule.value)
    if (filters) {
      quickFilters.value = filters
      editorMode.value = 'quick'
    }
  }
}

function discardDraft() {
  if (!window.confirm(t('accountMonitor.confirmDiscard'))) return
  clearDraft(editedId.value, lastStored)
  editorOpen.value = false
}

const editorError = ref('')
const saving = ref(false)
const archiveOpen = ref(false)
const archiving = ref(false)
const notificationOpen = ref(false)
const availableTasks = computed(() => tasks.value.filter((task) =>
  !plans.value.some((plan) => plan.id !== editedId.value && plan.task_id === task.id),
))

const versions = ref<PlanVersion[]>([])
const matches = ref<MatchPage | null>(null)
const mode = ref<'history' | 'run'>('history')
const accountId = ref<string | number>('')
const evaluatedAccountId = ref<number | null>(null)
const checking = ref(false)
const auditOpen = ref(false)
const singleResult = ref<MatchResult | null>(null)
const candidatesRevision = ref(0)
let matchRequest = 0

function taskLabel(id: number | null) {
  if (id === null) return t('accountMonitor.standalone')
  return tasks.value.find((task) => task.id === id)?.task_name ?? t('accountMonitor.otherTask', { id })
}

function ruleFieldLabel(name: string) {
  const key = `accountMonitor.field.${name}`
  return te(key) ? t(key) : (fields.value.find((field) => field.name === name)?.label ?? name)
}

async function choosePlan(id: number) {
  ++matchRequest
  checking.value = false
  auditOpen.value = false
  singleResult.value = null
  selectedId.value = id
  versions.value = []
  matches.value = null
  mode.value = 'history'
  accountId.value = ''
  error.value = ''
  try {
    const planVersions = await listPlanVersions(id)
    if (selectedId.value === id) versions.value = planVersions
  } catch (err) {
    if (selectedId.value === id) error.value = (err as Error).message
  }
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [savedPlans, allowedFields, savedTasks, savedAccounts] = await Promise.all([
      listMonitoringPlans(), getRuleFields(), getAllTasks(), listGameAccounts(0, 100),
    ])
    plans.value = savedPlans
    readDraft(null)
    for (const plan of savedPlans) readDraft(plan.id)
    fields.value = allowedFields.fields
    tasks.value = savedTasks
    accounts.value = savedAccounts.items
    const first = plans.value[0]
    if (first) await choosePlan(first.id)
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    loading.value = false
  }
}

function editPlan(plan: MonitoringPlan | null) {
  editedId.value = plan?.id ?? null
  name.value = plan?.name ?? ''
  taskId.value = plan?.task_id ?? null
  unknownPolicy.value = plan?.unknown_policy ?? 'review'
  preferredSkins.value = (plan?.preferred_skins ?? []).join('，')
  rule.value = plan?.rule ? JSON.parse(JSON.stringify(plan.rule)) : { type: 'and', children: [] }
  const filters = ruleToFilters(rule.value!)
  quickFilters.value = filters ?? emptyPlanFilters()
  editorMode.value = filters ? 'quick' : 'advanced'
  draftVersion.value = plan?.version ?? null
  originalDraft.value = draftText.value
  draftError.value = false
  lastStored = readDraft(editedId.value)
  if (lastStored) {
    try {
      const draft = JSON.parse(lastStored)
      if (draft.mode === 'quick') {
        const restored = restorePlanFilters(draft.filters)
        filtersToRule(restored)
        quickFilters.value = restored
      } else if (draft.mode === 'advanced' && draft.rule?.type) {
        rule.value = draft.rule
      } else throw new Error('invalid draft')
      if (typeof draft.preferredSkins === 'string') preferredSkins.value = draft.preferredSkins
      editorMode.value = draft.mode
      name.value = draft.name
      taskId.value = draft.taskId
      unknownPolicy.value = draft.policy
      draftVersion.value = draft.version
    } catch { draftError.value = true }
  }
  editorError.value = ''
  editorOpen.value = true
}

async function savePlan() {
  if (saving.value || !name.value.trim()) return
  if (!submittedRule.value && !preferredNames.value.length) {
    editorError.value = t('accountMonitor.needCondition')
    return
  }
  saving.value = true
  editorError.value = ''
  try {
    const saved = await saveMonitoringPlan({
      name: name.value.trim(), task_id: taskId.value, unknown_policy: unknownPolicy.value,
      rule: submittedRule.value, preferred_skins: preferredNames.value,
    }, editedId.value)
    const index = plans.value.findIndex((plan) => plan.id === saved.id)
    if (index === -1) plans.value.push(saved)
    else plans.value[index] = saved
    editorOpen.value = false
    clearDraft(editedId.value, lastStored)
    notice.value = t('accountMonitor.completed')
    await choosePlan(saved.id)
  } catch (err) {
    editorError.value = (err as Error).message
  } finally {
    saving.value = false
  }
}

async function archivePlan() {
  if (selectedId.value === null) return
  const id = selectedId.value
  archiving.value = true
  try {
    await archiveMonitoringPlan(id)
    clearDraft(id, readDraft(id))
    plans.value = plans.value.filter((plan) => plan.id !== id)
    selectedId.value = null
    versions.value = []
    matches.value = null
    archiveOpen.value = false
    notice.value = t('accountMonitor.archived')
    const first = plans.value[0]
    if (first) await choosePlan(first.id)
  } catch (err) {
    archiveOpen.value = false
    error.value = (err as Error).message
  } finally {
    archiving.value = false
  }
}

async function showMatches(nextMode: 'history' | 'run', offset: number, target: number | null = null) {
  if (selectedId.value === null) return
  const id = selectedId.value
  const request = ++matchRequest
  checking.value = true
  error.value = ''
  try {
    const data = nextMode === 'history'
      ? await listPlanMatches(id, offset, pageSize)
      : await evaluateMonitoringPlan(id, target, offset, pageSize)
    if (request === matchRequest && selectedId.value === id) {
      mode.value = nextMode
      matches.value = data
      evaluatedAccountId.value = target
      return data
    }
  } catch (err) {
    if (request === matchRequest && selectedId.value === id) error.value = (err as Error).message
  } finally {
    if (request === matchRequest) checking.value = false
  }
}

async function runPlan() {
  const text = String(accountId.value).trim()
  const target = text ? Number(text) : null
  auditOpen.value = false
  const data = await showMatches('run', 0, target)
  if (!data) return
  singleResult.value = target === null ? null : data.items[0] ?? null
  if (target === null) candidatesRevision.value++
}

function toggleAudit() {
  auditOpen.value = !auditOpen.value
  if (auditOpen.value && !matches.value) void showMatches('history', 0)
}

onMounted(() => {
  window.addEventListener('storage', onStorage)
  void load()
})
onUnmounted(() => window.removeEventListener('storage', onStorage))
</script>

<template>
  <div class="space-y-5">
    <header class="flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 class="text-2xl font-bold tracking-tight">{{ t('accountMonitor.plansTitle') }}</h1>
        <p class="mt-1 text-sm text-muted-foreground">{{ t('accountMonitor.plansDescription') }}</p>
      </div>
      <div class="flex flex-wrap gap-2">
        <Button variant="outline" @click="notificationOpen = true"><Bell />{{ t('accountMonitor.notifications.title') }}</Button>
        <Button :disabled="!fields.length || loading" @click="editPlan(null)"><Plus />{{ t(draftFlags[draftKey(null)] ? 'accountMonitor.continueDraft' : 'accountMonitor.addPlan') }}</Button>
      </div>
    </header>
    <p v-if="error" class="app-alert-error whitespace-pre-line" role="alert">{{ error }}</p>
    <p v-if="notice" class="text-sm text-emerald-700 dark:text-emerald-400" role="status">{{ notice }}</p>

    <div class="grid gap-4 xl:grid-cols-[minmax(14rem,18rem)_minmax(0,1fr)]">
      <aside class="app-surface self-start p-3" :aria-label="t('accountMonitor.plansTitle')">
        <p v-if="loading || !plans.length" class="p-3 text-sm text-muted-foreground">
          {{ t(loading ? 'common.loading' : 'accountMonitor.noPlans') }}
        </p>
        <ul v-else class="space-y-1">
          <li v-for="plan in plans" :key="plan.id">
            <button
              type="button"
              class="w-full rounded-xl border px-3 py-2 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              :class="plan.id === selectedId ? 'border-primary/40 bg-primary/10' : 'border-transparent hover:bg-muted'"
              :aria-pressed="plan.id === selectedId"
              @click="choosePlan(plan.id)"
            >
              <span class="block break-words text-sm font-semibold">{{ plan.name }}</span>
              <span class="mt-1 block break-words text-xs text-muted-foreground">{{ taskLabel(plan.task_id) }} · {{ t('accountMonitor.version', { version: plan.version }) }}</span>
            </button>
          </li>
        </ul>
      </aside>

      <div v-if="selectedPlan" class="min-w-0 space-y-4">
        <section class="app-surface space-y-4 p-4 sm:p-5">
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div class="min-w-0">
              <h2 class="break-words text-lg font-semibold">{{ selectedPlan.name }}</h2>
              <p class="mt-1 break-words text-sm text-muted-foreground">
                {{ taskLabel(selectedPlan.task_id) }} · {{ t('accountMonitor.version', { version: selectedPlan.version }) }} · {{ t(`accountMonitor.policy.${selectedPlan.unknown_policy}`) }}
              </p>
            </div>
            <div class="flex flex-wrap gap-2">
              <Button variant="outline" size="sm" @click="editPlan(selectedPlan)">{{ t(draftFlags[draftKey(selectedPlan.id)] ? 'accountMonitor.continueDraft' : 'common.edit') }}</Button>
              <Button variant="ghost" size="sm" class="text-destructive" @click="archiveOpen = true">{{ t('accountMonitor.archivePlan') }}</Button>
            </div>
          </div>

          <form class="flex flex-wrap items-end gap-2 border-t pt-4" @submit.prevent="runPlan">
            <label class="min-w-40 flex-1 space-y-1 text-sm font-medium sm:max-w-xs">
              <span>{{ t('accountMonitor.accountSelection') }}</span>
              <Input v-model="accountId" type="number" min="1" step="1" list="screening-accounts" :placeholder="t('accountMonitor.allAccounts')" />
              <datalist id="screening-accounts">
                <option v-for="account in accounts" :key="account.id" :value="account.id">{{ account.title ?? account.platform_item_id ?? t('accountMonitor.accountId', { id: account.id }) }}</option>
              </datalist>
            </label>
            <Button type="submit" :disabled="checking"><Play />{{ t(checking ? 'accountMonitor.checking' : 'accountMonitor.check') }}</Button>
          </form>
          <p class="text-xs text-muted-foreground">{{ t('accountMonitor.accountSelectionHint') }}</p>

          <details v-if="versions.length" class="rounded-xl border p-3 text-sm">
            <summary class="cursor-pointer font-medium">{{ t('accountMonitor.versionHistory') }}</summary>
            <div class="mt-2 divide-y">
              <details v-for="version in versions" :key="version.version" class="py-2">
                <summary class="cursor-pointer">
                  {{ t('accountMonitor.version', { version: version.version }) }} · {{ t(`accountMonitor.policy.${version.unknown_policy}`) }}
                  <span v-if="version.version === selectedPlan.version" class="ml-2 rounded bg-primary/10 px-1.5 py-0.5 text-xs text-primary">{{ t('accountMonitor.currentVersion') }}</span>
                </summary>
                <p v-if="version.preferred_skins.length" class="mt-2 text-sm">{{ t('accountMonitor.preferredSkins') }} · {{ version.preferred_skins.join('、') }}</p>
                <pre v-if="version.rule" class="mt-2 max-h-60 overflow-auto rounded-md bg-muted p-2 text-xs">{{ JSON.stringify(version.rule, null, 2) }}</pre>
              </details>
            </div>
          </details>
        </section>

        <CurrentPlanCandidates v-if="!singleResult" :key="candidatesRevision" :plan-id="selectedPlan.id" :version="selectedPlan.version" />
        <section v-else class="app-surface space-y-3 p-4 sm:p-5" aria-live="polite">
          <h2 class="font-semibold">{{ t('accountMonitor.singleScreening', { id: singleResult.account_id }) }}</h2>
          <p v-if="singleResult.result === 'match'" class="text-sm font-semibold">{{ singleResult.account_title ?? t('accountMonitor.accountId', { id: singleResult.account_id }) }}</p>
          <p v-else class="text-sm text-muted-foreground">{{ t(singleResult.result === 'review' ? 'accountMonitor.singlePending' : 'accountMonitor.singleNoMatch') }}</p>
        </section>
        <section class="app-surface space-y-3 p-4 sm:p-5">
          <button type="button" class="flex items-center gap-2 text-sm font-medium text-primary" :aria-expanded="auditOpen"
            aria-controls="plan-screening-audit" @click="toggleAudit">
            <ListFilter class="size-4" />{{ t('accountMonitor.screeningAudit') }}
          </button>
          <div v-if="auditOpen" id="plan-screening-audit" class="space-y-3">
            <header class="flex flex-wrap items-center justify-between gap-2">
              <h2 class="font-semibold">{{ t(mode === 'run' ? 'accountMonitor.runResults' : 'accountMonitor.matchHistory') }}</h2>
              <Button v-if="mode === 'run'" variant="outline" size="sm" :disabled="checking" @click="showMatches('history', 0)">{{ t('accountMonitor.matchHistory') }}</Button>
            </header>
            <p v-if="checking" class="py-5 text-sm text-muted-foreground">{{ t('common.loading') }}</p>
            <p v-else-if="!matches || !matches.items.length" class="py-5 text-sm text-muted-foreground">
              {{ t(mode === 'run' ? 'accountMonitor.noEvaluationAccounts' : 'accountMonitor.noMatches') }}
            </p>
            <ul v-else class="divide-y">
              <li v-for="(match, index) in matches.items" :key="`${match.account_id}-${match.version}-${index}`" class="space-y-2 py-3">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <p class="min-w-0 break-words text-sm font-semibold">{{ match.account_title ?? t('accountMonitor.accountId', { id: match.account_id }) }}</p>
                  <span class="rounded-full px-2.5 py-1 text-xs font-semibold" :class="outcomeClass[match.result]">{{ t(`accountMonitor.result.${match.result}`) }}</span>
                </div>
                <p class="text-xs text-muted-foreground">
                  {{ t('accountMonitor.version', { version: match.version }) }} · {{ t(`accountMonitor.truth.${match.truth}`) }}
                  <span v-if="match.evaluated_at"> · {{ formatDateTime(match.evaluated_at, { dateStyle: 'short', timeStyle: 'short' }) }}</span>
                </p>
                <p v-for="pref in match.reasons.filter(r => r.field === 'preferred_skins')" :key="pref.path"
                  class="text-xs" :class="pref.truth === 'true' ? 'font-medium text-emerald-700 dark:text-emerald-300' : 'text-muted-foreground'">{{ pref.message }}</p>
                <details v-if="match.reasons.some(r => r.field !== 'preferred_skins')" class="text-sm">
                  <summary class="cursor-pointer text-primary">{{ t('accountMonitor.reasons') }}</summary>
                  <ul class="mt-2 space-y-1 border-l-2 pl-3">
                    <li v-for="reason in match.reasons.filter(r => r.field !== 'preferred_skins')" :key="reason.path" class="break-words text-xs">
                      <span class="font-medium">{{ t(`accountMonitor.truth.${reason.truth}`) }}</span>
                      <span v-if="reason.field"> · {{ ruleFieldLabel(reason.field) }}</span>
                      <span class="text-muted-foreground"> · {{ reason.message }}</span>
                    </li>
                  </ul>
                </details>
              </li>
            </ul>
            <footer v-if="matches && matches.total > 0" class="flex flex-wrap items-center justify-between gap-3 border-t pt-3">
              <p class="text-xs text-muted-foreground">{{ t('accountMonitor.page', { from: matches.offset + 1, to: Math.min(matches.offset + matches.limit, matches.total), total: matches.total }) }}</p>
              <div class="flex gap-2">
                <Button variant="outline" size="sm" :disabled="checking || matches.offset === 0" @click="showMatches(mode, Math.max(0, matches.offset - matches.limit), evaluatedAccountId)">{{ t('accountMonitor.previous') }}</Button>
                <Button variant="outline" size="sm" :disabled="checking || matches.offset + matches.limit >= matches.total" @click="showMatches(mode, matches.offset + matches.limit, evaluatedAccountId)">{{ t('accountMonitor.next') }}</Button>
              </div>
            </footer>
          </div>
        </section>
      </div>
    </div>

    <Dialog :open="editorOpen" @update:open="(open) => { if (!saving) editorOpen = open }">
      <DialogContent class="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-3xl overflow-y-auto rounded-xl">
        <DialogHeader>
          <DialogTitle>{{ t(editedId === null ? 'accountMonitor.addPlan' : 'accountMonitor.editPlan') }}</DialogTitle>
          <DialogDescription>{{ t(draftError ? 'accountMonitor.draftUnavailable' : 'accountMonitor.draftHint') }}</DialogDescription>
          <p v-if="versionChanged" class="text-sm text-amber-700">{{ t('accountMonitor.draftVersionChanged') }}</p>
        </DialogHeader>
        <form class="space-y-4" @submit.prevent="savePlan">
          <p v-if="editorError" class="app-alert-error whitespace-pre-line" role="alert">{{ editorError }}</p>
          <fieldset :disabled="saving" class="grid gap-3 sm:grid-cols-2">
            <label class="space-y-1 text-sm font-medium sm:col-span-2">
              <span>{{ t('accountMonitor.planName') }}</span>
              <Input v-model="name" required />
            </label>
            <label class="space-y-1 text-sm font-medium">
              <span>{{ t('accountMonitor.planTask') }}</span>
              <select v-model="taskId" :class="selectClass">
                <option :value="null">{{ t('accountMonitor.standalone') }}</option>
                <option v-for="task in availableTasks" :key="task.id" :value="task.id">{{ task.task_name }}</option>
              </select>
            </label>
            <label class="space-y-1 text-sm font-medium">
              <span>{{ t('accountMonitor.unknownPolicy') }}</span>
              <select v-model="unknownPolicy" :class="selectClass">
                <option v-for="policy in policies" :key="policy" :value="policy">{{ t(`accountMonitor.policy.${policy}`) }}</option>
              </select>
            </label>
          </fieldset>
          <fieldset :disabled="saving" class="min-w-0 space-y-2">
            <legend class="font-semibold">{{ t('accountMonitor.rules') }}</legend>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <p class="text-xs text-muted-foreground">{{ t(editorMode === 'quick' ? 'accountMonitor.quickHint' : 'accountMonitor.advancedHint') }}</p>
              <Button type="button" size="sm" variant="outline" :disabled="!canUseQuick" @click="switchMode">
                {{ t(editorMode === 'quick' ? 'accountMonitor.advancedMode' : 'accountMonitor.quickMode') }}
              </Button>
            </div>
            <PlanQuickFilters v-if="editorMode === 'quick'" v-model="quickFilters" v-model:preferred-skins="preferredSkins" />
            <template v-else-if="rule">
              <AccountRuleEditor v-model="rule" :fields="fields" />
              <label class="block text-sm">{{ t('accountMonitor.preferredSkins') }}
                <textarea v-model="preferredSkins" class="mt-1 w-full rounded-md border bg-background p-2" :placeholder="t('accountMonitor.filterTermsHint')" />
              </label>
            </template>
            <p v-if="preferredNames.length && !submittedRule" class="text-sm text-muted-foreground">{{ t('accountMonitor.preferencesOnly') }}</p>
          </fieldset>
          <DialogFooter>
            <Button v-if="draftFlags[draftKey(editedId)]" type="button" variant="ghost" :disabled="saving" @click="discardDraft">{{ t('accountMonitor.discardDraft') }}</Button>
            <Button type="button" variant="outline" :disabled="saving" @click="editorOpen = false">{{ t('accountMonitor.closeEditor') }}</Button>
            <Button type="submit" :disabled="saving">{{ t(saving ? 'common.saving' : 'common.save') }}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>

    <Dialog v-model:open="archiveOpen">
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{{ t('accountMonitor.archivePlan') }}</DialogTitle>
          <DialogDescription v-if="selectedPlan">{{ t('accountMonitor.archivePlanDescription', { name: selectedPlan.name }) }}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" :disabled="archiving" @click="archiveOpen = false">{{ t('common.cancel') }}</Button>
          <Button variant="destructive" :disabled="archiving" @click="archivePlan">{{ t('common.delete') }}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <AccountNotificationPanel v-if="notificationOpen" v-model:open="notificationOpen" :plan="selectedPlan" />
  </div>
</template>
