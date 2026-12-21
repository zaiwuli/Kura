import { type ImgHTMLAttributes, useEffect, useRef, useState } from 'react'

type LazyImageProps = ImgHTMLAttributes<HTMLImageElement> & {
  rootMargin?: string
}

export function LazyImage({
  src,
  loading = 'lazy',
  decoding = 'async',
  rootMargin = '200px',
  ...props
}: LazyImageProps) {
  const imgRef = useRef<HTMLImageElement | null>(null)
  const [shouldLoad, setShouldLoad] = useState(loading === 'eager')
  const [prevSrc, setPrevSrc] = useState(src)
  // src 变化时重置懒加载状态（render 期调整，避免 effect 级联渲染）
  if (src !== prevSrc) {
    setPrevSrc(src)
    setShouldLoad(loading === 'eager')
  }

  useEffect(() => {
    if (!src || loading === 'eager') return

    const node = imgRef.current
    if (!node) return

    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting) return
        setShouldLoad(true)
        observer.disconnect()
      },
      { rootMargin }
    )

    observer.observe(node)
    return () => observer.disconnect()
  }, [loading, rootMargin, src])

  return (
    <img
      ref={imgRef}
      src={shouldLoad ? src : undefined}
      loading={loading}
      decoding={decoding}
      {...props}
    />
  )
}
