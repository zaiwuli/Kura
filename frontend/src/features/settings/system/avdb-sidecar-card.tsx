import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Copy,
  Database,
  Eye,
  EyeOff,
  Image,
  KeyRound,
  Loader2,
  PlugZap,
  RefreshCw,
  Save,
  ShieldCheck,
  XCircle,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  type AvdbOtaResult,
  type AvdbSidecarConfig,
  type AvdbSidecarCredentials,
  type AvdbSidecarTestResult,
  getAvdbSidecarConfig,
  getAvdbSidecarCredentials,
  saveAvdbSidecarConfig,
  testAvdbSidecarConfig,
  triggerAvdbSidecarOta,
  triggerAvdbSidecarR18Sync,
} from '@/api/config'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'

const AVDB_QUERY_KEY = ['AvdbSidecarConfig'] as const

const WEBSITE_OPTIONS = [
  { value: 'sehuatang', label: '色花堂' },
  { value: 'ltxjav', label: 'LTXJAV' },
  { value: 'ltx', label: 'LTX' },
] as const

interface FormState {
  api_url: string
  db_url: string
  trigger_remote_update: boolean
  auto_ota_enabled: boolean
  r18_cover_enabled: boolean
  clear_avdb_articles_after_sync: boolean
  sync_proxy: boolean
  proxy_override: string
  github_token: string
  websites: string[]
  lookback_hours: number
  poll_timeout_seconds: number
  username: string
  password: string
}

const DEFAULT_STATE: FormState = {
  api_url: '',
  db_url: '',
  trigger_remote_update: true,
  auto_ota_enabled: true,
  r18_cover_enabled: true,
  clear_avdb_articles_after_sync: true,
  sync_proxy: true,
  proxy_override: '',
  github_token: '',
  websites: ['sehuatang', 'ltxjav', 'ltx'],
  lookback_hours: 48,
  poll_timeout_seconds: 300,
  username: '',
  password: '',
}

function mapConfigToForm(cfg: AvdbSidecarConfig): FormState {
  return {
    api_url: cfg.api_url ?? '',
    db_url: cfg.db_url ?? '',
    trigger_remote_update: cfg.trigger_remote_update ?? true,
    auto_ota_enabled: cfg.auto_ota_enabled ?? true,
    r18_cover_enabled: cfg.r18_cover_enabled ?? true,
    clear_avdb_articles_after_sync: cfg.clear_avdb_articles_after_sync ?? true,
    sync_proxy: cfg.sync_proxy ?? true,
    proxy_override: cfg.proxy_override ?? '',
    github_token: cfg.github_token ?? '',
    websites:
      Array.isArray(cfg.websites) && cfg.websites.length > 0
        ? cfg.websites
        : ['sehuatang', 'ltxjav', 'ltx'],
    lookback_hours: cfg.lookback_hours ?? 48,
    poll_timeout_seconds: cfg.poll_timeout_seconds ?? 300,
    username: cfg.username ?? '',
    password: '',
  }
}

export function AvdbSidecarCard() {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<Partial<FormState>>({})
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [isSaving, setIsSaving] = useState(false)
  const [isTesting, setIsTesting] = useState(false)
  const [isCheckingOta, setIsCheckingOta] = useState(false)
  const [isSyncingR18, setIsSyncingR18] = useState(false)
  const [testResult, setTestResult] = useState<AvdbSidecarTestResult | null>(
    null
  )
  const [otaResult, setOtaResult] = useState<AvdbOtaResult['ota'] | null>(null)
  const [credentials, setCredentials] = useState<AvdbSidecarCredentials | null>(
    null
  )
  const [showPassword, setShowPassword] = useState(false)
  const [isLoadingCredentials, setIsLoadingCredentials] = useState(false)

  const { data: configData } = useQuery({
    queryKey: AVDB_QUERY_KEY,
    queryFn: async () => {
      const res = await getAvdbSidecarConfig()
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  const baseForm = configData ? mapConfigToForm(configData) : DEFAULT_STATE
  const form: FormState = { ...baseForm, ...draft }

  const updateForm = (patch: Partial<FormState>) => {
    setDraft((prev) => ({ ...prev, ...patch }))
  }

  const handleToggleWebsite = (site: string, checked: boolean) => {
    const next = checked
      ? Array.from(new Set([...form.websites, site]))
      : form.websites.filter((item) => item !== site)
    updateForm({ websites: next })
  }

  const buildPayload = () => ({
    api_url: form.api_url.trim(),
    db_url: form.db_url.trim(),
    trigger_remote_update: form.trigger_remote_update,
    auto_ota_enabled: form.auto_ota_enabled,
    r18_cover_enabled: form.r18_cover_enabled,
    clear_avdb_articles_after_sync: form.clear_avdb_articles_after_sync,
    sync_proxy: form.sync_proxy,
    proxy_override: form.proxy_override.trim(),
    github_token: form.github_token.trim(),
    websites:
      form.websites.length > 0 ? form.websites : ['sehuatang', 'ltxjav', 'ltx'],
    lookback_hours: Math.max(1, Number(form.lookback_hours) || 48),
    poll_timeout_seconds: Math.max(
      15,
      Number(form.poll_timeout_seconds) || 300
    ),
    username: form.username.trim(),
    ...(form.password.trim() ? { password: form.password.trim() } : {}),
  })

  const handleSave = async () => {
    setIsSaving(true)
    try {
      const res = await saveAvdbSidecarConfig(buildPayload())
      if (res.code === 0) {
        toast.success(res.message || 'AVdb 同步引擎配置已保存')
        setDraft({})
        await queryClient.invalidateQueries({
          queryKey: AVDB_QUERY_KEY,
          exact: true,
        })
      }
    } finally {
      setIsSaving(false)
    }
  }

  const handleTest = async () => {
    setIsTesting(true)
    try {
      const res = await testAvdbSidecarConfig(buildPayload())
      if (res.data) {
        setTestResult(res.data)
      }
      if (res.code === 0) {
        toast.success(res.message || 'AVdb 连接测试成功')
        await queryClient.invalidateQueries({
          queryKey: AVDB_QUERY_KEY,
          exact: true,
        })
      }
    } finally {
      setIsTesting(false)
    }
  }

  const handleOtaUpdate = async () => {
    setIsCheckingOta(true)
    try {
      const res = await triggerAvdbSidecarOta(buildPayload())
      if (res.data?.ota) {
        setOtaResult(res.data.ota)
      }
      if (res.code === 0) {
        toast.success(res.message || 'AVdb OTA 检查完成')
        await queryClient.invalidateQueries({
          queryKey: AVDB_QUERY_KEY,
          exact: true,
        })
      }
    } finally {
      setIsCheckingOta(false)
    }
  }

  const handleR18Sync = async () => {
    setIsSyncingR18(true)
    try {
      const res = await triggerAvdbSidecarR18Sync(buildPayload())
      if (res.code === 0) {
        toast.success(res.message || '已触发 AVdb R18 封面库同步')
      }
    } finally {
      setIsSyncingR18(false)
    }
  }

  const handleViewCredentials = async () => {
    if (credentials) {
      setCredentials(null)
      setShowPassword(false)
      return
    }
    setIsLoadingCredentials(true)
    try {
      const res = await getAvdbSidecarCredentials()
      if (res.code === 0 && res.data) {
        setCredentials(res.data)
        setShowPassword(false)
      } else if (res.message) {
        toast.error(res.message)
      }
    } finally {
      setIsLoadingCredentials(false)
    }
  }

  const handleCopyPassword = async () => {
    if (!credentials?.password) return
    try {
      await navigator.clipboard.writeText(credentials.password)
      toast.success('托管密码已复制')
    } catch {
      toast.error('复制失败，请手动选中复制')
    }
  }

  const autoManaged =
    testResult?.api.auto_managed ?? configData?.auto_managed ?? false
  const hasPassword = configData?.has_password ?? false

  return (
    <Card>
      <CardHeader>
        <div className='flex flex-wrap items-center justify-between gap-2'>
          <CardTitle className='flex items-center gap-2'>
            <Database className='h-5 w-5 text-primary' />
            AVdb 同步引擎
          </CardTitle>
          <div className='flex items-center gap-2'>
            {autoManaged && (
              <Badge variant='secondary' className='gap-1'>
                <ShieldCheck className='h-3.5 w-3.5' />
                已自动托管
              </Badge>
            )}
            {configData?.effective_api_url && (
              <Badge variant='outline' className='font-mono text-xs'>
                {configData.effective_api_url}
              </Badge>
            )}
          </div>
        </div>
        <CardDescription>
          由 Kura 直接控制内网 AVdb Sidecar 拉取上游数据并增量入库，全程无需打开
          AVdb 网页；TRAWL 地址与代理配置会自动同步给 AVdb。
        </CardDescription>
      </CardHeader>

      <CardContent className='space-y-5'>
        {/* 默认同步站点 */}
        <div className='space-y-2'>
          <Label>默认同步站点</Label>
          <div className='flex flex-wrap items-center gap-4'>
            {WEBSITE_OPTIONS.map((option) => {
              const checked = form.websites.includes(option.value)
              return (
                <label
                  key={option.value}
                  className='flex cursor-pointer items-center gap-2 text-sm'
                >
                  <Checkbox
                    checked={checked}
                    onCheckedChange={(value) =>
                      handleToggleWebsite(option.value, Boolean(value))
                    }
                  />
                  <span>{option.label}</span>
                </label>
              )
            })}
          </div>
        </div>

        {/* 核心开关 */}
        <div className='grid gap-4 sm:grid-cols-2'>
          <div className='flex items-center justify-between gap-3 rounded-lg border p-3'>
            <div className='space-y-0.5'>
              <Label htmlFor='avdb-trigger-remote'>
                同步前驱动 AVdb 拉取上游
              </Label>
              <p className='text-xs text-muted-foreground'>
                执行同步任务时自动触发 AVdb 更新最新资源包
              </p>
            </div>
            <Switch
              id='avdb-trigger-remote'
              checked={form.trigger_remote_update}
              onCheckedChange={(checked) =>
                updateForm({ trigger_remote_update: checked })
              }
            />
          </div>

          <div className='flex items-center justify-between gap-3 rounded-lg border p-3'>
            <div className='space-y-0.5'>
              <Label htmlFor='avdb-auto-ota'>自动 OTA 升级 AVdb</Label>
              <p className='text-xs text-muted-foreground'>
                每 24 小时或同步失败时自动检查并应用 AVdb OTA
              </p>
            </div>
            <Switch
              id='avdb-auto-ota'
              checked={form.auto_ota_enabled}
              onCheckedChange={(checked) =>
                updateForm({ auto_ota_enabled: checked })
              }
            />
          </div>

          <div className='flex items-center justify-between gap-3 rounded-lg border p-3'>
            <div className='space-y-0.5'>
              <Label htmlFor='avdb-r18-cover'>启用 AVdb 本地 R18 封面库</Label>
              <p className='text-xs text-muted-foreground'>
                直接只读共享卷秒查高清封面与剧照，并每 24 小时自动增量更新
              </p>
            </div>
            <Switch
              id='avdb-r18-cover'
              checked={form.r18_cover_enabled}
              onCheckedChange={(checked) =>
                updateForm({ r18_cover_enabled: checked })
              }
            />
          </div>

          <div className='flex items-center justify-between gap-3 rounded-lg border p-3'>
            <div className='space-y-0.5'>
              <Label htmlFor='avdb-clear-after'>
                同步完成后清空 AVdb 临时文章表
              </Label>
              <p className='text-xs text-muted-foreground'>
                入库 Kura 后自动清理 AVdb 中转文章，避免双份占盘（保留 R18
                封面库与版本水位）
              </p>
            </div>
            <Switch
              id='avdb-clear-after'
              checked={form.clear_avdb_articles_after_sync}
              onCheckedChange={(checked) =>
                updateForm({ clear_avdb_articles_after_sync: checked })
              }
            />
          </div>

          <div className='flex items-center justify-between gap-3 rounded-lg border p-3'>
            <div className='space-y-0.5'>
              <Label htmlFor='avdb-sync-proxy'>同步代理配置给 AVdb</Label>
              <p className='text-xs text-muted-foreground'>
                自动沿用「系统」页全局代理，无需单独进 AVdb 设置
              </p>
            </div>
            <Switch
              id='avdb-sync-proxy'
              checked={form.sync_proxy}
              onCheckedChange={(checked) => updateForm({ sync_proxy: checked })}
            />
          </div>
        </div>

        {form.sync_proxy && (
          <div className='space-y-1.5'>
            <Label htmlFor='avdb-proxy-override'>AVdb 专用代理（可选）</Label>
            <Input
              id='avdb-proxy-override'
              value={form.proxy_override}
              onChange={(e) => updateForm({ proxy_override: e.target.value })}
              placeholder='留空则自动沿用 Kura 系统全局 PROXY'
            />
          </div>
        )}

        <div className='space-y-1.5'>
          <Label htmlFor='avdb-github-token'>GitHub Token（明码显示）</Label>
          <Input
            id='avdb-github-token'
            type='text'
            autoComplete='off'
            spellCheck={false}
            className='font-mono'
            value={form.github_token}
            onChange={(e) => updateForm({ github_token: e.target.value })}
            placeholder='ghp_... 或 github_pat_...（留空则不带 Token）'
          />
          <p className='text-xs text-muted-foreground'>
            保存、测试或同步时会自动下发至 AVdb 的 <code>GITHUB_API_TOKEN</code>
            ，供上游更新、R18 封面库与 OTA 使用。
          </p>
        </div>

        {/* 高级 / 接管已有 AVdb 实例 */}
        <div className='space-y-3 rounded-lg border border-dashed p-3'>
          <button
            type='button'
            className='flex w-full items-center justify-between text-left text-sm font-medium'
            onClick={() => setShowAdvanced((v) => !v)}
          >
            <span>高级选项 / 接管已有 AVdb 实例</span>
            {showAdvanced ? (
              <ChevronUp className='h-4 w-4 text-muted-foreground' />
            ) : (
              <ChevronDown className='h-4 w-4 text-muted-foreground' />
            )}
          </button>

          {showAdvanced && (
            <div className='space-y-4 pt-2'>
              <div className='grid gap-4 sm:grid-cols-2'>
                <div className='space-y-1.5'>
                  <Label htmlFor='avdb-api-url'>AVdb API 地址（可选）</Label>
                  <Input
                    id='avdb-api-url'
                    value={form.api_url}
                    onChange={(e) => updateForm({ api_url: e.target.value })}
                    placeholder={
                      configData?.effective_api_url || 'http://avdb:8000'
                    }
                  />
                </div>
                <div className='space-y-1.5'>
                  <Label htmlFor='avdb-db-url'>源库路径或连接串（可选）</Label>
                  <Input
                    id='avdb-db-url'
                    value={form.db_url}
                    onChange={(e) => updateForm({ db_url: e.target.value })}
                    placeholder={
                      configData?.effective_db_hint || '自动探测 (/avdb-data)'
                    }
                  />
                </div>
              </div>

              <div className='grid gap-4 sm:grid-cols-2'>
                <div className='space-y-1.5'>
                  <Label htmlFor='avdb-username'>已有 AVdb 用户名</Label>
                  <Input
                    id='avdb-username'
                    value={form.username}
                    onChange={(e) => updateForm({ username: e.target.value })}
                    placeholder='全新部署留空即可自动托管'
                  />
                </div>
                <div className='space-y-1.5'>
                  <Label htmlFor='avdb-password'>已有 AVdb 密码</Label>
                  <Input
                    id='avdb-password'
                    type='password'
                    value={form.password}
                    onChange={(e) => updateForm({ password: e.target.value })}
                    placeholder={
                      hasPassword
                        ? '已加密保存，留空保持不变'
                        : '全新部署留空即可自动托管'
                    }
                  />
                </div>
              </div>

              <div className='grid gap-4 sm:grid-cols-2'>
                <div className='space-y-1.5'>
                  <Label htmlFor='avdb-lookback'>增量回看窗口（小时）</Label>
                  <Input
                    id='avdb-lookback'
                    type='number'
                    min={1}
                    value={form.lookback_hours}
                    onChange={(e) =>
                      updateForm({
                        lookback_hours: Number(e.target.value) || 48,
                      })
                    }
                  />
                </div>
                <div className='space-y-1.5'>
                  <Label htmlFor='avdb-timeout'>远端更新等待超时（秒）</Label>
                  <Input
                    id='avdb-timeout'
                    type='number'
                    min={15}
                    value={form.poll_timeout_seconds}
                    onChange={(e) =>
                      updateForm({
                        poll_timeout_seconds: Number(e.target.value) || 300,
                      })
                    }
                  />
                </div>
              </div>
            </div>
          )}
        </div>

        {/* 测试结果状态栏 */}
        {testResult && (
          <div className='space-y-2 rounded-lg border bg-muted/40 p-3 text-sm'>
            <div className='flex items-center gap-2'>
              {testResult.api.connected ? (
                <CheckCircle2 className='h-4 w-4 text-emerald-500' />
              ) : (
                <XCircle className='h-4 w-4 text-destructive' />
              )}
              <span>
                Sidecar API：
                {testResult.api.connected
                  ? testResult.api.bootstrapped
                    ? '已自动初始化并连接成功'
                    : '连接正常'
                  : testResult.api.error}
              </span>
            </div>
            <div className='flex items-center gap-2'>
              {testResult.db.connected ? (
                <CheckCircle2 className='h-4 w-4 text-emerald-500' />
              ) : (
                <XCircle className='h-4 w-4 text-amber-500' />
              )}
              <span>
                本地源库：
                {testResult.db.connected
                  ? `${testResult.db.db_kind} 共 ${testResult.db.total_articles} 条（${Object.entries(
                      testResult.db.site_counts
                    )
                      .map(([k, v]) => `${k}: ${v}`)
                      .join(' / ')}）${
                      typeof testResult.db.r18_count === 'number'
                        ? ` · R18 封面库 ${testResult.db.r18_count} 条`
                        : ''
                    }`
                  : testResult.db.error}
              </span>
            </div>
          </div>
        )}

        {/* OTA 结果状态栏 */}
        {otaResult && (
          <div className='flex items-center gap-2 rounded-lg border bg-muted/40 p-3 text-sm'>
            <CheckCircle2 className='h-4 w-4 shrink-0 text-emerald-500' />
            <span>
              AVdb OTA：{otaResult.message}
              {otaResult.current_version
                ? `（当前：${otaResult.current_version}${
                    otaResult.latest_version &&
                    otaResult.latest_version !== otaResult.current_version
                      ? ` → 最新：${otaResult.latest_version}`
                      : ''
                  }）`
                : ''}
            </span>
          </div>
        )}

        {/* 操作按钮 */}
        <div className='flex flex-wrap items-center gap-3'>
          <Button type='button' onClick={handleSave} disabled={isSaving}>
            {isSaving ? (
              <Loader2 className='mr-2 h-4 w-4 animate-spin' />
            ) : (
              <Save className='mr-2 h-4 w-4' />
            )}
            保存配置
          </Button>
          <Button
            type='button'
            variant='outline'
            onClick={handleTest}
            disabled={isTesting}
          >
            {isTesting ? (
              <Loader2 className='mr-2 h-4 w-4 animate-spin' />
            ) : (
              <PlugZap className='mr-2 h-4 w-4' />
            )}
            测试连接 / 初始化
          </Button>
          <Button
            type='button'
            variant='outline'
            onClick={handleOtaUpdate}
            disabled={isCheckingOta}
          >
            {isCheckingOta ? (
              <Loader2 className='mr-2 h-4 w-4 animate-spin' />
            ) : (
              <RefreshCw className='mr-2 h-4 w-4' />
            )}
            检查 / 更新 AVdb (OTA)
          </Button>
          <Button
            type='button'
            variant='outline'
            onClick={handleR18Sync}
            disabled={isSyncingR18}
          >
            {isSyncingR18 ? (
              <Loader2 className='mr-2 h-4 w-4 animate-spin' />
            ) : (
              <Image className='mr-2 h-4 w-4' />
            )}
            导入 / 更新 R18 封面库
          </Button>
          <Button
            type='button'
            variant='outline'
            onClick={handleViewCredentials}
            disabled={isLoadingCredentials}
          >
            {isLoadingCredentials ? (
              <Loader2 className='mr-2 h-4 w-4 animate-spin' />
            ) : (
              <KeyRound className='mr-2 h-4 w-4' />
            )}
            {credentials ? '隐藏托管密码' : '查看托管密码'}
          </Button>
        </div>

        {/* 托管凭证（默认掩码，点击眼睛切换明文） */}
        {credentials && (
          <div className='space-y-2 rounded-lg border bg-muted/40 p-3 text-sm'>
            <div className='flex flex-wrap items-center gap-2'>
              <span className='text-muted-foreground'>托管账号：</span>
              <span className='font-mono'>{credentials.username || '—'}</span>
              {credentials.auto_managed && (
                <Badge variant='secondary' className='gap-1'>
                  <ShieldCheck className='h-3.5 w-3.5' />
                  自动托管
                </Badge>
              )}
            </div>
            <div className='flex flex-wrap items-center gap-2'>
              <span className='text-muted-foreground'>托管密码：</span>
              <span className='font-mono break-all'>
                {showPassword
                  ? credentials.password
                  : '•'.repeat(Math.max(8, credentials.password.length))}
              </span>
              <Button
                type='button'
                variant='ghost'
                size='sm'
                className='h-7 px-2'
                onClick={() => setShowPassword((v) => !v)}
              >
                {showPassword ? (
                  <EyeOff className='mr-1 h-3.5 w-3.5' />
                ) : (
                  <Eye className='mr-1 h-3.5 w-3.5' />
                )}
                {showPassword ? '掩码' : '显示'}
              </Button>
              <Button
                type='button'
                variant='ghost'
                size='sm'
                className='h-7 px-2'
                onClick={handleCopyPassword}
              >
                <Copy className='mr-1 h-3.5 w-3.5' />
                复制
              </Button>
            </div>
            <p className='text-xs text-muted-foreground'>
              此密码由 Kura 加密托管，用于登录 AVdb
              网页；请勿外泄，修改密码请勿直接改此处配置，以免托管同步断裂。
            </p>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
