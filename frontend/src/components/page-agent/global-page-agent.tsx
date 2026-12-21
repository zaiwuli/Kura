import { useEffect, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Bot } from 'lucide-react'
import { PageAgent } from 'page-agent'
import {
  createPageAgentFetch,
  getPageAgentConfig,
  getPageAgentProxyBaseUrl,
  PAGE_AGENT_PUBLIC_CONFIG_QUERY_KEY,
} from '@/api/page-agent'
import { Button } from '@/components/ui/button'

function buildAgent(model: string, language: string) {
  return new PageAgent({
    model,
    baseURL: getPageAgentProxyBaseUrl(),
    apiKey: 'proxy',
    language: language === 'en-US' ? 'en-US' : 'zh-CN',
    customFetch: createPageAgentFetch(),
    instructions: {
      system:
        '你正在 Immortal 管理后台中执行任务。只在当前单页应用内操作，不要尝试跨标签页或新窗口。遇到删除、清空、重置等高风险操作时，先通过 ask_user 请求确认。',
    },
  })
}

export function GlobalPageAgent() {
  const agentRef = useRef<PageAgent | null>(null)
  const { data } = useQuery({
    queryKey: PAGE_AGENT_PUBLIC_CONFIG_QUERY_KEY,
    queryFn: async () => {
      const response = await getPageAgentConfig()
      return response.data
    },
    staleTime: 5 * 60 * 1000,
  })

  useEffect(() => {
    if (!data?.enabled || !data.model) {
      agentRef.current?.dispose()
      agentRef.current = null
      return
    }

    if (agentRef.current && !agentRef.current.disposed) {
      agentRef.current.dispose()
    }
    agentRef.current = null

    return () => {
      agentRef.current?.dispose()
      agentRef.current = null
    }
  }, [data?.enabled, data?.language, data?.model])

  const getAgent = () => {
    if (!data?.enabled || !data.model) {
      return null
    }

    if (!agentRef.current || agentRef.current.disposed) {
      agentRef.current = buildAgent(data.model, data.language)
    }

    return agentRef.current
  }

  if (!data?.enabled || !data.model) {
    return null
  }

  return (
    <Button
      type='button'
      size='icon'
      className='fixed left-2 bottom-1/2 z-40 size-12 rounded-full shadow-lg'
      onClick={() => getAgent()?.panel.show()}
      title='打开页面代理'
    >
      <Bot className='size-5' />
    </Button>
  )
}
