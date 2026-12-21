import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowLeft,
  ChevronRight,
  Folder,
  Loader2,
  RefreshCw,
  Search,
} from 'lucide-react'
import {
  type P115BreadcrumbItem,
  type P115DirRef,
  type P115FolderItem,
  fetchP115Folders,
} from '@/api/p115-extract'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'

interface P115FolderPickerDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  title?: string
  initialCid?: string
  onConfirm: (selected: P115DirRef) => void
}

function buildPathFromBreadcrumbs(breadcrumbs: P115BreadcrumbItem[]): string {
  const names = breadcrumbs
    .filter((item) => item.cid !== '0')
    .map((item) => item.name)
    .filter(Boolean)
  return names.length > 0 ? `/${names.join('/')}` : '/'
}

export function P115FolderPickerDialog({
  open,
  onOpenChange,
  title = '选择 115 网盘目录',
  initialCid = '0',
  onConfirm,
}: P115FolderPickerDialogProps) {
  const reqSeqRef = useRef(0)
  const [loading, setLoading] = useState(false)
  const [errorText, setErrorText] = useState('')
  const [keyword, setKeyword] = useState('')
  const [currentCid, setCurrentCid] = useState('0')
  const [breadcrumbs, setBreadcrumbs] = useState<P115BreadcrumbItem[]>([
    { cid: '0', name: '根目录' },
  ])
  const [folders, setFolders] = useState<P115FolderItem[]>([])

  const loadFolder = useCallback(async (cid: string) => {
    const seq = ++reqSeqRef.current
    setLoading(true)
    setErrorText('')
    try {
      const res = await fetchP115Folders(cid || '0')
      // 防竞态：丢弃过期的响应
      if (seq !== reqSeqRef.current) return
      if (res.code === 0 && res.data) {
        setCurrentCid(res.data.cid)
        setBreadcrumbs(
          res.data.breadcrumbs?.length
            ? res.data.breadcrumbs
            : [{ cid: '0', name: '根目录' }]
        )
        setFolders(res.data.folders || [])
      } else {
        setErrorText(res.message || '目录读取失败')
      }
    } catch {
      if (seq !== reqSeqRef.current) return
      setErrorText('目录读取失败，请检查 115 连接状态')
    } finally {
      if (seq === reqSeqRef.current) {
        setLoading(false)
      }
    }
  }, [])

  const [prevOpen, setPrevOpen] = useState(open)
  // 每次打开时清空搜索关键字（render 期调整，避免 effect 级联渲染）
  if (open !== prevOpen) {
    setPrevOpen(open)
    if (open) setKeyword('')
  }

  useEffect(() => {
    if (open) {
      // 打开时加载初始目录（loadFolder 内部 setState 均在异步回调中）
      // eslint-disable-next-line react-hooks/set-state-in-effect
      void loadFolder(initialCid || '0')
    } else {
      // 关闭弹窗时让在途请求失效
      reqSeqRef.current += 1
    }
  }, [open, initialCid, loadFolder])

  const filteredFolders = useMemo(() => {
    const q = keyword.trim().toLowerCase()
    if (!q) return folders
    return folders.filter((item) => item.name.toLowerCase().includes(q))
  }, [folders, keyword])

  const canGoUp = breadcrumbs.length > 1
  const currentPath = buildPathFromBreadcrumbs(breadcrumbs)
  const currentName = breadcrumbs[breadcrumbs.length - 1]?.name || '根目录'

  const handleGoUp = () => {
    if (!canGoUp) return
    const parent = breadcrumbs[breadcrumbs.length - 2]
    void loadFolder(parent.cid)
  }

  const handleConfirm = () => {
    onConfirm({
      cid: currentCid,
      name: currentName,
      path: currentPath,
    })
    onOpenChange(false)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className='sm:max-w-lg'>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            当前路径：{currentPath}（CID: {currentCid}）
          </DialogDescription>
        </DialogHeader>

        <div className='space-y-3'>
          {/* 面包屑导航 */}
          <div className='flex flex-wrap items-center gap-1 rounded-md border bg-muted/50 px-2.5 py-1.5 text-xs'>
            {breadcrumbs.map((crumb, index) => (
              <div key={`${crumb.cid}-${index}`} className='flex items-center'>
                {index > 0 && (
                  <ChevronRight className='mx-0.5 h-3.5 w-3.5 text-muted-foreground' />
                )}
                <button
                  type='button'
                  className='rounded px-1 py-0.5 transition-colors hover:text-primary'
                  onClick={() => void loadFolder(crumb.cid)}
                >
                  {crumb.name}
                </button>
              </div>
            ))}
          </div>

          {/* 工具栏 */}
          <div className='flex items-center gap-2'>
            <Button
              type='button'
              variant='outline'
              size='sm'
              disabled={!canGoUp || loading}
              onClick={handleGoUp}
            >
              <ArrowLeft className='me-1 h-4 w-4' />
              上级
            </Button>
            <div className='relative flex-1'>
              <Search className='pointer-events-none absolute top-2.5 left-2.5 h-4 w-4 text-muted-foreground' />
              <Input
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder='按目录名筛选...'
                className='h-9 pl-8'
              />
            </div>
            <Button
              type='button'
              variant='outline'
              size='icon'
              className='h-9 w-9 shrink-0'
              disabled={loading}
              onClick={() => void loadFolder(currentCid)}
              title='刷新目录'
            >
              <RefreshCw
                className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`}
              />
            </Button>
          </div>

          {/* 目录列表 */}
          <div className='max-h-72 min-h-44 overflow-y-auto rounded-md border'>
            {loading ? (
              <div className='flex h-44 items-center justify-center gap-2 text-sm text-muted-foreground'>
                <Loader2 className='h-4 w-4 animate-spin' />
                正在加载目录...
              </div>
            ) : errorText ? (
              <div className='flex h-44 items-center justify-center px-4 text-center text-sm text-destructive'>
                {errorText}
              </div>
            ) : filteredFolders.length === 0 ? (
              <div className='flex h-44 items-center justify-center text-sm text-muted-foreground'>
                当前目录下无匹配子目录
              </div>
            ) : (
              <div className='divide-y'>
                {filteredFolders.map((folder) => (
                  <button
                    key={folder.fid}
                    type='button'
                    onClick={() => void loadFolder(folder.fid)}
                    className='flex w-full items-center gap-2.5 px-3 py-2 text-left text-sm transition-colors hover:bg-accent hover:text-accent-foreground'
                  >
                    <Folder className='h-4 w-4 shrink-0 text-primary' />
                    <span className='flex-1 truncate'>{folder.name}</span>
                    <span className='font-mono text-xs text-muted-foreground'>
                      {folder.fid}
                    </span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <DialogFooter>
          <Button
            type='button'
            variant='outline'
            onClick={() => onOpenChange(false)}
          >
            取消
          </Button>
          <Button type='button' onClick={handleConfirm}>
            确认选择当前目录
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
