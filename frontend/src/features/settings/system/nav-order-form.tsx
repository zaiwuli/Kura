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
    dashboard: mode === 'simple' ? '资源总览' : '观星台',
    tasks: mode === 'simple' ? '任务管理' : '时轮殿',
    'rank-overview': mode === 'simple' ? '排行榜' : '天榜',
    'download-log': mode === 'simple' ? '下载记录' : '历练录',
    subscribes: mode === 'simple' ? '订阅管理' : '灵契簿',
    'database-search': mode === 'simple' ? '资源搜索' : '巡天鉴',
    articles: mode === 'simple' ? '磁力资源' : '藏经阁',
    'p115-extract': mode === 'simple' ? '云端解压' : '解印阁',
    'sub-config': mode === 'simple' ? '订阅配置' : '灵枢阁',
    settings: mode === 'simple' ? '设置中心' : '道枢',
    tokens: mode === 'simple' ? '访问令牌' : '法印',
    'help-center': mode === 'simple' ? '关于程序' : '问道台',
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
