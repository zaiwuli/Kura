import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Clock,
  Loader2,
  Play,
  Settings2,
  SlidersHorizontal,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  fetchFuncList,
  getRunningTasks,
  getTasks,
  runTask,
  type ArgRule,
  type Task,
  type TaskFunc,
  updateTask,
} from '@/api/task.ts'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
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
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { DirectoryPicker } from '@/features/tasks/components/directory-picker.tsx'

const PRESET_INTERVAL_HOURS = [1, 2, 4, 6, 12, 24, 48, 72] as const

const CATEGORY_META: Array<{ key: string; title: string; desc: string }> = [
  {
    key: 'data',
    title: '数据与榜单',
    desc: '核心资源库同步、榜单抓取与影片/演员元数据补全',
  },
  {
    key: 'subscribe',
    title: '订阅与规则',
    desc: '自动匹配订阅资源、演员追新与规则入库',
  },
  {
    key: 'maintenance',
    title: '补充与维护',
    desc: '按需开启的补充爬虫、115 维护与目录清理',
  },
]

const isRuleRequired = (rule: ArgRule) => rule.required ?? rule.require ?? false

function parseHoursFromCron(expr: string | undefined, fallback = 12): number {
  const text = String(expr || '').trim()
  const intervalMatch = /^interval:(\d+)h$/i.exec(text)
  if (intervalMatch) {
    return Math.max(1, Number(intervalMatch[1]) || fallback)
  }
  const parts = text.split(/\s+/)
  if (
    parts.length === 5 &&
    parts[2] === '*' &&
    parts[3] === '*' &&
    parts[4] === '*'
  ) {
    if (parts[1] === '*') return 1
    if (parts[1].startsWith('*/')) {
      const h = Number(parts[1].slice(2))
      if (Number.isFinite(h) && h > 0) return h
    }
    if (/^\d+$/.test(parts[1])) return 24
  }
  return fallback
}

function parseDynamicArgs(
  taskArgs: string | undefined,
  rules: ArgRule[]
): Record<string, string | string[] | boolean> {
  let existing: Record<string, unknown> = {}
  try {
    const parsed = JSON.parse(taskArgs || '{}')
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      existing = parsed as Record<string, unknown>
    }
  } catch {
    existing = {}
  }

  const initial: Record<string, string | string[] | boolean> = {}
  rules.forEach((rule) => {
    const rawValue = existing[rule.key]
    if (rule.type === 'multi-select') {
      const values = Array.isArray(rawValue) ? rawValue.map(String) : []
      initial[rule.key] = rule.options?.length
        ? values.filter((v) => rule.options?.some((opt) => opt.value === v))
        : values
      return
    }
    if (rule.type === 'select') {
      initial[rule.key] = Array.isArray(rawValue)
        ? String(rawValue[0] ?? '')
        : String(rawValue ?? '')
      return
    }
    if (rule.type === 'boolean') {
      initial[rule.key] = Boolean(rawValue)
      return
    }
    initial[rule.key] =
      rawValue !== undefined && rawValue !== null ? String(rawValue) : ''
  })
  return initial
}

function serializeDynamicArgs(
  values: Record<string, string | string[] | boolean>,
  rules: ArgRule[]
): { json: string; error?: string } {
  const payload: Record<string, unknown> = {}
  for (const rule of rules) {
    const val = values[rule.key]
    if (rule.type === 'multi-select') {
      const list = Array.isArray(val) ? val : []
      if (isRuleRequired(rule) && list.length === 0) {
        return { json: '', error: `请至少选择一个「${rule.label}」` }
      }
      if (list.length > 0 || isRuleRequired(rule)) {
        payload[rule.key] = list
      }
      continue
    }
    if (rule.type === 'boolean') {
      payload[rule.key] = Boolean(val)
      continue
    }
    if (rule.type === 'number') {
      const str = String(val ?? '').trim()
      if (!str) {
        if (isRuleRequired(rule)) {
          return { json: '', error: `请填写「${rule.label}」` }
        }
        continue
      }
      const num = Number(str)
      if (!Number.isFinite(num)) {
        return { json: '', error: `「${rule.label}」必须是有效数字` }
      }
      payload[rule.key] = num
      continue
    }
    const str = String(val ?? '').trim()
    if (!str && isRuleRequired(rule)) {
      return { json: '', error: `请填写「${rule.label}」` }
    }
    payload[rule.key] = str
  }
  return { json: JSON.stringify(payload) }
}

function hasMissingRequiredArgs(task: Task, funcMeta?: TaskFunc): boolean {
  const rules = funcMeta?.func_args_rule || []
  const requiredRules = rules.filter(isRuleRequired)
  if (!requiredRules.length) return false
  const parsed = parseDynamicArgs(task.task_args, rules)
  return requiredRules.some((rule) => {
    const val = parsed[rule.key]
    if (rule.type === 'multi-select') {
      return !Array.isArray(val) || val.length === 0
    }
    return String(val ?? '').trim() === ''
  })
}

export default function TaskManager() {
  const queryClient = useQueryClient()
  const [activeCategory, setActiveCategory] = useState<string>('data')
  const [editingTask, setEditingTask] = useState<Task | null>(null)
  const [editHours, setEditHours] = useState<number>(12)
  const [editEnable, setEditEnable] = useState<boolean>(true)
  const [editPushEnable, setEditPushEnable] = useState<boolean>(false)
  const [editPushTitle, setEditPushTitle] = useState<string>('')
  const [editPushMsg, setEditPushMsg] = useState<string>('')
  const [dynamicArgs, setDynamicArgs] = useState<
    Record<string, string | string[] | boolean>
  >({})

  const { data: tasks = [], isLoading: isTasksLoading } = useQuery({
    queryKey: ['tasks'],
    queryFn: async () => (await getTasks()).data ?? [],
  })

  const { data: funcList = [] } = useQuery({
    queryKey: ['task-funcs'],
    queryFn: async () => (await fetchFuncList()).data ?? [],
    staleTime: 5 * 60 * 1000,
  })

  const { data: runningIds = [] } = useQuery({
    queryKey: ['tasks-running'],
    queryFn: async () => (await getRunningTasks()).data?.task_ids ?? [],
    refetchInterval: 3000,
  })

  const funcMap = useMemo(() => {
    const map = new Map<string, TaskFunc>()
    funcList.forEach((item) => map.set(item.func_name, item))
    return map
  }, [funcList])

  const runningSet = useMemo(() => new Set(runningIds), [runningIds])

  const updateMutation = useMutation({
    mutationFn: (payload: Task) => updateTask(payload),
    onSuccess: (res) => {
      if (res.code === 0) {
        toast.success('任务设置已更新')
        queryClient.invalidateQueries({ queryKey: ['tasks'] })
      }
    },
  })

  const runMutation = useMutation({
    mutationFn: (taskId: number) => runTask(taskId),
    onSuccess: (res) => {
      if (res.code === 0) {
        toast.success('任务已开始执行')
        queryClient.invalidateQueries({ queryKey: ['tasks-running'] })
      }
    },
  })

  const openConfigDialog = (task: Task, forceEnable?: boolean) => {
    const meta = funcMap.get(task.task_func)
    setEditingTask(task)
    setEditHours(parseHoursFromCron(task.task_cron, meta?.default_hours ?? 12))
    setEditEnable(forceEnable ?? Boolean(task.enable))
    setEditPushEnable(Boolean(task.push_enable))
    setEditPushTitle(task.push_title_template ?? '')
    setEditPushMsg(task.push_message_template ?? '')
    setDynamicArgs(parseDynamicArgs(task.task_args, meta?.func_args_rule ?? []))
  }

  const handleToggleEnable = (task: Task, nextEnable: boolean) => {
    const meta = funcMap.get(task.task_func)
    if (nextEnable && hasMissingRequiredArgs(task, meta)) {
      toast.info('该任务需要先配置必填参数再启用')
      openConfigDialog(task, true)
      return
    }
    updateMutation.mutate({
      ...task,
      enable: nextEnable,
    })
  }

  const handleIntervalChange = (task: Task, hoursStr: string) => {
    const hours = Math.max(1, Number(hoursStr) || 12)
    updateMutation.mutate({
      ...task,
      task_cron: `interval:${hours}h`,
    })
  }

  const handleSaveDialog = () => {
    if (!editingTask) return
    const meta = funcMap.get(editingTask.task_func)
    const rules = meta?.func_args_rule ?? []
    const hours = Math.max(1, Math.min(720, Number(editHours) || 12))
    const serialized = serializeDynamicArgs(dynamicArgs, rules)
    if (editEnable && serialized.error) {
      toast.error(serialized.error)
      return
    }

    updateMutation.mutate(
      {
        ...editingTask,
        task_cron: `interval:${hours}h`,
        task_args: serialized.error ? editingTask.task_args : serialized.json,
        enable: editEnable,
        push_enable: editPushEnable,
        push_title_template: editPushTitle,
        push_message_template: editPushMsg,
      },
      {
        onSuccess: (res) => {
          if (res.code === 0) {
            setEditingTask(null)
          }
        },
      }
    )
  }

  const groupedTasks = useMemo(() => {
    const groups: Record<string, Task[]> = {
      data: [],
      subscribe: [],
      maintenance: [],
    }
    tasks.forEach((task) => {
      const cat = funcMap.get(task.task_func)?.category || 'maintenance'
      if (!groups[cat]) groups[cat] = []
      groups[cat].push(task)
    })
    return groups
  }, [tasks, funcMap])

  const editingMeta = editingTask
    ? funcMap.get(editingTask.task_func)
    : undefined

  const visibleCategories = useMemo(
    () =>
      activeCategory === 'all'
        ? CATEGORY_META
        : CATEGORY_META.filter((cat) => cat.key === activeCategory),
    [activeCategory]
  )

  const totalEnabledCount = useMemo(
    () => tasks.filter((t) => Boolean(t.enable)).length,
    [tasks]
  )

  return (
    <div
      className='scrollbar-hide flex-1 space-y-4 overflow-auto pb-8'
      data-main-scroll-container
    >
      {isTasksLoading && (
        <div className='flex items-center justify-center py-16 text-muted-foreground'>
          <Loader2 className='mr-2 h-5 w-5 animate-spin' />
          加载任务列表中...
        </div>
      )}

      {!isTasksLoading && (
        <Tabs value={activeCategory} onValueChange={setActiveCategory}>
          <TabsList className='flex h-auto w-full flex-wrap justify-start gap-1.5 bg-transparent p-0'>
            {CATEGORY_META.map((cat) => {
              const items = groupedTasks[cat.key] || []
              const enabledCount = items.filter((t) => Boolean(t.enable)).length
              return (
                <TabsTrigger
                  key={cat.key}
                  value={cat.key}
                  className='gap-1.5 rounded-xl border border-border/60 bg-background/50 px-3 py-1.5 text-xs data-[state=active]:border-primary/30 data-[state=active]:bg-primary/10 data-[state=active]:text-primary sm:text-sm'
                >
                  <span>{cat.title}</span>
                  <Badge
                    variant='secondary'
                    className='h-5 px-1.5 text-[11px] font-normal'
                  >
                    {enabledCount}/{items.length}
                  </Badge>
                </TabsTrigger>
              )
            })}
            <TabsTrigger
              value='all'
              className='gap-1.5 rounded-xl border border-border/60 bg-background/50 px-3 py-1.5 text-xs data-[state=active]:border-primary/30 data-[state=active]:bg-primary/10 data-[state=active]:text-primary sm:text-sm'
            >
              <span>全部任务</span>
              <Badge
                variant='secondary'
                className='h-5 px-1.5 text-[11px] font-normal'
              >
                {totalEnabledCount}/{tasks.length}
              </Badge>
            </TabsTrigger>
          </TabsList>
        </Tabs>
      )}

      {!isTasksLoading &&
        visibleCategories.map((cat) => {
          const items = groupedTasks[cat.key] || []
          if (items.length === 0) return null
          return (
            <Card key={cat.key}>
              <CardHeader className='pb-3'>
                <CardTitle className='flex items-center gap-2 text-base'>
                  <SlidersHorizontal className='h-4 w-4 text-primary' />
                  {cat.title}
                </CardTitle>
                <p className='text-xs text-muted-foreground'>{cat.desc}</p>
              </CardHeader>
              <CardContent className='divide-y p-0'>
                {items.map((task) => {
                  const meta = funcMap.get(task.task_func)
                  const hours = parseHoursFromCron(
                    task.task_cron,
                    meta?.default_hours ?? 12
                  )
                  const isRunning = runningSet.has(task.id)
                  const hourOptions = Array.from(
                    new Set([...PRESET_INTERVAL_HOURS, hours])
                  ).sort((a, b) => a - b)

                  return (
                    <div
                      key={task.id}
                      className='flex flex-col gap-3 px-6 py-4 sm:flex-row sm:items-center sm:justify-between'
                    >
                      <div className='min-w-0 flex-1 space-y-1'>
                        <div className='flex flex-wrap items-center gap-2'>
                          <span className='font-medium'>
                            {meta?.func_label || task.task_name}
                          </span>
                          {isRunning ? (
                            <Badge variant='default' className='gap-1 text-xs'>
                              <Loader2 className='h-3 w-3 animate-spin' />
                              执行中
                            </Badge>
                          ) : task.enable ? (
                            <Badge variant='secondary' className='text-xs'>
                              已开启
                            </Badge>
                          ) : (
                            <Badge
                              variant='outline'
                              className='text-xs text-muted-foreground'
                            >
                              未开启
                            </Badge>
                          )}
                        </div>
                        {meta?.description && (
                          <p className='text-xs text-muted-foreground'>
                            {meta.description}
                          </p>
                        )}
                      </div>

                      <div className='flex flex-wrap items-center gap-2.5 sm:shrink-0'>
                        <div className='flex items-center gap-1.5'>
                          <Clock className='h-3.5 w-3.5 text-muted-foreground' />
                          <Select
                            value={String(hours)}
                            onValueChange={(val) =>
                              handleIntervalChange(task, val)
                            }
                            disabled={updateMutation.isPending}
                          >
                            <SelectTrigger className='h-8 w-[112px] text-xs'>
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {hourOptions.map((h) => (
                                <SelectItem key={h} value={String(h)}>
                                  每 {h} 小时
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>

                        <Button
                          type='button'
                          size='sm'
                          variant='outline'
                          className='h-8 px-2.5 text-xs'
                          onClick={() => openConfigDialog(task)}
                        >
                          <Settings2 className='mr-1 h-3.5 w-3.5' />
                          参数
                        </Button>

                        <Button
                          type='button'
                          size='sm'
                          variant='outline'
                          className='h-8 px-2.5 text-xs'
                          disabled={isRunning || runMutation.isPending}
                          onClick={() => runMutation.mutate(task.id)}
                        >
                          {isRunning ? (
                            <Loader2 className='mr-1 h-3.5 w-3.5 animate-spin' />
                          ) : (
                            <Play className='mr-1 h-3.5 w-3.5' />
                          )}
                          立即运行
                        </Button>

                        <Switch
                          checked={Boolean(task.enable)}
                          disabled={updateMutation.isPending}
                          onCheckedChange={(checked) =>
                            handleToggleEnable(task, checked)
                          }
                          aria-label={`启用 ${meta?.func_label || task.task_name}`}
                        />
                      </div>
                    </div>
                  )
                })}
              </CardContent>
            </Card>
          )
        })}

      <Dialog
        open={Boolean(editingTask)}
        onOpenChange={(open) => {
          if (!open) setEditingTask(null)
        }}
      >
        <DialogContent className='max-h-[85vh] overflow-y-auto sm:max-w-lg'>
          <DialogHeader>
            <DialogTitle>
              {editingMeta?.func_label || editingTask?.task_name} — 参数设置
            </DialogTitle>
            {editingMeta?.description && (
              <DialogDescription>{editingMeta.description}</DialogDescription>
            )}
          </DialogHeader>

          <div className='space-y-4 py-2'>
            <div className='grid gap-4 sm:grid-cols-2'>
              <div className='space-y-1.5'>
                <Label htmlFor='task-interval-hours'>运行周期（小时）</Label>
                <Input
                  id='task-interval-hours'
                  type='number'
                  min={1}
                  max={720}
                  value={editHours}
                  onChange={(e) =>
                    setEditHours(Math.max(1, Number(e.target.value) || 1))
                  }
                />
              </div>
              <div className='flex items-center justify-between rounded-lg border px-3 py-2'>
                <Label htmlFor='task-enable-switch'>启用该定时任务</Label>
                <Switch
                  id='task-enable-switch'
                  checked={editEnable}
                  onCheckedChange={setEditEnable}
                />
              </div>
            </div>

            {(editingMeta?.func_args_rule || []).map((rule) => {
              const value = dynamicArgs[rule.key]
              const required = isRuleRequired(rule)
              return (
                <div key={rule.key} className='space-y-1.5'>
                  <Label>
                    {rule.label}
                    {required && (
                      <span className='ms-1 text-destructive'>*</span>
                    )}
                  </Label>
                  {rule.description && (
                    <p className='text-xs text-muted-foreground'>
                      {rule.description}
                    </p>
                  )}

                  {rule.type === 'boolean' && (
                    <div className='flex items-center gap-2 pt-1'>
                      <Switch
                        checked={Boolean(value)}
                        onCheckedChange={(checked) =>
                          setDynamicArgs((prev) => ({
                            ...prev,
                            [rule.key]: checked,
                          }))
                        }
                      />
                      <span className='text-xs text-muted-foreground'>
                        {value ? '已开启' : '已关闭'}
                      </span>
                    </div>
                  )}

                  {rule.type === 'select' && (
                    <Select
                      value={String(value ?? '')}
                      onValueChange={(nextVal) =>
                        setDynamicArgs((prev) => ({
                          ...prev,
                          [rule.key]: nextVal,
                        }))
                      }
                    >
                      <SelectTrigger>
                        <SelectValue placeholder='请选择' />
                      </SelectTrigger>
                      <SelectContent>
                        {(rule.options || []).map((opt) => (
                          <SelectItem key={opt.value} value={opt.value}>
                            {opt.label}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  )}

                  {rule.type === 'multi-select' && (
                    <div className='flex flex-wrap gap-3 rounded-lg border p-3'>
                      {(rule.options || []).map((opt) => {
                        const selected = Array.isArray(value)
                          ? value.includes(opt.value)
                          : false
                        return (
                          <label
                            key={opt.value}
                            className='flex cursor-pointer items-center gap-2 text-sm'
                          >
                            <Checkbox
                              checked={selected}
                              onCheckedChange={(checked) => {
                                const current = Array.isArray(value)
                                  ? value
                                  : []
                                const next = checked
                                  ? Array.from(new Set([...current, opt.value]))
                                  : current.filter((item) => item !== opt.value)
                                setDynamicArgs((prev) => ({
                                  ...prev,
                                  [rule.key]: next,
                                }))
                              }}
                            />
                            <span>{opt.label}</span>
                          </label>
                        )
                      })}
                      {(rule.options || []).length === 0 && (
                        <span className='text-xs text-muted-foreground'>
                          暂无可选项
                        </span>
                      )}
                    </div>
                  )}

                  {rule.type === 'directory' && (
                    <DirectoryPicker
                      value={String(value ?? '')}
                      onChange={(nextPath) =>
                        setDynamicArgs((prev) => ({
                          ...prev,
                          [rule.key]: nextPath,
                        }))
                      }
                    />
                  )}

                  {(rule.type === 'string' || rule.type === 'number') && (
                    <Input
                      type={rule.type === 'number' ? 'number' : 'text'}
                      value={String(value ?? '')}
                      placeholder={rule.placeholder || ''}
                      onChange={(e) =>
                        setDynamicArgs((prev) => ({
                          ...prev,
                          [rule.key]: e.target.value,
                        }))
                      }
                    />
                  )}
                </div>
              )
            })}

            <div className='space-y-3 rounded-lg border border-dashed p-3'>
              <div className='flex items-center justify-between'>
                <Label htmlFor='task-push-switch'>执行完成后推送通知</Label>
                <Switch
                  id='task-push-switch'
                  checked={editPushEnable}
                  onCheckedChange={setEditPushEnable}
                />
              </div>
              {editPushEnable && (
                <div className='space-y-2'>
                  <Input
                    value={editPushTitle}
                    onChange={(e) => setEditPushTitle(e.target.value)}
                    placeholder='通知标题模板（可选）'
                  />
                  <Textarea
                    rows={3}
                    value={editPushMsg}
                    onChange={(e) => setEditPushMsg(e.target.value)}
                    placeholder='通知正文模板（可选，支持 {{ message }} 等变量）'
                  />
                </div>
              )}
            </div>
          </div>

          <DialogFooter>
            <Button
              type='button'
              variant='outline'
              onClick={() => setEditingTask(null)}
            >
              取消
            </Button>
            <Button
              type='button'
              onClick={handleSaveDialog}
              disabled={updateMutation.isPending}
            >
              {updateMutation.isPending && (
                <Loader2 className='mr-2 h-4 w-4 animate-spin' />
              )}
              保存设置
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
