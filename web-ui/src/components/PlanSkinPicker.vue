<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Star, X } from 'lucide-vue-next'
import { listSkinCatalog, type SkinCatalogGroup } from '@/api/accountMonitor'
import { splitTerms } from '@/lib/gameAccountFilters'
import { choices, type PlanFilters } from '@/lib/planFilters'

const filters = defineModel<PlanFilters>({ required: true })
const preferredSkins = defineModel<string>('preferredSkins', { required: true })
const preferredSet = computed(() => new Set(splitTerms(preferredSkins.value)))
const { t } = useI18n()
const catalog = ref<SkinCatalogGroup[]>([])
const selectedNames = computed(() => [...new Set(splitTerms(filters.value.skinNames))])
const active = ref<string | null>(filters.value.selected.skin_qualities[0] ?? choices.skin_qualities[0]!)
const search = ref('')
const busy = ref(true)
const loadError = ref('')
const inputClass = 'h-9 rounded-md border border-input bg-background px-2 text-sm'
const chipClass = 'inline-flex min-w-0 items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-sm'
const namesByQuality = computed(() => new Map(catalog.value.map(group => [group.quality, group.names])))
const categories = computed(() => [...new Set([
  ...choices.skin_qualities, ...filters.value.selected.skin_qualities, ...namesByQuality.value.keys(),
])])
const qualitiesByName = computed(() => {
  const map = new Map<string, string[]>()
  for (const group of catalog.value) {
    if (!group.quality) continue
    for (const name of group.names) {
      const existing = map.get(name)
      if (existing) existing.push(group.quality)
      else map.set(name, [group.quality])
    }
  }
  return map
})
const selectedSet = computed(() => new Set(selectedNames.value))
const qualityNames = computed(() => namesByQuality.value.get(active.value) ?? [])
const visibleNames = computed(() => {
  const query = search.value.trim().toLowerCase()
  return qualityNames.value.filter(name => name.toLowerCase().includes(query))
})
function label(quality: string | null) {
  return quality ?? t('accountMonitor.unknownSkinQuality')
}
function nameQuality(name: string) {
  const groups = qualitiesByName.value.get(name) ?? qualitiesByName.value.get(name.split('_').slice(1).join('_'))
  return groups?.join(' / ') || t('accountMonitor.unknownSkinQuality')
}
function selectName(name: string, checked: boolean) {
  const names = new Set(selectedNames.value)
  if (checked) {
    names.add(name)
    if (preferredSet.value.has(name)) togglePreference(name)
  } else names.delete(name)
  filters.value.skinNames = [...names].join('，')
}
function togglePreference(name: string) {
  const prefs = new Set(preferredSet.value)
  if (prefs.has(name)) prefs.delete(name)
  else {
    prefs.add(name)
    if (selectedSet.value.has(name)) selectName(name, false)
  }
  preferredSkins.value = [...prefs].join('，')
}
function resolveManualOverlap(changed: 'required' | 'preferred') {
  if (changed === 'required') preferredSkins.value = [...preferredSet.value].filter(n => !selectedSet.value.has(n)).join('，')
  else filters.value.skinNames = selectedNames.value.filter(n => !preferredSet.value.has(n)).join('，')
}
async function load() {
  busy.value = true
  loadError.value = ''
  try {
    catalog.value = await listSkinCatalog()
    if (!filters.value.selected.skin_qualities.length) {
      const selected = catalog.value.find(g => g.names.some(name => selectedSet.value.has(name) || preferredSet.value.has(name)))
      if (selected) active.value = selected.quality
    }
  } catch (err) {
    loadError.value = (err as Error).message
  } finally { busy.value = false }
}
watch(active, () => { search.value = '' })
onMounted(load)
</script>

<template>
  <fieldset class="min-w-0 space-y-3">
    <legend class="text-sm font-medium">{{ t('accountMonitor.skinQualityFilter') }}</legend>
    <div class="flex flex-wrap gap-1.5" role="group" :aria-label="t('accountMonitor.browseSkinQuality')">
      <button v-for="category in categories" :key="JSON.stringify(category)" type="button"
        :class="[chipClass, category === active ? 'border-primary bg-primary/10 font-medium' : 'border-input hover:bg-muted']"
        :aria-pressed="category === active" @click="active = category">
        {{ label(category) }}
      </button>
    </div>
    <div class="space-y-2 rounded-md border p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-sm font-medium">{{ label(active) }}</span>
        <label v-if="active" class="flex items-center gap-1.5 text-sm">
          <input v-model="filters.selected.skin_qualities" type="checkbox" :value="active" />
          {{ t('accountMonitor.anyInQuality', { quality: active }) }}
        </label>
      </div>
      <p v-if="busy" class="text-sm text-muted-foreground">{{ t('common.loading') }}</p>
      <p v-else-if="loadError" role="alert" class="text-sm text-destructive">
        {{ loadError }} <button type="button" class="underline" @click="load">{{ t('accountMonitor.retryCatalog') }}</button>
      </p>
      <template v-else-if="qualityNames.length">
        <p class="text-xs text-muted-foreground">{{ t('accountMonitor.skinPreferenceHint') }}</p>
        <input v-if="qualityNames.length > 8" v-model="search" type="search" :class="[inputClass, 'w-full']"
          :placeholder="t('accountMonitor.searchSkin')" :aria-label="t('accountMonitor.searchSkin')" />
        <div v-if="visibleNames.length" class="grid max-h-44 grid-cols-2 gap-1 overflow-y-auto sm:grid-cols-3" role="group" :aria-label="t('accountMonitor.skinNamesFilter')">
          <div v-for="skin in visibleNames" :key="skin" class="flex items-center gap-1 rounded px-1 hover:bg-muted">
            <label class="flex min-w-0 flex-1 cursor-pointer items-center gap-2 py-1 text-sm">
              <input type="checkbox" :checked="selectedSet.has(skin)" @change="selectName(skin, ($event.target as HTMLInputElement).checked)" />
              <span class="break-all">{{ skin }}</span>
            </label>
            <button type="button" class="shrink-0 rounded p-1.5 hover:bg-muted-foreground/10" :aria-pressed="preferredSet.has(skin)"
              :title="t('accountMonitor.preferSkin', { name: skin })" :aria-label="t('accountMonitor.preferSkin', { name: skin })" @click="togglePreference(skin)">
              <Star class="size-4" :class="preferredSet.has(skin) ? 'fill-amber-400 text-amber-700 dark:text-amber-400' : 'text-muted-foreground'" />
            </button>
          </div>
        </div>
        <p v-else class="text-xs text-muted-foreground">{{ t('accountMonitor.noSkinSearchResults') }}</p>
      </template>
      <p v-else class="text-xs text-muted-foreground">{{ t('accountMonitor.noSkinsInQuality') }}</p>
    </div>
    <div v-if="selectedNames.length || filters.selected.skin_qualities.length" class="space-y-2">
      <span class="text-sm font-medium">{{ t('accountMonitor.selectedSkins') }}</span>
      <div class="flex flex-wrap gap-1.5">
        <button v-for="quality in filters.selected.skin_qualities" :key="'q-'+quality" type="button" :class="chipClass"
          :aria-label="t('accountMonitor.removeSkinChoice', { name: quality })"
          @click="filters.selected.skin_qualities = filters.selected.skin_qualities.filter(q => q !== quality)">
          {{ t('accountMonitor.anyInQuality', { quality }) }} <X class="size-3" />
        </button>
        <button v-for="skin in selectedNames" :key="'s-'+skin" type="button" :class="chipClass"
          :aria-label="t('accountMonitor.removeSkinChoice', { name: skin })" @click="selectName(skin, false)">
          <span class="text-muted-foreground">{{ nameQuality(skin) }}</span> · {{ skin }} <X class="size-3" />
        </button>
      </div>
    </div>
    <div v-if="preferredSet.size" class="space-y-2">
      <span class="text-sm font-medium">{{ t('accountMonitor.preferredSkins') }}</span>
      <div class="flex flex-wrap gap-1.5">
        <button v-for="skin in preferredSet" :key="skin" type="button" :class="chipClass"
          :aria-label="t('accountMonitor.removeSkinChoice', { name: skin })" @click="togglePreference(skin)">
          <Star class="size-3.5 fill-amber-400 text-amber-700" /> {{ nameQuality(skin) }} · {{ skin }} <X class="size-3" />
        </button>
      </div>
    </div>
    <label v-if="selectedNames.length > 1 || filters.skinMode !== 'all_of'" class="flex flex-wrap items-center gap-2 text-sm">
      {{ t('accountMonitor.skinMatchMode') }}
      <select v-model="filters.skinMode" :class="inputClass" :aria-label="t('accountMonitor.skinMatchMode')">
        <option value="all_of">{{ t('accountMonitor.operator.all_of') }}</option>
        <option value="any_of">{{ t('accountMonitor.operator.any_of') }}</option>
      </select>
    </label>
    <details class="text-sm">
      <summary class="cursor-pointer text-muted-foreground">{{ t('accountMonitor.enterSkinNames') }}</summary>
      <label class="mt-2 block">{{ t('accountMonitor.requiredSkins') }}
        <textarea v-model="filters.skinNames" @change="resolveManualOverlap('required')" class="mt-1 w-full rounded-md border bg-background p-2" rows="2"
          :aria-label="t('accountMonitor.skinNamesFilter')" :placeholder="t('accountMonitor.filterTermsHint')" />
      </label>
      <label class="mt-2 block">{{ t('accountMonitor.preferredSkins') }}
        <textarea v-model="preferredSkins" @change="resolveManualOverlap('preferred')" class="mt-1 w-full rounded-md border bg-background p-2" rows="2"
          :placeholder="t('accountMonitor.filterTermsHint')" />
      </label>
    </details>
  </fieldset>
</template>
