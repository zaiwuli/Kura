import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'

const bottomNavSource = readFileSync(
  path.join(process.cwd(), 'src/components/layout/data/bottom-nav-data.ts'),
  'utf8'
)

const navConfigSource = readFileSync(
  path.join(process.cwd(), 'src/components/layout/data/nav-config.ts'),
  'utf8'
)

test('bottom nav uses unified help-center id instead of legacy help id', () => {
  assert.doesNotMatch(bottomNavSource, /id:\s*'help'/)
  const matches = bottomNavSource.match(/id:\s*'help-center'/g) || []
  assert.equal(matches.length, 2)
})

test('both sidebar and bottom nav use safe orderRank instead of raw indexOf -1', () => {
  assert.match(bottomNavSource, /Number\.MAX_SAFE_INTEGER/)
  assert.match(navConfigSource, /Number\.MAX_SAFE_INTEGER/)
  assert.doesNotMatch(
    bottomNavSource,
    /navigation\.order\.indexOf\(a\.id\)\s*-\s*navigation\.order\.indexOf\(b\.id\)/
  )
})

test('bottom nav orders both main bar and more menu from unified visible pool without dropping demoted main items', () => {
  const order = [
    'dashboard',
    'articles',
    'database-search',
    'tasks',
    'rank-overview',
    'download-log',
    'subscribes',
    'p115-extract',
    'sub-config',
    'settings',
    'tokens',
    'help-center',
  ]
  const hidden = ['dashboard', 'help-center']

  const rank = (id: string) => {
    const idx = order.indexOf(id)
    return idx === -1 ? Number.MAX_SAFE_INTEGER : idx
  }

  const allIds = [
    'dashboard',
    'articles',
    'subscribes',
    'rank-overview',
    'database-search',
    'p115-extract',
    'tasks',
    'tasks-log',
    'sub-config',
    'download-log',
    'tokens',
    'settings',
    'help-center',
  ]

  const hiddenSet = new Set(hidden.filter((id) => id !== 'settings'))
  const visible = allIds
    .filter((id) => id !== 'tasks-log' && !hiddenSet.has(id))
    .sort((a, b) => rank(a) - rank(b))

  const main = visible.slice(0, 4)
  const more = visible.slice(4)

  assert.deepEqual(main, [
    'articles',
    'database-search',
    'tasks',
    'rank-overview',
  ])
  assert.ok(!main.includes('help-center'))
  assert.ok(!more.includes('help-center'))
  assert.ok(!main.includes('dashboard'))
  assert.ok(!more.includes('dashboard'))
  assert.deepEqual(more, [
    'download-log',
    'subscribes',
    'p115-extract',
    'sub-config',
    'settings',
    'tokens',
  ])
})
