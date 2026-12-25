import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ChevronRight,
  Copy,
  HelpCircle,
  Loader2,
  RotateCcwKey,
  Trash2,
  Zap,
} from 'lucide-react'
import { toast } from 'sonner'
import { addToken, deleteToken, listToken } from '@/api/token.ts'
import { useUIStore } from '@/stores/ui-store'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { ConfirmButton } from '@/components/confirm-button.tsx'

export default function TokenManager() {
  const isSimple = useUIStore((s) => s.routeNamingMode === 'simple')
  const [open, setOpen] = useState(false)
  const [newKey, setNewKey] = useState('')
  const [isCreating, setIsCreating] = useState(false)
  const queryClient = useQueryClient()
  const offlineUrl = `${window.location.origin}/api/v1/offline/import`
  const curlExample = [
    `curl -X POST '${offlineUrl}'`,
    "-H 'Authorization: Bearer <TOKEN>'",
    "-H 'Content-Type: application/json'",
    `--data '${JSON.stringify({ text: 'magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567' })}'`,
  ].join(' ')

  const unitLabel = isSimple ? '令牌' : '令符'
  const createLabel = isSimple ? '创建令牌' : '申领令符'
  const keyLabel = isSimple ? '令牌名称' : '令符标识'

  const { data, isLoading } = useQuery({
    queryKey: ['tokens'],
    queryFn: async () => {
      const res = await listToken()
      return res.data
    },
    staleTime: 60 * 1000,
  })

  const handleCreate = async () => {
    const trimmed = newKey.trim()
    if (!trimmed || isCreating) return

    setIsCreating(true)
    try {
      const res = await addToken(trimmed)
      if (res.code === 0) {
        setNewKey('')
        setOpen(false)
        toast.success(`${unitLabel}创建成功`)
        await queryClient.invalidateQueries({
          queryKey: ['tokens'],
          refetchType: 'active',
        })
      }
    } finally {
      setIsCreating(false)
    }
  }

  const handleDelete = async (id: number) => {
    const res = await deleteToken(id)
    if (res.code === 0) {
      toast.success(`${unitLabel}已删除`)
      await queryClient.invalidateQueries({
        queryKey: ['tokens'],
        refetchType: 'active',
      })
    }
  }

  const handleCopyToken = async (text: string, label = 'Token') => {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        try {
          await navigator.clipboard.writeText(text)
        } catch {
          if (!copyTextFallback(text)) throw new Error('execCommand failed')
        }
      } else {
        const ok = copyTextFallback(text)
        if (!ok) throw new Error('execCommand failed')
      }
      toast.success(`${label} 已复制`)
    } catch (err) {
      toast.error(`复制失败，请手动复制。${err}`)
    }
  }

  const copyTextFallback = (text: string) => {
    const textarea = document.createElement('textarea')
    textarea.value = text

    // 防止页面跳动
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'

    document.body.appendChild(textarea)
    textarea.focus()
    textarea.select()

    try {
      return document.execCommand('copy')
    } finally {
      document.body.removeChild(textarea)
    }
  }

  return (
    <div
      className='scrollbar-hide min-h-0 flex-1 space-y-4 overflow-auto pb-6'
      data-main-scroll-container
    >
      <div className='flex flex-wrap items-center justify-between gap-3 rounded-2xl border bg-card p-4 shadow-sm md:p-5'>
        <div className='min-w-0 flex-1 space-y-1.5'>
          <p className='flex items-center gap-1.5 text-xs text-muted-foreground md:text-sm'>
            <Zap className='h-3.5 w-3.5 fill-amber-500 text-amber-500' />
            当前{unitLabel}数量：{data?.length ?? 0}
          </p>
          <p className='text-xs text-amber-600 dark:text-amber-400'>
            此处生成的 Token 可通过 X-API-Key 或 Authorization: Bearer
            &lt;Token&gt; 接入外部工具或脚本，具备全部管理权限，请妥善保管。
          </p>

          <div className='flex flex-wrap items-center gap-x-4 gap-y-1 pt-0.5'>
            <Popover>
              <PopoverTrigger asChild>
                <button
                  type='button'
                  className='flex items-center gap-1 text-xs text-primary hover:underline'
                >
                  <HelpCircle className='h-3.5 w-3.5' />
                  {unitLabel}使用方法
                </button>
              </PopoverTrigger>

              <PopoverContent
                className='w-80 max-w-[calc(100vw-2rem)] bg-popover text-sm'
                align='start'
              >
                <div className='space-y-2'>
                  <p className='font-medium'>如何使用{unitLabel}</p>

                  <ol className='list-decimal space-y-1 pl-4 text-muted-foreground'>
                    <li>在请求 Header 中添加：</li>
                  </ol>

                  <pre className='break-all whitespace-pre-wrap'>
                    {`X-API-Key: YOUR_API_TOKEN`}
                  </pre>

                  <p className='text-xs text-muted-foreground'>
                    示例（curl）：
                  </p>

                  <pre className='break-all whitespace-pre-wrap'>
                    {`curl -H "X-API-Key: YOUR_API_TOKEN" https://api.example.com/v1/resource`}
                  </pre>
                </div>
              </PopoverContent>
            </Popover>

            <Popover>
              <PopoverTrigger asChild>
                <button
                  type='button'
                  className='flex items-center gap-1 text-xs text-primary hover:underline'
                >
                  <HelpCircle className='h-3.5 w-3.5' />
                  目前开放接口
                </button>
              </PopoverTrigger>

              <PopoverContent
                className='w-80 max-w-[calc(100vw-2rem)] bg-popover text-sm'
                align='start'
              >
                <div className='space-y-4'>
                  <div className='font-medium text-foreground'>已开放接口</div>

                  <div className='rounded-md border p-3'>
                    <div className='flex items-center justify-between'>
                      <span className='font-mono text-xs text-muted-foreground'>
                        GET /api/v1/articles/torrents
                      </span>
                      <span className='text-xs font-semibold text-green-600'>
                        GET
                      </span>
                    </div>

                    <div className='mt-2 text-xs text-muted-foreground'>
                      获取磁力种子
                    </div>

                    <div className='mt-2'>
                      <div className='text-xs font-medium'>参数</div>
                      <ul className='mt-1 list-disc pl-4 text-xs text-muted-foreground'>
                        <li>
                          <code>keyword</code>：string（必填）
                        </li>
                      </ul>
                    </div>
                  </div>

                  <div className='rounded-md border p-3'>
                    <div className='flex items-center justify-between'>
                      <span className='font-mono text-xs text-muted-foreground'>
                        GET /api/v1/rank/share
                      </span>
                      <span className='text-xs font-semibold text-green-600'>
                        GET
                      </span>
                    </div>

                    <div className='mt-2 text-xs text-muted-foreground'>
                      <code>share_rank_movie</code>{' '}
                      榜单分享接口。默认返回全部影片榜和演员榜，也可按榜单名称或类型筛选。
                    </div>

                    <div className='mt-2'>
                      <div className='text-xs font-medium'>参数</div>
                      <ul className='mt-1 list-disc pl-4 text-xs text-muted-foreground'>
                        <li>
                          <code>rank_name</code>：string（选填，指定某个榜单）
                        </li>
                        <li>
                          <code>rank_type</code>：string（选填，可选{' '}
                          <code>movie</code> / <code>cast</code>）
                        </li>
                      </ul>
                    </div>
                  </div>

                  <div className='rounded-md border p-3'>
                    <div className='flex items-center justify-between'>
                      <span className='font-mono text-xs text-muted-foreground'>
                        GET /api/v1/articles/share
                      </span>
                      <span className='text-xs font-semibold text-green-600'>
                        GET
                      </span>
                    </div>

                    <div className='mt-2 text-xs text-muted-foreground'>
                      <code>share_article</code>{' '}
                      资源库分享接口。返回当前文章库导出的 CSV
                      数据，可用于远程同步资源库。
                    </div>

                    <div className='mt-2'>
                      <div className='text-xs font-medium'>参数</div>
                      <div className='mt-1 text-xs text-muted-foreground'>
                        无
                      </div>
                    </div>
                  </div>
                </div>
              </PopoverContent>
            </Popover>
          </div>
        </div>

        <Dialog open={open} onOpenChange={setOpen}>
          <DialogTrigger asChild>
            <Button variant='default' className='shrink-0'>
              <RotateCcwKey className='mr-1.5 h-4 w-4' />
              {createLabel}
            </Button>
          </DialogTrigger>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{createLabel}</DialogTitle>
            </DialogHeader>

            <div className='space-y-2'>
              <Input
                placeholder={`输入${keyLabel}`}
                value={newKey}
                onChange={(e) => setNewKey(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    void handleCreate()
                  }
                }}
              />
            </div>

            <DialogFooter>
              <Button
                variant='outline'
                onClick={() => setOpen(false)}
                disabled={isCreating}
              >
                取消
              </Button>
              <Button
                onClick={() => void handleCreate()}
                disabled={isCreating || !newKey.trim()}
              >
                {isCreating && (
                  <Loader2 className='mr-1.5 h-4 w-4 animate-spin' />
                )}
                创建
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </div>

      {/* 令牌列表：首屏直接展示，桌面表格 + 移动卡片 */}
      <div className='hidden overflow-hidden rounded-xl border bg-card md:block'>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{keyLabel}</TableHead>
              <TableHead>{unitLabel}</TableHead>
              <TableHead className='w-32'>操作</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {isLoading && (
              <TableRow>
                <TableCell colSpan={3} className='py-8 text-center'>
                  加载中...
                </TableCell>
              </TableRow>
            )}
            {!isLoading && (!data || data.length === 0) && (
              <TableRow>
                <TableCell
                  colSpan={3}
                  className='py-8 text-center text-muted-foreground'
                >
                  暂无{unitLabel}，点击右上角「{createLabel}」新建
                </TableCell>
              </TableRow>
            )}
            {data?.map((token) => (
              <TableRow key={token.id}>
                <TableCell className='font-medium'>{token.token_key}</TableCell>
                <TableCell className='font-mono text-sm break-all'>
                  {token.token_value}
                </TableCell>
                <TableCell>
                  <div className='flex gap-2'>
                    <Button
                      variant='default'
                      size='icon'
                      aria-label={`复制${unitLabel}`}
                      onClick={() => {
                        void handleCopyToken(token.token_value)
                      }}
                    >
                      <Copy className='h-4 w-4' />
                    </Button>
                    <ConfirmButton
                      variant='outline'
                      className='text-destructive'
                      title={`删除${unitLabel}`}
                      description='删除后数据将无法恢复，是否确认？'
                      triggerText={<Trash2 className='h-4 w-4' />}
                      onConfirm={() => handleDelete(token.id)}
                    />
                  </div>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>

      <div className='space-y-3 md:hidden'>
        {isLoading && (
          <div className='rounded-xl border bg-card py-8 text-center text-sm text-muted-foreground'>
            加载中...
          </div>
        )}
        {!isLoading && (!data || data.length === 0) && (
          <div className='rounded-xl border bg-card py-8 text-center text-sm text-muted-foreground'>
            暂无{unitLabel}，点击上方「{createLabel}」新建
          </div>
        )}
        {data?.map((token) => (
          <div
            key={token.id}
            className='space-y-2.5 rounded-xl border bg-card p-3.5 shadow-xs'
          >
            <div className='flex items-center justify-between gap-2'>
              <span className='min-w-0 truncate text-sm font-medium'>
                {token.token_key}
              </span>
              <div className='flex shrink-0 items-center gap-2'>
                <Button
                  variant='default'
                  size='sm'
                  onClick={() => {
                    void handleCopyToken(token.token_value)
                  }}
                >
                  <Copy className='mr-1 h-3.5 w-3.5' />
                  复制
                </Button>
                <ConfirmButton
                  variant='outline'
                  className='h-8 w-8 p-0 text-destructive'
                  title={`删除${unitLabel}`}
                  description='删除后数据将无法恢复，是否确认？'
                  triggerText={<Trash2 className='h-4 w-4' />}
                  onConfirm={() => handleDelete(token.id)}
                />
              </div>
            </div>
            <div className='rounded-md bg-muted/70 px-2.5 py-2 font-mono text-xs break-all text-foreground/90'>
              {token.token_value}
            </div>
          </div>
        ))}
      </div>

      {/* iOS 快捷指令 / 外部离线提交说明：默认折叠并放在令牌列表下方 */}
      <details className='group rounded-xl border bg-card text-card-foreground'>
        <summary className='flex cursor-pointer list-none items-center justify-between gap-2 p-4 text-sm font-medium select-none [&::-webkit-details-marker]:hidden'>
          <span>iOS 快捷指令 / 外部离线提交</span>
          <ChevronRight className='h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-200 group-open:rotate-90' />
        </summary>
        <div className='min-w-0 space-y-4 border-t px-4 pt-4 pb-4 text-sm'>
          <div className='flex flex-wrap items-center gap-2'>
            <code className='min-w-0 flex-1 rounded-md bg-muted p-2 text-xs break-all'>
              POST {offlineUrl}
            </code>
            <Button
              variant='outline'
              size='sm'
              onClick={() => void handleCopyToken(offlineUrl, '接口地址')}
            >
              <Copy className='mr-1 h-4 w-4' />
              复制 URL
            </Button>
          </div>
          <ol className='list-decimal space-y-2 pl-5 text-muted-foreground'>
            <li>添加「获取剪贴板」，或直接使用「快捷指令输入」。</li>
            <li>添加「获取 URL 内容」，填入上方接口地址，方法选择 POST。</li>
            <li>
              在请求头中设置 <code>Authorization</code>，值填写{' '}
              <code className='break-all'>Bearer &lt;TOKEN&gt;</code>，将{' '}
              <code>&lt;TOKEN&gt;</code> 替换为本页创建的{unitLabel}。
            </li>
            <li>
              请求体选择 JSON，添加文本字段 <code>text</code>
              ，将值设为剪贴板或快捷指令输入变量。
            </li>
            <li>
              从返回的字典读取 <code>message</code>
              ，用「显示提醒」弹窗展示结果。
            </li>
          </ol>
          <div className='space-y-2'>
            <Button
              variant='outline'
              size='sm'
              onClick={() => void handleCopyToken(curlExample, 'curl 示例')}
            >
              <Copy className='mr-1 h-4 w-4' />
              复制 curl 示例
            </Button>
            <pre className='max-w-full rounded-md bg-muted p-3 text-xs break-all whitespace-pre-wrap'>
              {curlExample}
            </pre>
          </div>
          <p className='text-xs text-muted-foreground'>
            支持 magnet、ed2k、HTTP(S)、FTP 混合文本，每次最多 1000 条。也可通过
            multipart/form-data 上传 .txt 或 .torrent 文件，总大小不超过
            4MB。可选字段为 save_path、downloader、auto_extract。
            省略时沿用默认下载与自动解压配置。
          </p>
          <p className='text-xs text-muted-foreground'>
            外部工具重试时可携带相同的 Idempotency-Key 请求头，服务在 10
            分钟内复用相同内容的结果。
            {unitLabel}具备管理权限，请仅在可信的快捷指令中使用。
          </p>
        </div>
      </details>
    </div>
  )
}
