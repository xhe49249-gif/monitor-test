import assert from 'node:assert/strict'
import { test } from 'node:test'
import { possibleSameAccount } from '../src/lib/accountComparison.ts'

const skin = (name: string, aliases: string[] = []) => ({
  id: null, name, aliases, quality: null, rarity: null, limited: null,
})

const left = {
  platform: 'panzhi', server: 'qq', os: 'ios', skin_count: 250, hero_count: 100,
  skins: [skin('孙悟空全息碎影'), skin('武则天倪克斯神谕'), skin('鲁班七号寅虎瑞焰')],
}
const right = {
  ...left, platform: 'pangxie',
  skins: [skin('全息碎影', ['孙悟空全息碎影']), skin('倪克斯神谕', ['武则天倪克斯神谕']), skin('寅虎瑞焰', ['鲁班七号寅虎瑞焰'])],
}

test('flags a cross-platform pair with three one-to-one skin matches and matching known attributes', () => {
  assert.equal(possibleSameAccount(left, right), 3)
  assert.equal(possibleSameAccount(right, left), 3)
})

test('ignores missing, conflicting, unsupported or same-platform evidence', () => {
  assert.equal(possibleSameAccount(left, { ...right, server: null }), null)
  assert.equal(possibleSameAccount(left, { ...right, os: 'android' }), null)
  assert.equal(possibleSameAccount(left, { ...right, hero_count: 101 }), null)
  assert.equal(possibleSameAccount(left, { ...right, skins: null }), null)
  assert.equal(possibleSameAccount(left, { ...right, platform: 'panzhi' }), null)
  assert.equal(possibleSameAccount(left, { ...right, platform: 'xianyu' }), null)
  assert.equal(possibleSameAccount({ ...left, skin_count: 0 }, { ...right, skin_count: 0 }), null)
})

test('duplicate report groups and ambiguous aliases cannot inflate evidence', () => {
  const twoReportedSkins = [...right.skins.slice(0, 2), skin('全息碎影', ['孙悟空全息碎影'])]
  assert.equal(possibleSameAccount(left, { ...right, skins: twoReportedSkins }), null)
  const ambiguous = [...right.skins, skin('另一个皮肤', ['孙悟空全息碎影'])]
  assert.equal(possibleSameAccount(left, { ...right, skins: ambiguous }), null)
  assert.equal(possibleSameAccount({ ...right, skins: ambiguous }, left), null)
})
