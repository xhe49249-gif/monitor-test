import type { AccountRule, RuleField, RuleOperator, RuleValue } from '@/types/accountMonitor'

export function emptyRuleValue(operator: RuleOperator): RuleValue {
  if (operator === 'range') return {}
  if (operator === 'gte' || operator === 'lte') return ''
  return []
}

export function newAccountCondition(field?: RuleField): AccountRule {
  const operator = field?.operators[0] ?? 'in'
  return {
    type: 'condition',
    field: field?.name ?? '',
    operator,
    value: emptyRuleValue(operator),
  }
}
