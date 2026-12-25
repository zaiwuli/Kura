import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { postConfig } from '@/api/config'
import { DEFAULT_NAV_ORDER, useUIStore } from '@/stores/ui-store'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'

export function NavOrderForm() {
  const saved = useUIStore((s) => s.navigation)
  const setNavigation = useUIStore((s) => s.setNavigation)
  const mode = useUIStore((s) => s.routeNamingMode)
  const client = useQueryClient()
  const [draft, setDraft] = useState<typeof saved | null>(null)
  const value = draft ?? saved
  const setValue = setDraft
  const labels: Record<string, string> = {
    dashboard: mode === 'simple' ? '资源总览' : '观星总览',
    tasks: mode === 'simple' ? '定时任务' : '时轮任务',
    'rank-overview': mode === 'simple' ? '热门榜单' : '天榜排行',
    'download-log': mode === 'simple' ? '下载记录' : '下载历练录',
    subscribes: mode === 'simple' ? '订阅管理' : '灵契订阅',
    'database-search': mode === 'simple' ? '全库搜索' : '巡天搜片',
    articles: mode === 'simple' ? '磁力资源' : '藏经资源',
    'p115-extract': mode === 'simple' ? '115 云解压' : '解印云解压',
    'sub-config': mode === 'simple' ? '订阅规则' : '灵枢配置',
    settings: mode === 'simple' ? '系统设置' : '洞府设置',
    tokens: mode === 'simple' ? 'API 令牌' : '通天令牌',
    'help-center': mode === 'simple' ? '关于系统' : '问道说明',
  }
  const move = (index: number, offset: number) => {
    const order = [...value.order]
    const next = index + offset
    if (next < 0 || next >= order.length) return
    ;[order[index], order[next]] = [order[next], order[index]]
    setValue({ ...value, order })
  }
  const save = async () => {
    const res = await postConfig('UI.navigation', value as never)
    if (res.code === 0) {
      setNavigation(value)
      setDraft(null)
      await client.invalidateQueries({ queryKey: ['UI.navigation'] })
      toast.success(res.message || '导航设置已保存')
    }
  }
  return (
    <section className='space-y-3 rounded-xl border bg-card p-4'>
      <div>
        <h3 className='font-semibold'>导航菜单排序与显示</h3>
        <p className='text-sm text-muted-foreground'>
          设置保存到账号配置，并同步到其他设备。
        </p>
      </div>
      {value.order.map((id, index) => (
        <div key={id} className='flex items-center gap-2 border-b py-2'>
          <span className='flex-1'>{labels[id] ?? id}</span>
          <Button
            type='button'
            size='sm'
            variant='outline'
            disabled={!index}
            onClick={() => move(index, -1)}
          >
            上移
          </Button>
          <Button
            type='button'
            size='sm'
            variant='outline'
            disabled={index === value.order.length - 1}
            onClick={() => move(index, 1)}
          >
            下移
          </Button>
          <Switch
            checked={!value.hidden.includes(id)}
            disabled={id === 'settings'}
            onCheckedChange={(show) =>
              setValue({
                ...value,
                hidden: show
                  ? value.hidden.filter((x) => x !== id)
                  : [...value.hidden, id],
              })
            }
          />
          {id === 'settings' && <span className='text-xs'>必选</span>}
        </div>
      ))}
      <div className='flex gap-2'>
        <Button
          type='button'
          variant='outline'
          onClick={() =>
            setValue({ order: [...DEFAULT_NAV_ORDER], hidden: [] })
          }
        >
          恢复默认
        </Button>
        <Button type='button' onClick={save}>
          保存设置
        </Button>
      </div>
    </section>
  )
}
