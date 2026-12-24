import {
  Archive,
  BookCheck,
  Clock3,
  Compass,
  Download,
  Heart,
  HelpCircle,
  KeyRound,
  LayoutDashboard,
  ListChecks,
  Mountain,
  Newspaper,
  ScrollText,
  Search,
  Settings,
  Shield,
  Swords,
  Trophy,
  WandSparkles,
} from 'lucide-react'
import { useAuthStore } from '@/stores/auth-store.ts'
import { useUIStore } from '@/stores/ui-store'
import { type SidebarData } from '../types'

// 仙侠版导航数据
const fantasyNavGroups: SidebarData['navGroups'] = [
  {
    title: '洞府中枢',
    items: [
      { title: '观星台', url: '/', icon: Mountain },
      {
        title: '时轮殿',
        icon: Clock3,
        items: [
          { url: '/tasks', title: '阵令', icon: BookCheck },
          { url: '/tasks/log', title: '运转录', icon: Clock3 },
        ],
      },
      {
        title: '天榜',
        icon: Trophy,
        url: '/rank/movie',
      },
      { title: '历练录', url: '/download-log', icon: Swords },
      { title: '灵契簿', icon: Heart, url: '/subscribes' },
      { title: '巡天鉴', url: '/subscribes/search', icon: Compass },
      { title: '藏经阁', url: '/articles', icon: ScrollText },
      { title: '解印阁', url: '/p115-extract', icon: Archive },
    ],
  },
  {
    title: '仙府内务',
    items: [
      { title: '灵枢阁', url: '/sub-config', icon: WandSparkles },
      { title: '道枢', url: '/settings', icon: Shield },
      { title: '法印', url: '/tokens', icon: KeyRound },
      { title: '问道台', url: '/help-center', icon: HelpCircle },
    ],
  },
]

// 通俗版导航数据
const simpleNavGroups: SidebarData['navGroups'] = [
  {
    title: '首页',
    items: [
      { title: '资源总览', url: '/', icon: LayoutDashboard },
      {
        title: '任务管理',
        icon: ListChecks,
        items: [
          { url: '/tasks', title: '任务计划', icon: BookCheck },
          { url: '/tasks/log', title: '任务记录', icon: Clock3 },
        ],
      },
      {
        title: '排行榜',
        icon: Trophy,
        url: '/rank/movie',
      },
      { title: '下载记录', url: '/download-log', icon: Download },
      {
        title: '订阅管理',
        icon: Heart,
        url: '/subscribes',
      },
      { title: '资源搜索', url: '/subscribes/search', icon: Search },
      { title: '磁力资源', url: '/articles', icon: Newspaper },
      { title: '云端解压', url: '/p115-extract', icon: Archive },
    ],
  },
  {
    title: '系统',
    items: [
      { title: '订阅配置', url: '/sub-config', icon: WandSparkles },
      { title: '设置中心', url: '/settings', icon: Settings },
      { title: '访问令牌', url: '/tokens', icon: KeyRound },
      { title: '关于程序', url: '/help-center', icon: HelpCircle },
    ],
  },
]

export function useSidebarData(): SidebarData {
  const routeNamingMode = useUIStore((state) => state.routeNamingMode)
  const navigation = useUIStore((state) => state.navigation)
  const username = useAuthStore((state) => state.auth.username)
  const navGroups =
    routeNamingMode === 'simple' ? simpleNavGroups : fantasyNavGroups
  const idFor = (item: SidebarData['navGroups'][number]['items'][number]) => {
    if ('items' in item && item.items) return 'tasks'
    const urls: Record<string, string> = {
      '/': 'dashboard',
      '/rank/movie': 'rank-overview',
      '/download-log': 'download-log',
      '/subscribes': 'subscribes',
      '/subscribes/search': 'database-search',
      '/articles': 'articles',
      '/p115-extract': 'p115-extract',
      '/sub-config': 'sub-config',
      '/settings': 'settings',
      '/tokens': 'tokens',
      '/help-center': 'help-center',
    }
    return urls[String('url' in item ? item.url : '')]
  }
  const hidden = new Set(navigation.hidden.filter((id) => id !== 'settings'))
  const orderRank = (id: string) => {
    const index = navigation.order.indexOf(id)
    return index === -1 ? Number.MAX_SAFE_INTEGER : index
  }
  const all = navGroups
    .flatMap((group) => group.items)
    .filter((item) => !hidden.has(idFor(item)))
  all.sort((a, b) => orderRank(idFor(a)) - orderRank(idFor(b)))
  return {
    user: {
      name: username,
    },
    navGroups: [{ ...navGroups[0], items: all }],
  }
}
