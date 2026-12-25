import { Database, Layers, Sparkles } from 'lucide-react'
import type { Section } from '@/api/article.ts'
import { useUIStore } from '@/stores/ui-store'
import { Card, CardContent } from '@/components/ui/card.tsx'

const REALM_LEVELS = [
  { simple: '起步阶段', fantasy: '灵气枯竭', threshold: 0 },
  { simple: '初具规模', fantasy: '灵气稀薄', threshold: 5_000 },
  { simple: '稳定增长', fantasy: '灵气平稳', threshold: 20_000 },
  { simple: '丰富充实', fantasy: '灵气充沛', threshold: 200_000 },
  { simple: '海量归藏', fantasy: '灵气鼎盛', threshold: 300_000 },
]

function getRealm(total: number) {
  for (let i = REALM_LEVELS.length - 1; i >= 0; i--) {
    if (total >= REALM_LEVELS[i].threshold) {
      return {
        current: REALM_LEVELS[i],
        next: REALM_LEVELS[i + 1],
      }
    }
  }
  return {
    current: REALM_LEVELS[0],
    next: REALM_LEVELS[1],
  }
}

export function SummaryCards({ data }: { data: Section[] }) {
  const isSimple = useUIStore((s) => s.routeNamingMode === 'simple')
  const total = data.reduce((sum, c) => sum + c.count, 0)
  const realm = getRealm(total)
  const currentName = isSimple ? realm.current.simple : realm.current.fantasy
  const nextName = realm.next
    ? isSimple
      ? realm.next.simple
      : realm.next.fantasy
    : null

  return (
    <div className='grid grid-cols-1 gap-6 lg:grid-cols-3'>
      <Card className='relative overflow-hidden border-primary/20 bg-gradient-to-br from-primary/10 via-background to-background'>
        <div className='absolute -top-8 -right-8 h-32 w-32 rounded-full bg-primary/10 blur-2xl' />
        <CardContent className='flex items-center gap-4 p-6'>
          <div className='rounded-xl bg-primary/15 p-3'>
            <Layers className='h-6 w-6 text-primary' />
          </div>
          <div>
            <div className='text-sm text-muted-foreground'>
              {isSimple ? '板块分类数' : '天地属性（分类）'}
            </div>
            <div className='text-3xl font-bold tracking-tight'>
              {data.length}
            </div>
          </div>
        </CardContent>
      </Card>

      <Card className='relative overflow-hidden border-emerald-500/20 bg-gradient-to-br from-emerald-500/10 via-background to-background'>
        <div className='absolute -top-8 -right-8 h-32 w-32 rounded-full bg-emerald-500/10 blur-2xl' />
        <CardContent className='flex items-center gap-4 p-6'>
          <div className='rounded-xl bg-emerald-500/15 p-3'>
            <Database className='h-6 w-6 text-emerald-500' />
          </div>
          <div>
            <div className='text-sm text-muted-foreground'>
              {isSimple ? '资源总数' : '灵力总数（资源）'}
            </div>
            <div className='text-3xl font-bold tracking-tight tabular-nums'>
              {total.toLocaleString()}
            </div>
          </div>
        </CardContent>
      </Card>

      <Card className='relative overflow-hidden border-purple-500/20 bg-gradient-to-br from-purple-500/10 via-background to-background'>
        <div className='absolute -top-8 -right-8 h-32 w-32 rounded-full bg-purple-500/10 blur-2xl' />
        <CardContent className='flex items-center gap-4 p-6'>
          <div className='rounded-xl bg-purple-500/15 p-3'>
            <Sparkles className='h-6 w-6 text-purple-500' />
          </div>
          <div>
            <div className='text-sm text-muted-foreground'>
              {isSimple ? '资源库规模' : '此方天地（规模）'}
            </div>
            <div className='text-2xl font-bold tracking-tight'>
              {currentName}
            </div>

            {realm.next && nextName && (
              <div className='mt-1 text-xs text-muted-foreground'>
                距离 {nextName} 还需{' '}
                <span className='tabular-nums'>
                  {(realm.next.threshold - total).toLocaleString()}
                </span>{' '}
                {isSimple ? '条资源' : '灵力'}
              </div>
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
