import { http } from '@/lib/http'

export const accountNotificationFields = [
  'title', 'status', 'server', 'os', 'skin_count', 'honor_collection_count',
  'wushuang_count', 'legendary_count', 'epic_count', 'hero_count', 'nobility_level',
  'current_rank', 'highest_rank', 'skins',
] as const

type ImportantField = typeof accountNotificationFields[number]

export interface AccountNotificationSettings {
  enabled: boolean
}

export interface AccountNotificationDeliveryState {
  paused: boolean
  in_flight: number
}

export interface AccountPlanNotificationSettings extends AccountNotificationSettings {
  notify_first_match: boolean
  notify_price_drop: boolean
  min_drop_amount: string | null
  min_drop_percent: string | null
  target_price: string | null
  important_fields: ImportantField[]
}

export interface AccountNotificationEvent {
  id: number
  plan_id: number
  account_id: number
  observation_id: number
  event_type: 'first_match' | 'price_drop' | 'important_change'
  status: 'pending' | 'sending' | 'sent' | 'failed'
  created_at: string
  attempt_count: number
  last_error: string | null
  title: string
  body: string
  url: string | null
}

interface AccountNotificationEventPage {
  items: AccountNotificationEvent[]
  total: number
}

const path = '/api/account-notifications'

function putSettings(payload: AccountNotificationSettings): RequestInit {
  return {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }
}

export function getAccountNotificationSettings(): Promise<AccountNotificationSettings> {
  return http(`${path}/settings`)
}

export function saveAccountNotificationSettings(settings: AccountNotificationSettings): Promise<AccountNotificationSettings> {
  return http(`${path}/settings`, putSettings(settings))
}

export function getAccountNotificationDelivery(): Promise<AccountNotificationDeliveryState> {
  return http(`${path}/delivery`)
}

export function setAccountNotificationDeliveryPaused(paused: boolean): Promise<AccountNotificationDeliveryState> {
  return http(`${path}/delivery/${paused ? 'pause' : 'resume'}`, { method: 'POST' })
}

export function getAccountPlanNotificationSettings(planId: number): Promise<AccountPlanNotificationSettings> {
  return http(`${path}/plans/${planId}`)
}

export function saveAccountPlanNotificationSettings(
  planId: number, settings: AccountPlanNotificationSettings,
): Promise<AccountPlanNotificationSettings> {
  return http(`${path}/plans/${planId}`, putSettings(settings))
}

export function listAccountNotificationEvents(offset: number, limit: number): Promise<AccountNotificationEventPage> {
  return http(`${path}/events`, { params: { offset, limit } })
}

export function retryAccountNotification(eventId: number): Promise<AccountNotificationEvent> {
  return http(`${path}/events/${eventId}/retry`, { method: 'POST' })
}
