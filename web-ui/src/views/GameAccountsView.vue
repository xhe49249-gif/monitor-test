<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Archive, Columns2, FileUp, Plus, Search } from 'lucide-vue-next'
import { useI18n } from 'vue-i18n'
import {
  archiveGameAccount, getGameAccount, importGameAccounts, saveGameAccount, searchGameAccounts,
} from '@/api/accountMonitor'
import PanzhiCollection from '@/components/PanzhiCollection.vue'
import AccountComparisonDialog from '@/components/AccountComparisonDialog.vue'
import AccountHistoryDialog from '@/components/AccountHistoryDialog.vue'
import { formatDateTime } from '@/i18n'
import { accountDatePayload, localDateInput } from '@/lib/gameAccountDates'
import { emptyGameAccountFilters, gameAccountSearchCriteria, managedAccountPlatforms } from '@/lib/gameAccountFilters'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import type { AccountDraft, AccountImportAdapter, GameAccount, ImportFormat, ImportReport, Skin } from '@/types/accountMonitor'

const { t, te } = useI18n()
const pageSize = 25
const selectClass = 'block h-10 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
const filterBounds = ['priceMin', 'priceMax', 'skinCountMin', 'skinCountMax'] as const
const suggestedQualities = ['荣耀典藏', '无双', '珍品无双', '传说', '珍品传说', '史诗', '星传说']
const fieldGroups = [
  [
    { name: 'title', type: 'text' },
    { name: 'platform', type: 'text' },
    { name: 'platform_item_id', type: 'text' },
    { name: 'price', type: 'price' },
    { name: 'url', type: 'url' },
    { name: 'status', type: 'text' },
    { name: 'published_at', type: 'datetime-local' },
    { name: 'updated_at', type: 'datetime-local' },
    { name: 'source', type: 'text' },
  ],
  [
    { name: 'server', type: 'text', options: ['qq', 'wechat'] },
    { name: 'os', type: 'text', options: ['android', 'ios'] },
    { name: 'skin_count', type: 'count' },
    { name: 'honor_collection_count', type: 'count' },
    { name: 'wushuang_count', type: 'count' },
    { name: 'legendary_count', type: 'count' },
    { name: 'epic_count', type: 'count' },
    { name: 'hero_count', type: 'count' },
    { name: 'nobility_level', type: 'count' },
    { name: 'current_rank', type: 'text' },
    { name: 'highest_rank', type: 'text' },
  ],
] as const
const fields = fieldGroups.flat()
type ScalarField = typeof fields[number]['name']
type FormValues = Record<ScalarField, string | number>
type SkinForm = { id: string; name: string; quality: string; rarity: string; limited: boolean | null; aliases: string }
type ImportMode = ImportFormat | AccountImportAdapter
const importPlaceholders: Record<ImportMode, string> = {
  csv: 'platform,platform_item_id,title,price,skin_count',
  json: '[{"platform":"panzhi","platform_item_id":"example-id","skin_count":null}]',
  panzhi: '{"商品编号":"PZ-EXAMPLE","挂牌价格":"6014.00","区服":"QQ苹果"}',
  panzhi_extension: '[{"商品编号":"PZ-EXAMPLE","挂牌价格":"6014.00","皮肤数量":null}]',
  crab: '{"schema":"crab_public_detail_sample_v1","raw":{"path_item_id":"1234567890123456789","price_text":"￥6014"}}',
}

const accounts = ref<GameAccount[]>([])
const showPlaywrightControls = ref(false)
const total = ref(0)
const offset = ref(0)
const filters = ref(emptyGameAccountFilters())
const criteria = ref(gameAccountSearchCriteria(filters.value))
const hasActiveFilters = computed(() => Boolean(criteria.value.q || criteria.value.platform || criteria.value.conditions?.length))
const loading = ref(false)
const error = ref('')
const notice = ref('')
let accountLoadSequence = 0

const historyOpen = ref(false)
const historyAccount = ref<GameAccount | null>(null)
const comparisonOpen = ref(false)
const comparisonLoading = ref(false)
const comparisonSelection = ref<GameAccount[]>([])
const comparisonAccounts = ref<GameAccount[]>([])

const editorOpen = ref(false)
const editedId = ref<number | null>(null)
const originalDates = ref<Pick<GameAccount, 'published_at' | 'updated_at'> | null>(null)
const form = ref<FormValues>(makeForm(null))
const description = ref('')
const skins = ref<SkinForm[]>([])
const knownSkinList = ref(false)
const skinsComplete = ref<boolean | null>(null)
const saving = ref(false)
const editorError = ref('')
const archiveTarget = ref<GameAccount | null>(null)
const archiving = ref(false)

const importOpen = ref(false)
const importMode = ref<ImportMode>('csv')
const importAdapter = computed(() => {
  const mode = importMode.value
  return mode === 'csv' || mode === 'json' ? undefined : mode
})
const importContent = ref('')
const importReport = ref<ImportReport | null>(null)
const importError = ref('')
const importing = ref(false)
const importFields = [...fields.map(({ name }) => name), 'description', 'skins', 'skins_complete']
let importFileSequence = 0

function makeForm(account: GameAccount | null): FormValues {
  return Object.fromEntries(fields.map(({ name, type }) => {
    const value = name === 'platform' && account === null ? criteria.value.platform : account?.[name]
    return [name, type === 'datetime-local' ? localDateInput(value as string | null) : String(value ?? '')]
  })) as FormValues
}

function fromSkin(skin?: Skin): SkinForm {
  return {
    id: skin?.id ?? '',
    name: skin?.name ?? '',
    quality: skin?.quality ?? '',
    rarity: skin?.rarity ?? '',
    limited: skin?.limited ?? null,
    aliases: skin?.aliases?.join(', ') ?? '',
  }
}

function label(group: string, value: string | null) {
  if (value === null) return t('common.unknown')
  const key = `accountMonitor.${group}.${value}`
  return te(key) ? t(key) : value
}

function displayName(account: GameAccount) {
  return account.title ?? account.platform_item_id ?? t('accountMonitor.accountId', { id: account.id })
}

async function loadAccounts() {
  const request = ++accountLoadSequence
  const search = criteria.value
  const searchPage = (start: number) => searchGameAccounts({ ...search, offset: start, limit: pageSize })
  loading.value = true
  error.value = ''
  try {
    let start = offset.value
    let data = await searchPage(start)
    if (request !== accountLoadSequence) return
    if (!data.items.length && start > 0) {
      start = Math.max(0, Math.floor((data.total - 1) / pageSize) * pageSize)
      data = await searchPage(start)
      if (request !== accountLoadSequence) return
    }
    offset.value = start
    total.value = data.total
    accounts.value = data.items
  } catch (err) {
    if (request === accountLoadSequence) error.value = (err as Error).message
  } finally {
    if (request === accountLoadSequence) loading.value = false
  }
}

function applyFilters() {
  offset.value = 0
  criteria.value = gameAccountSearchCriteria(filters.value)
  return loadAccounts()
}

function resetFilters() {
  filters.value = emptyGameAccountFilters()
  return applyFilters()
}

function showHistory(account: GameAccount) {
  historyAccount.value = account
  historyOpen.value = true
}

function comparisonAction(account: GameAccount) {
  const selected = comparisonSelection.value.find((item) => item.platform === account.platform)
  return selected?.id === account.id ? 'compareRemove' : selected ? 'compareReplace' : 'compareAdd'
}

function toggleComparison(account: GameAccount) {
  const next = comparisonSelection.value.filter((item) => item.platform !== account.platform)
  if (comparisonAction(account) !== 'compareRemove') next.push(account)
  comparisonSelection.value = next
}

async function openComparison() {
  if (comparisonSelection.value.length !== 2) return
  comparisonLoading.value = true
  error.value = ''
  try {
    const selected = await Promise.all(comparisonSelection.value.map((account) => getGameAccount(account.id)))
    comparisonAccounts.value = managedAccountPlatforms.flatMap((platform) => selected.filter((account) => account.platform === platform))
    if (comparisonAccounts.value.length !== 2 || comparisonAccounts.value[0]?.platform === comparisonAccounts.value[1]?.platform) {
      comparisonSelection.value = []
      error.value = t('accountMonitor.compareUnavailable')
      return
    }
    comparisonSelection.value = comparisonAccounts.value
    comparisonOpen.value = true
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    comparisonLoading.value = false
  }
}

function editAccount(account: GameAccount | null) {
  editedId.value = account?.id ?? null
  originalDates.value = account ? { published_at: account.published_at, updated_at: account.updated_at } : null
  form.value = makeForm(account)
  description.value = account?.description ?? ''
  skins.value = account?.skins?.map(fromSkin) ?? []
  knownSkinList.value = account?.skins !== undefined && account.skins !== null
  skinsComplete.value = account?.skins_complete ?? null
  editorError.value = ''
  editorOpen.value = true
}

function addSkin() {
  knownSkinList.value = true
  skins.value.push(fromSkin())
}

const nullable = (value: string | number) => String(value).trim() || null

function accountPayload(): AccountDraft {
  const values = Object.fromEntries(fields.map(({ name, type }) => {
    const value = nullable(form.value[name])
    if (type === 'datetime-local') return [name, accountDatePayload(value, originalDates.value?.[name])]
    if (value === null) return [name, null]
    if (type === 'count') return [name, Number(value)]
    return [name, value]
  })) as Omit<AccountDraft, 'description' | 'skins' | 'skins_complete'>
  const skinList = skins.value.map((skin) => ({
    id: nullable(skin.id),
    name: nullable(skin.name),
    quality: nullable(skin.quality),
    rarity: nullable(skin.rarity),
    limited: skin.limited,
    aliases: skin.aliases.trim() ? skin.aliases.split(/[,，\n]/).map((alias) => alias.trim()).filter(Boolean) : null,
  }))
  if (skinList.some((skin) => skin.id === null && skin.name === null)) {
    throw new Error(t('accountMonitor.skinNameOrId'))
  }
  return {
    ...values,
    description: nullable(description.value),
    skins: knownSkinList.value || skinsComplete.value === true ? skinList : null,
    skins_complete: skinsComplete.value,
  }
}

async function saveAccount() {
  saving.value = true
  editorError.value = ''
  try {
    const draft = accountPayload()
    if (draft.platform !== 'panzhi' && draft.platform !== 'pangxie') {
      editorError.value = t('accountMonitor.platformSelectRequired')
      return
    }
    const saved = await saveGameAccount(draft, editedId.value)
    comparisonSelection.value = comparisonSelection.value.map((account) => account.id === saved.id ? saved : account)
    editorOpen.value = false
    notice.value = t('accountMonitor.completed')
    await loadAccounts()
  } catch (err) {
    editorError.value = (err as Error).message
  } finally {
    saving.value = false
  }
}

async function archiveAccount() {
  if (!archiveTarget.value) return
  const id = archiveTarget.value.id
  archiving.value = true
  try {
    await archiveGameAccount(id)
    comparisonSelection.value = comparisonSelection.value.filter((account) => account.id !== id)
    archiveTarget.value = null
    notice.value = t('accountMonitor.archived')
    await loadAccounts()
  } catch (err) {
    archiveTarget.value = null
    error.value = (err as Error).message
  } finally {
    archiving.value = false
  }
}

function openImport() {
  importFileSequence += 1
  importContent.value = ''
  importError.value = ''
  importReport.value = null
  importOpen.value = true
}

async function readImportFile(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  const request = ++importFileSequence
  const mode = importMode.value
  importError.value = ''
  importReport.value = null
  try {
    const content = await file.text()
    if (request !== importFileSequence || !importOpen.value) return
    importContent.value = content
    if (importMode.value === mode && (mode === 'csv' || mode === 'json')) {
      if (/\.json$/i.test(file.name)) importMode.value = 'json'
      else if (/\.csv$/i.test(file.name)) importMode.value = 'csv'
    }
  } catch {
    if (request === importFileSequence) importError.value = t('accountMonitor.readFileFailed')
  }
}

async function submitImport() {
  importing.value = true
  importError.value = ''
  importReport.value = null
  try {
    importReport.value = await importGameAccounts(importMode.value === 'csv' ? 'csv' : 'json', importContent.value, importAdapter.value)
    if (importReport.value.imported > 0) await loadAccounts()
  } catch (err) {
    importError.value = (err as Error).message
  } finally {
    importing.value = false
  }
}

onMounted(loadAccounts)
</script>

<template>
  <div class="space-y-5">
    <header class="flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 class="text-2xl font-bold tracking-tight">{{ t('accountMonitor.accountsTitle') }}</h1>
        <p class="mt-1 text-sm text-muted-foreground">{{ t('accountMonitor.accountsDescription') }}</p>
      </div>
      <div class="flex flex-wrap gap-2">
        <Button variant="outline" @click="openImport"><FileUp />{{ t('accountMonitor.importAction') }}</Button>
        <Button @click="editAccount(null)"><Plus />{{ t('accountMonitor.addAccount') }}</Button>
      </div>
    </header>

    <section class="app-surface space-y-2 p-4">
      <h2 class="font-semibold">{{ t('accountMonitor.collection.extensionTitle') }}</h2>
      <p class="text-sm">{{ t('accountMonitor.collection.extensionGuide') }}</p>
      <details @toggle="showPlaywrightControls = ($event.currentTarget as HTMLDetailsElement).open">
        <summary class="w-fit cursor-pointer text-sm text-muted-foreground">
          {{ t('accountMonitor.collection.playwrightControls') }}
        </summary>
        <PanzhiCollection v-if="showPlaywrightControls" class="mt-3" @collected="loadAccounts" />
      </details>
    </section>

    <p v-if="error" class="app-alert-error whitespace-pre-line" role="alert">{{ error }}</p>
    <p v-if="notice" class="text-sm text-emerald-700 dark:text-emerald-400" role="status">{{ notice }}</p>

    <section class="app-surface">
      <form class="space-y-4 border-b p-4" @submit.prevent="applyFilters">
        <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <label class="space-y-1 text-sm font-medium sm:col-span-2">
            <span>{{ t('accountMonitor.search') }}</span>
            <Input v-model="filters.search" type="search" maxlength="500" />
          </label>
          <label class="space-y-1 text-sm font-medium">
            <span>{{ t('accountMonitor.platformFilter') }}</span>
            <select v-model="filters.platform" :class="selectClass">
              <option value="">{{ t('accountMonitor.allPlatforms') }}</option>
              <option v-for="platform in managedAccountPlatforms" :key="platform" :value="platform">{{ label('platform', platform) }}</option>
            </select>
          </label>
          <label class="space-y-1 text-sm font-medium">
            <span>{{ t('accountMonitor.field.server') }}</span>
            <select v-model="filters.server" :class="selectClass">
              <option value="">{{ t('common.all') }}</option>
              <option value="qq">{{ label('server', 'qq') }}</option>
              <option value="wechat">{{ label('server', 'wechat') }}</option>
            </select>
          </label>
          <label class="space-y-1 text-sm font-medium">
            <span>{{ t('accountMonitor.field.os') }}</span>
            <select v-model="filters.os" :class="selectClass">
              <option value="">{{ t('common.all') }}</option>
              <option value="android">{{ label('os', 'android') }}</option>
              <option value="ios">{{ label('os', 'ios') }}</option>
            </select>
          </label>
        </div>
        <div class="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <label v-for="bound in filterBounds" :key="bound" class="space-y-1 text-sm font-medium">
            <span>{{ t(`accountMonitor.${bound}`) }}</span>
            <Input v-model="filters[bound]" :inputmode="bound.startsWith('price') ? 'decimal' : 'numeric'" maxlength="40" />
          </label>
        </div>
        <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-[1fr_1.4fr_auto]">
          <label class="space-y-1 text-sm font-medium">
            <span>{{ t('accountMonitor.skinQualityFilter') }}</span>
            <Input v-model="filters.skinQualities" list="listing-filter-skin-qualities" :placeholder="t('accountMonitor.filterTermsHint')" />
            <datalist id="listing-filter-skin-qualities">
              <option v-for="quality in suggestedQualities" :key="quality" :value="quality" />
            </datalist>
          </label>
          <label class="space-y-1 text-sm font-medium">
            <span>{{ t('accountMonitor.skinNamesFilter') }}</span>
            <Textarea v-model="filters.skinNames" class="min-h-10 resize-y" rows="1" :placeholder="t('accountMonitor.skinValuesHint')" />
          </label>
          <label class="space-y-1 text-sm font-medium">
            <span>{{ t('accountMonitor.skinMatchMode') }}</span>
            <select v-model="filters.skinMatchMode" :class="selectClass">
              <option value="all_of">{{ t('accountMonitor.operator.all_of') }}</option>
              <option value="any_of">{{ t('accountMonitor.operator.any_of') }}</option>
            </select>
          </label>
        </div>
        <div class="flex flex-wrap gap-2">
          <Button variant="outline" type="submit" :disabled="loading"><Search />{{ t('accountMonitor.applyFilters') }}</Button>
          <Button variant="ghost" type="button" :disabled="loading" @click="resetFilters">{{ t('accountMonitor.resetFilters') }}</Button>
        </div>
      </form>
      <div v-if="comparisonSelection.length" class="flex flex-wrap items-center gap-3 border-b bg-muted/30 px-4 py-3">
        <span class="text-sm font-medium">{{ t('accountMonitor.compareSelection') }}</span>
        <Button
          v-for="account in comparisonSelection"
          :key="account.id"
          variant="outline"
          size="sm"
          class="max-w-full"
          :disabled="comparisonLoading"
          @click="toggleComparison(account)"
        >
          {{ label('platform', account.platform) }} <span class="max-w-44 truncate">{{ displayName(account) }}</span>
          <span aria-hidden="true">×</span>
          <span class="sr-only">{{ t('accountMonitor.compareRemove') }}</span>
        </Button>
        <Button size="sm" class="ml-auto" :disabled="comparisonSelection.length !== 2 || comparisonLoading" @click="openComparison">
          <Columns2 />{{ t('accountMonitor.compareOpen') }}
        </Button>
      </div>
      <p v-if="loading || !accounts.length" class="p-8 text-center text-sm text-muted-foreground" role="status">
        {{ loading ? t('common.loading') : t(hasActiveFilters ? 'accountMonitor.noSearchResults' : 'accountMonitor.noAccounts') }}
      </p>
      <ul v-else class="divide-y">
        <li v-for="account in accounts" :key="account.id" class="grid gap-4 p-4 md:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_18rem] xl:items-center">
          <div class="min-w-0">
            <span class="mb-1 inline-block rounded-md bg-muted px-2 py-0.5 text-xs font-medium">
              {{ label('platform', account.platform) }}
            </span>
            <h2 class="break-words text-base font-semibold">{{ displayName(account) }}</h2>
            <p class="mt-1 break-words text-sm text-muted-foreground">
              #{{ account.id }}
              <span v-if="account.platform_item_id"> · {{ account.platform_item_id }}</span>
              <span v-if="account.display_code && account.display_code !== account.platform_item_id"> · {{ account.display_code }}</span>
              <span v-if="account.status"> · {{ account.status }}</span>
            </p>
            <p class="mt-1 text-xs text-muted-foreground">
              <template v-if="account.source === 'panzhi:web:v1'">
                {{ t('accountMonitor.collection.title') }}
                <span> · {{ t('accountMonitor.collection.published', { time: account.published_at ? formatDateTime(account.published_at) : account.published_at_text ?? t('common.unknown') }) }}</span>
                <span v-if="account.first_seen_at"> · {{ t('accountMonitor.collection.firstSeen', { time: formatDateTime(account.first_seen_at) }) }}</span>
              </template>
              <template v-else>{{ t(`accountMonitor.inputMethod.${account.input_method}`) }}</template>
              <span v-if="account.source && account.source !== 'panzhi:web:v1'"> · {{ account.source }}</span>
              <span v-if="account.updated_at"> · {{ formatDateTime(account.updated_at, { dateStyle: 'short' }) }}</span>
            </p>
          </div>
          <dl class="grid grid-cols-3 gap-3 text-sm">
            <div>
              <dt class="text-xs text-muted-foreground">{{ t('accountMonitor.field.price') }}</dt>
              <dd class="mt-1 font-semibold tabular-nums">{{ account.price === null ? t('common.unknown') : `¥${account.price}` }}</dd>
            </div>
            <div>
              <dt class="text-xs text-muted-foreground">{{ t('accountMonitor.field.skin_count') }}</dt>
              <dd class="mt-1 font-medium tabular-nums">{{ account.skin_count ?? t('common.unknown') }}</dd>
            </div>
            <div>
              <dt class="text-xs text-muted-foreground">{{ t('accountMonitor.field.server') }}</dt>
              <dd class="mt-1 break-words font-medium">{{ label('server', account.server) }} · {{ label('os', account.os) }}</dd>
            </div>
          </dl>
          <div class="flex flex-wrap items-center gap-2 md:col-span-2 xl:col-span-1">
            <a v-if="account.url" :href="account.url" rel="noopener noreferrer" target="_blank" class="px-2 py-1 text-sm text-primary underline-offset-4 hover:underline">
              {{ t('accountMonitor.listingLink') }}
            </a>
            <Button variant="outline" size="sm" @click="showHistory(account)">{{ t('accountMonitor.sourceHistory') }}</Button>
            <Button
              variant="outline"
              size="sm"
              :aria-pressed="comparisonAction(account) === 'compareRemove'"
              :disabled="comparisonLoading"
              @click="toggleComparison(account)"
            >{{ t(`accountMonitor.${comparisonAction(account)}`) }}</Button>
            <Button variant="outline" size="sm" @click="editAccount(account)">{{ t('common.edit') }}</Button>
            <Button variant="ghost" size="sm" @click="archiveTarget = account"><Archive />{{ t('accountMonitor.archive') }}</Button>
          </div>
        </li>
      </ul>
      <footer v-if="total > 0" class="flex flex-wrap items-center justify-between gap-3 border-t p-4">
        <p class="text-sm text-muted-foreground">{{ t('accountMonitor.page', { from: offset + 1, to: Math.min(offset + pageSize, total), total }) }}</p>
        <div class="flex gap-2">
          <Button variant="outline" size="sm" :disabled="loading || offset === 0" @click="offset -= pageSize; loadAccounts()">{{ t('accountMonitor.previous') }}</Button>
          <Button variant="outline" size="sm" :disabled="loading || offset + pageSize >= total" @click="offset += pageSize; loadAccounts()">{{ t('accountMonitor.next') }}</Button>
        </div>
      </footer>
    </section>

    <Dialog v-model:open="editorOpen">
      <DialogContent class="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-3xl overflow-y-auto rounded-xl">
        <DialogHeader>
          <DialogTitle>{{ t(editedId === null ? 'accountMonitor.addAccount' : 'accountMonitor.editAccount') }}</DialogTitle>
          <DialogDescription>{{ t('accountMonitor.unknownHint') }}</DialogDescription>
        </DialogHeader>
        <form class="space-y-5" @submit.prevent="saveAccount">
          <p v-if="editorError" class="app-alert-error whitespace-pre-line" role="alert">{{ editorError }}</p>
          <fieldset v-for="(group, groupIndex) in fieldGroups" :key="groupIndex" :disabled="saving" class="grid gap-3 sm:grid-cols-2">
            <legend v-if="groupIndex" class="mb-3 w-full border-t pt-4 font-semibold">{{ t('accountMonitor.details') }}</legend>
            <label v-for="field in group" :key="field.name" class="space-y-1.5 text-sm font-medium">
              <span>{{ t(`accountMonitor.field.${field.name}`) }}</span>
              <select v-if="field.name === 'platform'" v-model="form.platform" :class="selectClass" :disabled="editedId !== null" required>
                <option value="" disabled>{{ t('accountMonitor.platformSelectRequired') }}</option>
                <option v-for="platform in managedAccountPlatforms" :key="platform" :value="platform">{{ label('platform', platform) }}</option>
              </select>
              <Input
                v-else
                v-model="form[field.name]"
                :type="field.type === 'price' ? 'text' : field.type === 'count' ? 'number' : field.type"
                :inputmode="field.type === 'price' ? 'decimal' : undefined"
                :min="field.type === 'count' ? 0 : undefined"
                :step="field.type === 'datetime-local' ? '0.001' : field.type === 'count' ? '1' : undefined"
                :list="'options' in field ? `listing-${field.name}` : undefined"
              />
              <datalist v-if="'options' in field" :id="`listing-${field.name}`">
                <option v-for="option in field.options" :key="option" :value="option">{{ label(field.name, option) }}</option>
              </datalist>
            </label>
            <label v-if="groupIndex === 0" class="space-y-1.5 text-sm font-medium sm:col-span-2">
              <span>{{ t('accountMonitor.field.description') }}</span>
              <Textarea v-model="description" rows="3" />
            </label>
          </fieldset>
          <fieldset :disabled="saving" class="space-y-3 border-t pt-4">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h2 class="font-semibold">{{ t('accountMonitor.skinList') }}</h2>
              <Button type="button" variant="outline" size="sm" @click="addSkin"><Plus />{{ t('accountMonitor.newSkin') }}</Button>
            </div>
            <label class="block max-w-xs space-y-1.5 text-sm font-medium">
              <span>{{ t('accountMonitor.field.skins_complete') }}</span>
              <select v-model="skinsComplete" :class="selectClass">
                <option :value="null">{{ t('common.unknown') }}</option>
                <option :value="false">{{ t('accountMonitor.partial') }}</option>
                <option :value="true">{{ t('accountMonitor.complete') }}</option>
              </select>
            </label>
            <p v-if="!skins.length" class="text-sm text-muted-foreground">{{ t('accountMonitor.noSkins') }}</p>
            <div v-for="(skin, index) in skins" :key="index" class="grid gap-3 rounded-xl border p-3 sm:grid-cols-2">
              <label class="space-y-1 text-sm"><span>{{ t('accountMonitor.skinId') }}</span><Input v-model="skin.id" /></label>
              <label class="space-y-1 text-sm"><span>{{ t('accountMonitor.skinName') }}</span><Input v-model="skin.name" /></label>
              <label class="space-y-1 text-sm"><span>{{ t('accountMonitor.quality') }}</span><Input v-model="skin.quality" /></label>
              <label class="space-y-1 text-sm"><span>{{ t('accountMonitor.rarity') }}</span><Input v-model="skin.rarity" /></label>
              <label class="space-y-1 text-sm">
                <span>{{ t('accountMonitor.limited') }}</span>
                <select v-model="skin.limited" :class="selectClass">
                  <option :value="null">{{ t('common.unknown') }}</option>
                  <option :value="true">{{ t('common.yes') }}</option>
                  <option :value="false">{{ t('common.no') }}</option>
                </select>
              </label>
              <label class="space-y-1 text-sm"><span>{{ t('accountMonitor.aliases') }}</span><Input v-model="skin.aliases" :placeholder="t('accountMonitor.aliasesHint')" /></label>
              <Button type="button" variant="ghost" size="sm" class="justify-self-start text-destructive" @click="skins.splice(index, 1)">{{ t('common.delete') }}</Button>
            </div>
          </fieldset>
          <DialogFooter>
            <Button type="button" variant="outline" :disabled="saving" @click="editorOpen = false">{{ t('common.cancel') }}</Button>
            <Button type="submit" :disabled="saving">{{ t(saving ? 'common.saving' : 'common.save') }}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>

    <Dialog :open="archiveTarget !== null" @update:open="!$event && (archiveTarget = null)">
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{{ t('accountMonitor.archiveAccount') }}</DialogTitle>
          <DialogDescription v-if="archiveTarget">{{ t('accountMonitor.archiveAccountDescription', { name: displayName(archiveTarget) }) }}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" :disabled="archiving" @click="archiveTarget = null">{{ t('common.cancel') }}</Button>
          <Button variant="destructive" :disabled="archiving" @click="archiveAccount">{{ t('accountMonitor.archive') }}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <Dialog v-model:open="importOpen">
      <DialogContent class="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-2xl overflow-y-auto rounded-xl">
        <DialogHeader>
          <DialogTitle>{{ t('accountMonitor.importTitle') }}</DialogTitle>
          <DialogDescription>{{ t('accountMonitor.importDescription') }}</DialogDescription>
        </DialogHeader>
        <form class="space-y-4" @submit.prevent="submitImport">
          <p v-if="importError" class="app-alert-error whitespace-pre-line" role="alert">{{ importError }}</p>
          <div class="grid gap-3 sm:grid-cols-[11rem_1fr]">
            <label class="space-y-1 text-sm font-medium">
              <span>{{ t('accountMonitor.importMode') }}</span>
              <select v-model="importMode" :class="selectClass" :disabled="importing">
                <option value="panzhi">{{ t('accountMonitor.importPanzhi') }}</option>
                <option value="panzhi_extension">{{ t('accountMonitor.importPanzhiExtension') }}</option>
                <option value="crab">{{ t('accountMonitor.importCrab') }}</option>
                <option value="csv">{{ t('accountMonitor.importUnifiedCsv') }}</option>
                <option value="json">{{ t('accountMonitor.importUnifiedJson') }}</option>
              </select>
            </label>
            <label class="space-y-1 text-sm font-medium">
              <span>{{ t('accountMonitor.importFile') }}</span>
              <Input
                type="file"
                :accept="importAdapter ? '.json,application/json' : '.csv,.json,text/csv,application/json'"
                :disabled="importing"
                @change="readImportFile"
              />
            </label>
          </div>
          <label class="block space-y-1 text-sm font-medium">
            <span>{{ t('accountMonitor.importContent') }}</span>
            <Textarea
              v-model="importContent"
              rows="7"
              class="font-mono"
              :disabled="importing"
              :placeholder="importPlaceholders[importMode]"
            />
          </label>
          <p v-if="importAdapter" class="text-sm text-muted-foreground">{{ t('accountMonitor.importPlatformHint') }}</p>
          <p v-else class="text-sm text-muted-foreground">
            {{ t(importMode === 'csv' ? 'accountMonitor.csvHint' : 'accountMonitor.jsonHint') }}
            {{ t('accountMonitor.dualImportHint') }}
          </p>
          <details v-if="!importAdapter" class="text-sm">
            <summary class="cursor-pointer">{{ t('accountMonitor.importFields') }}</summary>
            <div class="mt-2 flex flex-wrap gap-1.5 text-xs">
              <code v-for="field in importFields" :key="field" class="rounded bg-muted px-1.5 py-0.5">{{ field }}</code>
            </div>
            <p class="mt-2 text-xs text-muted-foreground">
              {{ t('accountMonitor.skinList') }} · <code>id, name, quality, rarity, limited, aliases</code>
            </p>
          </details>
          <div v-if="importReport" class="space-y-2 rounded-xl border p-3 text-sm" role="status">
            <p class="font-medium">{{ t('accountMonitor.importSummary', { imported: importReport.imported, errors: importReport.errors.length }) }}</p>
            <ul v-if="importReport.errors.length" class="max-h-40 space-y-1 overflow-y-auto text-destructive">
              <li v-for="(issue, index) in importReport.errors" :key="index">{{ t('accountMonitor.importRow', { row: issue.row }) }} · {{ issue.message }}</li>
            </ul>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" :disabled="importing" @click="importOpen = false">{{ t('common.close') }}</Button>
            <Button type="submit" :disabled="importing || !importContent.trim()">{{ t(importing ? 'accountMonitor.importing' : 'accountMonitor.importSubmit') }}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>

    <AccountHistoryDialog v-model:open="historyOpen" :account="historyAccount" />
    <AccountComparisonDialog v-model:open="comparisonOpen" :accounts="comparisonAccounts" />
  </div>
</template>
