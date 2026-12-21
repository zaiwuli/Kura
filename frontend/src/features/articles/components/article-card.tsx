import { useMemo, useState } from 'react'
import {
  Copy,
  Image as ImageIcon,
  Loader2,
  Package,
  Calendar as CalendarIcon,
  CheckCircle2,
  Download,
  MoreVertical,
} from 'lucide-react'
import { toast } from 'sonner'
import type { Article } from '@/api/article.ts'
import { useImageMode } from '@/context/image-mode-provider.tsx'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { LazyImage } from '@/components/lazy-image'
import { filterValidArticleImages } from '@/features/articles/lib/image-url.ts'
import { splitHighlightSegments } from '@/features/articles/lib/search-utils.ts'

export function ArticleCard({
  article,
  onImgClick,
  onDownload,
  quickPushMode = false,
  isPushing = false,
  highlightTerms = [],
}: {
  article: Article
  onImgClick?: () => void
  onDownload: () => void
  quickPushMode?: boolean
  isPushing?: boolean
  highlightTerms?: string[]
}) {
  const { mode } = useImageMode()
  const images = useMemo(
    () =>
      filterValidArticleImages(
        article.img_list,
        import.meta.env.VITE_API_BASE_URL
      ),
    [article.img_list]
  )
  const [activeImageIndex, setActiveImageIndex] = useState(0)
  const [prevArticleId, setPrevArticleId] = useState(article.id)
  // 切换文章时回到第一张图（render 期调整状态，避免 effect 级联渲染）
  if (article.id !== prevArticleId) {
    setPrevArticleId(article.id)
    setActiveImageIndex(0)
  }
  const titleSegments = splitHighlightSegments(article.title, highlightTerms)

  const currentImage = images[activeImageIndex]
  const allImagesFailed = images.length > 0 && activeImageIndex >= images.length

  const copyTextFallback = (text: string) => {
    const textarea = document.createElement('textarea')
    textarea.value = text

    // 防止页面跳动
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'

    document.body.appendChild(textarea)
    textarea.focus()
    textarea.select()

    const success = document.execCommand('copy')
    document.body.removeChild(textarea)

    return success
  }

  const handleCopyMagnet = async () => {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(article.magnet.join('\n'))
      } else {
        const ok = copyTextFallback(article.magnet.join('\n'))
        if (!ok) throw new Error('execCommand failed')
      }
      toast.success('磁力链接已复制')
    } catch (err) {
      toast.error(`复制失败:${err}`)
    }
  }

  const handleCopyEd2k = async () => {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(article.edk.join('\n'))
      } else {
        const ok = copyTextFallback(article.edk.join('\n'))
        if (!ok) throw new Error('execCommand failed')
      }
      toast.success('Ed2k已复制')
    } catch (err) {
      toast.error(`复制失败:${err}`)
    }
  }

  return (
    <Card className='group glass-card relative flex w-full max-w-full flex-col gap-2 overflow-hidden rounded-none border-0 py-0 shadow-none ring-0 transition-all duration-300 md:rounded-2xl'>
      {/* 图片预览 */}
      {images.length > 0 && mode !== 'hide' && (
        <div
          className='relative aspect-[16/9] w-full cursor-pointer overflow-hidden'
          onClick={onImgClick}
        >
          {!allImagesFailed && currentImage ? (
            <>
              <LazyImage
                referrerPolicy='no-referrer'
                src={currentImage}
                alt={article.title}
                className={`h-full w-full object-cover transition-all duration-500 group-hover:scale-110 ${
                  mode === 'blur' ? 'blur-md' : ''
                }`}
                onError={() => setActiveImageIndex((prev) => prev + 1)}
              />

              {images.length > 1 && (
                <div className='absolute right-2 bottom-2 flex items-center gap-1 rounded-full bg-black/70 px-2 py-1 text-xs text-white backdrop-blur-sm'>
                  <ImageIcon className='h-3 w-3' />
                  {images.length}
                </div>
              )}

              <div className='absolute inset-0 flex items-center justify-center bg-black/30 opacity-0 transition-opacity duration-300 group-hover:opacity-100'>
                <div className='rounded-full bg-white/20 p-3 backdrop-blur-sm'>
                  <ImageIcon className='h-6 w-6 text-white' />
                </div>
              </div>
            </>
          ) : (
            <div className='flex h-full w-full items-center justify-center bg-muted'>
              <ImageIcon className='h-12 w-12 text-muted-foreground/30' />
            </div>
          )}
        </div>
      )}

      {/* 内容区 */}
      <div className='relative min-w-0 flex-1 flex-col gap-3 px-4 py-2'>
        <div className='absolute top-2 right-2 z-10'>
          <DropdownMenu modal={false}>
            <DropdownMenuTrigger asChild>
              <Button
                size='icon'
                variant='ghost'
                className='h-8 w-8 rounded-full'
                onClick={(e) => e.stopPropagation()}
              >
                <MoreVertical className='h-4 w-4' />
              </Button>
            </DropdownMenuTrigger>

            <DropdownMenuContent
              align='end'
              className='w-40 bg-background/20 backdrop-blur-md'
            >
              {article.magnet?.length > 0 && (
                <DropdownMenuItem onClick={handleCopyMagnet}>
                  <Copy className='mr-2 h-4 w-4' />
                  复制磁力
                </DropdownMenuItem>
              )}
              {article.edk?.length > 0 && (
                <DropdownMenuItem onClick={handleCopyEd2k}>
                  <Copy className='mr-2 h-4 w-4' />
                  复制Ed2k
                </DropdownMenuItem>
              )}
              <DropdownMenuItem onClick={onDownload}>
                <Download className='mr-2 h-4 w-4' />
                推送下载
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
        <div className='flex flex-wrap items-center gap-2 pr-8 text-xs'>
          <Badge variant='default' className='shadow-sm'>
            {article.website}
          </Badge>
          <Badge variant='secondary' className='shadow-sm'>
            {article.section}
          </Badge>

          {article.category && (
            <Badge variant='outline' className='shadow-sm'>
              {article.category}
            </Badge>
          )}

          <span className='flex items-center gap-1 text-muted-foreground'>
            <CalendarIcon className='h-3 w-3' />
            {article.publish_date}
          </span>
        </div>
        <h6 className='mt-2 line-clamp-3 pr-2 text-sm leading-snug font-medium break-words transition-colors group-hover:text-primary first-line:indent-8'>
          {titleSegments.map((segment, index) =>
            segment.matched ? (
              <mark
                key={index}
                className='rounded bg-amber-200/80 px-0.5 text-foreground dark:bg-amber-500/35 dark:text-amber-100'
              >
                {segment.text}
              </mark>
            ) : (
              <span key={index}>{segment.text}</span>
            )
          )}
        </h6>
        <div className='mt-2 flex flex-wrap items-center gap-2 text-xs'>
          {article.size > 0 && (
            <span className='flex items-center gap-1 rounded-full bg-muted px-2.5 py-1 font-medium'>
              <Package className='h-3 w-3' />
              {article.size} MB
            </span>
          )}

          {article.in_stock && (
            <span className='flex items-center gap-1 rounded-full bg-green-100 px-2.5 py-1 font-medium text-green-700 dark:bg-green-900/30 dark:text-green-400'>
              <CheckCircle2 className='h-3 w-3' />
              已下载
            </span>
          )}

          {article.in_library && (
            <span className='flex items-center gap-1 rounded-full bg-sky-100 px-2.5 py-1 font-medium text-sky-700 dark:bg-sky-900/30 dark:text-sky-400'>
              <CheckCircle2 className='h-3 w-3' />
              已入库
            </span>
          )}
        </div>
        {quickPushMode && (
          <div className='mt-2 flex justify-end'>
            <Button
              size='sm'
              variant={article.in_stock ? 'secondary' : 'default'}
              className='h-7 gap-1 px-2.5 text-xs'
              disabled={isPushing}
              onClick={(e) => {
                e.stopPropagation()
                onDownload()
              }}
            >
              {isPushing ? (
                <>
                  <Loader2 className='h-3 w-3 animate-spin' />
                  推送中
                </>
              ) : (
                <>
                  <Download className='h-3 w-3' />
                  {article.in_stock ? '再次推送' : '推送'}
                </>
              )}
            </Button>
          </div>
        )}
      </div>
    </Card>
  )
}
