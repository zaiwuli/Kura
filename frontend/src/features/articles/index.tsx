import { useRef, useState } from 'react'
import {
  Download,
  LayoutGrid,
  Library,
  List,
  Loader2,
  Upload,
  Zap,
  Link2,
} from 'lucide-react'
import { toast } from 'sonner'
import { downloadData, uploadArticle } from '@/api/article.ts'
import { useUIStore } from '@/stores/ui-store'
import { useLayout } from '@/context/layout-provider'
import { useIsMobile } from '@/hooks/use-mobile.tsx'
import { Button } from '@/components/ui/button.tsx'
import { Switch } from '@/components/ui/switch'
import { ConfigDrawer } from '@/components/config-drawer'
import { ContentTitle } from '@/components/content-title.tsx'
import { ImageModeSwitch } from '@/components/image-mode-switch.tsx'
import { Header } from '@/components/layout/header'
import { Main } from '@/components/layout/main'
import { Search } from '@/components/search'
import { ServerLogDialog } from '@/components/server-log-dialog.tsx'
import { ThemeSwitch } from '@/components/theme-switch'
import { ArticlesDesktop } from '@/features/articles/components/articles-desktop.tsx'
import { ArticlesMobile } from '@/features/articles/components/articles-mobile.tsx'
import { ArticlesTable } from '@/features/articles/components/articles-table.tsx'
import { ManualLinkDialog } from '@/features/articles/components/manual-link-dialog.tsx'

export function Articles() {
  const isMobile = useIsMobile()
  const { mobileNavigation } = useLayout()
  const [view, setView] = useState<'grid' | 'list'>('grid')
  const [manualLinkOpen, setManualLinkOpen] = useState(false)
  const [importing, setImporting] = useState(false)
  const [exporting, setExporting] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const quickPushMode = useUIStore((s) => s.quickPushMode)
  const setQuickPushMode = useUIStore((s) => s.setQuickPushMode)
  const isSimple = routeNamingMode === 'simple'

  const handleExport = async () => {
    try {
      setExporting(true)
      await downloadData()
    } finally {
      setExporting(false)
    }
  }
  const handleImport = async (file: File) => {
    try {
      setImporting(true)
      const res = await uploadArticle(file)
      if (res.code === 0) {
        toast.success(res.message)
      }
    } finally {
      setImporting(false)
    }
  }
  return (
    <>
      <Header fixed>
        <Search />
        <div className='ms-auto flex items-center space-x-2 sm:space-x-4'>
          <ServerLogDialog />
          <Button
            variant='ghost'
            size='icon'
            onClick={() => fileRef.current?.click()}
            disabled={importing}
          >
            {importing ? (
              <Loader2 size={18} className='animate-spin' />
            ) : (
              <Upload size={18} />
            )}
          </Button>
          <Button
            variant='ghost'
            size='icon'
            onClick={() => handleExport()}
            disabled={exporting}
          >
            {exporting ? (
              <Loader2 size={18} className='animate-spin' />
            ) : (
              <Download size={18} />
            )}
          </Button>
          <input
            ref={fileRef}
            type='file'
            hidden
            accept='.xls,.xlsx,.csv'
            onChange={(e) => {
              const selectedFile = e.currentTarget.files?.[0]
              e.currentTarget.value = ''
              if (selectedFile) {
                handleImport(selectedFile)
              }
            }}
          />
          {!isMobile && (
            <Button
              variant='ghost'
              size='icon'
              onClick={() => setView(view === 'grid' ? 'list' : 'grid')}
              title={view === 'grid' ? '切换为列表' : '切换为网格'}
            >
              {view === 'grid' ? <List size={18} /> : <LayoutGrid size={18} />}
            </Button>
          )}
          <div
            className='flex shrink-0 items-center gap-1.5'
            title='快速模式：开启后卡片下方显示一键推送按钮，使用上次确认的下载器与目录直接推送'
          >
            <Zap
              size={16}
              className={
                quickPushMode
                  ? 'text-[var(--nav-active-fg)]'
                  : 'text-muted-foreground'
              }
            />
            <Switch
              checked={quickPushMode}
              onCheckedChange={setQuickPushMode}
              aria-label='快速模式'
            />
          </div>
          <ImageModeSwitch />
          <ThemeSwitch />
          <ConfigDrawer />
        </div>
      </Header>

      <Main fixed>
        <ContentTitle
          title={isSimple ? '磁力资源' : '藏经资源'}
          description={
            isSimple
              ? '浏览、搜索与下载本地同步的磁力资源。'
              : '收录诸篇磁力卷册，可检索、翻阅与一键入库。'
          }
          icon={<Library className='h-8 w-8 text-primary' />}
          action={
            !isMobile ? (
              <Button className='h-9' onClick={() => setManualLinkOpen(true)}>
                <Link2 className='me-2 h-4 w-4' />
                手动输入链接
              </Button>
            ) : undefined
          }
        />

        {isMobile ? (
          <ArticlesMobile />
        ) : view === 'grid' ? (
          <ArticlesDesktop />
        ) : (
          <ArticlesTable />
        )}
      </Main>
      {isMobile && (
        <Button
          className={`fixed right-4 z-40 h-12 rounded-full px-4 shadow-lg ${mobileNavigation === 'bottom-nav' ? 'bottom-[calc(88px+env(safe-area-inset-bottom))]' : 'bottom-[calc(1.5rem+env(safe-area-inset-bottom))]'}`}
          onClick={() => setManualLinkOpen(true)}
        >
          <Link2 className='me-2 h-4 w-4' />
          手动输入链接
        </Button>
      )}
      <ManualLinkDialog
        open={manualLinkOpen}
        onOpenChange={setManualLinkOpen}
      />
    </>
  )
}
