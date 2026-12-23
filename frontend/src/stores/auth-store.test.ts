import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import path from 'node:path'
import { beforeEach, describe, it } from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

const currentDir = path.dirname(fileURLToPath(import.meta.url))
const cookiesUrl = pathToFileURL(
  path.resolve(currentDir, '../lib/cookies.ts')
).href

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === '@/lib/cookies') {
      return { url: cookiesUrl, shortCircuit: true }
    }
    return nextResolve(specifier, context)
  },
})

function createMockDocument() {
  const store = new Map<string, string>()
  return {
    get cookie() {
      return Array.from(store.entries())
        .map(([k, v]) => `${k}=${v}`)
        .join('; ')
    },
    set cookie(raw: string) {
      const [pair, ...attrs] = raw.split(';').map((part) => part.trim())
      const eqIdx = pair.indexOf('=')
      if (eqIdx === -1) return
      const name = pair.slice(0, eqIdx)
      const value = pair.slice(eqIdx + 1)
      const isExpired = attrs.some((attr) => attr.toLowerCase() === 'max-age=0')
      if (isExpired) {
        store.delete(name)
      } else {
        store.set(name, value)
      }
    },
    store,
  }
}

const mockDocument = createMockDocument()
Object.defineProperty(globalThis, 'document', {
  value: mockDocument,
  configurable: true,
})

const { useAuthStore } = await import('./auth-store.ts')

describe('useAuthStore', () => {
  beforeEach(() => {
    mockDocument.store.clear()
    useAuthStore.getState().auth.reset()
  })

  it('setAccessToken 与 setUsername 同步写入状态与 cookie', () => {
    const { auth } = useAuthStore.getState()
    auth.setAccessToken('token-123')
    auth.setUsername('alice')

    const next = useAuthStore.getState().auth
    assert.equal(next.accessToken, 'token-123')
    assert.equal(next.username, 'alice')
    assert.equal(mockDocument.store.get('jwt_token'), 'token-123')
    assert.equal(mockDocument.store.get('user'), 'alice')
  })

  it('reset 清空 token 与 username 并删除对应 cookie', () => {
    const { auth } = useAuthStore.getState()
    auth.setAccessToken('token-xyz')
    auth.setUsername('bob')

    useAuthStore.getState().auth.reset()

    const next = useAuthStore.getState().auth
    assert.equal(next.accessToken, '')
    assert.equal(next.username, '')
    assert.equal(mockDocument.store.has('jwt_token'), false)
    assert.equal(mockDocument.store.has('user'), false)
  })
})
