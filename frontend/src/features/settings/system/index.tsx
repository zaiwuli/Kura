import { Cog } from 'lucide-react'
import { useUIStore } from '@/stores/ui-store'
import { ContentSection } from '@/features/settings/components/content-section.tsx'
import { AvdbSidecarCard } from '@/features/settings/system/avdb-sidecar-card'
import { NavOrderForm } from '@/features/settings/system/nav-order-form'
import { RouteNamingForm } from '@/features/settings/system/route-naming-form.tsx'
import { SystemConfigForm } from '@/features/settings/system/system-config-form.tsx'

export function SettingsSystem() {
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const isSimple = routeNamingMode === 'simple'

  return (
    <div className='space-y-4'>
      <ContentSection
        title={isSimple ? '系统配置' : '天道细则'}
        desc={isSimple ? '配置系统全局设置。' : '统筹洞府全局法则与运行约束。'}
        icon={<Cog className='h-5 w-5 text-primary' />}
      >
        <SystemConfigForm />
      </ContentSection>

      <AvdbSidecarCard />
      <RouteNamingForm />
      <NavOrderForm />
    </div>
  )
}
