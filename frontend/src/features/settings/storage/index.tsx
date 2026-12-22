import { useCallback, useEffect, useState } from 'react'
import {
  ArrowRight,
  CheckCircle2,
  FolderOpen,
  HardDrive,
  Import,
  Loader2,
  Plus,
  RotateCcw,
  ShieldAlert,
  Trash2,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  type P115DirRef,
  type P115ManagedSource,
  type P115StorageConfig,
  fetchCd2SavePaths,
  fetchP115Storage,
  resetP115Circuit,
  testP115Storage,
  updateP115Storage,
} from '@/api/p115-extract'
import { useUIStore } from '@/stores/ui-store'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { P115FolderPickerDialog } from '@/components/p115-folder-picker-dialog'
import { ContentSection } from '@/features/settings/components/content-section.tsx'

type PickerTarget =
  | { kind: 'default_output' }
  | { kind: 'default_archive' }
  | { kind: 'default_failed' }
  | { kind: 'managed_source'; sourceId: string }
  | null

function genId() {
  return Math.random().toString(36).slice(2, 10)
}

export function SettingsStorage() {
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const isSimple = routeNamingMode === 'simple'

  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [importingCd2, setImportingCd2] = useState(false)
  const [cookieInput, setCookieInput] = useState('')
  const [config, setConfig] = useState<P115StorageConfig | null>(null)
  const [pickerTarget, setPickerTarget] = useState<PickerTarget>(null)

  const loadData = useCallback(async () => {
    setLoading(true)
    try {
      const res = await fetchP115Storage()
      if (res.code === 0 && res.data) {
        setConfig(res.data)
      }
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    // 挂载时拉取初始数据，属外部数据同步
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadData()
  }, [loadData])

  const handleSave = async () => {
    if (!config) return
    setSaving(true)
    try {
      const res = await updateP115Storage({
        cookie: cookieInput.trim() || undefined,
        hourly_budget: config.hourly_budget,
        daily_budget: config.daily_budget,
        managed_sources: config.managed_sources,
        default_output_dir: config.default_output_dir,
        default_archive_dir: config.default_archive_dir,
        default_failed_dir: config.default_failed_dir,
        local_temp_dir: config.local_temp_dir,
      })
      if (res.code === 0 && res.data) {
        setConfig(res.data)
        setCookieInput('')
        toast.success('115 网盘系统配置已保存并热重载')
      }
    } finally {
      setSaving(false)
    }
  }

  const handleTest = async () => {
    setTesting(true)
    try {
      const res = await testP115Storage()
      if (res.code === 0) {
        toast.success(
          res.data?.user_name
            ? `连接成功：${res.data.user_name}`
            : '115 登录态验证通过'
        )
      }
    } finally {
      setTesting(false)
    }
  }

  const handleResetCircuit = async () => {
    const res = await resetP115Circuit()
    if (res.code === 0 && res.data) {
      setConfig((prev) => (prev ? { ...prev, governor: res.data } : prev))
      toast.success('熔断状态已解除')
    }
  }

  const handleImportCd2 = async () => {
    if (!config) return
    setImportingCd2(true)
    try {
      const res = await fetchCd2SavePaths()
      if (res.code !== 0 || !res.data) return
      if (res.data.length === 0) {
        toast.info('未在 CD2 下载器配置中发现 save_paths')
        return
      }
      const existingPaths = new Set(
        config.managed_sources.map((s) => s.cd2_path || s.path)
      )
      const added: P115ManagedSource[] = []
      for (const item of res.data) {
        if (existingPaths.has(item.path)) continue
        added.push({
          id: genId(),
          label: item.label,
          cid: '',
          path: '/',
          cd2_path: item.path,
          origin: 'cd2',
        })
      }
      if (added.length === 0) {
        toast.info('CD2 保存路径已全部在受管目录池中')
        return
      }
      setConfig({
        ...config,
        managed_sources: [...config.managed_sources, ...added],
      })
      toast.success(
        `已导入 ${added.length} 个 CD2 路径，请点选目录绑定 115 文件夹后保存`
      )
    } finally {
      setImportingCd2(false)
    }
  }

  const handleAddSource = () => {
    if (!config) return
    setConfig({
      ...config,
      managed_sources: [
        ...config.managed_sources,
        {
          id: genId(),
          label: '新受管目录',
          cid: '',
          path: '/',
          cd2_path: '',
          origin: 'manual',
        },
      ],
    })
  }

  const handleRemoveSource = (sourceId: string) => {
    if (!config) return
    setConfig({
      ...config,
      managed_sources: config.managed_sources.filter((s) => s.id !== sourceId),
    })
  }

  const handleUpdateSource = (
    sourceId: string,
    patch: Partial<P115ManagedSource>
  ) => {
    if (!config) return
    setConfig({
      ...config,
      managed_sources: config.managed_sources.map((s) =>
        s.id === sourceId ? { ...s, ...patch } : s
      ),
    })
  }

  const handlePickerConfirm = (selected: P115DirRef) => {
    if (!config || !pickerTarget) return
    if (pickerTarget.kind === 'default_output') {
      setConfig({ ...config, default_output_dir: selected })
    } else if (pickerTarget.kind === 'default_archive') {
      setConfig({ ...config, default_archive_dir: selected })
    } else if (pickerTarget.kind === 'default_failed') {
      setConfig({ ...config, default_failed_dir: selected })
    } else if (pickerTarget.kind === 'managed_source') {
      handleUpdateSource(pickerTarget.sourceId, {
        cid: selected.cid,
        path: selected.path,
      })
    }
    setPickerTarget(null)
  }

  const pickerInitialCid = (() => {
    if (!config || !pickerTarget) return '0'
    if (pickerTarget.kind === 'default_output')
      return config.default_output_dir.cid
    if (pickerTarget.kind === 'default_archive')
      return config.default_archive_dir.cid
    if (pickerTarget.kind === 'default_failed')
      return config.default_failed_dir.cid
    const found = config.managed_sources.find(
      (s) => s.id === pickerTarget.sourceId
    )
    return found?.cid || '0'
  })()

  return (
    <ContentSection
      title={isSimple ? '115 网盘' : '灵库凭证'}
      desc={
        isSimple
          ? '集中管理 115 Cookie、风控预算、熔断状态与受管目录池。'
          : '统御 115 凭证、风控护符与洞府目录池，供解印阁等法阵共享。'
      }
      icon={<HardDrive className='h-5 w-5 text-primary' />}
    >
      <>
        {loading || !config ? (
          <div className='flex items-center gap-2 py-8 text-sm text-muted-foreground'>
            <Loader2 className='h-4 w-4 animate-spin' />
            正在加载 115 网盘配置...
          </div>
        ) : (
          <div className='space-y-6 pb-8'>
            {/* 风控与熔断状态 */}
            <div className='space-y-3 rounded-lg border bg-card p-4'>
              <div className='flex flex-wrap items-center justify-between gap-2'>
                <div className='flex items-center gap-2'>
                  {config.governor.circuit_open ? (
                    <ShieldAlert className='h-5 w-5 text-destructive' />
                  ) : (
                    <CheckCircle2 className='h-5 w-5 text-primary' />
                  )}
                  <span className='font-medium'>风控与熔断状态</span>
                  <Badge
                    variant={
                      config.governor.circuit_open ? 'destructive' : 'secondary'
                    }
                  >
                    {config.governor.circuit_open ? '熔断中' : '运行正常'}
                  </Badge>
                </div>
                <Button
                  type='button'
                  variant='outline'
                  size='sm'
                  disabled={!config.governor.circuit_open}
                  onClick={() => void handleResetCircuit()}
                >
                  <RotateCcw className='me-1.5 h-3.5 w-3.5' />
                  解除熔断
                </Button>
              </div>
              <div className='grid grid-cols-2 gap-3 text-xs text-muted-foreground sm:grid-cols-4'>
                <div>
                  连接凭证：
                  {config.has_cookie
                    ? config.cookie_preview || '已加密存储'
                    : '未配置'}
                </div>
                <div>
                  小时配额：{config.governor.hour_count} /{' '}
                  {config.governor.hourly_budget}
                </div>
                <div>
                  今日配额：{config.governor.day_count} /{' '}
                  {config.governor.daily_budget}
                </div>
                <div>队列深度：{config.governor.queue_depth}</div>
              </div>
              {config.governor.circuit_open && (
                <p className='text-xs text-destructive'>
                  原因：{config.governor.reason || config.governor.error_code}
                  （剩余 {config.governor.remaining_seconds} 秒）
                </p>
              )}
            </div>

            {/* 凭证与预算 */}
            <div className='space-y-4 rounded-lg border bg-card p-4'>
              <div className='space-y-2'>
                <div className='flex items-center justify-between gap-2'>
                  <Label htmlFor='p115-cookie'>
                    115 Cookie（AES-256-GCM 加密存储）
                  </Label>
                  <Button
                    type='button'
                    variant='outline'
                    size='sm'
                    disabled={testing || !config.has_cookie}
                    onClick={() => void handleTest()}
                  >
                    {testing && (
                      <Loader2 className='me-1.5 h-3.5 w-3.5 animate-spin' />
                    )}
                    测试登录态
                  </Button>
                </div>
                <Textarea
                  id='p115-cookie'
                  value={cookieInput}
                  onChange={(e) => setCookieInput(e.target.value)}
                  rows={3}
                  placeholder={
                    config.has_cookie
                      ? '已配置加密 Cookie（留空保存将保留原凭证，粘贴新值可覆盖）'
                      : '粘贴 UID=...; CID=...; SEID=...;'
                  }
                />
              </div>

              <div className='grid gap-4 sm:grid-cols-2'>
                <div className='space-y-1.5'>
                  <Label htmlFor='p115-hourly-budget'>小时请求预算</Label>
                  <Input
                    id='p115-hourly-budget'
                    type='number'
                    min={10}
                    value={config.hourly_budget}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        hourly_budget: Number(e.target.value) || 600,
                      })
                    }
                  />
                </div>
                <div className='space-y-1.5'>
                  <Label htmlFor='p115-daily-budget'>每日请求预算</Label>
                  <Input
                    id='p115-daily-budget'
                    type='number'
                    min={50}
                    value={config.daily_budget}
                    onChange={(e) =>
                      setConfig({
                        ...config,
                        daily_budget: Number(e.target.value) || 4000,
                      })
                    }
                  />
                </div>
              </div>
            </div>

            {/* 默认目录与临时工作区 */}
            <div className='space-y-4 rounded-lg border bg-card p-4'>
              <h3 className='font-medium'>默认目录配置</h3>
              <div className='grid gap-3'>
                <DirFieldRow
                  label='默认输出根目录'
                  value={config.default_output_dir}
                  onPick={() => setPickerTarget({ kind: 'default_output' })}
                />
                <DirFieldRow
                  label='默认原包归档目录'
                  value={config.default_archive_dir}
                  onPick={() => setPickerTarget({ kind: 'default_archive' })}
                />
                <DirFieldRow
                  label='默认失败隔离目录'
                  value={config.default_failed_dir}
                  onPick={() => setPickerTarget({ kind: 'default_failed' })}
                />
              </div>
              <div className='space-y-1.5'>
                <Label htmlFor='p115-temp-dir'>本地 7zz 临时工作目录</Label>
                <Input
                  id='p115-temp-dir'
                  value={config.local_temp_dir}
                  onChange={(e) =>
                    setConfig({ ...config, local_temp_dir: e.target.value })
                  }
                  placeholder='/tmp/kura-p115-extract'
                />
              </div>
            </div>

            {/* 受管来源目录池 */}
            <div className='space-y-4 rounded-lg border bg-card p-4'>
              <div className='flex flex-wrap items-center justify-between gap-2'>
                <div>
                  <h3 className='font-medium'>受管来源目录池</h3>
                  <p className='text-xs text-muted-foreground'>
                    可从 CD2 下载器一键导入保存路径并绑定真实 115
                    CID，解压插件仅需勾选启用。
                  </p>
                </div>
                <div className='flex items-center gap-2'>
                  <Button
                    type='button'
                    variant='outline'
                    size='sm'
                    disabled={importingCd2}
                    onClick={() => void handleImportCd2()}
                  >
                    {importingCd2 ? (
                      <Loader2 className='me-1.5 h-3.5 w-3.5 animate-spin' />
                    ) : (
                      <Import className='me-1.5 h-3.5 w-3.5' />
                    )}
                    从 CD2 一键导入
                  </Button>
                  <Button
                    type='button'
                    variant='outline'
                    size='sm'
                    onClick={handleAddSource}
                  >
                    <Plus className='me-1.5 h-3.5 w-3.5' />
                    新增目录
                  </Button>
                </div>
              </div>

              {config.managed_sources.length === 0 ? (
                <div className='rounded-md border border-dashed py-6 text-center text-xs text-muted-foreground'>
                  暂无受管来源目录，点击「从 CD2 一键导入」或「新增目录」。
                </div>
              ) : (
                <div className='space-y-2.5'>
                  {config.managed_sources.map((src) => {
                    const unbound = !src.cid
                    return (
                      <div
                        key={src.id}
                        className={`space-y-2 rounded-md border p-3 ${
                          unbound ? 'border-amber-500/70 bg-amber-500/5' : ''
                        }`}
                      >
                        <div className='flex flex-wrap items-center gap-2'>
                          <Input
                            value={src.label}
                            onChange={(e) =>
                              handleUpdateSource(src.id, {
                                label: e.target.value,
                              })
                            }
                            placeholder='目录别名'
                            className='sm:w-44'
                          />
                          {src.origin === 'cd2' && (
                            <Badge variant='secondary'>CD2</Badge>
                          )}
                          {unbound && (
                            <Badge className='border-amber-500/60 bg-amber-500/10 text-amber-600 dark:text-amber-400'>
                              未绑定 115 目录
                            </Badge>
                          )}
                          <Button
                            type='button'
                            variant='ghost'
                            size='icon'
                            className='ms-auto'
                            onClick={() => handleRemoveSource(src.id)}
                            title='移除目录'
                          >
                            <Trash2 className='h-4 w-4 text-destructive' />
                          </Button>
                        </div>
                        <div className='flex flex-col gap-2 md:flex-row md:items-end'>
                          <div className='min-w-0 flex-1 space-y-1.5'>
                            <Label className='text-xs text-muted-foreground'>
                              CD2 保存路径
                            </Label>
                            <div className='flex h-9 items-center rounded-md border bg-muted/40 px-3 font-mono text-xs break-all'>
                              {src.cd2_path || '手动目录'}
                            </div>
                          </div>
                          <ArrowRight className='hidden h-4 w-4 shrink-0 text-muted-foreground md:block' />
                          <div className='flex-1 space-y-1.5'>
                            <Label className='text-xs text-muted-foreground'>
                              115 目录
                            </Label>
                            <div className='flex items-center gap-1.5'>
                              <Input
                                readOnly
                                value={src.path || '/'}
                                placeholder='选择 115 目录后显示路径'
                                className='min-w-0 flex-1 bg-muted/40 font-mono text-xs'
                              />
                              <Input
                                value={src.cid}
                                onChange={(e) =>
                                  handleUpdateSource(src.id, {
                                    cid: e.target.value,
                                  })
                                }
                                placeholder='115 CID'
                                className='w-24 shrink-0 font-mono'
                              />
                              <Button
                                type='button'
                                variant='outline'
                                size='sm'
                                className='shrink-0'
                                onClick={() =>
                                  setPickerTarget({
                                    kind: 'managed_source',
                                    sourceId: src.id,
                                  })
                                }
                              >
                                <FolderOpen className='me-1 h-3.5 w-3.5' />
                                选目录
                              </Button>
                            </div>
                          </div>
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>

            <div className='flex justify-end'>
              <Button
                type='button'
                disabled={saving}
                onClick={() => void handleSave()}
              >
                {saving && <Loader2 className='me-2 h-4 w-4 animate-spin' />}
                保存系统级 115 配置
              </Button>
            </div>
          </div>
        )}

        <P115FolderPickerDialog
          open={Boolean(pickerTarget)}
          onOpenChange={(open) => {
            if (!open) setPickerTarget(null)
          }}
          initialCid={pickerInitialCid}
          onConfirm={handlePickerConfirm}
        />
      </>
    </ContentSection>
  )
}

function DirFieldRow({
  label,
  value,
  onPick,
}: {
  label: string
  value: P115DirRef
  onPick: () => void
}) {
  return (
    <div className='flex flex-col gap-1.5 sm:flex-row sm:items-center'>
      <Label className='shrink-0 sm:w-32'>{label}</Label>
      <div className='flex flex-1 items-center gap-2'>
        <Input
          readOnly
          value={`${value.path || '/'} (CID: ${value.cid || '0'})`}
          className='bg-muted/40 font-mono text-xs'
        />
        <Button type='button' variant='outline' size='sm' onClick={onPick}>
          <FolderOpen className='me-1 h-3.5 w-3.5' />
          选择
        </Button>
      </div>
    </div>
  )
}
