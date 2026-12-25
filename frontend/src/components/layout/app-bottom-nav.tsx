import { useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from '@tanstack/react-router'
import { MoreHorizontal, X } from 'lucide-react'
import { useUIStore } from '@/stores/ui-store.ts'
import { useBottomNavData } from '@/components/layout/data/bottom-nav-data.ts'

export default function AppBottomNav() {
  const [showMore, setShowMore] = useState(false)
  const [isVisible, setIsVisible] = useState(true)
  const navigate = useNavigate()
  const location = useLocation()
  const lastScrollY = useRef(0)
  const hideBottomNav = useUIStore((s) => s.hideBottomNav)
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const { mainNavItems, moreMenuItems } = useBottomNavData()

  useEffect(() => {
    lastScrollY.current = 0
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setIsVisible(true)

    let cleanupScroll: (() => void) | undefined
    const timer = setTimeout(() => {
      const scrollContainer = document.querySelector(
        '[data-main-scroll-container]'
      ) as HTMLDivElement | null

      const handleScroll = () => {
        const currentScrollY = Math.max(
          0,
          scrollContainer ? scrollContainer.scrollTop : window.scrollY
        )
        const delta = currentScrollY - lastScrollY.current

        if (currentScrollY <= 10) {
          setIsVisible(true)
        } else if (delta > 6) {
          setIsVisible(false)
          setShowMore(false)
        } else if (delta < -6) {
          setIsVisible(true)
        }

        lastScrollY.current = currentScrollY
      }

      if (scrollContainer) {
        scrollContainer.addEventListener('scroll', handleScroll, {
          passive: true,
        })
      }
      window.addEventListener('scroll', handleScroll, { passive: true })

      cleanupScroll = () => {
        scrollContainer?.removeEventListener('scroll', handleScroll)
        window.removeEventListener('scroll', handleScroll)
      }
    }, 100)

    return () => {
      clearTimeout(timer)
      cleanupScroll?.()
    }
  }, [location.pathname])

  const handleNavClick = (url: string) => {
    setShowMore(false)
    navigate({ to: url })
  }

  const handleMoreItemClick = (url: string) => {
    navigate({ to: url })
    setShowMore(false)
  }

  const isActive = (url: string) =>
    url === '/'
      ? location.pathname === '/'
      : location.pathname === url ||
        location.pathname.startsWith(url + '/') ||
        (url === '/rank/cast' && location.pathname === '/rank/movie')

  const morePanelBottom = 'calc(env(safe-area-inset-bottom, 0px) + 6rem)'

  return (
    <>
      {showMore && (
        <div
          className='fixed inset-0 z-40 animate-in bg-background/25 backdrop-blur-xl duration-200 fade-in'
          onClick={() => setShowMore(false)}
        >
          <div
            className='absolute right-4 left-4 mx-auto flex max-h-[calc(100dvh-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px)-8rem)] max-w-md animate-in flex-col overflow-hidden rounded-3xl border border-[var(--nav-active-border)]/60 bg-background/55 shadow-[0_24px_80px_rgba(12,18,16,0.28)] backdrop-blur-2xl duration-300 slide-in-from-bottom-4'
            style={{ bottom: morePanelBottom }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className='flex items-center justify-between border-b border-[var(--nav-active-border)]/40 px-6 py-3'>
              <h3 className='text-lg font-semibold text-foreground'>
                {routeNamingMode === 'simple' ? '更多功能' : '洞府诸阁'}
              </h3>
              <button
                onClick={() => setShowMore(false)}
                className='rounded-xl border border-border/60 bg-background/50 p-1.5 text-muted-foreground transition-colors hover:border-[var(--nav-active-border)] hover:text-foreground'
              >
                <X className='h-4 w-4' />
              </button>
            </div>

            <div className='min-h-0 flex-1 overflow-y-auto px-4 py-3'>
              {moreMenuItems.map((group, groupIndex) => (
                <div key={groupIndex} className='mb-4 last:mb-0'>
                  <div className='mb-2 px-3 text-xs font-medium tracking-[0.18em] text-muted-foreground/90'>
                    {group.title}
                  </div>
                  <div className='space-y-1'>
                    {group.items.map((item) => {
                      const Icon = item.icon
                      const active = isActive(item.url)

                      return (
                        <button
                          key={item.id}
                          onClick={() => handleMoreItemClick(item.url)}
                          className={`flex w-full items-center gap-3 rounded-2xl border px-4 py-3 transition-all ${
                            active
                              ? 'border-[var(--nav-active-border)] bg-[var(--nav-active-pill-bg)] text-[var(--nav-active-fg)] shadow-[0_8px_28px_var(--nav-active-shadow)]'
                              : 'border-border/50 bg-background/40 text-foreground/85 hover:border-[var(--nav-icon-border)] hover:bg-[var(--nav-icon-bg)]'
                          }`}
                        >
                          <span
                            className={`flex size-9 items-center justify-center rounded-xl border ${
                              active
                                ? 'border-[var(--nav-active-border)] bg-[var(--nav-active-bg)] text-[var(--nav-active-fg)]'
                                : 'border-[var(--nav-icon-border)] bg-[var(--nav-icon-bg)] text-[var(--nav-icon-fg)]'
                            }`}
                          >
                            <Icon className='h-4.5 w-4.5' />
                          </span>
                          <span className='font-medium'>{item.label}</span>
                        </button>
                      )
                    })}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
      <nav
        className={`pointer-events-none fixed right-0 bottom-0 left-0 z-50 transition-all duration-300 ease-in-out ${
          isVisible && !hideBottomNav
            ? 'translate-y-0 opacity-100'
            : 'translate-y-[120%] opacity-0'
        }`}
      >
        <div
          className='pointer-events-none flex items-end justify-center px-4 pt-2'
          style={{
            paddingBottom: 'calc(env(safe-area-inset-bottom, 0px) + 0.5rem)',
          }}
        >
          <div className='pointer-events-auto relative w-full max-w-md overflow-hidden rounded-4xl border border-[var(--nav-active-border)]/60 bg-background/45 shadow-[0_20px_60px_rgba(10,20,18,0.22)] backdrop-blur-2xl'>
            <div className='flex items-center justify-around px-2 py-1'>
              {mainNavItems.map((item) => {
                const Icon = item.icon
                const active = isActive(item.url)

                return (
                  <button
                    key={item.id}
                    onClick={() => handleNavClick(item.url)}
                    className={`relative flex min-w-16.25 flex-col items-center justify-center rounded-[1.4rem] px-3 py-1.5 transition-all duration-200 ease-out active:scale-95 ${
                      active && !showMore
                        ? 'bg-[var(--nav-active-pill-bg)] shadow-[inset_0_0_0_1px_var(--nav-active-border)]'
                        : 'hover:bg-[var(--nav-icon-bg)]'
                    }`}
                  >
                    <span
                      className={`mb-1 flex size-9 items-center justify-center rounded-2xl border transition-all ${
                        active && !showMore
                          ? 'border-[var(--nav-active-border)] bg-[var(--nav-active-bg)] text-[var(--nav-active-fg)] shadow-[0_0_22px_var(--nav-active-shadow)]'
                          : 'border-[var(--nav-icon-border)] bg-[var(--nav-icon-bg)] text-[var(--nav-icon-fg)]'
                      }`}
                    >
                      <Icon
                        className='h-4.5 w-4.5'
                        strokeWidth={active ? 2.35 : 2}
                      />
                    </span>

                    <span
                      className={`text-[11px] font-medium transition-colors ${
                        active && !showMore
                          ? 'text-[var(--nav-active-fg)]'
                          : 'text-foreground/78'
                      }`}
                    >
                      {item.label}
                    </span>
                  </button>
                )
              })}

              <button
                onClick={() => setShowMore(!showMore)}
                className={`relative flex min-w-16.25 flex-col items-center justify-center rounded-[1.4rem] px-3 py-1.5 transition-all duration-200 ease-out active:scale-95 ${
                  showMore
                    ? 'bg-[var(--nav-active-pill-bg)] shadow-[inset_0_0_0_1px_var(--nav-active-border)]'
                    : 'hover:bg-[var(--nav-icon-bg)]'
                }`}
              >
                <span
                  className={`mb-1 flex size-9 items-center justify-center rounded-2xl border transition-all ${
                    showMore
                      ? 'border-[var(--nav-active-border)] bg-[var(--nav-active-bg)] text-[var(--nav-active-fg)] shadow-[0_0_22px_var(--nav-active-shadow)]'
                      : 'border-[var(--nav-icon-border)] bg-[var(--nav-icon-bg)] text-[var(--nav-icon-fg)]'
                  }`}
                >
                  <MoreHorizontal
                    className='h-4.5 w-4.5'
                    strokeWidth={showMore ? 2.35 : 2}
                  />
                </span>

                <span
                  className={`text-[11px] font-medium transition-colors ${
                    showMore
                      ? 'text-[var(--nav-active-fg)]'
                      : 'text-foreground/78'
                  }`}
                >
                  更多
                </span>
              </button>
            </div>
          </div>
        </div>
      </nav>
    </>
  )
}
