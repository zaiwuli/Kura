import { request } from './request'
import { useAuthStore } from '@/stores/auth-store'

export interface PageAgentConfig {
  enabled: boolean
  model: string | null
  language: string
}

export const PAGE_AGENT_PUBLIC_CONFIG_QUERY_KEY = ['page-agent-config'] as const
export const PAGE_AGENT_SYSTEM_CONFIG_KEY = 'PageAgentConfig'
export const PAGE_AGENT_SYSTEM_CONFIG_QUERY_KEY = [PAGE_AGENT_SYSTEM_CONFIG_KEY] as const

const PAGE_AGENT_PROXY_BASE_URL = `${import.meta.env.VITE_API_BASE_URL}/page-agent`

export function getPageAgentConfig() {
  return request<PageAgentConfig>({
    url: '/page-agent/config',
    method: 'get',
  })
}

export function getPageAgentProxyBaseUrl() {
  return PAGE_AGENT_PROXY_BASE_URL
}

export function createPageAgentFetch(): typeof fetch {
  return async (input, init) => {
    const token = useAuthStore.getState().auth.accessToken
    const headers = new Headers(init?.headers)

    if (token) {
      headers.set('Authorization', `Bearer ${token}`)
    }

    return fetch(input, {
      ...init,
      headers,
    })
  }
}
