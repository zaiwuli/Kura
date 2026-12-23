import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { buildCastImageCandidates } from './cast-image.ts'

describe('buildCastImageCandidates', () => {
  it('按 photo -> avatar 直连优先，再依次回退 img-proxy 代理并去重', () => {
    const result = buildCastImageCandidates(
      {
        photo: '//cdn.example.com/photo.jpg',
        avatar: 'https://cdn.example.com/avatar.jpg',
      },
      'http://127.0.0.1:8001/api/v1'
    )
    assert.deepEqual(result, [
      'https://cdn.example.com/photo.jpg',
      'https://cdn.example.com/avatar.jpg',
      'http://127.0.0.1:8001/api/v1/img-proxy/?url=https%3A%2F%2Fcdn.example.com%2Fphoto.jpg',
      'http://127.0.0.1:8001/api/v1/img-proxy/?url=https%3A%2F%2Fcdn.example.com%2Favatar.jpg',
    ])
  })

  it('过滤失效 telegram 本地路径并支持同源相对代理', () => {
    const result = buildCastImageCandidates(
      {
        photo: '/api/v1/img-proxy/telegram/bad.jpg',
        avatar: 'https://pics.example.com/a.jpg',
      },
      '/api/v1'
    )
    assert.deepEqual(result, [
      'https://pics.example.com/a.jpg',
      '/api/v1/img-proxy/?url=https%3A%2F%2Fpics.example.com%2Fa.jpg',
    ])
  })

  it('photo 与 avatar 相同时去重，均为空返回空数组', () => {
    assert.deepEqual(
      buildCastImageCandidates(
        {
          photo: 'https://pics.example.com/same.jpg',
          avatar: 'https://pics.example.com/same.jpg',
        },
        ''
      ),
      [
        'https://pics.example.com/same.jpg',
        '/api/v1/img-proxy/?url=https%3A%2F%2Fpics.example.com%2Fsame.jpg',
      ]
    )
    assert.deepEqual(buildCastImageCandidates({ photo: '', avatar: null }), [])
  })
})
