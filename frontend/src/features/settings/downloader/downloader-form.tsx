import { useEffect, useState } from 'react'
import { useUIStore } from '@/stores/ui-store'
import { ScrollArea } from '@/components/ui/scroll-area.tsx'
import { Separator } from '@/components/ui/separator.tsx'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { DOWNLOADER_META } from '@/features/settings/data/downloader-list'
import { CommonDownloader } from '@/features/settings/downloader/common-downloader'
import { Thunder } from '@/features/settings/downloader/thunder'
import { P115StoragePanel } from '@/features/settings/storage'
import { CloudNas } from './cloudnas'

const P115_TAB_ID = 'p115'
const VALID_TAB_IDS = new Set([
  ...DOWNLOADER_META.map((d) => d.id),
  P115_TAB_ID,
])

function resolveTabId(tab?: string): string {
  return tab && VALID_TAB_IDS.has(tab) ? tab : 'qbittorrent'
}

export function DownloaderForm({ initialTab }: { initialTab?: string }) {
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const isSimple = routeNamingMode === 'simple'
  const [downloaderId, setDownloaderId] = useState<string>(() =>
    resolveTabId(initialTab)
  )

  useEffect(() => {
    if (initialTab && VALID_TAB_IDS.has(initialTab)) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setDownloaderId(initialTab)
    }
  }, [initialTab])

  return (
    <Tabs
      value={downloaderId}
      onValueChange={setDownloaderId}
      className='w-full'
    >
      <ScrollArea orientation='horizontal' type='hover' className='w-full'>
        <TabsList>
          {DOWNLOADER_META.map((d) => (
            <TabsTrigger key={d.id} value={d.id}>
              {d.name}
            </TabsTrigger>
          ))}
          <TabsTrigger value={P115_TAB_ID}>
            {isSimple ? '115 网盘' : '灵库凭证'}
          </TabsTrigger>
        </TabsList>
      </ScrollArea>
      <Separator />
      {DOWNLOADER_META.map((d) => (
        <TabsContent key={d.id} value={d.id}>
          {d.id === 'thunder' && <Thunder downloaderId={d.id} />}
          {d.id === 'clouddrive' && <CloudNas downloaderId={d.id} />}
          {(d.id === 'qbittorrent' || d.id === 'transmission') && (
            <CommonDownloader key={d.id} downloaderId={d.id} />
          )}
        </TabsContent>
      ))}
      <TabsContent value={P115_TAB_ID} className='pt-4'>
        <P115StoragePanel />
      </TabsContent>
    </Tabs>
  )
}
