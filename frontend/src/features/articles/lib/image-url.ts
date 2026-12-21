const INVALID_TELEGRAM_PROXY_PREFIX = '/api/v1/img-proxy/telegram/'

/**
 * 解析单张文章图片地址：
 * - 过滤失效的 /api/v1/img-proxy/telegram/... 本地路径；
 * - 将 // 开头的无协议地址补全为 https://；
 * - 当地址以 /api/v1/ 开头且 apiBaseUrl 为绝对地址时，自动拼接对应 origin；
 * - 当 apiBaseUrl 为相对路径或空（同源部署）时，保持 /api/v1/... 原样。
 */
export function resolveArticleImageUrl(
  rawUrl: string | null | undefined,
  apiBaseUrl?: string | null
): string | null {
  const trimmed = (rawUrl ?? '').trim()
  if (!trimmed || trimmed.startsWith(INVALID_TELEGRAM_PROXY_PREFIX)) {
    return null
  }
  if (trimmed.startsWith('//')) {
    return `https:${trimmed}`
  }
  if (trimmed.startsWith('/api/v1/')) {
    const base = (apiBaseUrl ?? '').trim()
    if (/^https?:\/\//i.test(base)) {
      try {
        const origin = new URL(base).origin
        return `${origin}${trimmed}`
      } catch {
        return trimmed
      }
    }
    return trimmed
  }
  return trimmed
}

/**
 * 批量过滤并解析有效文章图片列表。
 */
export function filterValidArticleImages(
  urls: readonly (string | null | undefined)[] | null | undefined,
  apiBaseUrl?: string | null
): string[] {
  if (!Array.isArray(urls) || urls.length === 0) {
    return []
  }
  const result: string[] = []
  for (const raw of urls) {
    const resolved = resolveArticleImageUrl(raw, apiBaseUrl)
    if (resolved) {
      result.push(resolved)
    }
  }
  return result
}
