import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { beforeEach, describe, it } from 'node:test'

type MockResponse = { data: { code: number; message: string; data: unknown } }

const state: {
  nextResponse: MockResponse
  toasts: string[]
} = {
  nextResponse: { data: { code: 0, message: 'ok', data: { id: 1 } } },
  toasts: [],
}

const axiosStubUrl =
  'data:text/javascript,' +
  encodeURIComponent(
    'export default function mockAxios() { return globalThis.__kuraRequestTestAxios(); }'
  )
const sonnerStubUrl =
  'data:text/javascript,' +
  encodeURIComponent(
    'export const toast = { error(msg) { globalThis.__kuraRequestTestToastError(msg); } };'
  )

Object.assign(globalThis, {
  __kuraRequestTestAxios: async () => state.nextResponse,
  __kuraRequestTestToastError: (msg: string) => {
    state.toasts.push(msg)
  },
})

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (
      specifier === './axios' &&
      context.parentURL?.endsWith('/api/request.ts')
    ) {
      return { url: axiosStubUrl, shortCircuit: true }
    }
    if (
      specifier === 'sonner' &&
      context.parentURL?.endsWith('/api/request.ts')
    ) {
      return { url: sonnerStubUrl, shortCircuit: true }
    }
    return nextResolve(specifier, context)
  },
})

const { request } = await import('./request.ts')

describe('request', () => {
  beforeEach(() => {
    state.toasts = []
  })

  it('code === 0 时直接返回响应体且不弹错误 toast', async () => {
    state.nextResponse = {
      data: { code: 0, message: '成功', data: { ok: true } },
    }
    const res = await request<{ ok: boolean }>({ url: '/demo' })
    assert.deepEqual(res, { code: 0, message: '成功', data: { ok: true } })
    assert.deepEqual(state.toasts, [])
  })

  it('code !== 0 时自动弹 toast.error 并返回响应体', async () => {
    state.nextResponse = { data: { code: 1, message: '操作失败', data: null } }
    const res = await request({ url: '/demo' })
    assert.deepEqual(res, { code: 1, message: '操作失败', data: null })
    assert.deepEqual(state.toasts, ['操作失败'])
  })
})
