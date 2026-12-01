import assert from 'node:assert/strict'
import test from 'node:test'
import { emptyGameAccountFilters, gameAccountSearchCriteria } from '../src/lib/gameAccountFilters.ts'

test('blank filters send no account criteria', () => {
  assert.deepEqual(gameAccountSearchCriteria(emptyGameAccountFilters()), {
    q: undefined,
    platform: undefined,
    conditions: [],
  })
})

test('ranges keep exact text and the specified skin operator is preserved', () => {
  const criteria = gameAccountSearchCriteria({
    ...emptyGameAccountFilters(),
    search: '  WKILS1224  ',
    platform: 'pangxie',
    server: 'qq',
    os: 'ios',
    priceMin: '6014.000000000000000001',
    skinCountMin: '0',
    skinCountMax: '600',
    skinNames: '幻阙歌，倪克斯神谕\n幻阙歌',
    skinMatchMode: 'any_of',
  })
  assert.equal(criteria.q, 'WKILS1224')
  assert.equal(criteria.platform, 'pangxie')
  assert.deepEqual(criteria.conditions, [
    { type: 'condition', field: 'server', operator: 'in', value: ['qq'] },
    { type: 'condition', field: 'os', operator: 'in', value: ['ios'] },
    { type: 'condition', field: 'price', operator: 'range', value: { min: '6014.000000000000000001', max: null } },
    { type: 'condition', field: 'skin_count', operator: 'range', value: { min: '0', max: '600' } },
    { type: 'condition', field: 'skins', operator: 'any_of', value: ['幻阙歌', '倪克斯神谕'] },
  ])
})

test('only verified quality spellings are expanded and premium categories stay distinct', () => {
  const criteria = gameAccountSearchCriteria({
    ...emptyGameAccountFilters(),
    skinQualities: '传说皮肤, 传说, 珍品无双, 珍品传说',
    skinNames: 'Star, Crown',
  })
  assert.deepEqual(criteria.conditions, [
    { type: 'condition', field: 'skin_qualities', operator: 'in', value: ['传说', '传说皮肤', '珍品无双', '珍品传说'] },
    { type: 'condition', field: 'skins', operator: 'all_of', value: ['Star', 'Crown'] },
  ])
})
