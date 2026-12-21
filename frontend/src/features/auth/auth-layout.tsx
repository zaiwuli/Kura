type AuthLayoutProps = {
  children: React.ReactNode
}

const brandLogo = `${import.meta.env.BASE_URL}kura_icon_180.png?v=20261221-badge`

export function AuthLayout({ children }: AuthLayoutProps) {
  return (
    <div className='container grid min-h-svh max-none items-center justify-center bg-[radial-gradient(circle_at_top,color-mix(in_srgb,var(--accent-primary)_18%,transparent)_0%,transparent_42%),linear-gradient(180deg,var(--bg-base)_0%,color-mix(in_srgb,var(--bg-base)_88%,var(--bg-surface)_12%)_100%)] px-4'>
      <div className='mx-auto flex w-full max-w-130 flex-col justify-center space-y-4 py-8 md:p-8'>
        <div className='rounded-[28px] border border-border bg-card/90 p-6 text-center shadow-[0_28px_80px_rgba(0,0,0,0.18)] backdrop-blur'>
          <div className='mx-auto flex size-20 items-center justify-center'>
            <img
              src={brandLogo}
              alt='归藏'
              data-image-mode-exempt='true'
              className='size-20 object-contain drop-shadow-[0_12px_24px_rgba(0,0,0,0.28)]'
            />
          </div>
          <p className='mt-4 text-xs font-medium tracking-[0.45em] text-primary uppercase'>
            KURA · 归藏
          </p>
          <h1 className='mt-2 text-3xl font-semibold tracking-[0.2em] text-foreground'>
            归藏 · 启卷
          </h1>
          <p className='mt-2 text-sm leading-6 text-muted-foreground'>
            山海归卷，万象藏珍。入阁即可检阅藏卷、调度任务与巡览万象。
          </p>
        </div>
        {children}
      </div>
    </div>
  )
}
