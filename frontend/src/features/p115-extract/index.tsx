import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from '@tanstack/react-router'
import {
  AlertTriangle,
  Archive,
  Box,
  CheckCircle2,
  Download,
  Package,
  ChevronLeft,
  ChevronRight,
  FolderOpen,
  HardDrive,
  KeyRound,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  RotateCcw,
  ScanSearch,
  Search as SearchIcon,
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
  triggerP115Scan,
  updateP115Settings,
} from '@/api/p115-extract'
import { useUIStore } from '@/stores/ui-store'
import { formatBytes } from '@/lib/format.ts'
import { formatDateTime } from '@/lib/utils.ts'
import { useIsMobile } from '@/hooks/use-mobile.tsx'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardFooter } from '@/components/ui/card'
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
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

const AUTO_EXTRACT_DOWNLOADER_OPTIONS = [
  { value: 'Downloader.clouddrive', label: 'CloudDrive' },
] as const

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

function isLocalRoute(routeDecision: string) {
  return routeDecision === 'local_7zz' || routeDecision === 'local'
}

function taskStageLabel(task: P115ExtractTask) {
  if (isLocalRoute(task.route_decision)) {
    if (task.status === 'local_running') return '本地 7zz 解压中'
    if (task.status === 'local_queued') return '本地 7zz 排队'
    return '本地 7zz 解压'
  }
  if (task.status === 'cloud_running') return '云端解压中'
  if (task.status === 'cloud_queued') return '云端排队'
  if (task.status === 'cloud_retry_wait') return '云端重试等待'
  return '云端解压'
}

function statusDotClass(status: string) {
  if (status === 'completed') return 'bg-green-500'
  if (
    status === 'failed' ||
    status === 'need_password' ||
    status === 'awaiting_confirm'
  )
    return 'bg-red-500'
  if (status === 'cloud_running' || status === 'local_running')
    return 'bg-blue-500'
  return 'bg-muted-foreground'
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
  const [manifests, setManifests] = useState<P115HandoffManifestSummary[]>([])
  const [loadingManifests, setLoadingManifests] = useState(false)
  const [manifestOpen, setManifestOpen] = useState(false)
  const [manifestLoading, setManifestLoading] = useState(false)
  const [manifestDetail, setManifestDetail] =
    useState<P115HandoffManifestDetail | null>(null)
  const [manifestSearch, setManifestSearch] = useState('')
  const [manifestRouteFilter, setManifestRouteFilter] = useState('all')
  const [manifestPage, setManifestPage] = useState(1)
  const isMobile = useIsMobile()
  const MANIFEST_PAGE_SIZE = 10

  const filteredManifests = useMemo(() => {
    const q = manifestSearch.trim().toLowerCase()
    return manifests.filter((item) => {
      if (
        manifestRouteFilter === 'local_7zz' &&
        item.route_decision !== 'local_7zz'
      )
        return false
      if (
        manifestRouteFilter === 'cloud' &&
        item.route_decision === 'local_7zz'
      )
        return false
      if (!q) return true
      return (
        item.file_name.toLowerCase().includes(q) ||
        item.manifest_id.toLowerCase().includes(q)
      )
    })
  }, [manifests, manifestSearch, manifestRouteFilter])
  const manifestTotalPages = Math.max(
    1,
    Math.ceil(filteredManifests.length / MANIFEST_PAGE_SIZE)
  )
  const safeManifestPage = Math.min(manifestPage, manifestTotalPages)
  const pagedManifests = filteredManifests.slice(
    (safeManifestPage - 1) * MANIFEST_PAGE_SIZE,
    safeManifestPage * MANIFEST_PAGE_SIZE
  )

  const loadBase = useCallback(async () => {
    const [stRes, setRes, pwdRes] = await Promise.all([
      fetchP115Storage(),
      fetchP115Settings(),
      fetchP115Passwords(),
    ])
    if (stRes.code === 0 && stRes.data) setStorage(stRes.data)
    if (setRes.code === 0 && setRes.data) {
      setSettings(setRes.data)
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

  const handleToggleAutoExtractDownloader = (
    downloader: string,
    checked: boolean
  ) => {
    if (!settings) return
    const current = settings.auto_extract_downloader ?? [
      'Downloader.clouddrive',
    ]
    const next = new Set(current)
    if (checked) next.add(downloader)
    else next.delete(downloader)
    setSettings({ ...settings, auto_extract_downloader: Array.from(next) })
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
      const res = await updateP115Settings({ ...settings })
      if (res.code === 0 && res.data) {
        setSettings(res.data)
        toast.success('解压策略已保存')
      } else if (res.message) {
        toast.error(res.message)
      }
    } finally {
      setSavingSettings(false)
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
              ) : isMobile ? (
                <div className='space-y-2 p-2'>
                  {tasks.map((task) => {
                    const local = isLocalRoute(task.route_decision)
                    const Icon = local ? Box : Download
                    return (
                      <Card key={task.id} className='w-full'>
                        <CardContent className='space-y-3 pt-4'>
                          <div className='flex min-w-0 items-start gap-2.5'>
                            <Icon className='mt-0.5 h-5 w-5 shrink-0 text-muted-foreground' />
                            <div className='min-w-0 flex-1 space-y-1'>
                              <div className='flex flex-wrap items-center gap-1.5'>
                                <span
                                  className='min-w-0 truncate font-medium'
                                  title={task.file_name}
                                >
                                  {task.file_name}
                                </span>
                                {task.is_encrypted && (
                                  <Badge
                                    variant='outline'
                                    className='gap-1 text-xs'
                                  >
                                    <Lock className='h-3 w-3' />
                                    已加密
                                  </Badge>
                                )}
                                {task.non_utf8 && (
                                  <Badge
                                    variant='destructive'
                                    className='gap-1 text-xs'
                                  >
                                    <AlertTriangle className='h-3 w-3' />非
                                    UTF-8
                                  </Badge>
                                )}
                              </div>
                              <p
                                className={`truncate text-xs ${task.error_message ? 'text-destructive' : 'text-muted-foreground'}`}
                                title={
                                  task.error_message
                                    ? `${task.error_code ? task.error_code + ': ' : ''}${task.error_message}`
                                    : `目标：${task.output_path || '/'}`
                                }
                              >
                                {task.error_message
                                  ? `${task.error_code ? task.error_code + ': ' : ''}${task.error_message}`
                                  : `目标：${task.output_path || '/'}`}
                              </p>
                            </div>
                          </div>
                          <dl className='space-y-2 text-sm'>
                            <div className='flex items-center justify-between gap-3'>
                              <dt className='text-muted-foreground'>
                                类型 / 阶段
                              </dt>
                              <dd className='text-right'>
                                解压任务
                                <span className='block text-xs text-muted-foreground'>
                                  {taskStageLabel(task)}
                                </span>
                              </dd>
                            </div>
                            <div className='flex items-center justify-between gap-3'>
                              <dt className='text-muted-foreground'>状态</dt>
                              <dd className='flex items-center gap-1.5'>
                                <span
                                  className={`h-2 w-2 shrink-0 rounded-full ${statusDotClass(task.status)}`}
                                />
                                {STATUS_LABELS[task.status] || task.status}
                              </dd>
                            </div>
                            <div className='flex items-center justify-between gap-3'>
                              <dt className='text-muted-foreground'>
                                更新时间
                              </dt>
                              <dd>
                                {task.update_time
                                  ? formatDateTime(task.update_time)
                                  : task.create_time
                                    ? formatDateTime(task.create_time)
                                    : '-'}
                              </dd>
                            </div>
                          </dl>
                        </CardContent>
                        <CardFooter className='flex flex-wrap items-center gap-1.5'>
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
                            size='sm'
                            disabled={!task.pickcode}
                            onClick={() => void handlePeek(task)}
                          >
                            详情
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
                            size='icon'
                            title='取消'
                            aria-label='取消'
                            onClick={() => void handleCancel(task.id)}
                          >
                            <XCircle className='h-4 w-4' />
                          </Button>
                          <Button
                            type='button'
                            variant='ghost'
                            size='icon'
                            title='删除并加入忽略表防复活'
                            aria-label='删除'
                            onClick={() => void handleDelete(task.id)}
                          >
                            <Trash2 className='h-4 w-4 text-destructive' />
                          </Button>
                        </CardFooter>
                      </Card>
                    )
                  })}
                </div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>任务名称与详情</TableHead>
                      <TableHead>类型 / 阶段</TableHead>
                      <TableHead>状态</TableHead>
                      <TableHead>更新时间</TableHead>
                      <TableHead className='text-right'>操作</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {tasks.map((task) => {
                      const local = isLocalRoute(task.route_decision)
                      const Icon = local ? Package : Download
                      return (
                        <TableRow key={task.id}>
                          <TableCell className='max-w-md'>
                            <div className='flex min-w-0 items-start gap-2.5'>
                              <Icon className='mt-0.5 h-5 w-5 shrink-0 text-muted-foreground' />
                              <div className='min-w-0 space-y-1'>
                                <div className='flex flex-wrap items-center gap-1.5'>
                                  <span
                                    className='min-w-0 truncate font-medium'
                                    title={task.file_name}
                                  >
                                    {task.file_name}
                                  </span>
                                  {task.is_encrypted && (
                                    <Badge
                                      variant='outline'
                                      className='gap-1 text-xs'
                                    >
                                      <Lock className='h-3 w-3' />
                                      已加密
                                    </Badge>
                                  )}
                                  {task.non_utf8 && (
                                    <Badge
                                      variant='destructive'
                                      className='gap-1 text-xs'
                                    >
                                      <AlertTriangle className='h-3 w-3' />非
                                      UTF-8
                                    </Badge>
                                  )}
                                </div>
                                <p
                                  className={`truncate text-xs ${task.error_message ? 'text-destructive' : 'text-muted-foreground'}`}
                                  title={
                                    task.error_message
                                      ? `${task.error_code ? task.error_code + ': ' : ''}${task.error_message}`
                                      : `目标：${task.output_path || '/'}`
                                  }
                                >
                                  {task.error_message
                                    ? `${task.error_code ? task.error_code + ': ' : ''}${task.error_message}`
                                    : `目标：${task.output_path || '/'}`}
                                </p>
                              </div>
                            </div>
                          </TableCell>
                          <TableCell className='whitespace-nowrap'>
                            解压任务
                            <span className='block text-xs text-muted-foreground'>
                              {taskStageLabel(task)}
                            </span>
                          </TableCell>
                          <TableCell className='whitespace-nowrap'>
                            <span className='flex items-center gap-1.5'>
                              <span
                                className={`h-2 w-2 shrink-0 rounded-full ${statusDotClass(task.status)}`}
                              />
                              {STATUS_LABELS[task.status] || task.status}
                            </span>
                          </TableCell>
                          <TableCell className='text-sm whitespace-nowrap text-muted-foreground'>
                            {task.update_time
                              ? formatDateTime(task.update_time)
                              : task.create_time
                                ? formatDateTime(task.create_time)
                                : '-'}
                          </TableCell>
                          <TableCell>
                            <div className='flex items-center justify-end gap-1.5'>
                              {task.status === 'awaiting_confirm' && (
                                <Button
                                  type='button'
                                  size='sm'
                                  onClick={() =>
                                    void handleConfirmLocal(task.id)
                                  }
                                >
                                  <HardDrive className='me-1 h-3.5 w-3.5' />
                                  确认切本地 7zz
                                </Button>
                              )}
                              <Button
                                type='button'
                                size='sm'
                                disabled={!task.pickcode}
                                onClick={() => void handlePeek(task)}
                              >
                                详情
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
                                size='icon'
                                title='取消'
                                aria-label='取消'
                                onClick={() => void handleCancel(task.id)}
                              >
                                <XCircle className='h-4 w-4' />
                              </Button>
                              <Button
                                type='button'
                                variant='ghost'
                                size='icon'
                                title='删除并加入忽略表防复活'
                                aria-label='删除'
                                onClick={() => void handleDelete(task.id)}
                              >
                                <Trash2 className='h-4 w-4 text-destructive' />
                              </Button>
                            </div>
                          </TableCell>
                        </TableRow>
                      )
                    })}
                  </TableBody>
                </Table>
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
                  <div className='space-y-3 rounded-md border p-3'>
                    <div className='space-y-1'>
                      <Label>下载完成自动监测的下载器</Label>
                      <p className='text-xs text-muted-foreground'>
                        仅对已匹配的受管目录触发扫描，空选即关闭自动监测。
                      </p>
                    </div>
                    <div className='flex flex-wrap gap-4'>
                      {AUTO_EXTRACT_DOWNLOADER_OPTIONS.map((option) => {
                        const checked = (
                          settings.auto_extract_downloader ?? [
                            'Downloader.clouddrive',
                          ]
                        ).includes(option.value)
                        return (
                          <div
                            key={option.value}
                            className='flex items-center gap-2'
                          >
                            <Checkbox
                              id={`auto-dl-${option.value}`}
                              checked={checked}
                              onCheckedChange={(val) =>
                                handleToggleAutoExtractDownloader(
                                  option.value,
                                  val === true
                                )
                              }
                            />
                            <Label
                              htmlFor={`auto-dl-${option.value}`}
                              className='cursor-pointer font-normal'
                            >
                              {option.label}
                            </Label>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                  <div className='flex items-center justify-between'>
                    <div>
                      <Label>手动输入链接自动监测解压</Label>
                      <p className='text-xs text-muted-foreground'>
                        控制手动输入磁力链接下载完成后是否自动进入监测并触发云解压（仅限已匹配的受管目录）。
                      </p>
                    </div>
                    <Switch
                      checked={settings.manual_link_auto_extract ?? true}
                      onCheckedChange={(val) =>
                        setSettings({
                          ...settings,
                          manual_link_auto_extract: val,
                        })
                      }
                    />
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
            <div className='flex flex-wrap items-center justify-between gap-2'>
              <div className='flex flex-wrap items-center gap-2'>
                <div className='relative'>
                  <SearchIcon className='pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground' />
                  <Input
                    value={manifestSearch}
                    onChange={(e) => {
                      setManifestSearch(e.target.value)
                      setManifestPage(1)
                    }}
                    placeholder='按文件名 / 清单 ID 搜索'
                    className='h-9 w-64 ps-8'
                  />
                </div>
                <Select
                  value={manifestRouteFilter}
                  onValueChange={(v) => {
                    setManifestRouteFilter(v)
                    setManifestPage(1)
                  }}
                >
                  <SelectTrigger className='h-9 w-32'>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value='all'>全部路线</SelectItem>
                    <SelectItem value='cloud'>云端</SelectItem>
                    <SelectItem value='local_7zz'>本地 7zz</SelectItem>
                  </SelectContent>
                </Select>
                <span className='text-xs text-muted-foreground'>
                  共 {filteredManifests.length} 条清单
                </span>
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
            <p className='text-xs text-muted-foreground'>
              记录每次解压完成收口生成的 `kura.handoff/v1`
              原子清单（路径已脱敏为 `cloud:/` 与 `work:/`）。
            </p>
            <div className='scrollbar-hide min-h-0 flex-1 overflow-auto'>
              {loadingManifests ? (
                <div className='flex h-40 items-center justify-center gap-2 text-sm text-muted-foreground'>
                  <Loader2 className='h-4 w-4 animate-spin' />
                  正在加载交接清单...
                </div>
              ) : pagedManifests.length === 0 ? (
                <div className='flex h-40 items-center justify-center rounded-lg border text-sm text-muted-foreground'>
                  {manifests.length === 0
                    ? '暂无交接清单记录。任务完成收口后会自动原子落盘生成。'
                    : '没有符合当前搜索 / 筛选条件的清单。'}
                </div>
              ) : isMobile ? (
                <div className='space-y-2 p-2'>
                  {pagedManifests.map((item) => {
                    const local = isLocalRoute(item.route_decision)
                    const Icon = local ? Box : Download
                    return (
                      <Card key={item.manifest_id} className='w-full'>
                        <CardContent className='space-y-3 pt-4'>
                          <div className='flex min-w-0 items-start gap-2.5'>
                            <Icon className='mt-0.5 h-5 w-5 shrink-0 text-muted-foreground' />
                            <div className='min-w-0 flex-1 space-y-1'>
                              <div className='flex flex-wrap items-center gap-1.5'>
                                <span
                                  className='min-w-0 truncate font-medium'
                                  title={item.file_name}
                                >
                                  {item.file_name}
                                </span>
                                <Badge variant='outline' className='text-xs'>
                                  {item.file_count} 个文件
                                </Badge>
                                {item.renamed_count > 0 && (
                                  <Badge variant='outline' className='text-xs'>
                                    重命名 {item.renamed_count} 项
                                  </Badge>
                                )}
                              </div>
                              <p
                                className='truncate font-mono text-xs text-muted-foreground'
                                title={item.manifest_id}
                              >
                                {item.manifest_id}
                              </p>
                              <p
                                className='truncate text-xs text-muted-foreground'
                                title={item.output_path}
                              >
                                {item.output_path}
                              </p>
                            </div>
                          </div>
                          <dl className='space-y-2 text-sm'>
                            <div className='flex items-center justify-between gap-3'>
                              <dt className='text-muted-foreground'>
                                类型 / 阶段
                              </dt>
                              <dd className='text-right'>
                                交接清单
                                <span className='block text-xs text-muted-foreground'>
                                  {local ? '本地 7zz 解压' : '云端解压'}
                                </span>
                              </dd>
                            </div>
                            <div className='flex items-center justify-between gap-3'>
                              <dt className='text-muted-foreground'>状态</dt>
                              <dd className='flex items-center gap-1.5'>
                                <span
                                  className={`h-2 w-2 shrink-0 rounded-full ${item.status === 'ready' ? 'bg-green-500' : statusDotClass(item.status)}`}
                                />
                                {STATUS_LABELS[item.status] || item.status}
                              </dd>
                            </div>
                            <div className='flex items-center justify-between gap-3'>
                              <dt className='text-muted-foreground'>
                                更新时间
                              </dt>
                              <dd>
                                {item.created_at
                                  ? formatDateTime(item.created_at)
                                  : '-'}
                              </dd>
                            </div>
                          </dl>
                        </CardContent>
                        <CardFooter className='flex flex-wrap items-center gap-1.5'>
                          <Button
                            type='button'
                            size='sm'
                            onClick={() =>
                              void handleOpenManifest(item.manifest_id)
                            }
                          >
                            详情
                          </Button>
                        </CardFooter>
                      </Card>
                    )
                  })}
                </div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>任务名称与详情</TableHead>
                      <TableHead>类型 / 阶段</TableHead>
                      <TableHead>状态</TableHead>
                      <TableHead>更新时间</TableHead>
                      <TableHead className='text-right'>操作</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {pagedManifests.map((item) => {
                      const local = isLocalRoute(item.route_decision)
                      const Icon = local ? Package : Download
                      return (
                        <TableRow key={item.manifest_id}>
                          <TableCell className='max-w-md'>
                            <div className='flex min-w-0 items-start gap-2.5'>
                              <Icon className='mt-0.5 h-5 w-5 shrink-0 text-muted-foreground' />
                              <div className='min-w-0 space-y-1'>
                                <div className='flex flex-wrap items-center gap-1.5'>
                                  <span
                                    className='min-w-0 truncate font-medium'
                                    title={item.file_name}
                                  >
                                    {item.file_name}
                                  </span>
                                  <Badge variant='outline' className='text-xs'>
                                    {item.file_count} 个文件
                                  </Badge>
                                  {item.renamed_count > 0 && (
                                    <Badge
                                      variant='outline'
                                      className='text-xs'
                                    >
                                      重命名 {item.renamed_count} 项
                                    </Badge>
                                  )}
                                </div>
                                <p
                                  className='truncate font-mono text-xs text-muted-foreground'
                                  title={item.manifest_id}
                                >
                                  {item.manifest_id}
                                </p>
                                <p
                                  className='truncate text-xs text-muted-foreground'
                                  title={item.output_path}
                                >
                                  {item.output_path}
                                </p>
                              </div>
                            </div>
                          </TableCell>
                          <TableCell className='whitespace-nowrap'>
                            交接清单
                            <span className='block text-xs text-muted-foreground'>
                              {local ? '本地 7zz 解压' : '云端解压'}
                            </span>
                          </TableCell>
                          <TableCell className='whitespace-nowrap'>
                            <span className='flex items-center gap-1.5'>
                              <span
                                className={`h-2 w-2 shrink-0 rounded-full ${item.status === 'ready' ? 'bg-green-500' : statusDotClass(item.status)}`}
                              />
                              {STATUS_LABELS[item.status] || item.status}
                            </span>
                          </TableCell>
                          <TableCell className='text-sm whitespace-nowrap text-muted-foreground'>
                            {item.created_at
                              ? formatDateTime(item.created_at)
                              : '-'}
                          </TableCell>
                          <TableCell>
                            <div className='flex items-center justify-end gap-1.5'>
                              <Button
                                type='button'
                                size='sm'
                                onClick={() =>
                                  void handleOpenManifest(item.manifest_id)
                                }
                              >
                                详情
                              </Button>
                            </div>
                          </TableCell>
                        </TableRow>
                      )
                    })}
                  </TableBody>
                </Table>
              )}
            </div>
            {!loadingManifests && filteredManifests.length > 0 && (
              <div className='flex shrink-0 items-center justify-between gap-2'>
                <span className='text-xs text-muted-foreground'>
                  第 {safeManifestPage} / {manifestTotalPages} 页，共{' '}
                  {filteredManifests.length} 条
                </span>
                <div className='flex items-center gap-1.5'>
                  <Button
                    type='button'
                    variant='outline'
                    size='sm'
                    disabled={safeManifestPage <= 1}
                    onClick={() => setManifestPage((p) => Math.max(1, p - 1))}
                  >
                    <ChevronLeft className='me-1 h-3.5 w-3.5' />
                    上一页
                  </Button>
                  <Button
                    type='button'
                    variant='outline'
                    size='sm'
                    disabled={safeManifestPage >= manifestTotalPages}
                    onClick={() =>
                      setManifestPage((p) =>
                        Math.min(manifestTotalPages, p + 1)
                      )
                    }
                  >
                    下一页
                    <ChevronRight className='ms-1 h-3.5 w-3.5' />
                  </Button>
                </div>
              </div>
            )}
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
