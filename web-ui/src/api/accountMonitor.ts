import { http } from '@/lib/http'
import type {
  AccountDraft, AccountImportAdapter, AccountObservationPage, AccountObservationRaw, AccountPage,
  AccountSearch, GameAccount, ImportFormat, ImportReport, MatchPage, MonitoringPlan, PlanDraft,
  PlanVersion, RuleField,
} from '@/types/accountMonitor'

const accountsPath = '/api/game-accounts'
const plansPath = '/api/monitoring-plans'

function jsonRequest(method: 'POST' | 'PUT', body: object): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export interface SkinCatalogGroup {
  quality: string | null
  names: string[]
}

export function listSkinCatalog(): Promise<SkinCatalogGroup[]> {
  return http(`${accountsPath}/skin-catalog`)
}

export function listGameAccounts(offset: number, limit: number, q?: string): Promise<AccountPage> {
  return http(accountsPath, { params: { offset, limit, q } })
}

export function searchGameAccounts(search: AccountSearch): Promise<AccountPage> {
  return http(`${accountsPath}/search`, jsonRequest('POST', search))
}

export function getGameAccount(id: number): Promise<GameAccount> {
  return http(`${accountsPath}/${id}`)
}

export function listGameAccountObservations(
  accountId: number, offset: number, limit: number,
): Promise<AccountObservationPage> {
  return http(`${accountsPath}/${accountId}/observations`, { params: { offset, limit } })
}

export function getGameAccountObservationRaw(accountId: number, observationId: number): Promise<AccountObservationRaw> {
  return http(`${accountsPath}/${accountId}/observations/${observationId}/raw`)
}

export function saveGameAccount(draft: AccountDraft, id: number | null): Promise<GameAccount> {
  return id === null
    ? http(accountsPath, jsonRequest('POST', draft))
    : http(`${accountsPath}/${id}`, jsonRequest('PUT', draft))
}

export function archiveGameAccount(id: number): Promise<void> {
  return http(`${accountsPath}/${id}`, { method: 'DELETE' })
}

export function importGameAccounts(format: ImportFormat, content: string, adapter?: AccountImportAdapter): Promise<ImportReport> {
  return http(`${accountsPath}/import`, jsonRequest('POST', {
    format, content, adapter, supported_platforms_only: true,
  }))
}

export function listMonitoringPlans(): Promise<MonitoringPlan[]> {
  return http(plansPath)
}

export function getRuleFields(): Promise<{ fields: RuleField[] }> {
  return http(`${plansPath}/fields`)
}

export function saveMonitoringPlan(draft: PlanDraft, id: number | null): Promise<MonitoringPlan> {
  return id === null
    ? http(plansPath, jsonRequest('POST', draft))
    : http(`${plansPath}/${id}`, jsonRequest('PUT', draft))
}

export function archiveMonitoringPlan(id: number): Promise<void> {
  return http(`${plansPath}/${id}`, { method: 'DELETE' })
}

export function listPlanVersions(id: number): Promise<PlanVersion[]> {
  return http(`${plansPath}/${id}/versions`)
}

export function evaluateMonitoringPlan(
  id: number, accountId: number | null, offset: number, limit: number,
): Promise<MatchPage> {
  return http(`${plansPath}/${id}/evaluate`, jsonRequest('POST', {
    account_id: accountId, offset, limit,
  }))
}

export function listPlanMatches(id: number, offset: number, limit: number): Promise<MatchPage> {
  return http(`${plansPath}/${id}/matches`, { params: { offset, limit } })
}
