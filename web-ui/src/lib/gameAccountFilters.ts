import type { AccountRuleCondition, AccountSearch, ManagedAccountPlatform } from '@/types/accountMonitor'

export const managedAccountPlatforms = ['panzhi', 'pangxie'] as const satisfies readonly ManagedAccountPlatform[]

const equivalentSkinQualities = [
  ['荣耀典藏', '荣耀皮肤', '荣耀典藏皮肤'],
  ['无双', '无双皮肤'],
  ['珍品无双', '珍品无双皮肤'],
  ['传说', '传说皮肤'],
  ['史诗', '史诗皮肤'],
  ['珍品传说', '珍品传说皮肤'],
  ['星传说', '星传说皮肤'],
  ['其他皮肤', '其它皮肤'],
] as const

export interface GameAccountFilters {
  search: string
  platform: ManagedAccountPlatform | ''
  server: 'qq' | 'wechat' | ''
  os: 'android' | 'ios' | ''
  priceMin: string
  priceMax: string
  skinCountMin: string
  skinCountMax: string
  skinQualities: string
  skinNames: string
  skinMatchMode: 'all_of' | 'any_of'
}

export function emptyGameAccountFilters(): GameAccountFilters {
  return {
    search: '',
    platform: '',
    server: '',
    os: '',
    priceMin: '',
    priceMax: '',
    skinCountMin: '',
    skinCountMax: '',
    skinQualities: '',
    skinNames: '',
    skinMatchMode: 'all_of',
  }
}

export function splitTerms(text: string): string[] {
  return text.split(/[,，\n]/).map((value) => value.trim()).filter(Boolean)
}

function skinQualityAliases(term: string) {
  return equivalentSkinQualities.find(group => group.some(alias => alias === term)) ?? [term]
}

export function canonicalSkinQuality(term: string): string {
  return skinQualityAliases(term)[0] ?? term
}

export function expandSkinQualities(terms: string[]): string[] {
  return [...new Set(terms.flatMap(term => [...skinQualityAliases(term)]))]
}

export function gameAccountSearchCriteria(filters: GameAccountFilters): Omit<AccountSearch, 'offset' | 'limit'> {
  const conditions: AccountRuleCondition[] = []
  const choices = [
    ['server', filters.server ? [filters.server] : []],
    ['os', filters.os ? [filters.os] : []],
    ['skin_qualities', expandSkinQualities(splitTerms(filters.skinQualities))],
  ] as const
  for (const [field, values] of choices) {
    if (values.length) conditions.push({ type: 'condition', field, operator: 'in', value: [...new Set(values)] })
  }

  const ranges = [
    ['price', filters.priceMin, filters.priceMax],
    ['skin_count', filters.skinCountMin, filters.skinCountMax],
  ] as const
  for (const [field, lower, upper] of ranges) {
    const min = lower.trim()
    const max = upper.trim()
    if (min || max) {
      conditions.push({ type: 'condition', field, operator: 'range', value: { min: min || null, max: max || null } })
    }
  }

  const skinNames = splitTerms(filters.skinNames)
  if (skinNames.length) {
    conditions.push({
      type: 'condition', field: 'skins', operator: filters.skinMatchMode, value: [...new Set(skinNames)],
    })
  }
  return { q: filters.search.trim() || undefined, platform: filters.platform || undefined, conditions }
}
