import { useState } from 'react'
import { Loader2 } from 'lucide-react'
import { toast } from 'sonner'
import { triggerP115Scan, type P115DirRef } from '@/api/p115-extract'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { P115FolderPickerDialog } from '@/components/p115-folder-picker-dialog'

export function ScanDepthSelect({
  id,
  value,
  onChange,
  disabled,
}: {
  id: string
  value: number
  onChange: (depth: number) => void
  disabled?: boolean
}) {
  return (
    <select
      id={id}
      className='h-9 w-full rounded-md border bg-background px-3'
      value={value}
      onChange={(e) => onChange(Number(e.target.value))}
      disabled={disabled}
    >
      {[0, 1, 2, 3, 4, 5].map((depth) => (
        <option key={depth} value={depth}>
          {depth === 0 ? '0 层（仅当前目录）' : depth + ' 层'}
        </option>
      ))}
    </select>
  )
}

export function P115ScanDialog({
  initialDirectory,
  defaultDepth,
  onClose,
  onScanned,
}: {
  initialDirectory: P115DirRef
  defaultDepth: number
  onClose: () => void
  onScanned: () => Promise<void>
}) {
  const [directory, setDirectory] = useState(initialDirectory)
  const [depth, setDepth] = useState(defaultDepth)
  const [picking, setPicking] = useState(false)
  const [scanning, setScanning] = useState(false)
  const scan = async () => {
    setScanning(true)
    try {
      const result = await triggerP115Scan({
        cid: directory.cid || undefined,
        path: directory.path || undefined,
        max_depth: depth,
      })
      const data = result.data
      if (result.code === 0 && data) {
        const message =
          '扫描 ' +
          data.scanned_sources +
          ' 个目录，新增 ' +
          data.created +
          ' 个任务'
        if (data.truncated)
          toast.warning(message + '，已达单次 30 个目录上限，剩余目录未扫描')
        else toast.success(message)
        await onScanned()
        onClose()
      } else {
        toast.error(result.message || '扫描失败')
        if (data?.created) await onScanned()
      }
    } catch {
      toast.error('扫描失败，请检查 115 连接状态')
    } finally {
      setScanning(false)
    }
  }
  return (
    <>
      <Dialog
        open={!picking}
        onOpenChange={(open) => {
          if (!open && !scanning) onClose()
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>扫描 115 目录</DialogTitle>
            <DialogDescription>
              默认 3 层，自动跳过归档与失败目录，单次最多扫 30 个目录
            </DialogDescription>
          </DialogHeader>
          <div className='space-y-2'>
            <Label>待扫描目录</Label>
            <p className='rounded-md border bg-muted p-3 text-sm break-all'>
              {directory.path || directory.name || 'CID ' + directory.cid}
            </p>
            <Button
              variant='outline'
              disabled={scanning}
              onClick={() => setPicking(true)}
            >
              选择 115 目录
            </Button>
          </div>
          <div className='space-y-2'>
            <Label htmlFor='manual-scan-depth'>最大递归深度</Label>
            <ScanDepthSelect
              id='manual-scan-depth'
              value={depth}
              onChange={setDepth}
              disabled={scanning}
            />
          </div>
          <DialogFooter>
            <Button variant='outline' disabled={scanning} onClick={onClose}>
              取消
            </Button>
            <Button
              disabled={scanning || !(directory.cid || directory.path)}
              onClick={() => void scan()}
            >
              {scanning && <Loader2 className='me-1.5 h-4 w-4 animate-spin' />}
              {scanning ? '扫描中' : '开始扫描'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <P115FolderPickerDialog
        open={picking}
        onOpenChange={setPicking}
        initialCid={directory.cid || '0'}
        onConfirm={setDirectory}
      />
    </>
  )
}
