import { useQuery } from '@tanstack/react-query'
import {
  ExternalLink,
  FileText,
  LoaderCircle,
  RefreshCw,
  Rocket,
} from 'lucide-react'
import { checkUpdate, type UpdateCheckInfo } from '@/api/user.ts'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'

function formatDateTime(value: string | null) {
  if (!value) {
    return '--'
  }

  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return value
  }

  return date.toLocaleString('zh-CN', {
    hour12: false,
  })
}

function getStatusMeta(data: UpdateCheckInfo | undefined) {
  if (!data) {
    return {
      label: '待检查',
      variant: 'secondary' as const,
      description: '点击按钮获取 Docker Hub 上的最新镜像版本。',
    }
  }

  if (data.error) {
    return {
      label: '检查失败',
      variant: 'destructive' as const,
      description: data.error,
    }
  }

  if (!data.comparable) {
    return {
      label: '无法比较',
      variant: 'outline' as const,
      description: '当前版本不是标准发布版本，无法直接与 Docker Hub 标签比较。',
    }
  }

  if (data.has_update) {
    return {
      label: '发现新版本',
      variant: 'default' as const,
      description: `Docker Hub 最新版本为 ${data.latest_version ?? '--'}。`,
    }
  }

  return {
    label: '已是最新',
    variant: 'secondary' as const,
    description: '当前运行版本已与 Docker Hub 最新发布版本一致。',
  }
}

function renderMetadataHint(data: UpdateCheckInfo | undefined) {
  if (!data) {
    return null
  }

  if (
    data.release_notes_version &&
    data.release_metadata_matches_latest === false
  ) {
    return (
      <p className='text-sm text-amber-700 dark:text-amber-300'>
        公共更新日志当前标记为 {data.release_notes_version}，与 Docker Hub
        最新镜像 {data.latest_version ?? '--'} 不一致。
      </p>
    )
  }

  if (data.release_notes.length > 0) {
    return (
      <p className='text-sm text-muted-foreground'>
        已同步公开更新日志版本 {data.release_notes_version ?? '--'}。
      </p>
    )
  }

  return null
}

export function UpdateCheckPanel() {
  const { data, isFetching, refetch } = useQuery({
    queryKey: ['check-update'],
    queryFn: async () => {
      const res = await checkUpdate()
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  const status = getStatusMeta(data)

  return (
    <div className='space-y-4'>
      <div className='flex flex-wrap items-center gap-2'>
        <Badge variant={status.variant}>{status.label}</Badge>
        {data?.cached && <Badge variant='outline'>缓存结果</Badge>}
        {data?.release_notes.length ? (
          <Badge variant='outline'>已同步更新日志</Badge>
        ) : null}
      </div>

      <p className='text-sm text-muted-foreground'>{status.description}</p>
      {renderMetadataHint(data)}

      <div className='grid gap-3 md:grid-cols-2'>
        <div className='rounded-lg border bg-muted/30 p-3'>
          <div className='text-xs text-muted-foreground'>当前版本</div>
          <div className='mt-1 text-sm font-medium'>
            {data?.current_version ?? '--'}
          </div>
        </div>
        <div className='rounded-lg border bg-muted/30 p-3'>
          <div className='text-xs text-muted-foreground'>镜像最新版本</div>
          <div className='mt-1 text-sm font-medium'>
            {data?.latest_version ?? '--'}
          </div>
        </div>
        <div className='rounded-lg border bg-muted/30 p-3'>
          <div className='text-xs text-muted-foreground'>日志最新版本</div>
          <div className='mt-1 text-sm font-medium'>
            {data?.release_notes_version ?? '--'}
          </div>
        </div>
        <div className='rounded-lg border bg-muted/30 p-3'>
          <div className='text-xs text-muted-foreground'>最新推送时间</div>
          <div className='mt-1 text-sm font-medium'>
            {formatDateTime(data?.latest_pushed_at ?? null)}
          </div>
        </div>
        <div className='rounded-lg border bg-muted/30 p-3 md:col-span-2'>
          <div className='text-xs text-muted-foreground'>最近检查时间</div>
          <div className='mt-1 text-sm font-medium'>
            {formatDateTime(data?.checked_at ?? null)}
          </div>
        </div>
      </div>

      {data?.release_notes.length ? (
        <div className='rounded-lg border bg-muted/30 p-3'>
          <div className='mb-2 flex items-center gap-2 text-xs text-muted-foreground'>
            <FileText className='h-4 w-4' />
            更新说明
          </div>
          <ul className='space-y-2 text-sm'>
            {data.release_notes.map((note) => (
              <li key={note} className='flex gap-2'>
                <span className='mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-primary' />
                <span>{note}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className='flex flex-wrap items-center gap-2'>
        <Button onClick={() => refetch()} disabled={isFetching}>
          {isFetching ? (
            <LoaderCircle className='animate-spin' />
          ) : (
            <RefreshCw />
          )}
          检查更新
        </Button>
        <Button variant='outline' asChild>
          <a
            href={
              data?.docker_hub_url ??
              'https://hub.docker.com/r/envyafish/immortal'
            }
            target='_blank'
            rel='noreferrer'
          >
            <Rocket />
            打开 Docker Hub
            <ExternalLink />
          </a>
        </Button>
        {data?.release_notes_url ? (
          <Button variant='outline' asChild>
            <a href={data.release_notes_url} target='_blank' rel='noreferrer'>
              <FileText />
              查看日志
              <ExternalLink />
            </a>
          </Button>
        ) : null}
      </div>
    </div>
  )
}
