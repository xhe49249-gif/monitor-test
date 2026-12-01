<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { http } from '@/lib/http'
import { Button } from '@/components/ui/button'

type Candidate = { account_id: number; title: string | null; price: string | null; url: string | null; preferences: string[] }
type Page = { items: Candidate[]; total: number; offset: number; limit: number }
const props = defineProps<{ planId: number; version: number }>()
const { t } = useI18n()
const result = ref<Page | null>(null)
const busy = ref(false)
const error = ref('')
let sequence = 0

async function load(offset: number) {
  const request = ++sequence
  busy.value = true
  error.value = ''
  try {
    const page: Page = await http(`/api/monitoring-plans/${props.planId}/candidates`, { params: { offset, limit: 25 } })
    if (sequence === request) {
      if (offset && !page.items.length) return void load(Math.max(0, Math.floor((page.total - 1) / 25) * 25))
      result.value = page
    }
  } catch (err) {
    if (sequence === request) error.value = (err as Error).message
  } finally {
    if (sequence === request) busy.value = false
  }
}
watch(() => [props.planId, props.version], () => { result.value = null; void load(0) }, { immediate: true })
onUnmounted(() => { sequence++ })
</script>

<template>
  <section class="app-surface space-y-3 p-4 sm:p-5">
    <div class="flex items-center justify-between gap-2">
      <h2 class="font-semibold">{{ t('accountMonitor.currentCandidates') }} <span v-if="result">({{ result.total }})</span></h2>
      <Button size="sm" variant="outline" :disabled="busy" @click="load(0)">{{ t('accountMonitor.refreshCandidates') }}</Button>
    </div>
    <p v-if="error" role="alert" class="text-sm text-destructive">{{ error }}</p>
    <p v-else-if="!result || !result.total" class="text-sm text-muted-foreground">{{ t(busy ? 'common.loading' : 'accountMonitor.noCandidates') }}</p>
    <ul v-else class="divide-y">
      <li v-for="item in result.items" :key="item.account_id" class="py-2 text-sm">
        <span v-if="item.price !== null" class="mr-2 font-semibold">¥{{ item.price }}</span>
        <a v-if="item.url" :href="item.url" target="_blank" rel="noopener noreferrer" class="text-primary underline">{{ item.title || t('accountMonitor.accountId', { id: item.account_id }) }}</a>
        <span v-else>{{ item.title || t('accountMonitor.accountId', { id: item.account_id }) }}</span>
        <p v-for="pref in item.preferences" :key="pref" class="mt-1 text-xs text-muted-foreground">{{ pref }}</p>
      </li>
    </ul>
    <div v-if="result && result.total > result.limit" class="flex items-center gap-2">
      <Button size="sm" variant="outline" :disabled="busy || !result.offset" @click="load(result.offset-result.limit)">{{ t('accountMonitor.previous') }}</Button>
      <Button size="sm" variant="outline" :disabled="busy || result.offset+result.limit >= result.total" @click="load(result.offset+result.limit)">{{ t('accountMonitor.next') }}</Button>
    </div>
  </section>
</template>
