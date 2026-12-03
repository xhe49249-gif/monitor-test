<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  accountNotificationFields, getAccountNotificationDelivery, getAccountNotificationSettings, getAccountPlanNotificationSettings,
  listAccountNotificationEvents, retryAccountNotification, saveAccountNotificationSettings,
  saveAccountPlanNotificationSettings, setAccountNotificationDeliveryPaused,
} from '@/api/accountNotifications'
import type {
  AccountNotificationDeliveryState, AccountNotificationEvent, AccountNotificationSettings, AccountPlanNotificationSettings,
} from '@/api/accountNotifications'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { formatDateTime } from '@/i18n'
import type { MonitoringPlan } from '@/types/accountMonitor'

const props = defineProps<{ plan?: MonitoringPlan }>()
const open = defineModel<boolean>('open', { required: true })
const { t } = useI18n()
const pageSize = 20
const thresholds = ['min_drop_amount', 'min_drop_percent', 'target_price'] as const
type Threshold = typeof thresholds[number]
type PlanForm = Omit<AccountPlanNotificationSettings, Threshold> & Record<Threshold, string>

const global = ref<AccountNotificationSettings | null>(null)
const globalBusy = ref(false)
const globalError = ref('')
const globalSaved = ref(false)
const delivery = ref<AccountNotificationDeliveryState | null>(null)
const deliveryBusy = ref(false)
const deliveryError = ref('')
const planForm = ref<PlanForm | null>(null)
const planBusy = ref(false)
const planError = ref('')
const planSaved = ref(false)
const events = ref<AccountNotificationEvent[]>([])
const offset = ref(0)
const total = ref(0)
const eventsBusy = ref(false)
const eventsError = ref('')
const retryQueued = ref(false)

function editPlanSettings(settings: AccountPlanNotificationSettings): PlanForm {
  return {
    ...settings,
    min_drop_amount: settings.min_drop_amount ?? '',
    min_drop_percent: settings.min_drop_percent ?? '',
    target_price: settings.target_price ?? '',
  }
}

async function loadGlobal() {
  globalBusy.value = true
  globalError.value = ''
  try {
    global.value = await getAccountNotificationSettings()
  } catch (err) {
    globalError.value = (err as Error).message
  } finally {
    globalBusy.value = false
  }
}

async function saveGlobal() {
  if (!global.value) return
  globalBusy.value = true
  globalError.value = ''
  globalSaved.value = false
  try {
    global.value = await saveAccountNotificationSettings(global.value)
    globalSaved.value = true
  } catch (err) {
    globalError.value = (err as Error).message
  } finally {
    globalBusy.value = false
  }
}

async function updateDelivery(paused?: boolean) {
  deliveryBusy.value = true
  deliveryError.value = ''
  try {
    delivery.value = paused === undefined
      ? await getAccountNotificationDelivery()
      : await setAccountNotificationDeliveryPaused(paused)
  } catch (err) {
    deliveryError.value = (err as Error).message
  } finally {
    deliveryBusy.value = false
  }
}

async function loadPlan(planId?: number) {
  planForm.value = null
  planError.value = ''
  planSaved.value = false
  if (planId === undefined) return
  planBusy.value = true
  try {
    const settings = await getAccountPlanNotificationSettings(planId)
    if (props.plan?.id === planId) planForm.value = editPlanSettings(settings)
  } catch (err) {
    if (props.plan?.id === planId) planError.value = (err as Error).message
  } finally {
    if (props.plan?.id === planId) planBusy.value = false
  }
}

async function savePlan() {
  const planId = props.plan?.id
  const form = planForm.value
  if (planId === undefined || form === null) return
  planBusy.value = true
  planError.value = ''
  planSaved.value = false
  try {
    const settings = await saveAccountPlanNotificationSettings(planId, {
      ...form,
      min_drop_amount: form.min_drop_amount.trim() || null,
      min_drop_percent: form.min_drop_percent.trim() || null,
      target_price: form.target_price.trim() || null,
    })
    if (props.plan?.id === planId) {
      planForm.value = editPlanSettings(settings)
      planSaved.value = true
    }
  } catch (err) {
    if (props.plan?.id === planId) planError.value = (err as Error).message
  } finally {
    if (props.plan?.id === planId) planBusy.value = false
  }
}

async function loadEvents(nextOffset: number) {
  eventsBusy.value = true
  eventsError.value = ''
  retryQueued.value = false
  try {
    const page = await listAccountNotificationEvents(nextOffset, pageSize)
    events.value = page.items
    offset.value = nextOffset
    total.value = page.total
  } catch (err) {
    eventsError.value = (err as Error).message
  } finally {
    eventsBusy.value = false
  }
}

async function retry(eventId: number) {
  eventsBusy.value = true
  eventsError.value = ''
  retryQueued.value = false
  try {
    const event = await retryAccountNotification(eventId)
    events.value = events.value.map((item) => item.id === event.id ? event : item)
    retryQueued.value = true
  } catch (err) {
    eventsError.value = (err as Error).message
  } finally {
    eventsBusy.value = false
  }
}

watch(() => props.plan?.id, loadPlan, { immediate: true })
onMounted(() => {
  void loadGlobal()
  void updateDelivery()
  void loadEvents(0)
})
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent class="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-3xl overflow-y-auto rounded-xl">
      <DialogHeader>
        <DialogTitle>{{ t('accountMonitor.notifications.title') }}</DialogTitle>
        <DialogDescription>{{ t('accountMonitor.notifications.description') }}</DialogDescription>
      </DialogHeader>

      <section class="space-y-3 rounded-xl border p-4" aria-labelledby="account-notification-global-title">
        <h3 id="account-notification-global-title" class="font-semibold">{{ t('accountMonitor.notifications.global') }}</h3>
        <p v-if="globalError" class="app-alert-error whitespace-pre-line" role="alert">{{ globalError }}</p>
        <form v-if="global" class="space-y-3" @submit.prevent="saveGlobal">
          <label class="flex items-center gap-3 text-sm" for="account-notification-global-enabled">
            <Switch id="account-notification-global-enabled" v-model="global.enabled" :disabled="globalBusy" />
            {{ t('accountMonitor.notifications.enableGlobal') }}
          </label>
          <div class="flex flex-wrap items-center gap-3">
            <Button type="submit" size="sm" :disabled="globalBusy">{{ t('accountMonitor.notifications.saveGlobal') }}</Button>
            <p v-if="globalSaved" class="text-sm text-muted-foreground" role="status">{{ t('accountMonitor.completed') }}</p>
          </div>
        </form>
        <p v-else-if="globalBusy" class="text-sm text-muted-foreground">{{ t('common.loading') }}</p>
        <Button v-else variant="outline" size="sm" @click="loadGlobal">{{ t('common.refresh') }}</Button>
      </section>

      <section class="space-y-3 rounded-xl border p-4" aria-labelledby="account-notification-delivery-title">
        <h3 id="account-notification-delivery-title" class="font-semibold">{{ t('accountMonitor.notifications.delivery') }}</h3>
        <p class="text-sm text-muted-foreground">{{ t('accountMonitor.notifications.deliveryHint') }}</p>
        <p v-if="deliveryError" class="app-alert-error whitespace-pre-line" role="alert">{{ deliveryError }}</p>
        <p v-if="delivery" class="text-sm" role="status">
          {{ delivery.paused
            ? t(delivery.in_flight ? 'accountMonitor.notifications.deliveryDraining' : 'accountMonitor.notifications.deliveryPaused', { count: delivery.in_flight })
            : t('accountMonitor.notifications.deliveryActive') }}
        </p>
        <div class="flex flex-wrap gap-2">
          <Button v-if="delivery" type="button" size="sm" variant="outline" :disabled="deliveryBusy" @click="updateDelivery(!delivery.paused)">
            {{ t(delivery.paused ? 'accountMonitor.notifications.resumeDelivery' : 'accountMonitor.notifications.pauseDelivery') }}
          </Button>
          <Button type="button" size="sm" variant="outline" :disabled="deliveryBusy" @click="updateDelivery()">
            {{ t('common.refresh') }}
          </Button>
        </div>
      </section>

      <section class="space-y-3 rounded-xl border p-4" aria-labelledby="account-notification-plan-title">
        <h3 id="account-notification-plan-title" class="break-words font-semibold">
          {{ plan ? t('accountMonitor.notifications.planNamed', { name: plan.name }) : t('accountMonitor.notifications.plan') }}
        </h3>
        <p v-if="planError" class="app-alert-error whitespace-pre-line" role="alert">{{ planError }}</p>
        <form v-if="planForm" class="space-y-4" @submit.prevent="savePlan">
          <fieldset :disabled="planBusy" class="space-y-3">
            <label class="flex items-center gap-3 text-sm" for="account-notification-plan-enabled">
              <Switch id="account-notification-plan-enabled" v-model="planForm.enabled" :disabled="planBusy" />
              {{ t('accountMonitor.notifications.enablePlan') }}
            </label>
            <div class="grid gap-3 sm:grid-cols-2">
              <label class="flex items-center gap-3 text-sm" for="account-notification-first-match">
                <Switch id="account-notification-first-match" v-model="planForm.notify_first_match" :disabled="planBusy" />
                {{ t('accountMonitor.notifications.firstMatch') }}
              </label>
              <label class="flex items-center gap-3 text-sm" for="account-notification-price-drop">
                <Switch id="account-notification-price-drop" v-model="planForm.notify_price_drop" :disabled="planBusy" />
                {{ t('accountMonitor.notifications.priceDrop') }}
              </label>
            </div>
          </fieldset>

          <fieldset :disabled="planBusy" class="space-y-2 border-t pt-3">
            <div class="grid gap-3 sm:grid-cols-3">
              <label v-for="field in thresholds" :key="field" class="space-y-1 text-sm">
                <span>{{ t(`accountMonitor.notifications.${field}`) }}</span>
                <Input v-model="planForm[field]" type="text" inputmode="decimal" />
              </label>
            </div>
            <p class="text-xs text-muted-foreground">{{ t('accountMonitor.notifications.thresholdHint') }}</p>
          </fieldset>

          <fieldset :disabled="planBusy" class="space-y-2 border-t pt-3">
            <legend class="text-sm font-medium">{{ t('accountMonitor.notifications.importantFields') }}</legend>
            <p class="text-xs text-muted-foreground">{{ t('accountMonitor.notifications.importantFieldsHint') }}</p>
            <div class="grid grid-cols-2 gap-x-3 gap-y-2 sm:grid-cols-3">
              <label v-for="field in accountNotificationFields" :key="field" class="flex items-center gap-2 text-sm">
                <input v-model="planForm.important_fields" type="checkbox" :value="field" class="size-4 shrink-0 accent-primary" />
                {{ t(field === 'skins' ? 'accountMonitor.notifications.skinList' : `accountMonitor.field.${field}`) }}
              </label>
            </div>
          </fieldset>

          <div class="flex flex-wrap items-center gap-3">
            <Button type="submit" size="sm" :disabled="planBusy">{{ t('accountMonitor.notifications.savePlan') }}</Button>
            <p v-if="planSaved" class="text-sm text-muted-foreground" role="status">{{ t('accountMonitor.completed') }}</p>
          </div>
        </form>
        <p v-else-if="planBusy || !plan" class="text-sm text-muted-foreground">
          {{ t(planBusy ? 'common.loading' : 'accountMonitor.notifications.choosePlan') }}
        </p>
        <Button v-else variant="outline" size="sm" @click="loadPlan(plan?.id)">{{ t('common.refresh') }}</Button>
      </section>

      <section class="space-y-3 rounded-xl border p-4" aria-labelledby="account-notification-events-title">
        <header class="flex flex-wrap items-center justify-between gap-2">
          <h3 id="account-notification-events-title" class="font-semibold">{{ t('accountMonitor.notifications.events') }}</h3>
          <Button variant="outline" size="sm" :disabled="eventsBusy" @click="loadEvents(0)">{{ t('common.refresh') }}</Button>
        </header>
        <p v-if="eventsError" class="app-alert-error whitespace-pre-line" role="alert">{{ eventsError }}</p>
        <p v-if="retryQueued" class="text-sm text-muted-foreground" role="status">{{ t('accountMonitor.notifications.retryQueued') }}</p>
        <ul v-if="events.length" class="divide-y">
          <li v-for="event in events" :key="event.id" class="space-y-1 py-3 text-sm">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <p class="min-w-0 break-words font-medium">{{ event.title }}</p>
              <span class="rounded-full bg-muted px-2 py-1 text-xs" :class="event.status === 'failed' ? 'text-destructive' : 'text-muted-foreground'">
                {{ t(`accountMonitor.notifications.status.${event.status}`) }}
              </span>
            </div>
            <p class="text-xs text-muted-foreground">
              {{ t(`accountMonitor.notifications.eventType.${event.event_type}`) }} ·
              {{ t('accountMonitor.notifications.eventReference', { plan: event.plan_id, account: event.account_id }) }} ·
              {{ formatDateTime(event.created_at, { dateStyle: 'short', timeStyle: 'short' }) }} ·
              {{ t('accountMonitor.notifications.attempts', { count: event.attempt_count }) }}
            </p>
            <p v-if="event.last_error" class="break-words text-xs text-destructive">{{ event.last_error }}</p>
            <details>
              <summary class="cursor-pointer text-primary">{{ t('accountMonitor.notifications.eventBody') }}</summary>
              <p class="mt-1 whitespace-pre-wrap break-words text-xs text-muted-foreground">{{ event.body }}</p>
            </details>
            <Button v-if="event.status === 'failed'" variant="outline" size="sm" :disabled="eventsBusy" @click="retry(event.id)">
              {{ t('accountMonitor.notifications.retry') }}
            </Button>
          </li>
        </ul>
        <p v-else-if="!eventsError" class="text-sm text-muted-foreground">{{ t(eventsBusy ? 'common.loading' : 'accountMonitor.notifications.emptyEvents') }}</p>
        <div v-if="total > pageSize" class="flex flex-wrap items-center justify-between gap-2 border-t pt-3">
          <p class="text-xs text-muted-foreground">{{ t('accountMonitor.page', { from: offset + 1, to: Math.min(offset + pageSize, total), total }) }}</p>
          <div class="flex gap-2">
            <Button variant="outline" size="sm" :disabled="eventsBusy || offset === 0" @click="loadEvents(Math.max(0, offset - pageSize))">{{ t('accountMonitor.previous') }}</Button>
            <Button variant="outline" size="sm" :disabled="eventsBusy || offset + pageSize >= total" @click="loadEvents(offset + pageSize)">{{ t('accountMonitor.next') }}</Button>
          </div>
        </div>
      </section>
    </DialogContent>
  </Dialog>
</template>
