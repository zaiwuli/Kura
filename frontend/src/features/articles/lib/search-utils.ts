/**
 * 藏经阁搜索词组解析与轻量关键词高亮切分工具。
 * 与后端 article_search.py 语法保持一致：
 * - 空白符分隔的多词组 AND 匹配
 * - 引号短语（如 "东京 热"）
 * - 排除词（如 -无码 / -"东京 热"）
 */

export interface ParsedSearchTerms {
  include: string[]
  exclude: string[]
}

export interface HighlightSegment {
  text: string
  matched: boolean
}

const MAX_SEARCH_TERMS = 20
const TOKEN_PATTERN = /(-?)"([^"]*)"|(-?)'([^']*)'|(\S+)/g

export function parseSearchTerms(
  keyword: string | null | undefined
): ParsedSearchTerms {
  const raw = String(keyword ?? '').trim()
  if (!raw) {
    return { include: [], exclude: [] }
  }

  const include: string[] = []
  const exclude: string[] = []
  const seenInc = new Set<string>()
  const seenExc = new Set<string>()

  TOKEN_PATTERN.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = TOKEN_PATTERN.exec(raw)) !== null) {
    const [, dqNeg, dqVal, sqNeg, sqVal, bare] = match
    let isExclude = false
    let term = ''

    if (dqVal !== undefined) {
      isExclude = Boolean(dqNeg)
      term = dqVal.trim()
    } else if (sqVal !== undefined) {
      isExclude = Boolean(sqNeg)
      term = sqVal.trim()
    } else {
      const bareText = (bare ?? '').trim()
      if (bareText.startsWith('-') && bareText.length > 1) {
        isExclude = true
        term = bareText.slice(1).trim()
      } else if (bareText === '-') {
        continue
      } else {
        isExclude = false
        term = bareText
      }
    }

    if (!term) continue

    const key = term.toLocaleLowerCase()
    if (isExclude) {
      if (!seenExc.has(key)) {
        seenExc.add(key)
        exclude.push(term)
      }
    } else {
      if (!seenInc.has(key)) {
        seenInc.add(key)
        include.push(term)
      }
    }

    if (include.length + exclude.length >= MAX_SEARCH_TERMS) {
      break
    }
  }

  return { include, exclude }
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

export function splitHighlightSegments(
  text: string,
  terms: string[]
): HighlightSegment[] {
  if (!text) return []
  const validTerms = terms
    .map((t) => t.trim())
    .filter(Boolean)
    .sort((a, b) => b.length - a.length)
  if (validTerms.length === 0) {
    return [{ text, matched: false }]
  }

  const pattern = new RegExp(
    `(${validTerms.map(escapeRegExp).join('|')})`,
    'gi'
  )
  const parts = text.split(pattern)
  const segments: HighlightSegment[] = []
  for (let i = 0; i < parts.length; i++) {
    const part = parts[i]
    if (!part) continue
    segments.push({ text: part, matched: i % 2 === 1 })
  }
  return segments
}
