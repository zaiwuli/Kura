import { Route } from 'lucide-react'
import { useUIStore } from '@/stores/ui-store'
import { ContentSection } from '@/features/settings/components/content-section.tsx'
import RulesManager from '@/features/settings/rule/rule-manager.tsx'

export function SettingsRule() {
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const isSimple = routeNamingMode === 'simple'

  return (
    <ContentSection
      title={isSimple ? '下载规则' : '入库秩序'}
      desc={
        isSimple
          ? '配置资源自动匹配下载器与保存路径的规则。'
          : '一经立定，资源便会循着既定路径流转入库。'
      }
      icon={<Route className='h-5 w-5 text-primary' />}
    >
      <RulesManager />
    </ContentSection>
  )
}
