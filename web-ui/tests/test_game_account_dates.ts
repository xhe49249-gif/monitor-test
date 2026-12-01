import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { accountDatePayload, localDateInput } from '../src/lib/gameAccountDates.ts'

const original = {
  title: '原始标题',
  price: '100',
  published_at: '2026-12-01T04:32:19.456Z',
  updated_at: '2026-12-01T12:40:00.123456+08:00',
}

function datePayloadWithEdits(edits: Partial<typeof original>) {
  const form = {
    ...original,
    published_at: localDateInput(original.published_at),
    updated_at: localDateInput(original.updated_at),
    ...edits,
  }
  return {
    ...form,
    published_at: accountDatePayload(form.published_at || null, original.published_at),
    updated_at: accountDatePayload(form.updated_at || null, original.updated_at),
  }
}

test('editing just the title preserves the original timestamps', () => {
  assert.deepEqual(datePayloadWithEdits({ title: '新标题' }), {
    ...original,
    title: '新标题',
  })
})

test('editing just the price preserves the original timestamps', () => {
  assert.deepEqual(datePayloadWithEdits({ price: '200' }), {
    ...original,
    price: '200',
  })
})

test('editing the publication time saves the selected milliseconds', () => {
  const newTime = '2026-12-01T09:15:00.001Z'
  const input = localDateInput(newTime)
  assert.match(input, /:00\.001$/)
  assert.deepEqual(datePayloadWithEdits({ published_at: input }), {
    ...original,
    published_at: newTime,
  })
})

test('clearing a publication time explicitly saves null', () => {
  assert.equal(datePayloadWithEdits({ published_at: '' }).published_at, null)
})

test('an unchanged unknown publication time stays null', () => {
  assert.equal(localDateInput(null), '')
  assert.equal(accountDatePayload(null, null), null)
})

test('the date editor uses normalized datetime-local fractions and seconds', () => {
  assert.match(localDateInput('2026-12-01T04:32:19.450Z'), /:19\.45$/)
  assert.match(localDateInput('2026-12-01T04:32:00.000Z'), /T\d{2}:\d{2}$/)
})
