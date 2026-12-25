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

// 仙侠版导航数据（保留韵味且一眼能懂用途）
const fantasyNavGroups: SidebarData['navGroups'] = [
  {
    title: '洞府中枢',
    items: [
      { title: '观星总览', url: '/', icon: Mountain },
      {
        title: '时轮任务',
        icon: Clock3,
        items: [
          { url: '/tasks', title: '任务令', icon: BookCheck },
          { url: '/tasks/log', title: '运转记录', icon: Clock3 },
        ],
      },
      {
        title: '天榜排行',
        icon: Trophy,
        url: '/rank/movie',
      },
      { title: '下载历练录', url: '/download-log', icon: Swords },
      { title: '灵契订阅', icon: Heart, url: '/subscribes' },
      { title: '巡天搜片', url: '/subscribes/search', icon: Compass },
      { title: '藏经资源', url: '/articles', icon: ScrollText },
      { title: '解印云解压', url: '/p115-extract', icon: Archive },
    ],
  },
  {
    title: '仙府内务',
    items: [
      { title: '灵枢配置', url: '/sub-config', icon: WandSparkles },
      { title: '洞府设置', url: '/settings', icon: Shield },
      { title: '通天令牌', url: '/tokens', icon: KeyRound },
      { title: '问道说明', url: '/help-center', icon: HelpCircle },
    ],
  },
]

// 通俗版导航数据（简洁直白）
const simpleNavGroups: SidebarData['navGroups'] = [
  {
    title: '功能导航',
    items: [
      { title: '资源总览', url: '/', icon: LayoutDashboard },
      {
        title: '定时任务',
        icon: ListChecks,
        items: [
          { url: '/tasks', title: '任务计划', icon: BookCheck },
          { url: '/tasks/log', title: '任务日志', icon: Clock3 },
        ],
      },
      {
        title: '热门榜单',
        icon: Trophy,
        url: '/rank/movie',
      },
      { title: '下载记录', url: '/download-log', icon: Download },
      {
        title: '订阅管理',
        icon: Heart,
        url: '/subscribes',
      },
      { title: '全库搜索', url: '/subscribes/search', icon: Search },
      { title: '磁力资源', url: '/articles', icon: Newspaper },
      { title: '115 云解压', url: '/p115-extract', icon: Archive },
    ],
  },
  {
    title: '系统管理',
    items: [
      { title: '订阅规则', url: '/sub-config', icon: WandSparkles },
      { title: '系统设置', url: '/settings', icon: Settings },
      { title: 'API 令牌', url: '/tokens', icon: KeyRound },
      { title: '关于系统', url: '/help-center', icon: HelpCircle },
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
