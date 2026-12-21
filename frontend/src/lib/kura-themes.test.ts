import assert from 'node:assert/strict'
import test from 'node:test'
import {
  DEFAULT_KURA_THEME,
  KURA_THEMES,
  KURA_THEME_GROUPS,
  KURA_THEME_STORAGE_KEY,
  getKuraThemeMeta,
  isValidKuraTheme,
  readStoredKuraTheme,
  removeStoredKuraTheme,
  resolveKuraThemeId,
  writeStoredKuraTheme,
} from './kura-themes.ts'

function createMemoryStorage() {
  const store = new Map<string, string>()
  return {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => {
      store.set(key, value)
    },
    removeItem: (key: string) => {
      store.delete(key)
    },
  }
}

test('includes all 11 themes across 4 groups', () => {
  assert.equal(KURA_THEMES.length, 11)
  assert.equal(KURA_THEME_GROUPS.length, 4)
  assert.deepEqual(
    KURA_THEME_GROUPS.map((g) => g.themes.length),
    [3, 3, 3, 2]
  )
  assert.equal(DEFAULT_KURA_THEME, 'dai-amber')
})

test('classifies dark and light themes accurately', () => {
  const darkIds = KURA_THEMES.filter((t) => t.isDark).map((t) => t.id)
  const lightIds = KURA_THEMES.filter((t) => !t.isDark).map((t) => t.id)
  assert.deepEqual(darkIds, [
    'dai-amber',
    'pine-paper',
    'xuan-emerald',
    'azure-gold',
    'plum-jade',
    'bamboo-ochre',
    'classic-dark',
  ])
  assert.deepEqual(lightIds, [
    'celadon-gilt',
    'moon-mist',
    'frost-cinnabar',
    'classic-light',
  ])
})

test('validates theme ids and falls back to dai-amber on invalid values', () => {
  assert.equal(isValidKuraTheme('dai-amber'), true)
  assert.equal(isValidKuraTheme('celadon-gilt'), true)
  assert.equal(isValidKuraTheme('non-existent'), false)
  assert.equal(isValidKuraTheme(null), false)
  assert.equal(resolveKuraThemeId('unknown'), 'dai-amber')
  assert.equal(resolveKuraThemeId(undefined), 'dai-amber')
  assert.equal(getKuraThemeMeta('frost-cinnabar').isDark, false)
})

test('persists, reads, removes, and falls back with localStorage adapter', () => {
  const storage = createMemoryStorage()
  assert.equal(readStoredKuraTheme(storage), 'dai-amber')

  writeStoredKuraTheme('azure-gold', storage)
  assert.equal(storage.getItem(KURA_THEME_STORAGE_KEY), 'azure-gold')
  assert.equal(readStoredKuraTheme(storage), 'azure-gold')

  storage.setItem(KURA_THEME_STORAGE_KEY, 'legacy-invalid')
  assert.equal(readStoredKuraTheme(storage), 'dai-amber')

  removeStoredKuraTheme(storage)
  assert.equal(readStoredKuraTheme(storage), 'dai-amber')
})
