export type KuraThemeId =
  | 'dai-amber'
  | 'pine-paper'
  | 'xuan-emerald'
  | 'azure-gold'
  | 'plum-jade'
  | 'bamboo-ochre'
  | 'celadon-gilt'
  | 'moon-mist'
  | 'frost-cinnabar'
  | 'classic-light'
  | 'classic-dark'

export type KuraThemeGroupId = 'library' | 'mineral' | 'celadon' | 'classic'

export type KuraThemeMeta = {
  id: KuraThemeId
  name: string
  group: KuraThemeGroupId
  isDark: boolean
  bgBase: string
  accentPrimary: string
  accentSecondary: string
  themeColor: string
}

export type KuraThemeGroup = {
  id: KuraThemeGroupId
  label: string
  themes: ReadonlyArray<KuraThemeMeta>
}

export const KURA_THEME_STORAGE_KEY = 'kura-theme'
export const DEFAULT_KURA_THEME: KuraThemeId = 'dai-amber'

export const KURA_THEMES: ReadonlyArray<KuraThemeMeta> = [
  // 典藏书阁系（深色）
  {
    id: 'dai-amber',
    name: '黛蓝 · 琥珀',
    group: 'library',
    isDark: true,
    bgBase: '#16242B',
    accentPrimary: '#C89B54',
    accentSecondary: '#B84B39',
    themeColor: '#16242B',
  },
  {
    id: 'pine-paper',
    name: '松烟 · 宣纸',
    group: 'library',
    isDark: true,
    bgBase: '#212320',
    accentPrimary: '#E8DFCE',
    accentSecondary: '#B84B39',
    themeColor: '#212320',
  },
  {
    id: 'xuan-emerald',
    name: '玄青 · 翠微',
    group: 'library',
    isDark: true,
    bgBase: '#121C20',
    accentPrimary: '#5F8E7F',
    accentSecondary: '#C89B54',
    themeColor: '#121C20',
  },
  // 华贵重彩系（深色）
  {
    id: 'azure-gold',
    name: '石青 · 泥金',
    group: 'mineral',
    isDark: true,
    bgBase: '#1E3950',
    accentPrimary: '#E0BA68',
    accentSecondary: '#C95B48',
    themeColor: '#1E3950',
  },
  {
    id: 'plum-jade',
    name: '绛紫 · 玉脂',
    group: 'mineral',
    isDark: true,
    bgBase: '#36212B',
    accentPrimary: '#F2EBD9',
    accentSecondary: '#D8B774',
    themeColor: '#36212B',
  },
  {
    id: 'bamboo-ochre',
    name: '竹青 · 赭石',
    group: 'mineral',
    isDark: true,
    bgBase: '#233028',
    accentPrimary: '#5B7A67',
    accentSecondary: '#9C5C3E',
    themeColor: '#233028',
  },
  // 仙侠清冷系（浅色）
  {
    id: 'celadon-gilt',
    name: '天青 · 鎏金',
    group: 'celadon',
    isDark: false,
    bgBase: '#E4EAE8',
    accentPrimary: '#9CB0AC',
    accentSecondary: '#D8B774',
    themeColor: '#E4EAE8',
  },
  {
    id: 'moon-mist',
    name: '月白 · 苍岚',
    group: 'celadon',
    isDark: false,
    bgBase: '#EEF1F0',
    accentPrimary: '#4A6572',
    accentSecondary: '#B84B39',
    themeColor: '#EEF1F0',
  },
  {
    id: 'frost-cinnabar',
    name: '霜蓝 · 银朱',
    group: 'celadon',
    isDark: false,
    bgBase: '#E7EDF1',
    accentPrimary: '#567080',
    accentSecondary: '#B84B39',
    themeColor: '#E7EDF1',
  },
  // 经典原版
  {
    id: 'classic-light',
    name: '经典 · 浅色',
    group: 'classic',
    isDark: false,
    bgBase: '#FFFFFF',
    accentPrimary: '#0F172A',
    accentSecondary: '#D97706',
    themeColor: '#FFFFFF',
  },
  {
    id: 'classic-dark',
    name: '经典 · 深色',
    group: 'classic',
    isDark: true,
    bgBase: '#020817',
    accentPrimary: '#E2E8F0',
    accentSecondary: '#F59E0B',
    themeColor: '#0B1020',
  },
] as const

export const KURA_THEME_GROUPS: ReadonlyArray<KuraThemeGroup> = [
  {
    id: 'library',
    label: '典藏书阁',
    themes: KURA_THEMES.filter((t) => t.group === 'library'),
  },
  {
    id: 'mineral',
    label: '华贵重彩',
    themes: KURA_THEMES.filter((t) => t.group === 'mineral'),
  },
  {
    id: 'celadon',
    label: '仙侠清冷',
    themes: KURA_THEMES.filter((t) => t.group === 'celadon'),
  },
  {
    id: 'classic',
    label: '经典原版',
    themes: KURA_THEMES.filter((t) => t.group === 'classic'),
  },
] as const

const KURA_THEME_MAP = new Map<string, KuraThemeMeta>(
  KURA_THEMES.map((theme) => [theme.id, theme])
)

export function isValidKuraTheme(value: unknown): value is KuraThemeId {
  return typeof value === 'string' && KURA_THEME_MAP.has(value)
}

export function resolveKuraThemeId(value: unknown): KuraThemeId {
  return isValidKuraTheme(value) ? value : DEFAULT_KURA_THEME
}

export function getKuraThemeMeta(themeId: KuraThemeId): KuraThemeMeta {
  return KURA_THEME_MAP.get(themeId) ?? KURA_THEMES[0]
}

export function readStoredKuraTheme(
  storage?: Pick<Storage, 'getItem'> | null
): KuraThemeId {
  const target =
    storage ?? (typeof window !== 'undefined' ? window.localStorage : null)
  if (!target) return DEFAULT_KURA_THEME
  try {
    return resolveKuraThemeId(target.getItem(KURA_THEME_STORAGE_KEY))
  } catch {
    return DEFAULT_KURA_THEME
  }
}

export function writeStoredKuraTheme(
  themeId: KuraThemeId,
  storage?: Pick<Storage, 'setItem'> | null
): void {
  const target =
    storage ?? (typeof window !== 'undefined' ? window.localStorage : null)
  if (!target) return
  try {
    target.setItem(KURA_THEME_STORAGE_KEY, resolveKuraThemeId(themeId))
  } catch {
    // Ignore storage quota or privacy-mode errors
  }
}

export function removeStoredKuraTheme(
  storage?: Pick<Storage, 'removeItem'> | null
): void {
  const target =
    storage ?? (typeof window !== 'undefined' ? window.localStorage : null)
  if (!target) return
  try {
    target.removeItem(KURA_THEME_STORAGE_KEY)
  } catch {
    // Ignore storage errors
  }
}
