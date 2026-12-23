import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link2 } from 'lucide-react'
import { toast } from 'sonner'
import {
  type Article,
  type ArticleListResult,
  batchDownloadArticle,
  batchManulDownloadArticle,
  flattenSectionsByWebsite,
  getArticles,
  getCategories,
} from '@/api/article.ts'
import { useUIStore } from '@/stores/ui-store'
import { getCookie } from '@/lib/cookies.ts'
import { useSearch } from '@/context/search-provider.tsx'
import { useDebounce } from '@/hooks/use-debounce.tsx'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/empty.tsx'
import { ImagePreview } from '@/components/image-preview.tsx'
import { Loading } from '@/components/loading.tsx'
import { CommonPagination } from '@/components/pagination.tsx'
import { ArticleCard } from '@/features/articles/components/article-card.tsx'
import { DownloaderDialog } from '@/features/articles/components/downloader-dialog.tsx'
import { FilterBar } from '@/features/articles/components/filter-bar.tsx'
import { ManualLinkDialog } from '@/features/articles/components/manual-link-dialog.tsx'
import { filterValidArticleImages } from '@/features/articles/lib/image-url.ts'
import {
  DOWNLOAD_PREF_KEY,
  evaluateQuickPushFallback,
  readLastDownloadPref,
  releasePushLock,
  tryAcquirePushLock,
} from '@/features/articles/lib/quick-push.ts'
import { parseSearchTerms } from '@/features/articles/lib/search-utils.ts'

export function ArticlesDesktop() {
  const queryClient = useQueryClient()
  const quickPushMode = useUIStore((s) => s.quickPushMode)
  const { keyword } = useSearch()
  const debouncedKeyword = useDebounce(keyword, 300)
  const highlightTerms = useMemo(
    () => parseSearchTerms(debouncedKeyword).include,
    [debouncedKeyword]
  )
  const [open, setOpen] = useState(false)
  const [manualLinkOpen, setManualLinkOpen] = useState(false)
  const [articleIdList, setArticleIdList] = useState<number[]>([])
  const [pushingIds, setPushingIds] = useState<Set<number>>(() => new Set())
  const pushingLockRef = useRef<Set<number>>(new Set())
  const [filter, setFilter] = useState({
    page: 1,
    page_size: 36,
    keyword: '',
    website: '',
    section: '',
    category: '',
    date_range: {
      from: '',
      to: '',
    },
  })
  const [previewImages, setPreviewImages] = useState<string[]>([])
  const [imgPreviewOpen, setImgPreviewOpen] = useState(false)
  const [alt, setAlt] = useState('')
  const [previewArticleIndex, setPreviewArticleIndex] = useState<number | null>(
    null
  )
  const [pendingPreviewPageSwitch, setPendingPreviewPageSwitch] = useState<{
    direction: 'prev' | 'next'
    targetPage: number
  } | null>(null)

  const { data, isLoading } = useQuery({
    queryKey: ['articles', filter, debouncedKeyword],
    queryFn: async ({ signal }) => {
      const res = await getArticles(
        { ...filter, keyword: debouncedKeyword },
        signal
      )
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setFilter((prev) => ({ ...prev, page: 1 }))
  }, [debouncedKeyword])

  const { data: categoryTree } = useQuery({
    queryKey: ['category'],
    queryFn: async () => {
      const res = await getCategories()
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  const categories = useMemo(
    () => flattenSectionsByWebsite(categoryTree ?? []),
    [categoryTree]
  )
  const previewArticles = useMemo(() => data?.items ?? [], [data?.items])

  const openPreview = (article: Article, index: number) => {
    setPreviewImages(
      filterValidArticleImages(
        article.img_list,
        import.meta.env.VITE_API_BASE_URL
      )
    )
    setAlt(article.title)
    setPreviewArticleIndex(index)
    setImgPreviewOpen(true)
  }

  const closePreview = () => {
    setImgPreviewOpen(false)
    setAlt('')
    setPreviewImages([])
    setPreviewArticleIndex(null)
    setPendingPreviewPageSwitch(null)
  }

  const switchPreviewArticle = useCallback(
    (nextIndex: number) => {
      const article = previewArticles[nextIndex]
      if (!article) {
        return
      }
      setPreviewImages(
        filterValidArticleImages(
          article.img_list,
          import.meta.env.VITE_API_BASE_URL
        )
      )
      setAlt(article.title)
      setPreviewArticleIndex(nextIndex)
    },
    [previewArticles]
  )

  useEffect(() => {
    if (!pendingPreviewPageSwitch || isLoading) {
      return
    }

    if (filter.page !== pendingPreviewPageSwitch.targetPage) {
      return
    }

    if (previewArticles.length === 0) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setPendingPreviewPageSwitch(null)
      return
    }

    const nextIndex =
      pendingPreviewPageSwitch.direction === 'next'
        ? 0
        : previewArticles.length - 1
    switchPreviewArticle(nextIndex)
    setPendingPreviewPageSwitch(null)
  }, [
    filter.page,
    isLoading,
    pendingPreviewPageSwitch,
    previewArticles,
    switchPreviewArticle,
  ])

  const openDownloadDialog = (articleId: number) => {
    setArticleIdList([articleId])
    setOpen(true)
  }

  const handleDownloadAction = async (article: Article) => {
    if (!quickPushMode) {
      openDownloadDialog(article.id)
      return
    }

    const pref = readLastDownloadPref(getCookie(DOWNLOAD_PREF_KEY))
    const decision = evaluateQuickPushFallback(article, pref)
    if (decision.fallback || !pref) {
      if (decision.reason) {
        toast.info(decision.reason)
      }
      openDownloadDialog(article.id)
      return
    }

    if (!tryAcquirePushLock(pushingLockRef.current, article.id)) {
      return
    }
    setPushingIds(new Set(pushingLockRef.current))
    try {
      const res =
        pref.downloader === 'auto'
          ? await batchDownloadArticle(String(article.id))
          : await batchManulDownloadArticle(
              String(article.id),
              pref.downloader,
              pref.savePath
            )
      if (res.code === 0) {
        toast.success(res.message || '已提交下载推送')
        queryClient.setQueriesData(
          { queryKey: ['articles'], exact: false },
          (oldData: ArticleListResult | undefined) => {
            if (!oldData) return oldData
            return {
              ...oldData,
              items: oldData.items.map((item) =>
                item.id === article.id ? { ...item, in_stock: true } : item
              ),
            }
          }
        )
      } else {
        toast.warning(res.message || '推送需要进一步确认，已打开弹窗')
        openDownloadDialog(article.id)
      }
    } catch (err) {
      toast.error(`快速推送失败，请确认下载配置：${String(err)}`)
      openDownloadDialog(article.id)
    } finally {
      releasePushLock(pushingLockRef.current, article.id)
      setPushingIds(new Set(pushingLockRef.current))
    }
  }

  const canSwitchToPrevPage = filter.page > 1
  const canSwitchToNextPage =
    data !== undefined && filter.page * filter.page_size < data.total

  const goToPrevPreviewArticle = () => {
    if (previewArticleIndex === null) {
      return
    }

    if (previewArticleIndex > 0) {
      switchPreviewArticle(previewArticleIndex - 1)
      return
    }

    if (!canSwitchToPrevPage) {
      return
    }

    const targetPage = filter.page - 1
    setPendingPreviewPageSwitch({ direction: 'prev', targetPage })
    setFilter((prev) => ({ ...prev, page: targetPage }))
  }

  const goToNextPreviewArticle = () => {
    if (previewArticleIndex === null) {
      return
    }

    if (previewArticleIndex < previewArticles.length - 1) {
      switchPreviewArticle(previewArticleIndex + 1)
      return
    }

    if (!canSwitchToNextPage) {
      return
    }

    const targetPage = filter.page + 1
    setPendingPreviewPageSwitch({ direction: 'next', targetPage })
    setFilter((prev) => ({ ...prev, page: targetPage }))
  }

  return (
    <div className='flex h-full flex-col space-y-2 overflow-hidden'>
      {/* 筛选栏 */}
      <div className='shrink-0'>
        <FilterBar
          value={filter}
          categories={categories || []}
          onChange={(v) => setFilter(v)}
          action={
            <Button
              variant='outline'
              size='sm'
              className='h-8 shrink-0 rounded-xl px-2.5 text-xs'
              title='手动输入链接'
              aria-label='手动输入链接'
              onClick={() => setManualLinkOpen(true)}
            >
              <Link2 className='h-3.5 w-3.5' />
              <span>手动链接</span>
            </Button>
          }
        />
      </div>

      <div className='flex-1 overflow-auto'>
        {isLoading && <Loading />}
        {data?.items.length === 0 && <EmptyState />}
        <div className='grid grid-cols-1 gap-4 lg:grid-cols-2 xl:grid-cols-4 2xl:grid-cols-6'>
          {data?.items.map((article, index) => (
            <ArticleCard
              key={article.id}
              article={article}
              quickPushMode={quickPushMode}
              isPushing={pushingIds.has(article.id)}
              highlightTerms={highlightTerms}
              onImgClick={() => openPreview(article, index)}
              onDownload={() => {
                void handleDownloadAction(article)
              }}
            />
          ))}
        </div>
      </div>
      <ImagePreview
        images={previewImages}
        alt={alt}
        open={imgPreviewOpen}
        onClose={closePreview}
        onPrevArticle={goToPrevPreviewArticle}
        onNextArticle={goToNextPreviewArticle}
        hasPrevArticle={
          previewArticleIndex !== null &&
          (previewArticleIndex > 0 || canSwitchToPrevPage)
        }
        hasNextArticle={
          previewArticleIndex !== null &&
          (previewArticleIndex < previewArticles.length - 1 ||
            canSwitchToNextPage)
        }
      ></ImagePreview>
      <DownloaderDialog
        articleIdList={articleIdList}
        open={open}
        onOpenChange={setOpen}
      ></DownloaderDialog>
      <ManualLinkDialog
        open={manualLinkOpen}
        onOpenChange={setManualLinkOpen}
      />

      <div className='shrink-0'>
        <CommonPagination
          page={filter.page}
          total={data?.total || 0}
          pageSize={filter.page_size}
          onChange={(v) => setFilter((prev) => ({ ...prev, page: v }))}
        />
      </div>
    </div>
  )
}
