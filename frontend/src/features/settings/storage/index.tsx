import { useEffect, useState } from 'react'
import {
  CheckCircle2,
  FolderOpen,
  HardDrive,
  RotateCcw,
  ShieldAlert,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  fetchP115Storage,
  resetP115Circuit,
  testP115Storage,
  updateP115Storage,
  type P115DirRef,
  type P115StorageConfig,
} from '@/api/p115-extract'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { P115FolderPickerDialog } from '@/components/p115-folder-picker-dialog'
import { ContentSection } from '@/features/settings/components/content-section.tsx'

type PickTarget = 'mount' | 'archive' | 'failed' | null
export function P115StoragePanel() {
  const [config, setConfig] = useState<P115StorageConfig | null>(null)
  const [cookie, setCookie] = useState('')
  const [target, setTarget] = useState<PickTarget>(null)
  useEffect(() => {
    void fetchP115Storage().then((r) => {
      if (r.code === 0 && r.data) setConfig(r.data)
    })
  }, [])
  if (!config)
    return (
      <div className='py-8 text-sm text-muted-foreground'>加载 115 配置…</div>
    )
  const onPick = (dir: P115DirRef) => {
    if (target === 'mount')
      setConfig({
        ...config,
        mount_mapping: {
          ...config.mount_mapping,
          p115_cid: dir.cid,
          p115_path: dir.path,
        },
      })
    if (target === 'archive') setConfig({ ...config, default_archive_dir: dir })
    if (target === 'failed') setConfig({ ...config, default_failed_dir: dir })
    setTarget(null)
  }
  const dirRow = (
    label: string,
    dir: P115DirRef,
    kind: 'archive' | 'failed'
  ) => (
    <div className='space-y-1.5'>
      <Label>{label}</Label>
      <div className='flex gap-2'>
        <Input
          readOnly
          value={(dir?.path || '/') + ' · CID ' + (dir?.cid || '0')}
        />
        <Button variant='outline' onClick={() => setTarget(kind)}>
          <FolderOpen className='me-2 h-4 w-4' />
          选择目录
        </Button>
      </div>
    </div>
  )
  return (
    <>
      <div className='space-y-4'>
        <section className='space-y-3 rounded-lg border bg-card p-4'>
          <div className='flex flex-wrap items-center justify-between gap-2'>
            <div className='flex items-center gap-2'>
              {config.governor.circuit_open ? (
                <ShieldAlert className='h-5 w-5 text-destructive' />
              ) : (
                <CheckCircle2 className='h-5 w-5 text-primary' />
              )}
              <b>115 登录与风控状态</b>
              <Badge
                variant={
                  config.governor.circuit_open ? 'destructive' : 'secondary'
                }
              >
                {config.governor.circuit_open
                  ? '熔断中'
                  : config.has_cookie
                    ? '正常'
                    : '未配置凭证'}
              </Badge>
            </div>
            <div className='flex gap-2'>
              <Button
                size='sm'
                variant='outline'
                disabled={!config.has_cookie}
                onClick={async () => {
                  const r = await testP115Storage()
                  if (r.code === 0)
                    toast.success(
                      r.data?.user_name
                        ? '登录有效：' + r.data.user_name
                        : '登录态有效'
                    )
                }}
              >
                测试登录态
              </Button>
              <Button
                size='sm'
                variant='outline'
                disabled={!config.governor.circuit_open}
                onClick={async () => {
                  const r = await resetP115Circuit()
                  if (r.code === 0 && r.data) {
                    setConfig({ ...config, governor: r.data })
                    toast.success('熔断已解除')
                  }
                }}
              >
                <RotateCcw className='me-1 h-4 w-4' />
                解除熔断
              </Button>
            </div>
          </div>
          <div className='grid grid-cols-2 gap-3 text-xs text-muted-foreground sm:grid-cols-4'>
            <span>
              凭证{' '}
              {config.has_cookie
                ? config.cookie_preview || '已加密保存'
                : '未配置'}
            </span>
            <span>
              小时 {config.governor.hour_count}/{config.governor.hourly_budget}
            </span>
            <span>
              今日 {config.governor.day_count}/{config.governor.daily_budget}
            </span>
            <span>队列 {config.governor.queue_depth}</span>
          </div>
        </section>
        <section className='space-y-3 rounded-lg border bg-card p-4'>
          <Label htmlFor='p115-cookie'>115 Cookie（加密存储）</Label>
          <Input
            id='p115-cookie'
            value={cookie}
            onChange={(e) => setCookie(e.target.value)}
            placeholder={
              config.has_cookie
                ? '留空保持当前凭证，粘贴新 Cookie 可覆盖'
                : '粘贴 UID=...; CID=...; SEID=...;'
            }
          />
          <div className='grid gap-3 sm:grid-cols-2'>
            <Input
              aria-label='小时请求预算'
              type='number'
              value={config.hourly_budget}
              onChange={(e) =>
                setConfig({ ...config, hourly_budget: +e.target.value })
              }
            />
            <Input
              aria-label='每日请求预算'
              type='number'
              value={config.daily_budget}
              onChange={(e) =>
                setConfig({ ...config, daily_budget: +e.target.value })
              }
            />
          </div>
        </section>
        <section className='space-y-3 rounded-lg border bg-card p-4'>
          <div>
            <h3 className='font-medium'>CD2 ↔ 115 顶层根映射</h3>
            <p className='text-xs text-muted-foreground'>
              绑定后自动解压规则将按相对路径查找或创建 115 目录，并映射 CID。
            </p>
          </div>
          <div className='grid gap-3 sm:grid-cols-[1fr_auto_1fr] sm:items-end'>
            <div className='space-y-1.5'>
              <Label>CD2 挂载根路径</Label>
              <Input
                value={config.mount_mapping.cd2_root}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    mount_mapping: {
                      ...config.mount_mapping,
                      cd2_root: e.target.value,
                    },
                  })
                }
                placeholder='/115open'
              />
            </div>
            <span className='hidden pb-2 sm:block'>↔</span>
            <div className='space-y-1.5'>
              <Label>115 对应根目录</Label>
              <div className='flex gap-2'>
                <Input
                  readOnly
                  value={
                    (config.mount_mapping.p115_path || '/') +
                    ' · CID ' +
                    (config.mount_mapping.p115_cid || '0')
                  }
                />
                <Button variant='outline' onClick={() => setTarget('mount')}>
                  <FolderOpen className='me-2 h-4 w-4' />
                  选择
                </Button>
              </div>
            </div>
          </div>
        </section>
        <section className='space-y-3 rounded-lg border bg-card p-4'>
          <h3 className='font-medium'>归档与隔离目录</h3>
          {dirRow(
            '原压缩包按日期归档根目录（成功后移入 YYYY-MM-DD/）',
            config.default_archive_dir,
            'archive'
          )}
          {dirRow('失败隔离目录', config.default_failed_dir, 'failed')}
        </section>
        <div className='flex justify-end'>
          <Button
            onClick={async () => {
              const r = await updateP115Storage({
                cookie: cookie.trim() || undefined,
                hourly_budget: config.hourly_budget,
                daily_budget: config.daily_budget,
                mount_mapping: config.mount_mapping,
                default_archive_dir: config.default_archive_dir,
                default_failed_dir: config.default_failed_dir,
              })
              if (r.code === 0 && r.data) {
                setConfig(r.data)
                setCookie('')
                toast.success('115 配置已保存')
              }
            }}
          >
            保存配置
          </Button>
        </div>
      </div>
      <P115FolderPickerDialog
        open={Boolean(target)}
        onOpenChange={(open) => {
          if (!open) setTarget(null)
        }}
        initialCid={
          target === 'mount'
            ? config.mount_mapping.p115_cid || '0'
            : target === 'archive'
              ? config.default_archive_dir?.cid || '0'
              : config.default_failed_dir?.cid || '0'
        }
        onConfirm={onPick}
      />
    </>
  )
}
export function SettingsStorage() {
  return (
    <ContentSection
      title='115 网盘'
      desc='配置 115 凭证、配额、根映射与归档目录。'
      icon={<HardDrive className='h-5 w-5 text-primary' />}
    >
      <P115StoragePanel />
    </ContentSection>
  )
}
