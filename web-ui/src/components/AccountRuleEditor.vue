<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Plus, Trash2 } from 'lucide-vue-next'
import { useI18n } from 'vue-i18n'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { splitTerms } from '@/lib/gameAccountFilters'
import { emptyRuleValue, newAccountCondition } from '@/lib/accountRuleEditor'
import type { AccountRule, RuleField, RuleOperator, RuleScalar, RuleValue } from '@/types/accountMonitor'

const props = defineProps<{ modelValue: AccountRule; fields: RuleField[]; removable?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [AccountRule]; remove: [] }>()

const { t, te } = useI18n()
const nodeTypes = ['and', 'or', 'not', 'condition'] as const
const selectClass = 'h-10 w-full rounded-md border border-input bg-background px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
const suggestedOptions: Record<string, string[]> = {
  platform: ['xianyu', 'panzhi', 'pangxie'],
  server: ['qq', 'wechat'],
  os: ['android', 'ios'],
}
const node = computed(() => props.modelValue)
const condition = computed(() => node.value.type === 'condition' ? node.value : null)
const field = computed(() => props.fields.find((candidate) => candidate.name === condition.value?.field))
const listValues = computed(() => Array.isArray(condition.value?.value) ? condition.value.value : [])
const valueListText = computed(() => listValues.value.join('\n'))
const typedChoices = ref(valueListText.value)
watch(valueListText, value => {
  if (splitTerms(typedChoices.value).join('\n') !== value) typedChoices.value = value
})
const scalarValue = computed(() => {
  const value = condition.value?.value
  return typeof value === 'number' || typeof value === 'string' ? value : ''
})
const rangeValue = computed(() => {
  const value = condition.value?.value
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {}
})
const inputType = computed(() => field.value?.type === 'date' ? 'date' : 'text')
const inputMode = computed(() => field.value?.type === 'date' ? undefined : 'decimal')

function fieldLabel(candidate: RuleField) {
  const key = `accountMonitor.field.${candidate.name}`
  return te(key) ? t(key) : candidate.label
}

function updateType(event: Event) {
  const type = (event.target as HTMLSelectElement).value as AccountRule['type']
  if (type === node.value.type) return
  if (type === 'condition') {
    const child = node.value.type === 'not' ? node.value.child : node.value.type === 'condition' ? node.value : node.value.children[0]
    emit('update:modelValue', child?.type === 'condition' ? child : newAccountCondition(props.fields[0]))
  } else if (type === 'not') {
    emit('update:modelValue', { type, child: node.value })
  } else {
    const children = node.value.type === 'and' || node.value.type === 'or' ? node.value.children : [node.value]
    emit('update:modelValue', { type, children })
  }
}

function setChild(index: number, child: AccountRule) {
  if (node.value.type !== 'and' && node.value.type !== 'or') return
  const children = [...node.value.children]
  children[index] = child
  emit('update:modelValue', { type: node.value.type, children })
}

function removeChild(index: number) {
  if (node.value.type !== 'and' && node.value.type !== 'or') return
  emit('update:modelValue', {
    type: node.value.type,
    children: node.value.children.filter((_, childIndex) => childIndex !== index),
  })
}

function addChild(asGroup: boolean) {
  if (node.value.type !== 'and' && node.value.type !== 'or') return
  const child = newAccountCondition(props.fields[0])
  emit('update:modelValue', {
    type: node.value.type,
    children: [...node.value.children, asGroup ? { type: 'and', children: [child] } : child],
  })
}

function updateField(event: Event) {
  const name = (event.target as HTMLSelectElement).value
  emit('update:modelValue', newAccountCondition(props.fields.find((candidate) => candidate.name === name)))
}

function updateOperator(event: Event) {
  if (!condition.value) return
  const operator = (event.target as HTMLSelectElement).value as RuleOperator
  emit('update:modelValue', { ...condition.value, operator, value: emptyRuleValue(operator) })
}

function setValue(value: RuleValue) {
  if (condition.value) emit('update:modelValue', { ...condition.value, value })
}

function setBound(side: 'min' | 'max', value: string | number) {
  setValue({ ...rangeValue.value, [side]: String(value).trim() || null })
}

function setValues(text: string | number) {
  typedChoices.value = String(text)
  const values = splitTerms(typedChoices.value)
  if (values.join('\n') !== valueListText.value) setValue(values)
}

function toggleValue(value: RuleScalar) {
  setValue(listValues.value.includes(value) ? listValues.value.filter((item) => item !== value) : [...listValues.value, value])
}
</script>

<template>
  <div class="min-w-0 space-y-3 rounded-xl border border-border/80 bg-background/50 p-2.5 sm:p-3">
    <div class="flex flex-wrap items-end justify-between gap-2">
      <label class="min-w-0 flex-1 space-y-1 text-xs font-medium sm:max-w-[15rem]">
        <span class="text-muted-foreground">{{ t('accountMonitor.groupType') }}</span>
        <select :value="node.type" :class="selectClass" @change="updateType">
          <option v-for="type in nodeTypes" :key="type" :value="type">{{ t(`accountMonitor.type.${type}`) }}</option>
        </select>
      </label>
      <Button v-if="removable" type="button" variant="ghost" size="icon-sm" class="text-destructive" :aria-label="t('common.delete')" @click="emit('remove')">
        <Trash2 />
      </Button>
    </div>

    <template v-if="node.type === 'and' || node.type === 'or'">
      <div v-if="node.children.length" class="min-w-0 space-y-2 border-l-2 border-primary/30 pl-2 sm:pl-3">
        <AccountRuleEditor
          v-for="(child, index) in node.children"
          :key="index"
          :model-value="child"
          :fields="fields"
          removable
          @update:model-value="setChild(index, $event)"
          @remove="removeChild(index)"
        />
      </div>
      <div class="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" @click="addChild(false)"><Plus />{{ t('accountMonitor.addCondition') }}</Button>
        <Button type="button" variant="ghost" size="sm" @click="addChild(true)"><Plus />{{ t('accountMonitor.addGroup') }}</Button>
      </div>
    </template>
    <div v-else-if="node.type === 'not'" class="min-w-0 border-l-2 border-destructive/35 pl-2 sm:pl-3">
      <AccountRuleEditor :model-value="node.child" :fields="fields" @update:model-value="emit('update:modelValue', { type: 'not', child: $event })" />
    </div>
    <template v-else-if="condition">
      <div class="grid gap-2 sm:grid-cols-2">
        <label class="min-w-0 space-y-1 text-sm font-medium">
          <span>{{ t('accountMonitor.ruleField') }}</span>
          <select :value="condition.field" :class="selectClass" @change="updateField">
            <option v-for="candidate in fields" :key="candidate.name" :value="candidate.name">{{ fieldLabel(candidate) }}</option>
          </select>
        </label>
        <label class="min-w-0 space-y-1 text-sm font-medium">
          <span>{{ t('accountMonitor.ruleOperator') }}</span>
          <select :value="condition.operator" :class="selectClass" @change="updateOperator">
            <option v-for="operator in field?.operators ?? []" :key="operator" :value="operator">{{ t(`accountMonitor.operator.${operator}`) }}</option>
          </select>
        </label>
      </div>
      <div v-if="condition.operator === 'range'" class="grid gap-2 sm:grid-cols-2">
        <label class="min-w-0 space-y-1 text-sm font-medium">
          <span>{{ t('accountMonitor.min') }}</span>
          <Input :model-value="String(rangeValue.min ?? '')" :type="inputType" :inputmode="inputMode" @update:model-value="setBound('min', $event)" />
        </label>
        <label class="min-w-0 space-y-1 text-sm font-medium">
          <span>{{ t('accountMonitor.max') }}</span>
          <Input :model-value="String(rangeValue.max ?? '')" :type="inputType" :inputmode="inputMode" @update:model-value="setBound('max', $event)" />
        </label>
      </div>
      <label v-else-if="condition.operator === 'gte' || condition.operator === 'lte'" class="block space-y-1 text-sm font-medium">
        <span>{{ t('accountMonitor.ruleValue') }}</span>
        <Input :model-value="scalarValue" :type="inputType" :inputmode="inputMode" @update:model-value="setValue(String($event).trim())" />
      </label>
      <div v-else-if="field?.type === 'boolean'" class="space-y-2">
        <p class="text-sm font-medium">{{ t('accountMonitor.ruleValue') }}</p>
        <div class="flex flex-wrap gap-2">
          <Button
            v-for="value in [true, false]"
            :key="String(value)"
            type="button"
            size="sm"
            :variant="listValues.includes(value) ? 'default' : 'outline'"
            :aria-pressed="listValues.includes(value)"
            @click="toggleValue(value)"
          >{{ t(value ? 'common.yes' : 'common.no') }}</Button>
        </div>
      </div>
      <div v-else class="space-y-2">
        <label class="block space-y-1 text-sm font-medium">
          <span>{{ t('accountMonitor.ruleValue') }}</span>
          <Textarea
            :model-value="typedChoices"
            :placeholder="t(field?.name === 'skins' ? 'accountMonitor.skinValuesHint' : 'accountMonitor.valuesHint')"
            rows="2"
            @update:model-value="setValues"
          />
        </label>
        <div v-if="suggestedOptions[condition.field]" class="flex flex-wrap gap-2">
          <Button
            v-for="option in suggestedOptions[condition.field]"
            :key="option"
            type="button"
            size="sm"
            :variant="listValues.includes(option) ? 'default' : 'outline'"
            :aria-pressed="listValues.includes(option)"
            @click="toggleValue(option)"
          >{{ t(`accountMonitor.${condition.field}.${option}`) }}</Button>
        </div>
      </div>
    </template>
  </div>
</template>
