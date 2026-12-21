import { useEffect, useRef } from 'react'
import { Zap } from 'lucide-react'
import type { ArticleFilter, Section } from '@/api/article.ts'
import { useUIStore } from '@/stores/ui-store'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'

interface FilterBarProps {
  value: ArticleFilter
  categories: Section[]
  onChange: (v: ArticleFilter) => void
}

export function FilterBar({ value, categories, onChange }: FilterBarProps) {
  const scrollAreaRef = useRef<HTMLDivElement>(null)
  const tabsListRef = useRef<HTMLDivElement>(null)
  const quickPushMode = useUIStore((s) => s.quickPushMode)
  const setQuickPushMode = useUIStore((s) => s.setQuickPushMode)

  useEffect(() => {
    if (!scrollAreaRef.current || !tabsListRef.current) return

    const scrollArea = scrollAreaRef.current
    const tabsList = tabsListRef.current
    const activeTab = tabsList.querySelector(
      '[data-state="active"]'
    ) as HTMLElement | null

    if (!activeTab) return

    const scrollContainer = scrollArea.querySelector(
      '[data-radix-scroll-area-viewport]'
    ) as HTMLElement | null
    if (!scrollContainer) return

    const containerRect = scrollContainer.getBoundingClientRect()
    const activeRect = activeTab.getBoundingClientRect()
    const scrollLeft =
      activeTab.offsetLeft - containerRect.width / 2 + activeRect.width / 2

    scrollContainer.scrollTo({
      left: scrollLeft,
      behavior: 'smooth',
    })
  }, [value.section])

  return (
    <div className='relative flex w-full items-center gap-2'>
      <ScrollArea
        ref={scrollAreaRef}
        className='mb-2 min-w-0 flex-1'
        orientation='horizontal'
      >
        <Tabs
          value={value.section || 'all'}
          onValueChange={(v) =>
            onChange({ ...value, section: v === 'all' ? '' : v })
          }
        >
          <TabsList
            ref={tabsListRef}
            className='w-max min-w-full justify-start gap-2 bg-transparent p-0'
            variant='line'
          >
            <TabsTrigger
              value='all'
              className='rounded-xl border border-border/50 bg-background/35 px-3 py-1.5 text-foreground/72 transition-all data-[state=active]:border-amber-500/15 data-[state=active]:bg-amber-500/8 data-[state=active]:text-amber-700 dark:data-[state=active]:text-amber-300'
            >
              全部
            </TabsTrigger>
            {categories.map((c) => (
              <TabsTrigger
                key={c.name}
                value={c.name}
                className='rounded-xl border border-border/50 bg-background/35 px-3 py-1.5 text-foreground/72 transition-all data-[state=active]:border-amber-500/15 data-[state=active]:bg-amber-500/8 data-[state=active]:text-amber-700 dark:data-[state=active]:text-amber-300'
              >
                {c.name}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      </ScrollArea>
      <label
        className='mb-2 flex shrink-0 cursor-pointer items-center gap-1.5 rounded-xl border border-border/50 bg-background/35 px-2.5 py-1.5 text-xs text-foreground/80 transition-colors hover:border-amber-500/30'
        title='开启后卡片下方显示一键推送按钮，使用上次确认的下载器与目录直接推送'
      >
        <Zap className={`h-3.5 w-3.5 ${quickPushMode ? 'text-amber-500' : 'text-muted-foreground'}`} />
        <span className='whitespace-nowrap'>快速模式</span>
        <Switch
          checked={quickPushMode}
          onCheckedChange={setQuickPushMode}
          aria-label='快速模式'
        />
      </label>
    </div>
  )
}
