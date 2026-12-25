export const DASHBOARD_CONFIG_KEY = 'DashboardConfig'
export const DASHBOARD_CONFIG_QUERY_KEY = [DASHBOARD_CONFIG_KEY] as const

export const DASHBOARD_SECTION_DEFINITIONS = [
  {
    key: 'download_dashboard',
    title: '下载总览',
    description: '累计下载次数与各板块分布图表',
  },
  {
    key: 'summary_cards',
    title: '资源汇总',
    description: '总分类数、总资源数与资源规模概览',
  },
  {
    key: 'category_cards',
    title: '分类面板',
    description: '展示各板块资源数量概览',
  },
] as const

export type DashboardSectionKey =
  (typeof DASHBOARD_SECTION_DEFINITIONS)[number]['key']

export interface DashboardConfigPayload {
  sections: DashboardSectionKey[]
}

export const DEFAULT_DASHBOARD_SECTIONS: DashboardSectionKey[] =
  DASHBOARD_SECTION_DEFINITIONS.map((item) => item.key)

export function resolveDashboardSections(
  payload?: DashboardConfigPayload | null
): DashboardSectionKey[] {
  if (!payload || !Array.isArray(payload.sections)) {
    return DEFAULT_DASHBOARD_SECTIONS
  }

  const allowed = new Set(DEFAULT_DASHBOARD_SECTIONS)
  const uniqueSections: DashboardSectionKey[] = []
  for (const key of payload.sections) {
    if (!allowed.has(key) || uniqueSections.includes(key)) {
      continue
    }
    uniqueSections.push(key)
  }
  return uniqueSections
}

export function isDashboardSectionVisible(
  sections: DashboardSectionKey[],
  key: DashboardSectionKey
) {
  return sections.includes(key)
}
