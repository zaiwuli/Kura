import { useQuery } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import { BellRing, ExternalLink, FileText, RefreshCw } from 'lucide-react'
import { checkUpdate } from '@/api/user.ts'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'

export function DashboardUpdateNotice() {
  const navigate = useNavigate()
  const { data, isFetching, refetch } = useQuery({
    queryKey: ['check-update'],
    queryFn: async () => {
      const res = await checkUpdate()
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  if (!data) {
    return null
  }

  const shouldShow = data.has_update || !data.comparable || Boolean(data.error)
  if (!shouldShow) {
    return null
  }

  const title = data.error
    ? '更新检查失败'
    : data.has_update
      ? `发现新版本 ${data.latest_version ?? ''}`.trim()
      : '当前版本无法比较'

  const description = data.error
    ? data.error
    : data.has_update
      ? `Docker Hub 已发布 ${data.latest_version ?? '--'}，当前运行版本为 ${data.current_version}。`
      : '当前实例未写入标准版本号，建议后续构建时注入 IMMORTAL_VERSION。'

  return (
    <Alert className='border-amber-500/25 bg-amber-500/8'>
      <BellRing className='text-amber-700 dark:text-amber-300' />
      <AlertTitle className='flex flex-wrap items-center gap-2 text-amber-900 dark:text-amber-100'>
        {title}
        {data.cached && <Badge variant='outline'>缓存结果</Badge>}
        {data.release_notes.length > 0 && (
          <Badge variant='outline'>更新说明</Badge>
        )}
      </AlertTitle>
      <AlertDescription className='w-full justify-items-stretch gap-3'>
        <p>{description}</p>
        {data.release_notes.length > 0 ? (
          <ul className='space-y-1 text-sm'>
            {data.release_notes.map((note) => (
              <li key={note} className='flex gap-2'>
                <span className='mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-primary' />
                <span>{note}</span>
              </li>
            ))}
          </ul>
        ) : null}
        {data.release_notes_version &&
        data.release_metadata_matches_latest === false ? (
          <p className='text-sm text-amber-700 dark:text-amber-300'>
            公开日志版本 {data.release_notes_version} 与 Docker Hub 镜像版本{' '}
            {data.latest_version ?? '--'} 当前不一致。
          </p>
        ) : null}
        <div className='flex w-full flex-wrap justify-end gap-2'>
          <Button
            size='sm'
            onClick={() => navigate({ to: '/settings/system' })}
          >
            查看详情
          </Button>
          <Button
            size='sm'
            variant='outline'
            onClick={() => refetch()}
            disabled={isFetching}
          >
            <RefreshCw className={isFetching ? 'animate-spin' : ''} />
            重新检查
          </Button>
          {data.release_notes_url ? (
            <Button size='sm' variant='outline' asChild>
              <a href={data.release_notes_url} target='_blank' rel='noreferrer'>
                <FileText />
                更新日志
                <ExternalLink />
              </a>
            </Button>
          ) : null}
          <Button size='sm' variant='outline' asChild>
            <a href={data.docker_hub_url} target='_blank' rel='noreferrer'>
              打开 Docker Hub
              <ExternalLink />
            </a>
          </Button>
        </div>
      </AlertDescription>
    </Alert>
  )
}
