import { create } from 'zustand'
import { persist } from 'zustand/middleware'

type RouteNamingMode = 'simple' | 'fantasy'
export const DEFAULT_NAV_ORDER = [
  'dashboard',
  'tasks',
  'rank-overview',
  'download-log',
  'subscribes',
  'database-search',
  'articles',
  'p115-extract',
  'sub-config',
  'settings',
  'tokens',
  'help-center',
]
export function normalizeNavigation(value: unknown) {
  const data =
    value && typeof value === 'object'
      ? (value as { order?: unknown; hidden?: unknown })
      : {}
  const order = Array.isArray(data.order)
    ? data.order.filter((x): x is string => typeof x === 'string')
    : []
  const hidden = Array.isArray(data.hidden)
    ? data.hidden.filter(
        (x): x is string => typeof x === 'string' && x !== 'settings'
      )
    : []
  return {
    order: [...new Set([...order, ...DEFAULT_NAV_ORDER])],
    hidden: [...new Set(hidden)],
  }
}

interface UIState {
  hideBottomNav: boolean
  setHideBottomNav: (hide: boolean) => void
  routeNamingMode: RouteNamingMode
  setRouteNamingMode: (mode: RouteNamingMode) => void
  quickPushMode: boolean
  navigation: { order: string[]; hidden: string[] }
  setNavigation: (value: unknown) => void
  setQuickPushMode: (enabled: boolean) => void
}

export const useUIStore = create<UIState>()(
  persist(
    (set) => ({
      hideBottomNav: false,
      setHideBottomNav: (hide) => set({ hideBottomNav: hide }),
      routeNamingMode: 'fantasy',
      setRouteNamingMode: (mode) => set({ routeNamingMode: mode }),
      quickPushMode: false,
      navigation: normalizeNavigation(undefined),
      setNavigation: (value) => set({ navigation: normalizeNavigation(value) }),
      setQuickPushMode: (enabled) => set({ quickPushMode: enabled }),
    }),
    {
      name: 'ui-settings',
    }
  )
)
