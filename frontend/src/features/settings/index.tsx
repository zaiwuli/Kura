import { Outlet } from '@tanstack/react-router'
import {
  Bell,
  Cog,
  Database,
  Download,
  Route,
  Settings2,
  UserPen,
} from 'lucide-react'
import { useUIStore } from '@/stores/ui-store'
import { ConfigDrawer } from '@/components/config-drawer'
import { ContentTitle } from '@/components/content-title.tsx'
import { ImageModeSwitch } from '@/components/image-mode-switch.tsx'
import { Header } from '@/components/layout/header'
import { Main } from '@/components/layout/main'
import { Search } from '@/components/search'
import { ServerLogDialog } from '@/components/server-log-dialog.tsx'
import { ThemeSwitch } from '@/components/theme-switch'
import { TopNav } from '@/features/settings/components/top-nav.tsx'

export function Settings() {
  const simple = useUIStore((s) => s.routeNamingMode === 'simple')
  const navItems = [
    { title: '账号', href: '/settings', icon: <UserPen size={18} /> },
    {
      title: simple ? '下载规则' : '入库秩序',
      href: '/settings/rule',
      icon: <Route size={18} />,
    },
    {
      title: '下载器',
      href: '/settings/downloader',
      icon: <Download size={18} />,
    },
    {
      title: simple ? 'AVdb 同步' : 'AVdb 云库',
      href: '/settings/avdb',
      icon: <Database size={18} />,
    },
    {
      title: '通知',
      href: '/settings/notifications',
      icon: <Bell size={18} />,
    },
    { title: '系统', href: '/settings/system', icon: <Cog size={18} /> },
  ]

  return (
    <>
      <Header fixed>
        <Search />
        <div className='ms-auto flex items-center space-x-4'>
          <ServerLogDialog />
          <ImageModeSwitch />
          <ThemeSwitch />
          <ConfigDrawer />
        </div>
      </Header>
      <Main fixed>
        <ContentTitle
          title={simple ? '系统设置' : '洞府设置'}
          description='管理账号、下载规则、下载器、AVdb 同步、通知与系统设置。'
          icon={<Settings2 className='h-8 w-8 text-primary' />}
        />
        <div className='flex min-h-0 flex-1 flex-col overflow-hidden'>
          <div className='shrink-0'>
            <TopNav items={navItems} />
          </div>
          <div
            className='scrollbar-hide flex-1 overflow-auto md:pb-0'
            data-main-scroll-container
          >
            <Outlet />
          </div>
        </div>
      </Main>
    </>
  )
}
