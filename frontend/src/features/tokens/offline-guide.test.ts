import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, it } from 'node:test'

const source = readFileSync(
  new URL('./token-manager.tsx', import.meta.url),
  'utf8'
)

describe('offline submission guide', () => {
  it('uses the current origin and the shared clipboard helper', () => {
    assert.match(source, /window\.location\.origin\}\/api\/v1\/offline\/import/)
    assert.match(source, /handleCopyToken\(offlineUrl,/)
    assert.match(source, /handleCopyToken\(curlExample,/)
    assert.match(source, /copyTextFallback\(text\)/)
    assert.match(source, /navigator\.clipboard\.writeText\(text\)/)
  })

  it('includes a collapsed-by-default guide and the Shortcuts request contract', () => {
    assert.match(source, /<details\s+className=/)
    assert.doesNotMatch(source, /<details[^>]*\bopen\b/)
    assert.match(source, /Authorization: Bearer <TOKEN>/)
    assert.match(source, /JSON\.stringify\(\{\s*text:/)
    assert.match(source, /获取剪贴板/)
    assert.match(source, /获取 URL 内容/)
    assert.match(source, /<code>message<\/code>/)
  })

  it('keeps token management actions and opaque themed popovers', () => {
    assert.match(source, /addToken\(/)
    assert.match(source, /deleteToken\(id\)/)
    assert.match(source, /handleCopyToken\(token\.token_value\)/)
    assert.doesNotMatch(source, /bg-background\/20|backdrop-blur-lg/)
    assert.match(source, /bg-popover/)
  })
})
