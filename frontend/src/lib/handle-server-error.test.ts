import { AxiosError, type AxiosResponse } from 'axios'
import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { extractServerErrorMessage } from './handle-server-error.ts'

function makeAxiosError(
  message: string,
  data?: Record<string, unknown>,
  status = 400
) {
  const response = {
    data,
    status,
    statusText: 'Error',
    headers: {},
    config: { headers: {} },
  } as AxiosResponse
  return new AxiosError(
    message,
    'ERR_BAD_REQUEST',
    undefined,
    undefined,
    response
  )
}

describe('extractServerErrorMessage', () => {
  it('优先读取 response.data.message', () => {
    const err = makeAxiosError('Request failed', {
      message: '用户名已存在',
      detail: 'fallback detail',
    })
    assert.equal(extractServerErrorMessage(err), '用户名已存在')
  })

  it('message 缺失时回退到 response.data.detail', () => {
    const err = makeAxiosError('Request failed', { detail: '参数校验失败' })
    assert.equal(extractServerErrorMessage(err), '参数校验失败')
  })

  it('data 无 message/detail 时回退到 error.message', () => {
    const err = makeAxiosError('Network Error', {})
    assert.equal(extractServerErrorMessage(err), 'Network Error')
  })

  it('状态码 204 返回 Content not found.', () => {
    assert.equal(
      extractServerErrorMessage({ status: 204 }),
      'Content not found.'
    )
  })

  it('未知错误返回默认文案', () => {
    assert.equal(extractServerErrorMessage(null), 'Something went wrong!')
  })
})
