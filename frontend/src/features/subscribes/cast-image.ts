import { resolveArticleImageUrl } from '../articles/lib/image-url.ts'

const IMG_PROXY_PREFIX = '/api/v1/img-proxy/?url='

function buildProxyUrl(
  rawUrl: string,
  apiBaseUrl?: string | null
): string | null {
  if (!/^https?:\/\//i.test(rawUrl)) {
    return null
  }
  const proxiedPath = `${IMG_PROXY_PREFIX}${encodeURIComponent(rawUrl)}`
  return resolveArticleImageUrl(proxiedPath, apiBaseUrl)
}

/**
 * 生成演员头像候选地址列表（去重保序）：
 * 1. 先尝试规范化后的直连地址（photo 优先，avatar 兜底）；
 * 2. 若直连失败（防盗链 / 网络限制 / 跨域），再依次回退到后端 img-proxy 代理地址。
 */
export function buildCastImageCandidates(
  cast: { photo?: string | null; avatar?: string | null },
  apiBaseUrl?: string | null
): string[] {
  const directCandidates: string[] = []
  const proxyCandidates: string[] = []
  const seen = new Set<string>()

  const pushUnique = (list: string[], url: string | null) => {
    if (!url || seen.has(url)) return
    seen.add(url)
    list.push(url)
  }

  for (const raw of [cast.photo, cast.avatar]) {
    const resolved = resolveArticleImageUrl(raw, apiBaseUrl)
    if (!resolved) continue
    pushUnique(directCandidates, resolved)
    if (!resolved.includes(IMG_PROXY_PREFIX)) {
      pushUnique(proxyCandidates, buildProxyUrl(resolved, apiBaseUrl))
    }
  }

  return [...directCandidates, ...proxyCandidates]
}
