<script setup lang="ts">
import PlanSkinPicker from '@/components/PlanSkinPicker.vue'
import { useI18n } from 'vue-i18n'
import { managedAccountPlatforms } from '@/lib/gameAccountFilters'
import { comparisons, rangeFields, regionKeys, switchComparison } from '@/lib/planFilters'
import type { Comparison, PlanFilters } from '@/lib/planFilters'

const filters = defineModel<PlanFilters>({ required: true })
const preferredSkins = defineModel<string>('preferredSkins', { required: true })
const { t } = useI18n()
const inputClass = 'h-9 w-full min-w-0 rounded-md border border-input bg-background px-2 text-sm'
const pill = 'inline-flex cursor-pointer items-center gap-2 rounded-md border border-input px-2.5 py-1.5 text-sm has-[:checked]:border-primary has-[:checked]:bg-primary/10'
function changeMode(field: string, event: Event) {
  const mode = (event.target as HTMLSelectElement).value as Comparison
  filters.value.ranges[field] = switchComparison(filters.value.ranges[field]!, mode)
}

function visibleBounds(mode: Comparison): ('min' | 'max')[] {
  if (mode === 'range') return ['min', 'max']
  return [mode === 'lte' ? 'max' : 'min']
}

</script>

<template>
  <div class="space-y-4">
    <fieldset class="space-y-1.5">
      <legend class="text-sm font-medium">{{ t('accountMonitor.field.platform') }}</legend>
      <div class="flex flex-wrap gap-2">
        <label v-for="p in managedAccountPlatforms" :key="p" :class="pill">
          <input v-model="filters.selected.platform" type="checkbox" :value="p" />{{ t(`accountMonitor.platform.${p}`) }}
        </label>
      </div>
    </fieldset>
    <fieldset class="space-y-1.5">
      <legend class="text-sm font-medium">{{ t('accountMonitor.field.server') }}</legend>
      <div class="flex flex-wrap gap-2">
        <label v-for="region in regionKeys" :key="region" :class="pill">
          <input v-model="filters.regions" type="checkbox" :value="region" />{{ t(`accountMonitor.region.${region}`) }}
        </label>
      </div>
    </fieldset>
    <div class="grid gap-3 sm:grid-cols-2">
      <fieldset v-for="field in rangeFields" :key="field" class="min-w-0 space-y-1">
        <legend class="text-sm font-medium">{{ t(`accountMonitor.field.${field}`) }}</legend>
        <div class="flex items-center gap-1.5">
          <select class="h-9 shrink-0 rounded-md border border-input bg-background px-1.5 text-sm"
            :aria-label="t('accountMonitor.comparisonLabel', { field: t(`accountMonitor.field.${field}`) })"
            :value="filters.ranges[field]!.mode" @change="changeMode(field, $event)">
            <option v-for="mode in comparisons" :key="mode" :value="mode">{{ t(`accountMonitor.numericComparison.${mode}`) }}</option>
          </select>
          <input v-for="side in visibleBounds(filters.ranges[field]!.mode)" :key="side"
            v-model="filters.ranges[field]![side]" :class="inputClass" :inputmode="field === 'price' ? 'decimal' : 'numeric'"
            :aria-label="t('accountMonitor.boundLabel', { field: t(`accountMonitor.field.${field}`), bound: filters.ranges[field]!.mode === 'eq' ? t('accountMonitor.numericComparison.eq') : t(`accountMonitor.${side}`) })"
            :placeholder="filters.ranges[field]!.mode === 'range' ? t(`accountMonitor.${side}`) : t('accountMonitor.unrestricted')" maxlength="40" />
        </div>
      </fieldset>
    </div>
    <PlanSkinPicker v-model="filters" v-model:preferred-skins="preferredSkins" />
  </div>
</template>
