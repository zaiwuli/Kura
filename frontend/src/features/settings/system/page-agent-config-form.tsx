import { useEffect } from 'react'
import * as z from 'zod'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, Save } from 'lucide-react'
import { toast } from 'sonner'
import { getConfig, postConfig } from '@/api/config.ts'
import {
  PAGE_AGENT_PUBLIC_CONFIG_QUERY_KEY,
  PAGE_AGENT_SYSTEM_CONFIG_KEY,
  PAGE_AGENT_SYSTEM_CONFIG_QUERY_KEY,
} from '@/api/page-agent'
import { Button } from '@/components/ui/button.tsx'
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form.tsx'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'

const formScheme = z.object({
  enabled: z.boolean(),
  base_url: z.string(),
  api_key: z.string(),
  model: z.string(),
  language: z.string(),
  max_agent_rounds: z.number().int().min(1).max(10),
})

type FormValues = z.infer<typeof formScheme>

const defaultValues: FormValues = {
  enabled: false,
  base_url: '',
  api_key: '',
  model: '',
  language: 'zh-CN',
  max_agent_rounds: 3,
}

export function PageAgentConfigForm() {
  const queryClient = useQueryClient()
  const form = useForm<FormValues>({
    resolver: zodResolver(formScheme),
    defaultValues,
  })

  const { data } = useQuery({
    queryKey: PAGE_AGENT_SYSTEM_CONFIG_QUERY_KEY,
    queryFn: async () => {
      const res = await getConfig<FormValues>(PAGE_AGENT_SYSTEM_CONFIG_KEY)
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  useEffect(() => {
    if (data) {
      form.reset({
        ...defaultValues,
        ...data,
      })
    }
  }, [data, form])

  const handleSubmit = async (values: FormValues) => {
    const res = await postConfig(PAGE_AGENT_SYSTEM_CONFIG_KEY, values as never)
    toast.success(res.message)

    await Promise.all([
      queryClient.invalidateQueries({
        queryKey: PAGE_AGENT_SYSTEM_CONFIG_QUERY_KEY,
        exact: true,
      }),
      queryClient.invalidateQueries({
        queryKey: PAGE_AGENT_PUBLIC_CONFIG_QUERY_KEY,
        exact: true,
      }),
    ])
  }

  return (
    <Form {...form}>
      <form
        onSubmit={form.handleSubmit(handleSubmit)}
        className='max-w-xl space-y-4'
      >
        <div className='flex items-center gap-2 text-sm text-muted-foreground'>
          <Bot className='size-4' />
          配置 Page Agent 的模型与页面入口。模型配置也会被 TG / Discord AI Bot
          复用。
        </div>

        <FormField
          control={form.control}
          name='enabled'
          render={({ field }) => (
            <FormItem className='flex items-center justify-between rounded-lg border p-4'>
              <div className='space-y-1'>
                <FormLabel>启用页面 Agent</FormLabel>
                <div className='text-sm text-muted-foreground'>
                  关闭后只会关闭前端 Page Agent 入口，不影响 TG / Discord AI Bot
                  使用同一份模型配置。
                </div>
              </div>
              <FormControl>
                <Switch
                  checked={field.value}
                  onCheckedChange={field.onChange}
                />
              </FormControl>
            </FormItem>
          )}
        />

        <FormField
          control={form.control}
          name='base_url'
          render={({ field }) => (
            <FormItem>
              <FormLabel>模型 Base URL</FormLabel>
              <FormControl>
                <Input
                  placeholder='https://dashscope.aliyuncs.com/compatible-mode/v1'
                  {...field}
                />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />

        <FormField
          control={form.control}
          name='api_key'
          render={({ field }) => (
            <FormItem>
              <FormLabel>模型 API Key</FormLabel>
              <FormControl>
                <Input
                  type='password'
                  placeholder='输入模型 API Key'
                  {...field}
                />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />

        <FormField
          control={form.control}
          name='model'
          render={({ field }) => (
            <FormItem>
              <FormLabel>模型名称</FormLabel>
              <FormControl>
                <Input placeholder='qwen3.5-plus' {...field} />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />

        <FormField
          control={form.control}
          name='language'
          render={({ field }) => (
            <FormItem>
              <FormLabel>界面语言</FormLabel>
              <FormControl>
                <Input placeholder='zh-CN' {...field} />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />

        <FormField
          control={form.control}
          name='max_agent_rounds'
          render={({ field }) => (
            <FormItem>
              <FormLabel>最大思考轮次</FormLabel>
              <FormControl>
                <Input
                  type='number'
                  min={1}
                  max={10}
                  step={1}
                  value={field.value}
                  onChange={(e) => field.onChange(Number(e.target.value))}
                />
              </FormControl>
              <div className='text-sm text-muted-foreground'>
                控制 AI Bot / Page Agent 单次请求最多可进行的工具调用轮次。
              </div>
              <FormMessage />
            </FormItem>
          )}
        />

        <Button type='submit'>
          <Save />
          保存配置
        </Button>
      </form>
    </Form>
  )
}
