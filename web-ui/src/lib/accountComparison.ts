import type { GameAccount, Skin } from '@/types/accountMonitor'

type AccountEvidence = Pick<GameAccount, 'platform' | 'server' | 'os' | 'skin_count' | 'hero_count' | 'skins'>

const normalizeSkinName = (name: string) => name.normalize('NFKC').trim().toLowerCase()

function knownSkinNames(skins: Skin[] | null) {
  const names = new Map<string, Set<string>>()
  for (const skin of skins ?? []) {
    const name = normalizeSkinName(skin.name ?? '')
    if (!name) continue
    const labels = names.get(name) ?? new Set<string>()
    for (const label of [name, ...(skin.aliases ?? [])]) {
      const normalized = normalizeSkinName(label)
      if (normalized) labels.add(normalized)
    }
    names.set(name, labels)
  }
  return names
}

function sharedSkinCount(leftSkins: Skin[] | null, rightSkins: Skin[] | null): number {
  const rightNamesByLabel = new Map<string, Set<string>>()
  for (const [name, labels] of knownSkinNames(rightSkins)) {
    for (const label of labels) {
      const names = rightNamesByLabel.get(label) ?? new Set<string>()
      names.add(name)
      rightNamesByLabel.set(label, names)
    }
  }

  const leftMatchesPerRight = new Map<string, number>()
  const uniqueRightNames: string[] = []
  for (const labels of knownSkinNames(leftSkins).values()) {
    const candidates = new Set<string>()
    for (const label of labels) {
      for (const name of rightNamesByLabel.get(label) ?? []) candidates.add(name)
    }
    for (const candidate of candidates) {
      leftMatchesPerRight.set(candidate, (leftMatchesPerRight.get(candidate) ?? 0) + 1)
      if (candidates.size === 1) uniqueRightNames.push(candidate)
    }
  }
  // A name or alias counts only when it identifies one skin on each side.
  return uniqueRightNames.filter((name) => leftMatchesPerRight.get(name) === 1).length
}

export function possibleSameAccount(left: AccountEvidence, right: AccountEvidence): number | null {
  const platforms = new Set([left.platform, right.platform])
  if (!platforms.has('panzhi') || !platforms.has('pangxie')) return null
  if (!left.server || left.server !== right.server || !['qq', 'wechat'].includes(left.server)) return null
  if (!left.os || left.os !== right.os || !['android', 'ios'].includes(left.os)) return null
  if (left.skin_count === null || !Number.isSafeInteger(left.skin_count) || left.skin_count <= 0 || left.skin_count !== right.skin_count) return null
  if (left.hero_count !== null && right.hero_count !== null && left.hero_count !== right.hero_count) return null

  const matches = sharedSkinCount(left.skins, right.skins)
  return matches >= 3 ? matches : null
}
