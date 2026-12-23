import { Route } from '@/routes/_authenticated/settings/downloader'
import { Download } from 'lucide-react'
import { useUIStore } from '@/stores/ui-store'
import { ContentSection } from '@/features/settings/components/content-section.tsx'
import { DownloaderForm } from '@/features/settings/downloader/downloader-form.tsx'

export function SettingsDownloader() {
  const { tab } = Route.useSearch()
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const isSimple = routeNamingMode === 'simple'

  return (
    <ContentSection
      title={isSimple ? '下载器设置' : '下载法器'}
      desc={
        isSimple
          ? '配置下载器类型、保存路径与 115 网盘凭证及受管目录。'
          : '布设下载器、藏经路径与灵库凭证，使资源各归其位。'
      }
      icon={<Download className='h-5 w-5 text-primary' />}
    >
      <DownloaderForm initialTab={tab} />
    </ContentSection>
  )
}
