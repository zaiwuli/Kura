import { useCallback, useEffect, useState } from 'react'
import { Link } from '@tanstack/react-router'
import {
  AlertTriangle,
  Archive,
  BellRing,
  CheckCircle2,
  Copy,
  Eye,
  FileJson,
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
  type P115HandoffManifestDetail,
  type P115HandoffManifestSummary,
  type P115PeekResult,
  type P115SourcePolicy,
  type P115StorageConfig,
  addP115Password,
  cancelP115Task,
  confirmLocalExtract,
  deleteP115Password,
  deleteP115Task,
  fetchP115HandoffManifest,
  fetchP115HandoffManifests,
  fetchP115Passwords,
  fetchP115Settings,
  fetchP115Storage,
  fetchP115Tasks,
  peekArchive,
  retryP115Task,
  rotateP115BarkKey,
  triggerP115Scan,
  updateP115Settings,
} from '@/api/p115-extract'
import { useUIStore } from '@/stores/ui-store'
import { formatBytes } from '@/lib/format.ts'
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
  if (status === 'cloud_running' || status === 'local_running')
    return 'secondary'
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
  const [overridePickerSourceId, setOverridePickerSourceId] = useState<
    string | null
  >(null)
  const [peekOpen, setPeekOpen] = useState(false)
  const [peekLoading, setPeekLoading] = useState(false)
  const [peekData, setPeekData] = useState<P115PeekResult | null>(null)
  const [peekError, setPeekError] = useState('')
  const [peekTitle, setPeekTitle] = useState('')
  const [cleanupExtInput, setCleanupExtInput] = useState('')
  const [rotatingBarkKey, setRotatingBarkKey] = useState(false)
  const [manifests, setManifests] = useState<P115HandoffManifestSummary[]>([])
  const [loadingManifests, setLoadingManifests] = useState(false)
  const [manifestOpen, setManifestOpen] = useState(false)
  const [manifestLoading, setManifestLoading] = useState(false)
  const [manifestDetail, setManifestDetail] =
    useState<P115HandoffManifestDetail | null>(null)

  const loadBase = useCallback(async () => {
    const [stRes, setRes, pwdRes] = await Promise.all([
      fetchP115Storage(),
      fetchP115Settings(),
      fetchP115Passwords(),
    ])
    if (stRes.code === 0 && stRes.data) setStorage(stRes.data)
    if (setRes.code === 0 && setRes.data) {
      setSettings(setRes.data)
      setCleanupExtInput((setRes.data.cleanup_extensions || []).join(', '))
    }
    if (pwdRes.code === 0 && pwdRes.data) setPasswords(pwdRes.data)
  }, [])

  const loadManifests = useCallback(async () => {
    setLoadingManifests(true)
    try {
      const res = await fetchP115HandoffManifests(50)
      if (res.code === 0 && res.data) {
        setManifests(res.data.items || [])
      }
    } finally {
      setLoadingManifests(false)
    }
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
    // 挂载时拉取初始数据，属外部数据同步
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadBase()
  }, [loadBase])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 状态筛选变化时重新拉取任务列表
    void loadTasks(statusFilter)
  }, [loadTasks, statusFilter])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 挂载时拉取初始数据
    void loadManifests()
  }, [loadManifests])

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
      const parsedExts = cleanupExtInput
        .split(/[,，\s;；]+/)
        .map((x) => x.trim())
        .filter(Boolean)
      const res = await updateP115Settings({
        ...settings,
        cleanup_extensions: parsedExts,
      })
      if (res.code === 0 && res.data) {
        setSettings(res.data)
        setCleanupExtInput((res.data.cleanup_extensions || []).join(', '))
        toast.success('解压策略已保存')
      } else if (res.message) {
        toast.error(res.message)
      }
    } finally {
      setSavingSettings(false)
    }
  }

  const handleCopyBarkWebhook = async () => {
    const path = settings?.bark_webhook_path || ''
    if (!path) return
    const fullUrl =
      typeof window !== 'undefined' ? `${window.location.origin}${path}` : path
    try {
      await navigator.clipboard.writeText(fullUrl)
      toast.success('已复制 Bark 入站 Webhook URL')
    } catch {
      toast.error('复制失败，请手动选中复制')
    }
  }

  const handleRotateBarkKey = async () => {
    setRotatingBarkKey(true)
    try {
      const res = await rotateP115BarkKey()
      if (res.code === 0 && res.data && settings) {
        setSettings({
          ...settings,
          bark_device_key: res.data.bark_device_key,
          bark_webhook_path: res.data.bark_webhook_path,
        })
        toast.success('已轮换 Bark 入站密钥，请更新推送端地址')
      }
    } finally {
      setRotatingBarkKey(false)
    }
  }

  const handleOpenManifest = async (manifestId: string) => {
    setManifestDetail(null)
    setManifestOpen(true)
    setManifestLoading(true)
    try {
      const res = await fetchP115HandoffManifest(manifestId)
      if (res.code === 0 && res.data) {
        setManifestDetail(res.data)
      } else {
        toast.error(res.message || '读取交接清单失败')
      }
    } finally {
      setManifestLoading(false)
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
        <div className='mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-card px-3.5 py-2 text-xs'>
          <div className='flex flex-wrap items-center gap-3'>
            <span className='flex items-center gap-1.5 font-medium'>
              {gov?.circuit_open ? (
                <ShieldAlert className='h-4 w-4 text-destructive' />
              ) : (
                <CheckCircle2 className='h-4 w-4 text-primary' />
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
            <TabsTrigger value='handoff'>交接清单</TabsTrigger>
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
                <span className='text-xs text-muted-foreground'>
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
                <div className='flex h-40 items-center justify-center gap-2 text-sm text-muted-foreground'>
                  <Loader2 className='h-4 w-4 animate-spin' />
                  正在加载任务...
                </div>
              ) : tasks.length === 0 ? (
                <div className='flex h-40 items-center justify-center text-sm text-muted-foreground'>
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
                          <span className='text-xs text-muted-foreground'>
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
                              <AlertTriangle className='h-3 w-3' />非 UTF-8
                            </Badge>
                          )}
                        </div>
                        <div className='truncate text-xs text-muted-foreground'>
                          目标：{task.output_path || '/'}
                          {task.password_attempts > 0
                            ? ` · 密码尝试 ${task.password_attempts} 次`
                            : ''}
                          {task.cloud_retries > 0
                            ? ` · 重试 ${task.cloud_retries} 次`
                            : ''}
                        </div>
                        {task.route_reason && (
                          <div className='text-xs text-muted-foreground'>
                            路由依据：{task.route_reason}
                          </div>
                        )}
                        {task.name_mapping &&
                          Object.keys(task.name_mapping).length > 0 && (
                            <div className='text-xs text-primary'>
                              长文件名映射：已安全重命名{' '}
                              {Object.keys(task.name_mapping).length} 项（UTF-8
                              超过 240 字节）
                            </div>
                          )}
                        {task.error_message && (
                          <div className='text-xs text-destructive'>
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
                          <Trash2 className='h-4 w-4 text-destructive' />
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
                <div className='space-y-3 rounded-lg border bg-card p-4'>
                  <div>
                    <h3 className='font-medium'>启用的受管来源目录</h3>
                    <p className='text-xs text-muted-foreground'>
                      来源目录统一在设置中心「115
                      网盘」维护，此处仅勾选启用，支持按单目录覆写输出目标。
                    </p>
                  </div>
                  {!storage?.managed_sources?.length ? (
                    <div className='rounded-md border border-dashed py-5 text-center text-xs text-muted-foreground'>
                      系统尚未配置受管来源目录，请先前往「
                      <Link
                        to='/settings/storage'
                        className='text-primary underline'
                      >
                        115 网盘
                      </Link>
                      」添加或从 CD2 导入。
                    </div>
                  ) : (
                    <div className='space-y-2.5'>
                      {storage.managed_sources.map((src) => {
                        const checked = settings.enabled_source_ids.includes(
                          src.id
                        )
                        const override =
                          settings.source_output_overrides[src.id]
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
                                <div className='font-mono text-xs text-muted-foreground'>
                                  {src.path} (CID: {src.cid || '未绑定'})
                                  {src.bark_prefix
                                    ? ` · Bark前缀: ${src.bark_prefix}`
                                    : ''}
                                </div>
                                {override && (
                                  <div className='text-xs text-primary'>
                                    覆写输出：{override.path} (CID:{' '}
                                    {override.cid})
                                  </div>
                                )}
                              </div>
                            </div>
                            <div className='flex items-center gap-1.5'>
                              <Button
                                type='button'
                                variant='outline'
                                size='sm'
                                onClick={() =>
                                  setOverridePickerSourceId(src.id)
                                }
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
                <div className='space-y-4 rounded-lg border bg-card p-4'>
                  <h3 className='font-medium'>解压策略</h3>
                  <div className='flex items-center justify-between'>
                    <div>
                      <Label>启用日期子目录</Label>
                      <p className='text-xs text-muted-foreground'>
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
                          <SelectItem value='auto_local'>
                            自动转本地 7zz 解压
                          </SelectItem>
                          <SelectItem value='move_failed'>
                            移入失败隔离目录
                          </SelectItem>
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
                          <SelectItem value='archive'>
                            移动至默认归档目录
                          </SelectItem>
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
                  <div className='flex items-center justify-between'>
                    <div>
                      <Label>启用云端套娃拍平</Label>
                      <p className='text-xs text-muted-foreground'>
                        剥离冗余单层或同名嵌套目录（删空壳前二次复核，碰撞自动重命名）。
                      </p>
                    </div>
                    <Switch
                      checked={settings.flatten_enabled ?? true}
                      onCheckedChange={(val) =>
                        setSettings({ ...settings, flatten_enabled: val })
                      }
                    />
                  </div>
                  <div className='flex items-center justify-between'>
                    <div>
                      <Label>开启原包审批删除（危险开关）</Label>
                      <p className='text-xs text-muted-foreground'>
                        仅当策略为「校验后删除」且同时开启本开关并超过延迟期后才会删除原包。
                      </p>
                    </div>
                    <Switch
                      checked={settings.delete_approved ?? false}
                      onCheckedChange={(val) =>
                        setSettings({ ...settings, delete_approved: val })
                      }
                    />
                  </div>
                  <div className='grid gap-4 sm:grid-cols-2'>
                    <div className='space-y-1.5'>
                      <Label htmlFor='cleanup-extensions'>
                        垃圾后缀清理白名单（逗号分隔）
                      </Label>
                      <Input
                        id='cleanup-extensions'
                        value={cleanupExtInput}
                        onChange={(e) => setCleanupExtInput(e.target.value)}
                        placeholder='例如：.txt, .url, .nfo, .html'
                        className='font-mono text-xs'
                      />
                    </div>
                    <div className='grid grid-cols-2 gap-3'>
                      <div className='space-y-1.5'>
                        <Label htmlFor='delete-delay-hours'>
                          删除延迟（小时）
                        </Label>
                        <Input
                          id='delete-delay-hours'
                          type='number'
                          min={0}
                          max={720}
                          value={settings.delete_delay_hours ?? 24}
                          onChange={(e) =>
                            setSettings({
                              ...settings,
                              delete_delay_hours: Math.max(
                                0,
                                Math.min(720, Number(e.target.value) || 0)
                              ),
                            })
                          }
                        />
                      </div>
                      <div className='space-y-1.5'>
                        <Label htmlFor='handoff-retention-days'>
                          清单保留（天）
                        </Label>
                        <Input
                          id='handoff-retention-days'
                          type='number'
                          min={7}
                          max={90}
                          value={settings.handoff_retention_days ?? 30}
                          onChange={(e) =>
                            setSettings({
                              ...settings,
                              handoff_retention_days: Math.max(
                                7,
                                Math.min(90, Number(e.target.value) || 30)
                              ),
                            })
                          }
                        />
                      </div>
                    </div>
                  </div>
                  {/* Bark 入站聚合触发器 */}
                  <div className='space-y-3 rounded-md border bg-muted/30 p-3.5'>
                    <div className='flex items-center gap-2'>
                      <BellRing className='h-4 w-4 text-primary' />
                      <h4 className='text-sm font-medium'>
                        Bark 入站聚合触发器（最长前缀匹配，未命中零 API 调用）
                      </h4>
                    </div>
                    <div className='space-y-1.5'>
                      <Label>入站 Webhook URL</Label>
                      <div className='flex flex-wrap items-center gap-2'>
                        <Input
                          readOnly
                          value={
                            settings.bark_webhook_path
                              ? typeof window !== 'undefined'
                                ? `${window.location.origin}${settings.bark_webhook_path}`
                                : settings.bark_webhook_path
                              : '加载中...'
                          }
                          className='flex-1 bg-background font-mono text-xs'
                        />
                        <Button
                          type='button'
                          variant='outline'
                          size='sm'
                          onClick={() => void handleCopyBarkWebhook()}
                        >
                          <Copy className='me-1 h-3.5 w-3.5' />
                          复制
                        </Button>
                        <Button
                          type='button'
                          variant='outline'
                          size='sm'
                          disabled={rotatingBarkKey}
                          onClick={() => void handleRotateBarkKey()}
                        >
                          {rotatingBarkKey ? (
                            <Loader2 className='me-1 h-3.5 w-3.5 animate-spin' />
                          ) : (
                            <RotateCcw className='me-1 h-3.5 w-3.5' />
                          )}
                          轮换密钥
                        </Button>
                      </div>
                    </div>
                    <div className='grid gap-3 sm:grid-cols-2'>
                      <div className='space-y-1.5'>
                        <Label htmlFor='bark-window-seconds'>
                          聚合窗口（秒，10~600）
                        </Label>
                        <Input
                          id='bark-window-seconds'
                          type='number'
                          min={10}
                          max={600}
                          value={settings.bark_window_seconds ?? 90}
                          onChange={(e) =>
                            setSettings({
                              ...settings,
                              bark_window_seconds: Math.max(
                                10,
                                Math.min(600, Number(e.target.value) || 90)
                              ),
                            })
                          }
                        />
                      </div>
                      <div className='space-y-1.5'>
                        <Label htmlFor='bark-forward-url'>
                          异步转发 URL（可选，禁用重定向）
                        </Label>
                        <Input
                          id='bark-forward-url'
                          value={settings.bark_forward_url || ''}
                          onChange={(e) =>
                            setSettings({
                              ...settings,
                              bark_forward_url: e.target.value,
                            })
                          }
                          placeholder='https://...'
                          className='font-mono text-xs'
                        />
                      </div>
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
            <div className='space-y-3 rounded-lg border bg-card p-4'>
              <div className='flex items-center gap-2'>
                <KeyRound className='h-4 w-4 text-primary' />
                <h3 className='font-medium'>
                  解压密码本（加密落盘，明文胶囊管理）
                </h3>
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
                <p className='text-xs text-muted-foreground'>暂无密码条目。</p>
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
                        className='rounded-full p-0.5 transition-colors hover:text-destructive'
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

          {/* Tab 3: 交接清单 (handoff/v1) */}
          <TabsContent
            value='handoff'
            className='mt-3 flex min-h-0 flex-1 flex-col gap-3 overflow-hidden'
          >
            <div className='flex items-center justify-between gap-2'>
              <div className='text-xs text-muted-foreground'>
                记录每次解压完成收口生成的 `kura.handoff/v1`
                原子清单（路径已脱敏为 `cloud:/` 与 `work:/`）。
              </div>
              <Button
                type='button'
                variant='outline'
                size='sm'
                disabled={loadingManifests}
                onClick={() => void loadManifests()}
              >
                <RefreshCw
                  className={`me-1.5 h-3.5 w-3.5 ${loadingManifests ? 'animate-spin' : ''}`}
                />
                刷新清单
              </Button>
            </div>
            <div className='scrollbar-hide min-h-0 flex-1 overflow-auto rounded-lg border'>
              {loadingManifests ? (
                <div className='flex h-40 items-center justify-center gap-2 text-sm text-muted-foreground'>
                  <Loader2 className='h-4 w-4 animate-spin' />
                  正在加载交接清单...
                </div>
              ) : manifests.length === 0 ? (
                <div className='flex h-40 items-center justify-center text-sm text-muted-foreground'>
                  暂无交接清单记录。任务完成收口后会自动原子落盘生成。
                </div>
              ) : (
                <div className='divide-y'>
                  {manifests.map((item) => (
                    <div
                      key={item.manifest_id}
                      className='flex flex-col gap-2 p-3.5 sm:flex-row sm:items-center sm:justify-between'
                    >
                      <div className='min-w-0 flex-1 space-y-1'>
                        <div className='flex flex-wrap items-center gap-2'>
                          <FileJson className='h-4 w-4 shrink-0 text-primary' />
                          <span className='truncate font-medium'>
                            {item.file_name}
                          </span>
                          <Badge variant='outline' className='text-xs'>
                            {item.route_decision === 'local_7zz'
                              ? '本地 7zz'
                              : '云端'}
                          </Badge>
                          <Badge
                            variant='secondary'
                            className='font-mono text-xs'
                          >
                            {item.file_count} 个文件
                          </Badge>
                          {item.renamed_count > 0 && (
                            <Badge variant='outline' className='text-xs'>
                              重命名 {item.renamed_count} 项
                            </Badge>
                          )}
                        </div>
                        <div className='truncate font-mono text-xs text-muted-foreground'>
                          {item.manifest_id} · {item.output_path}
                        </div>
                      </div>
                      <Button
                        type='button'
                        variant='outline'
                        size='sm'
                        onClick={() =>
                          void handleOpenManifest(item.manifest_id)
                        }
                      >
                        <Eye className='me-1 h-3.5 w-3.5' />
                        详情
                      </Button>
                    </div>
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
            <div className='flex h-40 items-center justify-center gap-2 text-sm text-muted-foreground'>
              <Loader2 className='h-4 w-4 animate-spin' />
              正在执行 Range 预探测...
            </div>
          ) : peekError ? (
            <div className='rounded-md border p-4 text-sm text-destructive'>
              {peekError}
            </div>
          ) : peekData ? (
            <div className='space-y-3 overflow-hidden'>
              <div className='flex flex-wrap items-center gap-2 rounded-md border bg-muted/50 p-2.5 text-xs'>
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
                <p className='text-xs text-muted-foreground'>
                  路由结论：{peekData.route_reason}
                </p>
              )}

              {!peekData.supported ? (
                <div className='rounded-md border border-dashed p-4 text-center text-xs text-muted-foreground'>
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
                        <span className='shrink-0 text-muted-foreground'>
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

      <Dialog open={manifestOpen} onOpenChange={setManifestOpen}>
        <DialogContent className='max-h-[85vh] max-w-2xl overflow-hidden'>
          <DialogHeader>
            <DialogTitle className='truncate'>
              交接清单详情：{manifestDetail?.file_name || '加载中'}
            </DialogTitle>
            <DialogDescription>
              Schema: {manifestDetail?.schema || 'kura.handoff/v1'} ·
              脱敏路径安全视图
            </DialogDescription>
          </DialogHeader>
          {manifestLoading ? (
            <div className='flex h-40 items-center justify-center gap-2 text-sm text-muted-foreground'>
              <Loader2 className='h-4 w-4 animate-spin' />
              正在读取清单详情...
            </div>
          ) : manifestDetail ? (
            <div className='scrollbar-hide max-h-[60vh] space-y-3 overflow-auto text-xs'>
              <div className='space-y-1 rounded-md border bg-muted/40 p-3 font-mono'>
                <div>清单 ID：{manifestDetail.manifest_id}</div>
                <div>创建时间：{manifestDetail.created_at}</div>
                <div>输出 CID：{manifestDetail.output.cid || '-'}</div>
                <div>输出路径：{manifestDetail.output.path}</div>
                {manifestDetail.output.work_ref && (
                  <div>工作别名：{manifestDetail.output.work_ref}</div>
                )}
              </div>

              <div className='space-y-1.5'>
                <div className='font-medium'>
                  输出文件（{manifestDetail.files?.length || 0}）
                </div>
                {manifestDetail.files?.length ? (
                  <div className='max-h-40 overflow-auto rounded-md border'>
                    <div className='divide-y font-mono'>
                      {manifestDetail.files.map((fp, i) => (
                        <div
                          key={`${fp}-${i}`}
                          className='truncate px-3 py-1.5'
                        >
                          {fp}
                        </div>
                      ))}
                    </div>
                  </div>
                ) : (
                  <p className='text-muted-foreground'>无本地文件清单记录。</p>
                )}
              </div>

              {manifestDetail.name_mapping &&
                Object.keys(manifestDetail.name_mapping).length > 0 && (
                  <div className='space-y-1.5'>
                    <div className='font-medium'>长文件名安全映射</div>
                    <div className='max-h-40 overflow-auto rounded-md border'>
                      <div className='divide-y font-mono'>
                        {Object.entries(manifestDetail.name_mapping).map(
                          ([src, dst]) => (
                            <div key={src} className='px-3 py-1.5 break-all'>
                              <div className='text-muted-foreground'>{src}</div>
                              <div className='text-primary'>→ {dst}</div>
                            </div>
                          )
                        )}
                      </div>
                    </div>
                  </div>
                )}
            </div>
          ) : null}
        </DialogContent>
      </Dialog>
    </>
  )
}
