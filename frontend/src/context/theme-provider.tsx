import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import {
  DEFAULT_KURA_THEME,
  type KuraThemeId,
  getKuraThemeMeta,
  readStoredKuraTheme,
  removeStoredKuraTheme,
  resolveKuraThemeId,
  writeStoredKuraTheme,
} from '@/lib/kura-themes'

type ResolvedTheme = 'dark' | 'light'

type ThemeProviderProps = {
  children: React.ReactNode
  defaultTheme?: KuraThemeId
}

type ThemeProviderState = {
  defaultTheme: KuraThemeId
  theme: KuraThemeId
  resolvedTheme: ResolvedTheme
  setTheme: (theme: KuraThemeId) => void
  resetTheme: () => void
}

const initialState: ThemeProviderState = {
  defaultTheme: DEFAULT_KURA_THEME,
  theme: DEFAULT_KURA_THEME,
  resolvedTheme: 'dark',
  setTheme: () => null,
  resetTheme: () => null,
}

const ThemeContext = createContext<ThemeProviderState>(initialState)

function applyKuraThemeToDocument(themeId: KuraThemeId) {
  const meta = getKuraThemeMeta(themeId)
  const resolved: ResolvedTheme = meta.isDark ? 'dark' : 'light'
  const root = document.documentElement

  root.dataset.theme = meta.id
  root.classList.remove('light', 'dark')
  root.classList.add(resolved)
  root.style.colorScheme = resolved

  const metaThemeColor = document.querySelector('meta[name="theme-color"]')
  if (metaThemeColor) {
    metaThemeColor.setAttribute('content', meta.themeColor)
  }

  let metaColorScheme = document.querySelector('meta[name="color-scheme"]')
  if (!metaColorScheme) {
    metaColorScheme = document.createElement('meta')
    metaColorScheme.setAttribute('name', 'color-scheme')
    document.head.appendChild(metaColorScheme)
  }
  metaColorScheme.setAttribute(
    'content',
    meta.isDark ? 'dark light' : 'light dark'
  )
}

export function ThemeProvider({
  children,
  defaultTheme = DEFAULT_KURA_THEME,
  ...props
}: ThemeProviderProps) {
  const safeDefault = resolveKuraThemeId(defaultTheme)
  const [theme, _setTheme] = useState<KuraThemeId>(() => readStoredKuraTheme())

  const resolvedTheme = useMemo<ResolvedTheme>(
    () => (getKuraThemeMeta(theme).isDark ? 'dark' : 'light'),
    [theme]
  )

  useEffect(() => {
    applyKuraThemeToDocument(theme)
  }, [theme])

  const setTheme = (nextTheme: KuraThemeId) => {
    const resolvedId = resolveKuraThemeId(nextTheme)
    writeStoredKuraTheme(resolvedId)
    _setTheme(resolvedId)
  }

  const resetTheme = () => {
    removeStoredKuraTheme()
    _setTheme(safeDefault)
  }

  const contextValue: ThemeProviderState = {
    defaultTheme: safeDefault,
    theme,
    resolvedTheme,
    setTheme,
    resetTheme,
  }

  return (
    <ThemeContext value={contextValue} {...props}>
      {children}
    </ThemeContext>
  )
}

// eslint-disable-next-line react-refresh/only-export-components
export const useTheme = () => {
  const context = useContext(ThemeContext)

  if (!context) throw new Error('useTheme must be used within a ThemeProvider')

  return context
}
