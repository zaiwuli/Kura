import { useEffect } from 'react'
import { z } from 'zod'
import { useForm, useWatch } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Download, FolderOpen, HardDrive, Check, Link2 } from 'lucide-react'
import { toast } from 'sonner'
import { manualLinkDownload } from '@/api/article'
import { fetchDownloaderList } from '@/api/config'
import { getCookie, setCookie } from '@/lib/cookies.ts'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog.tsx'
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form.tsx'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import { ScrollArea } from '@/components/ui/scroll-area'

const formSchema = z.object({
  magnet: z.string().min(1, '请输入 magnet / 链接'),
  downloader: z.string().min(1, '请选择下载器'),
  savePath: z.string().min(1, '请选择下载目录'),
})

type FormValues = z.infer<typeof formSchema>

interface ManualLinkDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function ManualLinkDialog({
  open,
  onOpenChange,
}: ManualLinkDialogProps) {
  const { data: downloaders, isLoading } = useQuery({
    queryKey: ['downloaders'],
    queryFn: async () => (await fetchDownloaderList()).data,
    staleTime: 5 * 60 * 1000,
    enabled: open,
  })
  const form = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: { magnet: '', downloader: 'auto', savePath: 'auto' },
  })
  const selectedDownloader = useWatch({
    control: form.control,
    name: 'downloader',
  })
  const currentDownloader = downloaders?.find(
    (d) => d.id === selectedDownloader
  )

  const submitMutation = useMutation({
    mutationFn: (values: FormValues) =>
      manualLinkDownload(
        values.magnet.trim(),
        values.downloader,
        values.savePath
      ),
    onSuccess: (res) => {
      if (res.code === 0) {
        toast.success(res.message)
        setCookie(
          'manual-link:last-selection',
          JSON.stringify({
            downloader: form.getValues('downloader'),
            savePath: form.getValues('savePath'),
          })
        )
        onOpenChange(false)
        form.reset({ magnet: '', downloader: 'auto', savePath: 'auto' })
      }
    },
    onError: (err: Error) => toast.error(`推送失败，请重试:${err}`),
  })

  useEffect(() => {
    if (!open) return
    const raw = getCookie('manual-link:last-selection')
    if (!raw) {
      form.reset({ magnet: '', downloader: 'auto', savePath: 'auto' })
      return
    }
    try {
      const saved = JSON.parse(raw) as {
        downloader?: string
        savePath?: string
      }
      const downloader = downloaders?.find(
        (item) => item.id === saved.downloader
      )
      const pathValid = downloader?.save_paths.some(
        (item) => item.path === saved.savePath
      )
      form.reset({
        magnet: '',
        downloader: downloader ? downloader.id : 'auto',
        savePath: pathValid
          ? saved.savePath!
          : (downloader?.save_paths[0]?.path ?? 'auto'),
      })
    } catch {
      form.reset({ magnet: '', downloader: 'auto', savePath: 'auto' })
    }
  }, [downloaders, form, open])

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        onOpenAutoFocus={(e) => e.preventDefault()}
        className='bg-background/95 backdrop-blur-lg'
      >
        <DialogHeader>
          <DialogTitle>手动输入链接</DialogTitle>
        </DialogHeader>
        {isLoading ? (
          <div className='flex h-48 items-center justify-center'>
            <div className='flex flex-col items-center gap-2 text-muted-foreground'>
              <div className='h-8 w-8 animate-spin rounded-full border-4 border-primary border-t-transparent' />
              <p className='text-sm'>加载配置中...</p>
            </div>
          </div>
        ) : !downloaders?.length ? (
          <div className='flex h-48 flex-col items-center justify-center gap-2 text-muted-foreground'>
            <HardDrive className='h-12 w-12 opacity-30' />
            <p className='text-sm'>未配置任何下载器</p>
            <p className='text-xs'>请先在设置中配置下载器</p>
          </div>
        ) : (
          <Form {...form}>
            <form
              onSubmit={form.handleSubmit((values) =>
                submitMutation.mutate(values)
              )}
              className='space-y-6 py-4'
            >
              <FormField
                control={form.control}
                name='magnet'
                render={({ field }) => (
                  <FormItem className='space-y-2'>
                    <FormLabel className='flex items-center gap-2'>
                      <Link2 className='h-4 w-4' />
                      magnet / 链接
                    </FormLabel>
                    <FormControl>
                      <Input
                        {...field}
                        placeholder='magnet:?xt=urn:btih:...'
                        className='font-mono'
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />

              <FormField
                control={form.control}
                name='downloader'
                render={({ field }) => (
                  <FormItem className='space-y-2'>
                    <FormLabel className='flex items-center gap-2'>
                      <HardDrive className='h-4 w-4' />
                      下载器
                    </FormLabel>
                    <FormControl>
                      <RadioGroup
                        onValueChange={(value) => {
                          field.onChange(value)
                          if (value === 'auto')
                            form.setValue('savePath', 'auto')
                          else {
                            const downloader = downloaders?.find(
                              (d) => d.id === value
                            )
                            const paths = downloader?.save_paths ?? []
                            const current = form.getValues('savePath')
                            if (!paths.some((item) => item.path === current))
                              form.setValue('savePath', paths[0]?.path ?? '')
                          }
                        }}
                        value={field.value}
                        className='space-y-2'
                      >
                        <div
                          className={`flex items-center space-x-3 rounded-lg border p-3 backdrop-blur-sm transition-all ${
                            field.value === 'auto'
                              ? 'border-primary bg-primary/10'
                              : 'border-border/50 bg-background/30 hover:border-primary/50 hover:bg-background/40'
                          }`}
                        >
                          <RadioGroupItem value='auto' id='manual-auto' />
                          <Label
                            htmlFor='manual-auto'
                            className='flex flex-1 cursor-pointer items-center justify-between'
                          >
                            <div className='flex flex-col gap-1'>
                              <span className='font-medium'>
                                🎯 自动选择（推荐）
                              </span>
                              <span className='text-xs text-muted-foreground'>
                                由服务端优先匹配通用规则，否则使用默认保存目录
                              </span>
                            </div>
                            {field.value === 'auto' && (
                              <Check className='h-4 w-4 flex-shrink-0 text-primary' />
                            )}
                          </Label>
                        </div>
                        {downloaders?.map((downloader) => (
                          <div
                            key={downloader.id}
                            className={`flex items-center space-x-3 rounded-lg border p-3 backdrop-blur-sm transition-all ${
                              field.value === downloader.id
                                ? 'border-primary bg-primary/10'
                                : 'border-border/50 bg-background/30 hover:border-primary/50 hover:bg-background/40'
                            }`}
                          >
                            <RadioGroupItem
                              value={downloader.id}
                              id={`manual-${downloader.id}`}
                            />
                            <Label
                              htmlFor={`manual-${downloader.id}`}
                              className='flex flex-1 cursor-pointer items-center justify-between'
                            >
                              <span className='font-medium'>
                                {downloader.id}
                              </span>
                              {field.value === downloader.id && (
                                <Check className='h-4 w-4 flex-shrink-0 text-primary' />
                              )}
                            </Label>
                          </div>
                        ))}
                      </RadioGroup>
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />

              {selectedDownloader !== 'auto' && currentDownloader && (
                <FormField
                  control={form.control}
                  name='savePath'
                  render={({ field }) => (
                    <FormItem className='space-y-2'>
                      <FormLabel className='flex items-center gap-2'>
                        <FolderOpen className='h-4 w-4' />
                        保存路径
                        <span className='text-xs font-normal text-muted-foreground'>
                          ({currentDownloader.save_paths.length} 个可用目录)
                        </span>
                      </FormLabel>
                      <FormControl>
                        <ScrollArea className='h-[160px] rounded-md border border-border/50 bg-background/30 backdrop-blur-sm'>
                          <RadioGroup
                            onValueChange={field.onChange}
                            value={field.value}
                            className='p-2'
                          >
                            {currentDownloader.save_paths.map(
                              (pathObj, index) => (
                                <div
                                  key={index}
                                  className={`flex items-start space-x-3 rounded-md p-2 backdrop-blur-sm transition-all ${
                                    field.value === pathObj.path
                                      ? 'bg-primary/15'
                                      : 'hover:bg-muted/30'
                                  }`}
                                >
                                  <RadioGroupItem
                                    value={pathObj.path}
                                    id={`manual-path-${index}`}
                                    className='mt-0.5'
                                  />
                                  <Label
                                    htmlFor={`manual-path-${index}`}
                                    className='flex flex-1 cursor-pointer flex-col gap-1'
                                  >
                                    <div className='flex items-center justify-between gap-2'>
                                      <span className='font-mono text-sm break-all'>
                                        {pathObj.path}
                                      </span>
                                      {pathObj.auto_extract && (
                                        <Badge
                                          variant='secondary'
                                          className='shrink-0'
                                        >
                                          自动解压
                                        </Badge>
                                      )}
                                      {field.value === pathObj.path && (
                                        <Check className='h-4 w-4 flex-shrink-0 text-primary' />
                                      )}
                                    </div>
                                  </Label>
                                </div>
                              )
                            )}
                          </RadioGroup>
                        </ScrollArea>
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
              )}
              <p className='text-xs text-muted-foreground'>
                目标目录在下载器设置中开启自动解压时会自动触发云端解压
              </p>
              <div className='flex justify-end gap-2'>
                <Button
                  type='submit'
                  disabled={submitMutation.isPending}
                  className='w-full'
                >
                  {submitMutation.isPending ? (
                    <>
                      <div className='mr-2 h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent' />
                      推送中...
                    </>
                  ) : (
                    <>
                      <Download className='mr-2 h-4 w-4' />
                      确认推送
                    </>
                  )}
                </Button>
              </div>
            </form>
          </Form>
        )}
      </DialogContent>
    </Dialog>
  )
}
