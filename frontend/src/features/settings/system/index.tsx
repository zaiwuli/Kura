import { Cog } from 'lucide-react'
import { useUIStore } from '@/stores/ui-store'
import { ContentSection } from '@/features/settings/components/content-section.tsx'
import { NavOrderForm } from '@/features/settings/system/nav-order-form'
import { RouteNamingForm } from '@/features/settings/system/route-naming-form.tsx'
import { SystemConfigForm } from '@/features/settings/system/system-config-form.tsx'

export function SettingsSystem() {
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const isSimple = routeNamingMode === 'simple'

  return (
    <div className='space-y-4'>
      <ContentSection
        title={isSimple ? '系统配置' : '洞府配置'}
        desc={
          isSimple
            ? '配置系统全局代理与辅助地址。'
            : '统筹洞府全局代理与运行法则。'
        }
        icon={<Cog className='h-5 w-5 text-primary' />}
      >
        <SystemConfigForm />
      </ContentSection>

      <RouteNamingForm />
      <NavOrderForm />
    </div>
  )
}
