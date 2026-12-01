<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getGameAccountObservationRaw, listGameAccountObservations } from '@/api/accountMonitor'
import { formatDateTime } from '@/i18n'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import type { AccountObservation, AccountObservationRaw, GameAccount } from '@/types/accountMonitor'

const props = defineProps<{ account: GameAccount | null }>()
const open = defineModel<boolean>('open', { required: true })
const { t } = useI18n()
const pageSize = 12
const items = ref<AccountObservation[]>([])
const offset = ref(0)
const total = ref(0)
const loading = ref(false)
const error = ref('')
const raw = ref<AccountObservationRaw | null>(null)
const selectedObservation = ref<number | null>(null)
const loadingRaw = ref(false)
const rawError = ref('')
let pageRequest = 0
let rawRequest = 0

const description = computed(() => {
  const account = props.account
  if (!account) return ''
  return t('accountMonitor.history.description', {
    platform: t(`accountMonitor.platform.${account.platform}`),
    name: account.title ?? account.platform_item_id ?? t('accountMonitor.accountId', { id: account.id }),
  })
})

function clearRaw() {
  rawRequest += 1
  raw.value = null
  rawError.value = ''
  selectedObservation.value = null
  loadingRaw.value = false
}

async function loadPage(nextOffset: number) {
  const id = props.account?.id
  if (id === undefined) return
  const request = ++pageRequest
  clearRaw()
  loading.value = true
  error.value = ''
  try {
    const page = await listGameAccountObservations(id, nextOffset, pageSize)
    if (request !== pageRequest || !open.value || props.account?.id !== id) return
    items.value = page.items
    total.value = page.total
    offset.value = nextOffset
  } catch (err) {
    if (request === pageRequest) error.value = (err as Error).message
  } finally {
    if (request === pageRequest) loading.value = false
  }
}

async function viewRaw(observation: AccountObservation) {
  const id = props.account?.id
  if (id === undefined) return
  const request = ++rawRequest
  selectedObservation.value = observation.observation_id
  raw.value = null
  rawError.value = ''
  loadingRaw.value = true
  try {
    const source = await getGameAccountObservationRaw(id, observation.observation_id)
    if (request === rawRequest && open.value && props.account?.id === id) raw.value = source
  } catch (err) {
    if (request === rawRequest) rawError.value = (err as Error).message
  } finally {
    if (request === rawRequest) loadingRaw.value = false
  }
}

watch(() => [open.value, props.account?.id, props.account?.observation_id] as const, ([isOpen]) => {
  pageRequest += 1
  clearRaw()
  items.value = []
  total.value = 0
  offset.value = 0
  error.value = ''
  loading.value = false
  if (isOpen && props.account) void loadPage(0)
}, { immediate: true })

function recordedTime(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : formatDateTime(date, { dateStyle: 'medium', timeStyle: 'medium' })
}

function hasOriginalLink(url: string | null): url is string {
  return url !== null && /^https?:\/\//i.test(url)
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent class="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-3xl overflow-y-auto rounded-xl">
      <DialogHeader>
        <DialogTitle>{{ t('accountMonitor.history.title') }}</DialogTitle>
        <DialogDescription>{{ description }}</DialogDescription>
      </DialogHeader>

      <p v-if="error" class="app-alert-error whitespace-pre-line" role="alert">{{ error }}</p>
      <p v-if="loading" class="text-sm text-muted-foreground" role="status">{{ t('common.loading') }}</p>
      <p v-else-if="!error && !items.length" class="text-sm text-muted-foreground">{{ t('accountMonitor.history.empty') }}</p>

      <div v-if="items.length" class="max-h-64 overflow-auto rounded-lg border" :aria-busy="loading">
        <table class="w-full min-w-[27rem] text-left text-sm" :aria-label="t('accountMonitor.history.title')">
          <thead class="sticky top-0 border-b bg-background text-xs text-muted-foreground">
            <tr>
              <th scope="col" class="px-3 py-2">{{ t('accountMonitor.history.receivedAt') }}</th>
              <th scope="col" class="px-3 py-2">{{ t('accountMonitor.field.price') }}</th>
              <th scope="col" class="px-3 py-2">{{ t('accountMonitor.field.status') }}</th>
              <th scope="col" class="px-3 py-2"><span class="sr-only">{{ t('accountMonitor.history.viewRaw') }}</span></th>
            </tr>
          </thead>
          <tbody class="divide-y">
            <tr v-for="item in items" :key="item.observation_id" :class="selectedObservation === item.observation_id ? 'bg-muted/60' : ''">
              <td class="px-3 py-2">
                <div class="tabular-nums">{{ recordedTime(item.received_at) }}</div>
                <div class="text-xs text-muted-foreground">
                  {{ t('accountMonitor.history.observation', { id: item.observation_id }) }} · {{ t(`accountMonitor.inputMethod.${item.input_method}`) }}
                </div>
              </td>
              <td class="px-3 py-2 font-medium tabular-nums">{{ item.price === null ? t('common.unknown') : `¥${item.price}` }}</td>
              <td class="break-words px-3 py-2">{{ item.status ?? t('common.unknown') }}</td>
              <td class="px-3 py-2 text-right">
                <Button size="sm" variant="outline" type="button" :aria-pressed="selectedObservation === item.observation_id" :disabled="loading" @click="viewRaw(item)">
                  {{ t('accountMonitor.history.viewRaw') }}
                </Button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="total > pageSize" class="flex flex-wrap items-center justify-between gap-2 text-sm">
        <p class="text-muted-foreground">{{ t('accountMonitor.page', { from: offset + 1, to: Math.min(offset + pageSize, total), total }) }}</p>
        <div class="flex gap-2">
          <Button variant="outline" size="sm" type="button" :disabled="loading || offset === 0" @click="loadPage(offset - pageSize)">{{ t('accountMonitor.previous') }}</Button>
          <Button variant="outline" size="sm" type="button" :disabled="loading || offset + pageSize >= total" @click="loadPage(offset + pageSize)">{{ t('accountMonitor.next') }}</Button>
        </div>
      </div>

      <p v-if="loadingRaw" class="text-sm text-muted-foreground" role="status">{{ t('common.loading') }}</p>
      <p v-if="rawError" class="app-alert-error whitespace-pre-line" role="alert">{{ rawError }}</p>
      <section v-if="raw" class="min-w-0 space-y-3 border-t pt-3">
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h3 class="font-semibold">{{ t('accountMonitor.history.rawTitle', { id: raw.observation_id }) }}</h3>
            <p class="mt-1 text-xs text-muted-foreground">
              {{ raw.raw_format.toUpperCase() }} · {{ t('accountMonitor.history.sourceRow', { row: raw.input_row }) }}
              <span v-if="raw.source"> · {{ raw.source }}</span>
            </p>
          </div>
          <a v-if="hasOriginalLink(raw.url)" :href="raw.url" class="text-sm text-primary underline-offset-4 hover:underline" target="_blank" rel="noopener noreferrer">{{ t('accountMonitor.listingLink') }}</a>
        </div>
        <pre class="max-h-72 overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 text-xs">{{ raw.raw_content }}</pre>
        <details v-if="raw.field_sources && Object.keys(raw.field_sources).length" class="text-sm">
          <summary class="cursor-pointer font-medium">{{ t('accountMonitor.history.fieldSources') }}</summary>
          <pre class="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 text-xs">{{ JSON.stringify(raw.field_sources, null, 2) }}</pre>
        </details>
        <details v-if="raw.field_conflicts && Object.keys(raw.field_conflicts).length" class="text-sm">
          <summary class="cursor-pointer font-medium">{{ t('accountMonitor.history.fieldConflicts') }}</summary>
          <pre class="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-all rounded-lg border bg-muted/30 p-3 text-xs">{{ JSON.stringify(raw.field_conflicts, null, 2) }}</pre>
        </details>
      </section>
    </DialogContent>
  </Dialog>
</template>
