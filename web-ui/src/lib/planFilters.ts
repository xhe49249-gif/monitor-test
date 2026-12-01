import { canonicalSkinQuality, expandSkinQualities, splitTerms } from '@/lib/gameAccountFilters'
import type { AccountRule } from '@/types/accountMonitor'

export const rangeFields = ['price', 'skin_count', 'wushuang_count', 'honor_collection_count', 'legendary_count', 'epic_count', 'hero_count', 'nobility_level'] as const
export const choices = {
  platform: ['panzhi', 'pangxie'],
  skin_qualities: ['荣耀典藏', '无双', '珍品无双', '传说', '珍品传说', '史诗', '星传说'],
}
type ChoiceField = keyof typeof choices
export const choiceFields: ChoiceField[] = ['platform', 'skin_qualities']
export const regions = {
  ios_qq: ['ios', 'qq'], android_qq: ['android', 'qq'],
  android_wechat: ['android', 'wechat'], ios_wechat: ['ios', 'wechat'],
} as const
export type Region = keyof typeof regions
export const regionKeys = Object.keys(regions) as Region[]

export const comparisons = ['gte', 'lte', 'eq', 'range'] as const
export type Comparison = typeof comparisons[number]
type Bounds = { min: string; max: string; mode: Comparison }

function fromBounds(field: string, min = '', max = ''): Bounds {
  let mode: Comparison = field === 'price' ? 'lte' : 'gte'
  if (min && max) mode = min === max ? 'eq' : 'range'
  else if (min) mode = 'gte'
  else if (max) mode = 'lte'
  return { min, max: mode === 'eq' ? '' : max, mode }
}

export function switchComparison(bounds: Bounds, mode: Comparison): Bounds {
  if (mode === bounds.mode) return bounds
  if (mode === 'range') {
    return { ...bounds, mode, max: bounds.mode === 'eq' ? bounds.min : bounds.max }
  }
  const value = mode === 'lte' ? bounds.max || bounds.min : bounds.min || bounds.max
  return { mode, min: mode === 'lte' ? '' : value, max: mode === 'lte' ? value : '' }
}

export function restorePlanFilters(filters: PlanFilters): PlanFilters {
  // Drafts written by the two-input editor only have min and max.
  for (const field of rangeFields) {
    const bounds = filters.ranges[field]!
    if (!comparisons.includes(bounds.mode)) {
      filters.ranges[field] = fromBounds(field, bounds.min, bounds.max)
    }
  }
  filters.selected.skin_qualities = [...new Set(filters.selected.skin_qualities.map(canonicalSkinQuality))]
  return filters
}

export interface PlanFilters {
  regions: Region[]
  ranges: Record<string, Bounds>
  selected: Record<ChoiceField, string[]>
  skinNames: string
  skinMode: 'all_of' | 'any_of'
}

export function emptyPlanFilters(): PlanFilters {
  return {
    ranges: Object.fromEntries(rangeFields.map(field => [field, fromBounds(field)])),
    selected: { platform: [], skin_qualities: [] }, regions: [],
    skinNames: '', skinMode: 'all_of',
  }
}

export function filtersToRule(filters: PlanFilters): AccountRule {
  const children: AccountRule[] = []
  for (const field of rangeFields) {
    const bounds = filters.ranges[field]!
    const min = bounds.min.trim()
    const max = bounds.max.trim()
    if (bounds.mode === 'range') {
      if (min || max) children.push({ type: 'condition', field, operator: 'range', value: { min: min || null, max: max || null } })
    } else if (bounds.mode === 'eq') {
      if (min) children.push({ type: 'condition', field, operator: 'range', value: { min, max: min } })
    } else {
      const value = bounds.mode === 'gte' ? min : max
      if (value) children.push({ type: 'condition', field, operator: bounds.mode, value })
    }
  }
  for (const field of choiceFields) {
    const selected = filters.selected[field]
    if (selected.length) children.push({ type: 'condition', field, operator: 'in', value: field === 'skin_qualities' ? expandSkinQualities(selected) : [...selected] })
  }
  if (filters.regions.length) {
    children.push({ type: 'or', children: filters.regions.map(id => {
      const [os, server] = regions[id]
      return { type: 'and', children: [
        { type: 'condition', field: 'os', operator: 'in', value: [os] },
        { type: 'condition', field: 'server', operator: 'in', value: [server] },
      ] }
    }) })
  }
  const names = [...new Set(splitTerms(filters.skinNames))]
  if (names.length) children.push({ type: 'condition', field: 'skins', operator: filters.skinMode, value: names })
  return { type: 'and', children }
}

function valueIn(node: AccountRule, field: string): string[] | null {
  if (node.type !== 'condition' || node.field !== field || node.operator !== 'in' || !Array.isArray(node.value)) return null
  return node.value.every(v => typeof v === 'string') ? node.value as string[] : null
}

function regionForPair(node: AccountRule): Region | undefined {
  if (node.type !== 'and' || node.children.length !== 2) return
  const os = node.children.map(n => valueIn(n, 'os')).find(Boolean)
  const server = node.children.map(n => valueIn(n, 'server')).find(Boolean)
  return regionKeys.find(id => os?.length === 1 && server?.length === 1 && os[0] === regions[id][0] && server[0] === regions[id][1])
}

// Switch editors only if every condition can be represented without changing its meaning.
export function ruleToFilters(rule: AccountRule): PlanFilters | null {
  const filters = emptyPlanFilters()
  const seen = new Set<string>()
  let legacyOs: string[] | null = null
  let legacyServers: string[] | null = null
  for (const node of rule.type === 'and' ? rule.children : [rule]) {
    if (node.type === 'or' && node.children.length && !filters.regions.length) {
      for (const child of node.children) {
        const region = regionForPair(child)
        if (!region) return null
        if (!filters.regions.includes(region)) filters.regions.push(region)
      }
      continue
    }
    if (node.type !== 'condition' || seen.has(node.field)) return null
    const { field, operator, value } = node
    seen.add(field)
    if (field === 'os' || field === 'server') {
      const values = valueIn(node, field)
      const all = field === 'os' ? ['ios', 'android'] : ['qq', 'wechat']
      if (!values?.length || !values.every(v => all.includes(v))) return null
      if (field === 'os') legacyOs = values
      else legacyServers = values
      continue
    }
    if (rangeFields.some(key => key === field)) {
      if (operator === 'range' && value && typeof value === 'object' && !Array.isArray(value)) {
        if (value.min == null && value.max == null) return null
        filters.ranges[field] = fromBounds(field, String(value.min ?? ''), String(value.max ?? ''))
      } else if ((operator === 'gte' || operator === 'lte') && (typeof value === 'string' || typeof value === 'number') && String(value).trim()) {
        filters.ranges[field] = fromBounds(field, operator === 'gte' ? String(value) : '', operator === 'lte' ? String(value) : '')
      } else return null
      continue
    }
    if (!Array.isArray(value) || !value.length || !value.every(v => typeof v === 'string' && v.trim())) return null
    const values = value as string[]
    if (field === 'skins' && (operator === 'any_of' || operator === 'all_of') && values.every(v => !/[,，\n]/.test(v))) {
      filters.skinMode = operator
      filters.skinNames = values.join(', ')
      continue
    }
    const choice = choiceFields.find(key => key === field)
    if (!choice || operator !== 'in') return null
    if (choice === 'skin_qualities') {
      filters.selected[choice] = [...new Set(values.map(canonicalSkinQuality))]
    } else {
      if (!values.every(v => choices.platform.includes(v))) return null
      filters.selected[choice] = [...new Set(values)]
    }
  }
  if (legacyOs || legacyServers) {
    if (!legacyOs || !legacyServers || filters.regions.length) return null
    filters.regions = regionKeys.filter(id => legacyOs.includes(regions[id][0]) && legacyServers.includes(regions[id][1]))
  }
  return filters
}
