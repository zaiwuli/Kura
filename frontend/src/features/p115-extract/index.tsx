import { useCallback, useEffect, useState } from 'react'
import { Link } from '@tanstack/react-router'
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  Eye,
  FolderOpen,
  HardDrive,
  KeyRound,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  RotateCcw,
  ScanSearch,
  Settings2,
  ShieldAlert,
  Trash2,
  X,
  XCircle,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  type P115DirRef,
  type P115ExtractSettings,
  type P115ExtractTask,
  type P115FailurePolicy,
  type P115PeekResult,
  type P115SourcePolicy,
  type P115StorageConfig,
  addP115Password,
  cancelP115Task,
  confirmLocalExtract,
  deleteP115Password,
  deleteP115Task,
  fetchP115Passwords,
  fetchP115Settings,
  fetchP115Storage,
  fetchP115Tasks,
  peekArchive,
  retryP115Task,
  triggerP115Scan,
  updateP115Settings,
} from '@/api/p115-extract'
import { useUIStore } from '@/stores/ui-store'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { ConfigDrawer } from '@/components/config-drawer'
import { ContentTitle } from '@/components/content-title.tsx'
import { ImageModeSwitch } from '@/components/image-mode-switch.tsx'
import { Header } from '@/components/layout/header'
import { Main } from '@/components/layout/main'
import { P115FolderPickerDialog } from '@/components/p115-folder-picker-dialog'
import { Search } from '@/components/search'
import { ServerLogDialog } from '@/components/server-log-dialog.tsx'
import { ThemeSwitch } from '@/components/theme-switch'

const STATUS_LABELS: Record<string, string> = {
  all: '全部状态',
  discovered: '已发现',
  waiting_volumes: '等待分卷',
  cloud_queued: '云端排队',
  cloud_running: '云端解压中',
  cloud_retry_wait: '重试等待',
  need_password: '需密码',
  awaiting_confirm: '待人工确认',
  local_queued: '本地排队',
  local_running: '本地解压中',
  finalizing: '收尾中',
  completed: '已完成',
  failed: '已失败',
  cancelled: '已取消',
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let val = bytes
  let idx = 0
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024
    idx += 1
  }
  return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`
}

function statusBadgeVariant(
  status: string
): 'default' | 'secondary' | 'destructive' | 'outline' {
  if (status === 'completed') return 'default'
  if (
    status === 'failed' ||
    status === 'need_password' ||
    status === 'awaiting_confirm'
  ) {
    return 'destructive'
  }
  if (status === 'cloud_running' || status === 'local_running') return 'secondary'
  return 'outline'
}

export function P115ExtractPage() {
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const isSimple = routeNamingMode === 'simple'

  const [storage, setStorage] = useState<P115StorageConfig | null>(null)
  const [settings, setSettings] = useState<P115ExtractSettings | null>(null)
  const [passwords, setPasswords] = useState<string[]>([])
  const [newPassword, setNewPassword] = useState('')
  const [tasks, setTasks] = useState<P115ExtractTask[]>([])
  const [taskTotal, setTaskTotal] = useState(0)
  const [statusFilter, setStatusFilter] = useState('all')
  const [loadingTasks, setLoadingTasks] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [savingSettings, setSavingSettings] = useState(false)
  const [overridePickerSourceId, setOverridePickerSourceId] = useState<string | null>(
    null
  )
  const [peekOpen, setPeekOpen] = useState(false)
  const [peekLoading, setPeekLoading] = useState(false)
  const [peekData, setPeekData] = useState<P115PeekResult | null>(null)
  const [peekError, setPeekError] = useState('')
  const [peekTitle, setPeekTitle] = useState('')

  const loadBase = useCallback(async () => {
    const [stRes, setRes, pwdRes] = await Promise.all([
      fetchP115Storage(),
      fetchP115Settings(),
      fetchP115Passwords(),
    ])
    if (stRes.code === 0 && stRes.data) setStorage(stRes.data)
    if (setRes.code === 0 && setRes.data) setSettings(setRes.data)
    if (pwdRes.code === 0 && pwdRes.data) setPasswords(pwdRes.data)
  }, [])

  const loadTasks = useCallback(async (status: string) => {
    setLoadingTasks(true)
    try {
      const res = await fetchP115Tasks({ status, page: 1, page_size: 50 })
      if (res.code === 0 && res.data) {
        setTasks(res.data.items || [])
        setTaskTotal(res.data.total || 0)
      }
    } finally {
      setLoadingTasks(false)
    }
  }, [])

  useEffect(() => {
    void loadBase()
  }, [loadBase])

  useEffect(() => {
    void loadTasks(statusFilter)
  }, [loadTasks, statusFilter])

  const handleScan = async () => {
    setScanning(true)
    try {
      const res = await triggerP115Scan()
      if (res.code === 0 && res.data) {
        toast.success(
          `扫描完成：${res.data.scanned_sources} 个目录，新增 ${res.data.created} 个任务`
        )
        void loadTasks(statusFilter)
        void loadBase()
      }
    } finally {
      setScanning(false)
    }
  }

  const handleRetry = async (taskId: number) => {
    const res = await retryP115Task(taskId)
    if (res.code === 0) {
      toast.success('任务已重新加入云解压队列')
      void loadTasks(statusFilter)
    }
  }

  const handleCancel = async (taskId: number) => {
    const res = await cancelP115Task(taskId)
    if (res.code === 0) {
      toast.success('任务已取消')
      void loadTasks(statusFilter)
    }
  }

  const handleDelete = async (taskId: number) => {
    const res = await deleteP115Task(taskId, true)
    if (res.code === 0) {
      toast.success('任务已删除并写入忽略表，重扫不会复活')
      void loadTasks(statusFilter)
    }
  }

  const handleConfirmLocal = async (taskId: number) => {
    const res = await confirmLocalExtract(taskId)
    if (res.code === 0) {
      toast.success('已确认切换至本地 7zzs 解压队列')
      void loadTasks(statusFilter)
    }
  }

  const handlePeek = async (task: P115ExtractTask) => {
    setPeekTitle(task.file_name)
    setPeekData(null)
    setPeekError('')
    setPeekOpen(true)
    setPeekLoading(true)
    try {
      const res = await peekArchive({
        task_id: task.id,
        pickcode: task.pickcode,
        fid: task.fid,
        file_name: task.file_name,
        size_bytes: task.size_bytes,
      })
      if (res.code === 0 && res.data) {
        setPeekData(res.data)
        void loadTasks(statusFilter)
      } else {
        setPeekError(res.message || '预探测失败')
      }
    } catch {
      setPeekError('预探测请求异常，请检查网络或 115 底座状态')
    } finally {
      setPeekLoading(false)
    }
  }

  const handleToggleSource = (sourceId: string, checked: boolean) => {
    if (!settings) return
    const next = new Set(settings.enabled_source_ids)
    if (checked) next.add(sourceId)
    else next.delete(sourceId)
    setSettings({ ...settings, enabled_source_ids: Array.from(next) })
  }

  const handleOverrideConfirm = (selected: P115DirRef) => {
    if (!settings || !overridePickerSourceId) return
    setSettings({
      ...settings,
      source_output_overrides: {
        ...settings.source_output_overrides,
        [overridePickerSourceId]: selected,
      },
    })
    setOverridePickerSourceId(null)
  }

  const handleClearOverride = (sourceId: string) => {
    if (!settings) return
    const next = { ...settings.source_output_overrides }
    delete next[sourceId]
    setSettings({ ...settings, source_output_overrides: next })
  }

  const handleSaveSettings = async () => {
    if (!settings) return
    setSavingSettings(true)
    try {
      const res = await updateP115Settings(settings)
      if (res.code === 0 && res.data) {
        setSettings(res.data)
        toast.success('解压策略已保存')
      }
    } finally {
      setSavingSettings(false)
    }
  }

  const handleAddPassword = async () => {
    const pwd = newPassword.trim()
    if (!pwd) return
    const res = await addP115Password(pwd)
    if (res.code === 0 && res.data) {
      setPasswords(res.data)
      setNewPassword('')
      toast.success('已添加密码')
    }
  }

  const handleDeletePassword = async (idx: number) => {
    const res = await deleteP115Password(idx)
    if (res.code === 0 && res.data) {
      setPasswords(res.data)
      toast.success('已删除密码')
    }
  }

  const gov = storage?.governor

  return (
    <>
      <Header>
        <Search />
        <div className='ms-auto flex items-center space-x-4'>
          <ServerLogDialog />
          <ImageModeSwitch />
          <ThemeSwitch />
          <ConfigDrawer />
        </div>
      </Header>

      <Main fixed>
        <ContentTitle
          title={isSimple ? '云端解压' : '解印阁'}
          description={
            isSimple
              ? '管理 115 云解压任务、启用受管来源目录与解压密码本。'
              : '借系统灵库凭证驱动云端解印，统筹分卷识别、退避重试与密匙锦囊。'
          }
          icon={<Archive className='h-8 w-8 text-primary' />}
        />

        {/* 紧凑系统底座状态条 */}
        <div className='bg-card mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3.5 py-2 text-xs'>
          <div className='flex flex-wrap items-center gap-3'>
            <span className='flex items-center gap-1.5 font-medium'>
              {gov?.circuit_open ? (
                <ShieldAlert className='text-destructive h-4 w-4' />
              ) : (
                <CheckCircle2 className='text-primary h-4 w-4' />
              )}
              115 底座：
              {!storage?.has_cookie
                ? '未配置凭证'
                : gov?.circuit_open
                  ? `熔断中（${gov.remaining_seconds}s）`
                  : '正常'}
            </span>
            <span className='text-muted-foreground'>
              今日配额：{gov?.day_count ?? 0} / {gov?.daily_budget ?? 4000}
            </span>
            <span className='text-muted-foreground'>
              小时配额：{gov?.hour_count ?? 0} / {gov?.hourly_budget ?? 600}
            </span>
          </div>
          <Button asChild variant='outline' size='sm' className='h-7 text-xs'>
            <Link to='/settings/storage'>
              <Settings2 className='me-1 h-3.5 w-3.5' />
              前往「{isSimple ? '115 网盘' : '灵库凭证'}」
            </Link>
          </Button>
        </div>

        <Tabs defaultValue='tasks' className='flex min-h-0 flex-1 flex-col'>
          <TabsList className='w-fit shrink-0'>
            <TabsTrigger value='tasks'>解压任务</TabsTrigger>
            <TabsTrigger value='settings'>解压策略与密码本</TabsTrigger>
          </TabsList>

          {/* Tab 1: 解压任务 */}
          <TabsContent
            value='tasks'
            className='mt-3 flex min-h-0 flex-1 flex-col gap-3 overflow-hidden'
          >
            <div className='flex flex-wrap items-center justify-between gap-2'>
              <div className='flex items-center gap-2'>
                <Select value={statusFilter} onValueChange={setStatusFilter}>
                  <SelectTrigger className='h-9 w-40'>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.entries(STATUS_LABELS).map(([key, label]) => (
                      <SelectItem key={key} value={key}>
                        {label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <span className='text-muted-foreground text-xs'>
                  共 {taskTotal} 条任务
                </span>
              </div>

              <div className='flex items-center gap-2'>
                <Button
                  type='button'
                  variant='outline'
                  size='sm'
                  disabled={loadingTasks}
                  onClick={() => void loadTasks(statusFilter)}
                >
                  <RefreshCw
                    className={`me-1.5 h-3.5 w-3.5 ${loadingTasks ? 'animate-spin' : ''}`}
                  />
                  刷新
                </Button>
                <Button
                  type='button'
                  size='sm'
                  disabled={scanning || !storage?.has_cookie}
                  onClick={() => void handleScan()}
                >
                  {scanning ? (
                    <Loader2 className='me-1.5 h-3.5 w-3.5 animate-spin' />
                  ) : (
                    <ScanSearch className='me-1.5 h-3.5 w-3.5' />
                  )}
                  立即扫描
                </Button>
              </div>
            </div>

            <div className='scrollbar-hide min-h-0 flex-1 overflow-auto rounded-lg border'>
              {loadingTasks ? (
                <div className='text-muted-foreground flex h-40 items-center justify-center gap-2 text-sm'>
                  <Loader2 className='h-4 w-4 animate-spin' />
                  正在加载任务...
                </div>
              ) : tasks.length === 0 ? (
                <div className='text-muted-foreground flex h-40 items-center justify-center text-sm'>
                  暂无解压任务。请先在「解压策略与密码本」勾选受管目录后点击「立即扫描」。
                </div>
              ) : (
                <div className='divide-y'>
                  {tasks.map((task) => (
                    <div
                      key={task.id}
                      className='flex flex-col gap-2 p-3.5 sm:flex-row sm:items-center sm:justify-between'
                    >
                      <div className='min-w-0 flex-1 space-y-1'>
                        <div className='flex flex-wrap items-center gap-2'>
                          <Badge variant={statusBadgeVariant(task.status)}>
                            {STATUS_LABELS[task.status] || task.status}
                          </Badge>
                          <span className='truncate font-medium'>
                            {task.file_name}
                          </span>
                          <span className='text-muted-foreground text-xs'>
                            {formatBytes(task.size_bytes)}
                          </span>
                          <Badge
                            variant={
                              task.route_decision === 'local_7zz' ||
                              task.route_decision === 'local'
                                ? 'secondary'
                                : 'outline'
                            }
                            className='text-xs'
                          >
                            {task.route_decision === 'local_7zz' ||
                            task.route_decision === 'local'
                              ? '本地 7zz'
                              : '云端'}
                          </Badge>
                          {task.is_encrypted && (
                            <Badge variant='outline' className='gap-1 text-xs'>
                              <Lock className='h-3 w-3' />
                              已加密
                            </Badge>
                          )}
                          {task.non_utf8 && (
                            <Badge
                              variant='destructive'
                              className='gap-1 text-xs'
                            >
                              <AlertTriangle className='h-3 w-3' />
                              非 UTF-8
                            </Badge>
                          )}
                        </div>
                        <div className='text-muted-foreground truncate text-xs'>
                          目标：{task.output_path || '/'}
                          {task.password_attempts > 0
                            ? ` · 密码尝试 ${task.password_attempts} 次`
                            : ''}
                          {task.cloud_retries > 0
                            ? ` · 重试 ${task.cloud_retries} 次`
                            : ''}
                        </div>
                        {task.route_reason && (
                          <div className='text-muted-foreground text-xs'>
                            路由依据：{task.route_reason}
                          </div>
                        )}
                        {task.name_mapping &&
                          Object.keys(task.name_mapping).length > 0 && (
                            <div className='text-primary text-xs'>
                              长文件名映射：已安全重命名{' '}
                              {Object.keys(task.name_mapping).length} 项（UTF-8
                              超过 240 字节）
                            </div>
                          )}
                        {task.error_message && (
                          <div className='text-destructive text-xs'>
                            {task.error_code ? `[${task.error_code}] ` : ''}
                            {task.error_message}
                          </div>
                        )}
                      </div>

                      <div className='flex shrink-0 flex-wrap items-center gap-1.5'>
                        {task.status === 'awaiting_confirm' && (
                          <Button
                            type='button'
                            size='sm'
                            onClick={() => void handleConfirmLocal(task.id)}
                          >
                            <HardDrive className='me-1 h-3.5 w-3.5' />
                            确认切本地 7zz
                          </Button>
                        )}
                        <Button
                          type='button'
                          variant='outline'
                          size='sm'
                          disabled={!task.pickcode}
                          onClick={() => void handlePeek(task)}
                        >
                          <Eye className='me-1 h-3.5 w-3.5' />
                          预览
                        </Button>
                        <Button
                          type='button'
                          variant='outline'
                          size='sm'
                          onClick={() => void handleRetry(task.id)}
                        >
                          <RotateCcw className='me-1 h-3.5 w-3.5' />
                          重试
                        </Button>
                        <Button
                          type='button'
                          variant='outline'
                          size='sm'
                          onClick={() => void handleCancel(task.id)}
                        >
                          <XCircle className='me-1 h-3.5 w-3.5' />
                          取消
                        </Button>
                        <Button
                          type='button'
                          variant='ghost'
                          size='icon'
                          title='删除并加入忽略表防复活'
                          onClick={() => void handleDelete(task.id)}
                        >
                          <Trash2 className='text-destructive h-4 w-4' />
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </TabsContent>

          {/* Tab 2: 解压策略与密码本 */}
          <TabsContent
            value='settings'
            className='scrollbar-hide mt-3 flex-1 space-y-5 overflow-auto pb-8'
          >
            {settings && (
              <>
                {/* 勾选系统级受管来源目录 */}
                <div className='bg-card space-y-3 rounded-lg border p-4'>
                  <div>
                    <h3 className='font-medium'>启用的受管来源目录</h3>
                    <p className='text-muted-foreground text-xs'>
                      来源目录统一在设置中心「115 网盘」维护，此处仅勾选启用，支持按单目录覆写输出目标。
                    </p>
                  </div>
                  {!storage?.managed_sources?.length ? (
                    <div className='text-muted-foreground rounded-md border border-dashed py-5 text-center text-xs'>
                      系统尚未配置受管来源目录，请先前往「
                      <Link to='/settings/storage' className='text-primary underline'>
                        115 网盘
                      </Link>
                      」添加或从 CD2 导入。
                    </div>
                  ) : (
                    <div className='space-y-2.5'>
                      {storage.managed_sources.map((src) => {
                        const checked = settings.enabled_source_ids.includes(src.id)
                        const override = settings.source_output_overrides[src.id]
                        return (
                          <div
                            key={src.id}
                            className='flex flex-col gap-2 rounded-md border p-3 sm:flex-row sm:items-center sm:justify-between'
                          >
                            <div className='flex items-start gap-2.5'>
                              <Checkbox
                                id={`src-${src.id}`}
                                checked={checked}
                                onCheckedChange={(val) =>
                                  handleToggleSource(src.id, val === true)
                                }
                              />
                              <div className='space-y-0.5'>
                                <Label
                                  htmlFor={`src-${src.id}`}
                                  className='cursor-pointer font-medium'
                                >
                                  {src.label}
                                </Label>
                                <div className='text-muted-foreground font-mono text-xs'>
                                  {src.path} (CID: {src.cid || '未绑定'})
                                </div>
                                {override && (
                                  <div className='text-primary text-xs'>
                                    覆写输出：{override.path} (CID: {override.cid})
                                  </div>
                                )}
                              </div>
                            </div>
                            <div className='flex items-center gap-1.5'>
                              <Button
                                type='button'
                                variant='outline'
                                size='sm'
                                onClick={() => setOverridePickerSourceId(src.id)}
                              >
                                <FolderOpen className='me-1 h-3.5 w-3.5' />
                                覆写输出
                              </Button>
                              {override && (
                                <Button
                                  type='button'
                                  variant='ghost'
                                  size='sm'
                                  onClick={() => handleClearOverride(src.id)}
                                >
                                  恢复默认
                                </Button>
                              )}
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>

                {/* 解压策略 */}
                <div className='bg-card space-y-4 rounded-lg border p-4'>
                  <h3 className='font-medium'>解压策略</h3>
                  <div className='flex items-center justify-between'>
                    <div>
                      <Label>启用日期子目录</Label>
                      <p className='text-muted-foreground text-xs'>
                        按 YYYY-MM-DD/&lt;压缩包名&gt;/ 双层防散落结构输出。
                      </p>
                    </div>
                    <Switch
                      checked={settings.use_date_subdir}
                      onCheckedChange={(val) =>
                        setSettings({ ...settings, use_date_subdir: val })
                      }
                    />
                  </div>
                  <div className='grid gap-4 sm:grid-cols-2'>
                    <div className='space-y-1.5'>
                      <Label>云端失败策略</Label>
                      <Select
                        value={settings.failure_policy}
                        onValueChange={(val) =>
                          setSettings({
                            ...settings,
                            failure_policy: val as P115FailurePolicy,
                          })
                        }
                      >
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value='confirm_local'>
                            待人工确认后转本地（推荐）
                          </SelectItem>
                          <SelectItem value='auto_local'>自动转本地 7zz 解压</SelectItem>
                          <SelectItem value='move_failed'>移入失败隔离目录</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                    <div className='space-y-1.5'>
                      <Label>成功后原包处理</Label>
                      <Select
                        value={settings.source_policy}
                        onValueChange={(val) =>
                          setSettings({
                            ...settings,
                            source_policy: val as P115SourcePolicy,
                          })
                        }
                      >
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value='archive'>移动至默认归档目录</SelectItem>
                          <SelectItem value='keep'>保留原位</SelectItem>
                          <SelectItem value='delete'>校验后删除</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                  </div>
                  <div className='grid gap-4 sm:grid-cols-3'>
                    <div className='space-y-1.5'>
                      <Label htmlFor='max-cloud-size-gb'>
                        云端体积阈值（GiB）
                      </Label>
                      <Input
                        id='max-cloud-size-gb'
                        type='number'
                        min={1}
                        value={settings.max_cloud_size_gb ?? 20}
                        onChange={(e) =>
                          setSettings({
                            ...settings,
                            max_cloud_size_gb: Math.max(
                              1,
                              Number(e.target.value) || 20
                            ),
                          })
                        }
                      />
                    </div>
                    <div className='space-y-1.5'>
                      <Label htmlFor='cloud-password-limit'>
                        云端密码试探上限
                      </Label>
                      <Input
                        id='cloud-password-limit'
                        type='number'
                        min={0}
                        value={settings.cloud_password_limit ?? 3}
                        onChange={(e) =>
                          setSettings({
                            ...settings,
                            cloud_password_limit: Math.max(
                              0,
                              Number(e.target.value) || 0
                            ),
                          })
                        }
                      />
                    </div>
                    <div className='space-y-1.5'>
                      <Label htmlFor='max-dict-mb'>
                        本地 7zz 字典上限（MiB）
                      </Label>
                      <Input
                        id='max-dict-mb'
                        type='number'
                        min={16}
                        value={settings.max_dict_mb ?? 256}
                        onChange={(e) =>
                          setSettings({
                            ...settings,
                            max_dict_mb: Math.max(
                              16,
                              Number(e.target.value) || 256
                            ),
                          })
                        }
                      />
                    </div>
                  </div>
                  <div className='flex justify-end'>
                    <Button
                      type='button'
                      disabled={savingSettings}
                      onClick={() => void handleSaveSettings()}
                    >
                      {savingSettings && (
                        <Loader2 className='me-2 h-4 w-4 animate-spin' />
                      )}
                      保存解压策略
                    </Button>
                  </div>
                </div>
              </>
            )}

            {/* 密码本明文胶囊 */}
            <div className='bg-card space-y-3 rounded-lg border p-4'>
              <div className='flex items-center gap-2'>
                <KeyRound className='text-primary h-4 w-4' />
                <h3 className='font-medium'>解压密码本（加密落盘，明文胶囊管理）</h3>
              </div>
              <div className='flex gap-2'>
                <Input
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder='输入常用解压密码...'
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      void handleAddPassword()
                    }
                  }}
                />
                <Button type='button' onClick={() => void handleAddPassword()}>
                  <Plus className='me-1 h-4 w-4' />
                  添加
                </Button>
              </div>
              {passwords.length === 0 ? (
                <p className='text-muted-foreground text-xs'>暂无密码条目。</p>
              ) : (
                <div className='flex flex-wrap gap-2 pt-1'>
                  {passwords.map((pwd, idx) => (
                    <Badge
                      key={`${pwd}-${idx}`}
                      variant='secondary'
                      className='flex items-center gap-1.5 px-2.5 py-1 font-mono text-xs'
                    >
                      <span>{pwd}</span>
                      <button
                        type='button'
                        className='hover:text-destructive rounded-full p-0.5 transition-colors'
                        onClick={() => void handleDeletePassword(idx)}
                        aria-label={`删除密码 ${pwd}`}
                      >
                        <X className='h-3 w-3' />
                      </button>
                    </Badge>
                  ))}
                </div>
              )}
            </div>
          </TabsContent>
        </Tabs>
      </Main>

      <Dialog open={peekOpen} onOpenChange={setPeekOpen}>
        <DialogContent className='max-h-[85vh] max-w-2xl overflow-hidden'>
          <DialogHeader>
            <DialogTitle className='truncate'>
              压缩包预探测：{peekTitle || '未命名'}
            </DialogTitle>
            <DialogDescription>
              通过 HTTP Range 零整包读取远端目录元数据（累计读取硬熔断 16 MiB）
            </DialogDescription>
          </DialogHeader>

          {peekLoading ? (
            <div className='text-muted-foreground flex h-40 items-center justify-center gap-2 text-sm'>
              <Loader2 className='h-4 w-4 animate-spin' />
              正在执行 Range 预探测...
            </div>
          ) : peekError ? (
            <div className='text-destructive rounded-md border p-4 text-sm'>
              {peekError}
            </div>
          ) : peekData ? (
            <div className='space-y-3 overflow-hidden'>
              <div className='bg-muted/50 flex flex-wrap items-center gap-2 rounded-md border p-2.5 text-xs'>
                <Badge
                  variant={
                    peekData.route_decision === 'local_7zz'
                      ? 'secondary'
                      : 'default'
                  }
                >
                  建议路由：
                  {peekData.route_decision === 'local_7zz'
                    ? '本地 7zz'
                    : '115 云端'}
                </Badge>
                <Badge
                  variant={peekData.is_encrypted ? 'destructive' : 'outline'}
                >
                  {peekData.is_encrypted ? '已加密' : '未加密'}
                </Badge>
                {peekData.non_utf8 && (
                  <Badge variant='destructive' className='gap-1'>
                    <AlertTriangle className='h-3 w-3' />
                    存在 Non-UTF-8 编码风险
                  </Badge>
                )}
                <span className='text-muted-foreground'>
                  共 {peekData.entry_count} 项 · 探测耗流{' '}
                  {formatBytes(peekData.bytes_read)}
                </span>
              </div>

              {peekData.route_reason && (
                <p className='text-muted-foreground text-xs'>
                  路由结论：{peekData.route_reason}
                </p>
              )}

              {!peekData.supported ? (
                <div className='text-muted-foreground rounded-md border border-dashed p-4 text-center text-xs'>
                  当前文件暂不支持 Range ZIP 预探测：
                  {peekData.reason || '远端未返回 206 Partial Content'}
                </div>
              ) : (
                <div className='max-h-[45vh] overflow-auto rounded-md border'>
                  <div className='divide-y text-xs'>
                    {peekData.entries.map((entry, idx) => (
                      <div
                        key={`${entry.name}-${idx}`}
                        className='flex items-center justify-between gap-3 px-3 py-1.5'
                      >
                        <span className='truncate font-mono'>{entry.name}</span>
                        <span className='text-muted-foreground shrink-0'>
                          {entry.is_dir ? '目录' : formatBytes(entry.size)}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : null}
        </DialogContent>
      </Dialog>

      <P115FolderPickerDialog
        open={Boolean(overridePickerSourceId)}
        onOpenChange={(open) => {
          if (!open) setOverridePickerSourceId(null)
        }}
        title='选择该目录的覆写输出目标'
        onConfirm={handleOverrideConfirm}
      />
    </>
  )
}
