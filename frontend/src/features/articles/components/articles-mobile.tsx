import { useState, useEffect, useRef, useMemo, useCallback } from 'react'
import {
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query'
import { Loader2, ArrowUp, Link2 } from 'lucide-react'
import { toast } from 'sonner'
import {
  type Article,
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
import { ImagePreview } from '@/components/image-preview.tsx'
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

export function ArticlesMobile() {
  const queryClient = useQueryClient()
  const quickPushMode = useUIStore((s) => s.quickPushMode)
  const { keyword } = useSearch()
  const [open, setOpen] = useState(false)
  const [manualLinkOpen, setManualLinkOpen] = useState(false)
  const [articleIdList, setArticleIdList] = useState<number[]>([])
  const [pushingIds, setPushingIds] = useState<Set<number>>(() => new Set())
  const pushingLockRef = useRef<Set<number>>(new Set())
  const [previewImages, setPreviewImages] = useState<string[]>([])
  const [imgPreviewOpen, setImgPreviewOpen] = useState(false)
  const [alt, setAlt] = useState('')
  const [previewArticleIndex, setPreviewArticleIndex] = useState<number | null>(
    null
  )
  const [pendingPreviewNextFetch, setPendingPreviewNextFetch] = useState(false)
  const [showBackToTop, setShowBackToTop] = useState(false)
  const debouncedKeyword = useDebounce(keyword, 300)
  const highlightTerms = useMemo(
    () => parseSearchTerms(debouncedKeyword).include,
    [debouncedKeyword]
  )
  const [filter, setFilter] = useState({
    page: 1,
    page_size: 10,
    keyword: '',
    website: '',
    section: '',
    category: '',
    date_range: {
      from: '',
      to: '',
    },
  })

  const loadMoreRef = useRef<HTMLDivElement>(null)
  const scrollContainerRef = useRef<HTMLDivElement>(null)
  const cardRefs = useRef<(HTMLDivElement | null)[]>([])

  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading } =
    useInfiniteQuery({
      queryKey: ['articles-infinite', filter, debouncedKeyword],
      queryFn: async ({ pageParam = 1, signal }) => {
        const res = await getArticles(
          {
            ...filter,
            page: pageParam,
            keyword: debouncedKeyword,
          },
          signal
        )
        return res.data
      },
      getNextPageParam: (lastPage) => {
        return lastPage.hasMore ? lastPage.page + 1 : undefined
      },
      initialPageParam: 1,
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

  // 监听滚动显示/隐藏回到顶部按钮
  useEffect(() => {
    const scrollContainer = scrollContainerRef.current
    if (!scrollContainer) return

    const handleScroll = () => {
      setShowBackToTop(scrollContainer.scrollTop > 300)
    }

    scrollContainer.addEventListener('scroll', handleScroll)
    return () => scrollContainer.removeEventListener('scroll', handleScroll)
  }, [])

  useEffect(() => {
    if (!loadMoreRef.current) return
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting && hasNextPage && !isFetchingNextPage) {
          fetchNextPage()
        }
      },
      {
        root: null,
        rootMargin: '100px',
      }
    )
    observer.observe(loadMoreRef.current)
    return () => observer.disconnect()
  }, [hasNextPage, isFetchingNextPage, fetchNextPage])

  const scrollToTop = () => {
    scrollContainerRef.current?.scrollTo({
      top: 0,
      behavior: 'smooth',
    })
  }

  const articles = useMemo(
    () => data?.pages.flatMap((page) => page.items) || [],
    [data?.pages]
  )
  const total = data?.pages[0]?.total || 0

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
        void queryClient.invalidateQueries({ queryKey: ['articles-infinite'] })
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
    setPendingPreviewNextFetch(false)
  }

  const switchPreviewArticle = useCallback(
    (nextIndex: number) => {
      const article = articles[nextIndex]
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
      const card = cardRefs.current[nextIndex]
      if (card) {
        card.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
      }
    },
    [articles]
  )

  useEffect(() => {
    if (!pendingPreviewNextFetch || isFetchingNextPage) {
      return
    }

    if (previewArticleIndex === null) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setPendingPreviewNextFetch(false)
      return
    }

    if (previewArticleIndex < articles.length - 1) {
      switchPreviewArticle(previewArticleIndex + 1)
    }

    setPendingPreviewNextFetch(false)
  }, [
    articles,
    isFetchingNextPage,
    pendingPreviewNextFetch,
    previewArticleIndex,
    switchPreviewArticle,
  ])

  const goToPrevPreviewArticle = () => {
    if (previewArticleIndex === null || previewArticleIndex <= 0) {
      return
    }
    switchPreviewArticle(previewArticleIndex - 1)
  }

  const goToNextPreviewArticle = async () => {
    if (previewArticleIndex === null) {
      return
    }

    if (previewArticleIndex < articles.length - 1) {
      switchPreviewArticle(previewArticleIndex + 1)
      return
    }

    if (!hasNextPage || isFetchingNextPage || pendingPreviewNextFetch) {
      return
    }

    setPendingPreviewNextFetch(true)
    await fetchNextPage()
  }

  const hasPrevPreviewArticle =
    previewArticleIndex !== null && previewArticleIndex > 0
  const hasNextPreviewArticle =
    previewArticleIndex !== null &&
    (previewArticleIndex < articles.length - 1 ||
      hasNextPage ||
      pendingPreviewNextFetch)
  const isSwitchingPreviewArticle =
    isFetchingNextPage && pendingPreviewNextFetch

  return (
    <div className='-mx-4 flex flex-col overflow-hidden md:mx-0 md:w-full'>
      <div className='shrink-0'>
        <FilterBar
          value={filter}
          categories={categories || []}
          onChange={(v) => setFilter(v)}
          action={
            <Button
              variant='outline'
              size='icon'
              className='h-8 w-8 shrink-0 rounded-xl'
              title='手动输入链接'
              aria-label='手动输入链接'
              onClick={() => setManualLinkOpen(true)}
            >
              <Link2 className='h-4 w-4' />
            </Button>
          }
        />
      </div>
      <div
        ref={scrollContainerRef}
        className='scrollbar-hide flex-1 overflow-auto'
        data-main-scroll-container
      >
        <div className='grid gap-2'>
          {articles.map((article, index) => (
            <div
              key={article.id}
              ref={(el) => {
                cardRefs.current[index] = el
              }}
            >
              <ArticleCard
                article={article}
                quickPushMode={quickPushMode}
                isPushing={pushingIds.has(article.id)}
                highlightTerms={highlightTerms}
                onImgClick={() => openPreview(article, index)}
                onDownload={() => {
                  void handleDownloadAction(article)
                }}
              />
            </div>
          ))}
        </div>
        <ImagePreview
          images={previewImages}
          alt={alt}
          open={imgPreviewOpen}
          onClose={closePreview}
          onPrevArticle={goToPrevPreviewArticle}
          onNextArticle={goToNextPreviewArticle}
          hasPrevArticle={hasPrevPreviewArticle}
          hasNextArticle={hasNextPreviewArticle}
        ></ImagePreview>
        {isSwitchingPreviewArticle && (
          <div className='px-4 pb-2 text-center text-sm text-muted-foreground'>
            正在加载下一篇...
          </div>
        )}
        <DownloaderDialog
          articleIdList={articleIdList}
          open={open}
          onOpenChange={setOpen}
        ></DownloaderDialog>
        <ManualLinkDialog
          open={manualLinkOpen}
          onOpenChange={setManualLinkOpen}
        />

        <div ref={loadMoreRef} className='py-4 text-center'>
          {isFetchingNextPage && (
            <div className='flex items-center justify-center gap-2 text-muted-foreground'>
              <Loader2 className='h-5 w-5 animate-spin' />
              <span>加载中...</span>
            </div>
          )}
          {!hasNextPage && articles.length > 0 && (
            <div className='text-sm text-muted-foreground'>
              已加载全部 {total} 条数据
            </div>
          )}
        </div>

        {isLoading && (
          <div className='flex items-center justify-center py-8'>
            <Loader2 className='h-6 w-6 animate-spin text-muted-foreground' />
          </div>
        )}
      </div>

      {/* 回到顶部按钮 */}
      <button
        className={`fixed right-4 bottom-[calc(90px+env(safe-area-inset-bottom))] z-40 flex h-11 w-11 items-center justify-center rounded-full bg-linear-to-br from-primary/90 to-primary shadow-lg backdrop-blur-sm transition-all duration-300 hover:scale-110 hover:shadow-xl active:scale-95 ${
          showBackToTop
            ? 'translate-y-0 opacity-100'
            : 'pointer-events-none translate-y-16 opacity-0'
        }`}
        onClick={scrollToTop}
        aria-label='回到顶部'
      >
        <ArrowUp className='h-5 w-5 text-primary-foreground' />
      </button>
    </div>
  )
}
