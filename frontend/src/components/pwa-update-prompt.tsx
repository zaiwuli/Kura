import { useEffect } from 'react'
import { toast } from 'sonner'

type ServiceWorkerWithWaiting = ServiceWorkerRegistration & {
  waiting?: ServiceWorker | null
}

function isStandalonePwa() {
  if (typeof window === 'undefined') {
    return false
  }

  const isStandaloneDisplayMode = window.matchMedia(
    '(display-mode: standalone)'
  ).matches
  const isIosStandalone =
    'standalone' in window.navigator &&
    Boolean(
      (window.navigator as Navigator & { standalone?: boolean }).standalone
    )

  return isStandaloneDisplayMode || isIosStandalone
}

function promptRefresh(registration: ServiceWorkerWithWaiting) {
  if (!registration.waiting || !isStandalonePwa()) {
    return
  }

  const toastId = 'pwa-update-available'

  toast.info('发现新版本，可立即刷新', {
    id: toastId,
    duration: Infinity,
    dismissible: false,
    description: '刷新后将在当前 PWA 窗口内完成更新，不会关闭窗口。',
    action: {
      label: '立即刷新',
      onClick: () => {
        registration.waiting?.postMessage({ type: 'SKIP_WAITING' })
        toast.dismiss(toastId)
      },
    },
    cancel: {
      label: '稍后',
      onClick: () => {
        toast.dismiss(toastId)
      },
    },
  })
}

export function PwaUpdatePrompt() {
  useEffect(() => {
    if (typeof window === 'undefined' || !('serviceWorker' in navigator)) {
      return
    }

    let isMounted = true
    const bound = new WeakSet<ServiceWorkerRegistration>()
    const cleanups: Array<() => void> = []
    const hadController = Boolean(navigator.serviceWorker.controller)

    const handleControllerChange = () => {
      window.location.reload()
    }

    const bindRegistration = (
      registration: ServiceWorkerRegistration | null | undefined
    ) => {
      if (!registration || !isMounted) {
        return
      }
      if (bound.has(registration)) return
      bound.add(registration)

      const typedRegistration = registration as ServiceWorkerWithWaiting

      if (hadController && typedRegistration.waiting) {
        promptRefresh(typedRegistration)
      }

      const onUpdateFound = () => {
        const installingWorker = typedRegistration.installing
        if (!installingWorker) {
          return
        }

        installingWorker.addEventListener('statechange', () => {
          if (
            installingWorker.state === 'installed' &&
            hadController &&
            navigator.serviceWorker.controller
          ) {
            promptRefresh(typedRegistration)
          }
        })
      }
      typedRegistration.addEventListener('updatefound', onUpdateFound)
      cleanups.push(() =>
        typedRegistration.removeEventListener('updatefound', onUpdateFound)
      )
    }

    navigator.serviceWorker.addEventListener(
      'controllerchange',
      handleControllerChange
    )

    navigator.serviceWorker.ready.then(bindRegistration)
    navigator.serviceWorker.getRegistration().then(bindRegistration)

    return () => {
      isMounted = false
      cleanups.forEach((cleanup) => cleanup())
      navigator.serviceWorker.removeEventListener(
        'controllerchange',
        handleControllerChange
      )
    }
  }, [])

  return null
}
