import { useCallback, useEffect, useState } from 'react'
import { Link } from '@tanstack/react-router'
import {
  KeyRound,
  Loader2,
  RefreshCw,
  ScanSearch,
  Settings2,
  Trash2,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  addP115Password,
  cancelP115Task,
  deleteP115Password,
  deleteP115Task,
  fetchP115Passwords,
  fetchP115Settings,
  fetchP115Storage,
  fetchP115Tasks,
  retryP115Task,
  updateP115Settings,
  type P115ExtractSettings,
  type P115ExtractTask,
  type P115StorageConfig,
} from '@/api/p115-extract'
import { useUIStore } from '@/stores/ui-store'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { ConfigDrawer } from '@/components/config-drawer'
import { ContentTitle } from '@/components/content-title.tsx'
import { Header } from '@/components/layout/header'
import { Main } from '@/components/layout/main'
import { P115FolderPickerDialog } from '@/components/p115-folder-picker-dialog'
import { Search } from '@/components/search'
import { ServerLogDialog } from '@/components/server-log-dialog.tsx'
import { ThemeSwitch } from '@/components/theme-switch'
import { P115ScanDialog, ScanDepthSelect } from './components/scan-dialog'

const initialSettings: P115ExtractSettings = {
  manual_link_auto_extract: false,
  source_cleanup_policy: 'archive_move',
  delay_delete_days: 7,
  failure_policy: 'mark_only',
  flatten_single_dir: true,
}
const filters = [
  ['all', '全部'],
  ['active', '进行中'],
  ['need_password', '需密码'],
  ['completed', '已完成'],
  ['failed', '已失败'],
  ['cancelled', '已取消'],
]
const labels: Record<string, string> = {
  discovered: '已发现',
  waiting_volumes: '等待分卷',
  cloud_queued: '云端排队',
  cloud_running: '云端解压中',
  cloud_retry_wait: '重试等待',
  need_password: '需密码',
  completed: '已完成',
  failed: '已失败',
  cancelled: '已取消',
}

export function P115ExtractPage() {
  const isSimple = useUIStore((s) => s.routeNamingMode === 'simple')
  const [storage, setStorage] = useState<P115StorageConfig | null>(null)
  const [settings, setSettings] = useState(initialSettings)
  const [tasks, setTasks] = useState<P115ExtractTask[]>([])
  const [passwords, setPasswords] = useState<string[]>([])
  const [draft, setDraft] = useState('')
  const [taskPasswords, setTaskPasswords] = useState<Record<number, string>>({})
  const [filter, setFilter] = useState('all')
  const [loading, setLoading] = useState(false)
  const [scanOpen, setScanOpen] = useState(false)
  const [scanDirectoryPickerOpen, setScanDirectoryPickerOpen] = useState(false)
  const mappingDirectory = {
    cid: storage?.mount_mapping?.p115_cid || '',
    name: '',
    path: storage?.mount_mapping?.p115_path || '',
  }
  const defaultScanDirectory =
    settings.scan_dir?.cid || settings.scan_dir?.path
      ? settings.scan_dir
      : mappingDirectory
  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [s, c, p, t] = await Promise.all([
        fetchP115Storage(),
        fetchP115Settings(),
        fetchP115Passwords(),
        fetchP115Tasks({ page: 1, page_size: 50 }),
      ])
      if (s.code === 0 && s.data) setStorage(s.data)
      if (c.code === 0 && c.data) setSettings(c.data)
      if (p.code === 0 && p.data) setPasswords(p.data)
      if (t.code === 0 && t.data) setTasks(t.data.items || [])
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load()
  }, [load])
  const refreshTasks = async () => {
    const r = await fetchP115Tasks({
      status: filter === 'active' ? 'active' : filter,
      page: 1,
      page_size: 50,
    })
    if (r.code === 0 && r.data) setTasks(r.data.items || [])
  }
  const runTaskAction = async (
    action: '取消' | '重试' | '删除',
    request: () => Promise<{ code: number; message: string }>
  ) => {
    try {
      const r = await request()
      if (r.code === 0) {
        toast.success(r.message || `任务${action}成功`)
        await refreshTasks().catch(() => toast.error('刷新任务列表失败'))
      } else {
        toast.error(r.message || `任务${action}失败`)
      }
    } catch {
      toast.error(`任务${action}失败，请检查网络后重试`)
    }
  }
  const saveSettings = async (next: P115ExtractSettings) => {
    try {
      const r = await updateP115Settings(next)
      if (r.code === 0 && r.data) setSettings(r.data)
      else toast.error(r.message || '策略保存失败')
    } catch {
      toast.error('策略保存失败')
    }
  }
  const visible =
    filter === 'all'
      ? tasks
      : filter === 'active'
        ? tasks.filter(
            (t) => !['completed', 'failed', 'cancelled'].includes(t.status)
          )
        : tasks.filter((t) => t.status === filter)
  return (
    <>
      <Header fixed>
        <Search />
        <div className='ms-auto flex items-center gap-3'>
          <ServerLogDialog />
          <ThemeSwitch />
          <ConfigDrawer />
        </div>
      </Header>
      <Main fixed className='min-h-0'>
        <div
          className='scrollbar-hide min-h-0 flex-1 overflow-auto pb-[calc(env(safe-area-inset-bottom,0px)+1rem)]'
          data-main-scroll-container
        >
          <ContentTitle
            title={isSimple ? '115 云解压' : '解印云解压'}
            description={
              isSimple
                ? '管理 115 云端解压任务、密码本与清理策略。'
                : '解印阁 · 115 云端解压任务、密匙与归档策略。'
            }
            icon={<KeyRound className='h-8 w-8 text-primary' />}
          />
          <div className='mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-card p-3 text-sm'>
            <div className='flex flex-wrap items-center gap-x-5 gap-y-2'>
              <span>
                {storage?.has_cookie ? '🟢 115 已登录' : '⚪ 115 未配置'}
              </span>
              <span>
                {storage?.governor?.circuit_open
                  ? '🔴 风控熔断'
                  : '🟢 风控正常'}
              </span>
              <span>
                小时 {storage?.governor?.hour_count || 0}/
                {storage?.governor?.hourly_budget || 0}
              </span>
              <span>
                今日 {storage?.governor?.day_count || 0}/
                {storage?.governor?.daily_budget || 0}
              </span>
              <span className='text-muted-foreground'>
                CD2 {storage?.mount_mapping?.cd2_root || '未配置'} ↔ 115{' '}
                {storage?.mount_mapping?.p115_path || '未配置'}
              </span>
            </div>
            <div className='flex gap-2'>
              <Link
                to='/settings/downloader'
                search={{ tab: 'p115' } as never}
                className='inline-flex h-9 items-center rounded-md border px-3 text-sm'
              >
                配置映射
              </Link>
              <Button
                size='sm'
                disabled={loading || !storage}
                onClick={() => setScanOpen(true)}
              >
                <ScanSearch className='me-1.5 h-4 w-4' />
                立即扫描
              </Button>
              <Button size='sm' variant='outline' onClick={() => void load()}>
                <RefreshCw className='me-1.5 h-4 w-4' />
                刷新
              </Button>
            </div>
          </div>
          <Tabs defaultValue='tasks' className='min-h-0 flex-1'>
            <TabsList className='mb-3'>
              <TabsTrigger value='tasks'>解压任务</TabsTrigger>
              <TabsTrigger value='passwords'>密码本</TabsTrigger>
              <TabsTrigger value='settings'>解压策略</TabsTrigger>
            </TabsList>
            <TabsContent value='tasks' className='space-y-3'>
              <div className='flex flex-wrap gap-2'>
                {filters.map(([id, title]) => (
                  <Button
                    key={id}
                    size='sm'
                    variant={filter === id ? 'default' : 'outline'}
                    onClick={() => setFilter(id)}
                  >
                    {title}
                  </Button>
                ))}
              </div>
              {loading ? (
                <div className='flex justify-center p-8'>
                  <Loader2 className='animate-spin' />
                </div>
              ) : (
                <div className='space-y-2'>
                  {visible.map((task) => (
                    <article
                      key={task.id}
                      className='grid gap-2 rounded-lg border bg-card p-3 md:grid-cols-[minmax(0,2fr)_1fr_1fr_minmax(12rem,1.2fr)_auto] md:items-center'
                    >
                      <div className='min-w-0'>
                        <div
                          className='truncate font-medium'
                          title={task.file_name}
                        >
                          {task.file_name}
                        </div>
                        <div className='truncate text-xs text-muted-foreground'>
                          解压到当前目录 ·{' '}
                          {task.output_path || '路径由根映射推算'}
                        </div>
                      </div>
                      <span className='text-sm'>
                        {labels[task.status] || task.status}
                      </span>
                      <span className='text-xs text-muted-foreground'>
                        {task.update_time || '—'}
                      </span>
                      {task.status === 'need_password' ? (
                        <div className='flex gap-2'>
                          <Input
                            value={taskPasswords[task.id] || ''}
                            onChange={(e) =>
                              setTaskPasswords({
                                ...taskPasswords,
                                [task.id]: e.target.value,
                              })
                            }
                            placeholder='输入解压密码'
                          />
                          <Button
                            size='sm'
                            onClick={() =>
                              runTaskAction('重试', () =>
                                retryP115Task(task.id, taskPasswords[task.id])
                              )
                            }
                          >
                            重试
                          </Button>
                        </div>
                      ) : (
                        <span className='text-xs text-muted-foreground'>
                          {task.error_message || task.route_reason || ''}
                        </span>
                      )}
                      <div className='flex gap-1'>
                        {['failed', 'cancelled'].includes(task.status) && (
                          <Button
                            size='sm'
                            variant='outline'
                            onClick={() =>
                              runTaskAction('重试', () =>
                                retryP115Task(task.id)
                              )
                            }
                          >
                            重试
                          </Button>
                        )}
                        {!['completed', 'failed', 'cancelled'].includes(
                          task.status
                        ) && (
                          <Button
                            size='icon'
                            variant='ghost'
                            title='取消'
                            aria-label='取消'
                            onClick={() =>
                              runTaskAction('取消', () =>
                                cancelP115Task(task.id)
                              )
                            }
                          >
                            ×
                          </Button>
                        )}
                        <Button
                          size='icon'
                          variant='ghost'
                          title='删除'
                          aria-label='删除'
                          onClick={() =>
                            runTaskAction('删除', () => deleteP115Task(task.id))
                          }
                        >
                          <Trash2 className='h-4 w-4' />
                        </Button>
                      </div>
                    </article>
                  ))}
                  {!visible.length && (
                    <p className='py-8 text-center text-sm text-muted-foreground'>
                      当前没有解压任务
                    </p>
                  )}
                </div>
              )}
            </TabsContent>
            <TabsContent value='passwords' className='space-y-4'>
              <div className='flex gap-2'>
                <Input
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  placeholder='输入密码，可多行批量粘贴'
                />
                <Button
                  onClick={async () => {
                    for (const p of draft
                      .split(/\r?\n/)
                      .map((x) => x.trim())
                      .filter(Boolean)) {
                      await addP115Password(p)
                    }
                    setDraft('')
                    await load()
                  }}
                >
                  添加密码
                </Button>
              </div>
              <div className='space-y-2'>
                {passwords.map((p, i) => (
                  <div
                    key={i}
                    className='flex items-center justify-between rounded-md border px-3 py-2 font-mono text-sm'
                  >
                    <span>{p}</span>
                    <Button
                      size='icon'
                      variant='ghost'
                      onClick={async () => {
                        await deleteP115Password(i)
                        await load()
                      }}
                    >
                      <Trash2 className='h-4 w-4' />
                    </Button>
                  </div>
                ))}
              </div>
            </TabsContent>
            <TabsContent
              value='settings'
              className='max-w-2xl space-y-4 rounded-lg border bg-card p-4'
            >
              <div className='space-y-2'>
                <Label>定时/手动默认扫描目录</Label>
                <p className='text-sm break-all text-muted-foreground'>
                  {defaultScanDirectory?.path ||
                    defaultScanDirectory?.name ||
                    '未配置根映射'}
                </p>
                <div className='flex gap-2'>
                  <Button
                    variant='outline'
                    onClick={() => setScanDirectoryPickerOpen(true)}
                  >
                    选择 115 目录
                  </Button>
                  <Button
                    variant='ghost'
                    disabled={
                      !(settings.scan_dir?.cid || settings.scan_dir?.path)
                    }
                    onClick={() =>
                      void saveSettings({
                        ...settings,
                        scan_dir: { cid: '', name: '', path: '' },
                      })
                    }
                  >
                    清空并使用根映射
                  </Button>
                </div>
                <p className='text-xs text-muted-foreground'>
                  定时任务未指定扫描路径时使用此目录，留空使用系统根映射
                </p>
              </div>
              <div className='space-y-2'>
                <Label htmlFor='default-scan-depth'>
                  默认递归深度（0–5 层）
                </Label>
                <ScanDepthSelect
                  id='default-scan-depth'
                  value={settings.scan_max_depth ?? 3}
                  onChange={(depth) =>
                    void saveSettings({ ...settings, scan_max_depth: depth })
                  }
                />
              </div>
              <p className='text-xs text-muted-foreground'>
                可在「设置 → 下载器 →
                CloudDrive2」按保存目录开启自动云解压，或在「
                {isSimple ? '下载规则' : '入库秩序'}」按规则开启。
              </p>
              <div className='flex items-center justify-between gap-4'>
                <div>
                  <Label>手动链接自动解压</Label>
                  <p className='text-xs text-muted-foreground'>
                    新添加的手动下载链接自动进入解压队列
                  </p>
                </div>
                <Switch
                  checked={settings.manual_link_auto_extract}
                  onCheckedChange={(v) =>
                    void saveSettings({
                      ...settings,
                      manual_link_auto_extract: v,
                    })
                  }
                />
              </div>
              <div className='space-y-2'>
                <Label>原压缩包处理</Label>
                <select
                  className='h-9 w-full rounded-md border bg-background px-3'
                  value={settings.source_cleanup_policy}
                  onChange={(e) =>
                    void saveSettings({
                      ...settings,
                      source_cleanup_policy: e.target
                        .value as P115ExtractSettings['source_cleanup_policy'],
                    })
                  }
                >
                  <option value='archive_move'>按日期归档</option>
                  <option value='delay_delete'>延迟删除</option>
                  <option value='keep'>保留</option>
                </select>
              </div>
              {settings.source_cleanup_policy === 'delay_delete' && (
                <div className='space-y-2'>
                  <Label>延迟删除天数</Label>
                  <Input
                    type='number'
                    min={1}
                    value={settings.delay_delete_days}
                    onChange={(e) =>
                      setSettings({
                        ...settings,
                        delay_delete_days: Number(e.target.value),
                      })
                    }
                    onBlur={() => void saveSettings(settings)}
                  />
                </div>
              )}
              <div className='space-y-2'>
                <Label>失败策略</Label>
                <select
                  className='h-9 w-full rounded-md border bg-background px-3'
                  value={settings.failure_policy}
                  onChange={(e) =>
                    void saveSettings({
                      ...settings,
                      failure_policy: e.target
                        .value as P115ExtractSettings['failure_policy'],
                    })
                  }
                >
                  <option value='mark_only'>仅标记</option>
                  <option value='move_to_failed'>移入失败隔离目录</option>
                </select>
              </div>
              <div className='flex items-center justify-between gap-4'>
                <div>
                  <Label>单层目录扁平化</Label>
                  <p className='text-xs text-muted-foreground'>
                    解压后移除唯一顶层目录
                  </p>
                </div>
                <Switch
                  checked={settings.flatten_single_dir}
                  onCheckedChange={(v) =>
                    void saveSettings({ ...settings, flatten_single_dir: v })
                  }
                />
              </div>
              <div className='flex items-center gap-2 text-xs text-muted-foreground'>
                <Settings2 className='h-4 w-4' />
                策略更改后立即生效
              </div>
            </TabsContent>
          </Tabs>
        </div>
      </Main>
      {scanOpen && defaultScanDirectory && (
        <P115ScanDialog
          initialDirectory={defaultScanDirectory}
          defaultDepth={settings.scan_max_depth ?? 3}
          onClose={() => setScanOpen(false)}
          onScanned={refreshTasks}
        />
      )}
      <P115FolderPickerDialog
        open={scanDirectoryPickerOpen}
        onOpenChange={setScanDirectoryPickerOpen}
        initialCid={defaultScanDirectory?.cid || '0'}
        onConfirm={(directory) =>
          void saveSettings({ ...settings, scan_dir: directory })
        }
      />
    </>
  )
}
