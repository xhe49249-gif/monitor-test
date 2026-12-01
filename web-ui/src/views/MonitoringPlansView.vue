<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Bell, ListFilter, Play, Plus } from 'lucide-vue-next'
import { useI18n } from 'vue-i18n'
import { getAllTasks } from '@/api/tasks'
import {
  archiveMonitoringPlan, evaluateMonitoringPlan, getRuleFields, listGameAccounts, listMonitoringPlans,
  listPlanMatches, listPlanVersions, saveMonitoringPlan,
} from '@/api/accountMonitor'
import AccountRuleEditor from '@/components/AccountRuleEditor.vue'
import AccountNotificationPanel from '@/components/AccountNotificationPanel.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { formatDateTime } from '@/i18n'
import { newAccountCondition } from '@/lib/accountRuleEditor'
import type { Task } from '@/types/task'
import type {
  AccountRule, GameAccount, MatchOutcome, MatchPage, MonitoringPlan, PlanVersion, RuleField, UnknownPolicy,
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

function taskLabel(id: number | null) {
  if (id === null) return t('accountMonitor.standalone')
  return tasks.value.find((task) => task.id === id)?.task_name ?? t('accountMonitor.otherTask', { id })
}

function ruleFieldLabel(name: string) {
  const key = `accountMonitor.field.${name}`
  return te(key) ? t(key) : (fields.value.find((field) => field.name === name)?.label ?? name)
}

async function choosePlan(id: number) {
  selectedId.value = id
  versions.value = []
  matches.value = null
  mode.value = 'history'
  accountId.value = ''
  error.value = ''
  try {
    const [planVersions, planMatches] = await Promise.all([listPlanVersions(id), listPlanMatches(id, 0, pageSize)])
    if (selectedId.value === id) {
      versions.value = planVersions
      matches.value = planMatches
    }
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
  rule.value = plan ? JSON.parse(JSON.stringify(plan.rule)) : { type: 'and', children: [newAccountCondition(fields.value[0])] }
  editorError.value = ''
  editorOpen.value = true
}

async function savePlan() {
  if (!rule.value || !name.value.trim()) return
  saving.value = true
  editorError.value = ''
  try {
    const saved = await saveMonitoringPlan({
      name: name.value.trim(), task_id: taskId.value, unknown_policy: unknownPolicy.value, rule: rule.value,
    }, editedId.value)
    const index = plans.value.findIndex((plan) => plan.id === saved.id)
    if (index === -1) plans.value.push(saved)
    else plans.value[index] = saved
    editorOpen.value = false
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
  checking.value = true
  error.value = ''
  try {
    const data = nextMode === 'history'
      ? await listPlanMatches(id, offset, pageSize)
      : await evaluateMonitoringPlan(id, target, offset, pageSize)
    if (selectedId.value === id) {
      mode.value = nextMode
      matches.value = data
      evaluatedAccountId.value = target
    }
  } catch (err) {
    if (selectedId.value === id) error.value = (err as Error).message
  } finally {
    checking.value = false
  }
}

function runPlan() {
  const text = String(accountId.value).trim()
  return showMatches('run', 0, text ? Number(text) : null)
}

onMounted(load)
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
        <Button :disabled="!fields.length || loading" @click="editPlan(null)"><Plus />{{ t('accountMonitor.addPlan') }}</Button>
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
              <Button variant="outline" size="sm" @click="editPlan(selectedPlan)">{{ t('common.edit') }}</Button>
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
                <pre class="mt-2 max-h-60 overflow-auto rounded-md bg-muted p-2 text-xs">{{ JSON.stringify(version.rule, null, 2) }}</pre>
              </details>
            </div>
          </details>
        </section>

        <section class="app-surface space-y-3 p-4 sm:p-5">
          <header class="flex flex-wrap items-center justify-between gap-2">
            <h2 class="flex items-center gap-2 font-semibold"><ListFilter class="size-4 text-primary" />{{ t(mode === 'run' ? 'accountMonitor.runResults' : 'accountMonitor.matchHistory') }}</h2>
            <Button v-if="mode === 'run'" variant="outline" size="sm" :disabled="checking" @click="showMatches('history', 0)">{{ t('accountMonitor.matchHistory') }}</Button>
          </header>
          <p v-if="!matches || !matches.items.length" class="py-5 text-sm text-muted-foreground">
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
              <details v-if="match.reasons.length" class="text-sm">
                <summary class="cursor-pointer text-primary">{{ t('accountMonitor.reasons') }}</summary>
                <ul class="mt-2 space-y-1 border-l-2 pl-3">
                  <li v-for="reason in match.reasons" :key="reason.path" class="break-words text-xs">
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
        </section>
      </div>
    </div>

    <Dialog v-model:open="editorOpen">
      <DialogContent class="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-3xl overflow-y-auto rounded-xl">
        <DialogHeader>
          <DialogTitle>{{ t(editedId === null ? 'accountMonitor.addPlan' : 'accountMonitor.editPlan') }}</DialogTitle>
          <DialogDescription>{{ t('accountMonitor.plansDescription') }}</DialogDescription>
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
            <legend class="mb-2 font-semibold">{{ t('accountMonitor.rules') }}</legend>
            <AccountRuleEditor v-if="rule" v-model="rule" :fields="fields" />
          </fieldset>
          <DialogFooter>
            <Button type="button" variant="outline" :disabled="saving" @click="editorOpen = false">{{ t('common.cancel') }}</Button>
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
