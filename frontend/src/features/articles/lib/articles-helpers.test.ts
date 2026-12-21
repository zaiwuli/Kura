import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import {
  filterValidArticleImages,
  resolveArticleImageUrl,
} from './image-url.ts'
import {
  evaluateQuickPushFallback,
  readLastDownloadPref,
  releasePushLock,
  tryAcquirePushLock,
} from './quick-push.ts'
import { parseSearchTerms, splitHighlightSegments } from './search-utils.ts'

describe('parseSearchTerms', () => {
  it('支持多词组 AND、引号短语、排除词与空词去重', () => {
    const res = parseSearchTerms('  东京  "东京 热"  -无码  -  东京  ')
    assert.deepEqual(res.include, ['东京', '东京 热'])
    assert.deepEqual(res.exclude, ['无码'])
  })

  it('空查询与孤立负号返回空数组', () => {
    assert.deepEqual(parseSearchTerms('   '), { include: [], exclude: [] })
    assert.deepEqual(parseSearchTerms('-'), { include: [], exclude: [] })
  })
})

describe('splitHighlightSegments', () => {
  it('按命中词切分文本（大小写不敏感）', () => {
    const segs = splitHighlightSegments('SSIS-001 东京 热 经典', [
      'ssis-001',
      '东京',
    ])
    assert.deepEqual(
      segs.filter((s) => s.matched).map((s) => s.text),
      ['SSIS-001', '东京']
    )
  })

  it('无关键词时返回原文单段', () => {
    assert.deepEqual(splitHighlightSegments('普通标题', []), [
      { text: '普通标题', matched: false },
    ])
  })
})

describe('quick-push', () => {
  it('读取上次下载偏好并校验完整性', () => {
    assert.deepEqual(
      readLastDownloadPref('{"downloader":"auto","savePath":"auto"}'),
      {
        downloader: 'auto',
        savePath: 'auto',
      }
    )
    assert.equal(
      readLastDownloadPref('{"downloader":"qb","savePath":""}'),
      null
    )
    assert.equal(readLastDownloadPref('invalid-json'), null)
  })

  it('缺少链接或缺少下载偏好时自动降级到弹窗', () => {
    assert.equal(
      evaluateQuickPushFallback(
        { id: 1, magnet: [], edk: [] },
        { downloader: 'auto', savePath: 'auto' }
      ).fallback,
      true
    )
    assert.equal(
      evaluateQuickPushFallback(
        { id: 1, magnet: ['magnet:?xt=urn:btih:abc'] },
        null
      ).fallback,
      true
    )
    assert.equal(
      evaluateQuickPushFallback(
        { id: 1, magnet: ['magnet:?xt=urn:btih:abc'] },
        { downloader: 'auto', savePath: 'auto' }
      ).fallback,
      false
    )
  })

  it('按条目防连击锁', () => {
    const active = new Set<number>()
    assert.equal(tryAcquirePushLock(active, 42), true)
    assert.equal(tryAcquirePushLock(active, 42), false)
    assert.equal(tryAcquirePushLock(active, 99), true)
    releasePushLock(active, 42)
    assert.equal(tryAcquirePushLock(active, 42), true)
  })
})

describe('image-url', () => {
  it('过滤 telegram 本地代理路径并补全无协议地址', () => {
    assert.equal(
      resolveArticleImageUrl(
        '/api/v1/img-proxy/telegram/abc.jpg',
        'http://127.0.0.1:8001/api/v1'
      ),
      null
    )
    assert.equal(
      resolveArticleImageUrl('//cdn.example.com/a.jpg', ''),
      'https://cdn.example.com/a.jpg'
    )
    assert.equal(
      resolveArticleImageUrl('   ', 'http://127.0.0.1:8001/api/v1'),
      null
    )
  })

  it('按 VITE_API_BASE_URL 解析绝对/同源相对代理路径', () => {
    const raw = '/api/v1/img-proxy/?url=https%3A%2F%2Fimg.test%2F1.jpg'
    assert.equal(
      resolveArticleImageUrl(raw, 'http://127.0.0.1:8001/api/v1'),
      'http://127.0.0.1:8001/api/v1/img-proxy/?url=https%3A%2F%2Fimg.test%2F1.jpg'
    )
    assert.equal(resolveArticleImageUrl(raw, '/api/v1'), raw)
    assert.equal(resolveArticleImageUrl(raw, ''), raw)
  })

  it('批量过滤并解析有效图片列表', () => {
    assert.deepEqual(
      filterValidArticleImages(
        [
          '/api/v1/img-proxy/telegram/bad.jpg',
          '/api/v1/img-proxy/?url=https%3A%2F%2Fimg.test%2F1.jpg',
          '//cdn.test/2.jpg',
          null,
        ],
        'http://127.0.0.1:8001/api/v1'
      ),
      [
        'http://127.0.0.1:8001/api/v1/img-proxy/?url=https%3A%2F%2Fimg.test%2F1.jpg',
        'https://cdn.test/2.jpg',
      ]
    )
  })
})
