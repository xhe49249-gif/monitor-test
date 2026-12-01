<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { possibleSameAccount } from '@/lib/accountComparison'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import type { GameAccount } from '@/types/accountMonitor'

const props = defineProps<{ accounts: GameAccount[] }>()
const open = defineModel<boolean>('open', { required: true })
const { t, te } = useI18n()

const evidence = computed(() => {
  const [left, right] = props.accounts
  return left && right ? possibleSameAccount(left, right) : null
})

const basicFields = [
  'platform_item_id', 'price', 'server', 'os', 'skin_count',
  'honor_collection_count', 'wushuang_count', 'legendary_count', 'epic_count',
  'hero_count', 'nobility_level', 'current_rank', 'published_at', 'status',
] as const
const extraFields = ['display_code', 'premium_wushuang_count', 'premium_legendary_count', 'star_legendary_count'] as const
const fields = computed(() => [
  ...basicFields,
  ...extraFields.filter((field) => props.accounts.some((account) => account[field] != null)),
])

function fieldValue(account: GameAccount, field: (typeof fields.value)[number]) {
  const value = field === 'published_at' ? account.published_at_text ?? account.published_at : account[field]
  if (value == null) return t('common.unknown')
  if (field === 'price') return `¥${value}`
  if (field === 'server' || field === 'os') {
    const label = `accountMonitor.${field}.${value}`
    return te(label) ? t(label) : String(value)
  }
  return String(value)
}

function accountName(account: GameAccount) {
  return account.title ?? account.platform_item_id ?? t('accountMonitor.accountId', { id: account.id })
}

function accountQualities(account: GameAccount) {
  return [...new Set(account.skins?.flatMap((skin) => skin.quality ? [skin.quality] : []))].join(' · ')
}

function hasOriginalLink(url: string | null): url is string {
  return url !== null && /^https?:\/\//i.test(url)
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent class="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-4xl overflow-y-auto rounded-xl">
      <DialogHeader>
        <DialogTitle>{{ t('accountMonitor.comparison.title') }}</DialogTitle>
        <DialogDescription>{{ t('accountMonitor.comparison.description') }}</DialogDescription>
      </DialogHeader>

      <template v-if="accounts.length === 2">
        <div v-if="evidence !== null" class="rounded-lg border border-amber-400/50 bg-amber-50 p-3 text-sm text-amber-950 dark:bg-amber-950/40 dark:text-amber-100" role="status">
          <p class="font-semibold">{{ t('accountMonitor.comparison.suspected') }}</p>
          <p class="mt-1">{{ t('accountMonitor.comparison.suspectedEvidence', { count: evidence }) }}</p>
        </div>
        <p v-else class="text-sm text-muted-foreground">{{ t('accountMonitor.comparison.insufficient') }}</p>

        <div class="overflow-x-auto rounded-lg border">
          <table class="w-full min-w-[35rem] table-fixed text-sm" :aria-label="t('accountMonitor.comparison.title')">
            <thead class="border-b bg-muted/35 text-left">
              <tr>
                <th scope="col" class="w-[24%] px-4 py-3">{{ t('accountMonitor.comparison.feature') }}</th>
                <th v-for="account in accounts" :key="account.id" scope="col" class="w-[38%] break-words px-4 py-3 align-top">
                  <p class="mb-1 text-xs font-medium text-muted-foreground">{{ t(`accountMonitor.platform.${account.platform}`) }}</p>
                  <p class="font-semibold">{{ accountName(account) }}</p>
                  <a v-if="hasOriginalLink(account.url)" :href="account.url" class="mt-2 inline-block text-sm font-medium text-primary underline-offset-4 hover:underline" target="_blank" rel="noopener noreferrer">
                    {{ t('accountMonitor.listingLink') }}
                  </a>
                </th>
              </tr>
            </thead>
            <tbody class="divide-y">
              <tr v-for="field in fields" :key="field" class="odd:bg-muted/15">
                <th scope="row" class="px-4 py-2 text-left font-medium text-muted-foreground">{{ t(`accountMonitor.field.${field}`) }}</th>
                <td v-for="account in accounts" :key="account.id" class="break-words px-4 py-2 tabular-nums" :class="field === 'price' ? 'font-semibold' : ''">{{ fieldValue(account, field) }}</td>
              </tr>
              <tr class="align-top">
                <th scope="row" class="px-4 py-2 text-left font-medium text-muted-foreground">{{ t('accountMonitor.field.skin_qualities') }}</th>
                <td v-for="account in accounts" :key="account.id" class="break-words px-4 py-2">{{ accountQualities(account) || t('common.unknown') }}</td>
              </tr>
              <tr class="align-top">
                <th scope="row" class="px-4 py-2 text-left font-medium text-muted-foreground">{{ t('accountMonitor.skinList') }}</th>
                <td v-for="account in accounts" :key="account.id" class="break-words px-4 py-2">
                  <p class="text-xs text-muted-foreground">
                    {{ t(account.skins_complete === true ? 'accountMonitor.complete' : account.skins_complete === false ? 'accountMonitor.partial' : 'common.unknown') }}
                  </p>
                  <ul v-if="account.skins?.length" class="mt-2 max-h-44 space-y-1 overflow-y-auto">
                    <li v-for="(skin, index) in account.skins" :key="index">
                      {{ skin.name ?? skin.id ?? t('common.unknown') }}
                      <span v-if="skin.quality" class="text-xs text-muted-foreground"> · {{ skin.quality }}</span>
                    </li>
                  </ul>
                  <p v-else class="mt-2 text-xs text-muted-foreground">{{ t('accountMonitor.noSkins') }}</p>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </DialogContent>
  </Dialog>
</template>
