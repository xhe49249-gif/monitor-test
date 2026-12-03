export interface Skin {
  id: string | null
  name: string | null
  quality: string | null
  rarity: string | null
  limited: boolean | null
  aliases: string[] | null
}

export interface AccountDraft {
  platform: string | null
  platform_item_id: string | null
  title: string | null
  description: string | null
  price: string | number | null
  url: string | null
  server: string | null
  os: string | null
  skin_count: number | null
  skins: Skin[] | null
  skins_complete: boolean | null
  honor_collection_count: number | null
  wushuang_count: number | null
  legendary_count: number | null
  epic_count: number | null
  hero_count: number | null
  nobility_level: number | null
  current_rank: string | null
  highest_rank: string | null
  published_at: string | null
  status: string | null
  source: string | null
  updated_at: string | null
}

export type ImportFormat = 'csv' | 'json'
export type AccountImportAdapter = 'panzhi' | 'panzhi_extension' | 'crab'
export type ManagedAccountPlatform = 'panzhi' | 'pangxie'
type AccountInputMethod = 'manual' | ImportFormat

export interface AccountFieldConflict {
  values: Record<string, number>
  reason: string
}

export interface GameAccount extends AccountDraft {
  first_seen_at?: string | null
  id: number
  input_method: AccountInputMethod
  observation_id: number
  display_code: string | null
  premium_wushuang_count: number | null
  premium_legendary_count: number | null
  star_legendary_count: number | null
  published_at_text: string | null
  field_conflicts: Record<string, AccountFieldConflict> | null
}

export interface AccountPage {
  items: GameAccount[]
  total: number
}

export interface AccountSearch {
  offset: number
  limit: number
  q?: string
  platform?: ManagedAccountPlatform
  conditions?: AccountRuleCondition[]
}

export interface AccountObservation {
  observation_id: number
  input_method: AccountInputMethod
  input_row: number
  received_at: string
  price: string | null
  url: string | null
  status: string | null
  source: string | null
}

export interface AccountObservationPage {
  items: AccountObservation[]
  total: number
}

export interface AccountObservationRaw extends AccountObservation {
  raw_content: string
  raw_format: 'json' | 'csv'
  field_sources: Record<string, string[]> | null
  field_conflicts: Record<string, AccountFieldConflict> | null
}

export interface ImportReport {
  imported: number
  errors: { row: number; message: string }[]
}

export type RuleOperator = 'range' | 'gte' | 'lte' | 'in' | 'all_of' | 'any_of'
export type RuleScalar = string | number | boolean
export type RuleValue = RuleScalar | RuleScalar[] | { min?: RuleScalar | null; max?: RuleScalar | null }

export type AccountRuleCondition = { type: 'condition'; field: string; operator: RuleOperator; value: RuleValue }

export type AccountRule =
  | { type: 'and' | 'or'; children: AccountRule[] }
  | { type: 'not'; child: AccountRule }
  | AccountRuleCondition

export interface RuleField {
  name: string
  label: string
  type: 'number' | 'text' | 'skins' | 'date' | 'boolean'
  operators: RuleOperator[]
}

export type UnknownPolicy = 'reject' | 'accept' | 'review'

export interface PlanDraft {
  name: string
  task_id: number | null
  unknown_policy: UnknownPolicy
  rule: AccountRule | null
  preferred_skins: string[]
}

export interface MonitoringPlan extends PlanDraft {
  id: number
  version: number
  updated_at: string
}

export interface PlanVersion {
  version: number
  unknown_policy: UnknownPolicy
  rule: AccountRule | null
  preferred_skins: string[]
}

export type RuleTruth = 'true' | 'false' | 'unknown'
export type MatchOutcome = 'match' | 'no_match' | 'review'

export interface MatchResult {
  account_id: number
  account_title: string | null
  plan_id: number
  version: number
  result: MatchOutcome
  truth: RuleTruth
  reasons: { path: string; field: string | null; truth: RuleTruth; message: string }[]
  evaluated_at: string
}

export interface MatchPage {
  items: MatchResult[]
  total: number
  limit: number
  offset: number
}
