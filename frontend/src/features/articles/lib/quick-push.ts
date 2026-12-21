/**
 * 藏经阁快速模式一键推送辅助逻辑（纯函数，无 React 依赖）。
 */

export const DOWNLOAD_PREF_KEY = 'download:last-selection'

export interface DownloadPref {
  downloader: string
  savePath: string
}

export interface QuickPushArticleLike {
  id: number
  magnet?: string[] | null
  edk?: string[] | null
}

export interface FallbackDecision {
  fallback: boolean
  reason?: string
}

export function readLastDownloadPref(
  raw: string | undefined | null
): DownloadPref | null {
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as Partial<DownloadPref>
    const downloader =
      typeof parsed.downloader === 'string' ? parsed.downloader.trim() : ''
    const savePath =
      typeof parsed.savePath === 'string' ? parsed.savePath.trim() : ''
    if (!downloader) return null
    if (downloader !== 'auto' && !savePath) return null
    return { downloader, savePath: downloader === 'auto' ? 'auto' : savePath }
  } catch {
    return null
  }
}

export function evaluateQuickPushFallback(
  article: QuickPushArticleLike,
  pref: DownloadPref | null
): FallbackDecision {
  const hasMagnet =
    Array.isArray(article.magnet) && article.magnet.some(Boolean)
  const hasEdk = Array.isArray(article.edk) && article.edk.some(Boolean)
  if (!hasMagnet && !hasEdk) {
    return {
      fallback: true,
      reason: '当前条目暂无可用磁力或 Ed2k 链接，请在弹窗中确认',
    }
  }

  if (!pref || !pref.downloader) {
    return { fallback: true, reason: '尚未配置默认下载器，请选择后推送' }
  }

  if (pref.downloader !== 'auto' && !pref.savePath) {
    return { fallback: true, reason: '尚未选择下载目录，请在弹窗中确认' }
  }

  return { fallback: false }
}

/**
 * 按条目防连击锁：同一 articleId 推送期间不允许重复触发。
 */
export function tryAcquirePushLock(
  activeIds: Set<number>,
  articleId: number
): boolean {
  if (activeIds.has(articleId)) {
    return false
  }
  activeIds.add(articleId)
  return true
}

export function releasePushLock(
  activeIds: Set<number>,
  articleId: number
): void {
  activeIds.delete(articleId)
}
