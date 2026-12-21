import { useEffect } from 'react'
import * as z from 'zod'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, Save } from 'lucide-react'
import { toast } from 'sonner'
import { getConfig, postConfig } from '@/api/config.ts'
import { Button } from '@/components/ui/button.tsx'
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form.tsx'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea.tsx'

const CONFIG_KEY = 'DiscordBotConfig'

const formSchema = z.object({
  enabled: z.boolean(),
  allowed_channel_ids: z.string(),
  system_prompt: z.string(),
})

type FormValues = z.infer<typeof formSchema>

const defaultValues: FormValues = {
  enabled: false,
  allowed_channel_ids: '',
  system_prompt: '',
}

export function DiscordBotConfigForm() {
  const queryClient = useQueryClient()
  const form = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues,
  })

  const { data } = useQuery({
    queryKey: [CONFIG_KEY],
    queryFn: async () => {
      const res = await getConfig<FormValues>(CONFIG_KEY)
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  useEffect(() => {
    if (data) {
      form.reset({
        ...defaultValues,
        ...data,
        allowed_channel_ids: Array.isArray(data.allowed_channel_ids)
          ? data.allowed_channel_ids.join(',')
          : (data.allowed_channel_ids ?? ''),
      })
    }
  }, [data, form])

  const handleSubmit = async (values: FormValues) => {
    const res = await postConfig(CONFIG_KEY, values as never)
    toast.success(res.message)
    await queryClient.invalidateQueries({ queryKey: [CONFIG_KEY] })
  }

  return (
    <Form {...form}>
      <form
        onSubmit={form.handleSubmit(handleSubmit)}
        className='max-w-2xl space-y-4'
      >
        <div className='flex items-center gap-2 text-sm text-muted-foreground'>
          <Bot className='size-4' />
          Discord AI Bot 会复用 Discord 通知里的 Bot Token，以及 Page Agent
          的大模型配置；页面 Agent 开关不会影响 Discord AI Bot。
        </div>

        <FormField
          control={form.control}
          name='enabled'
          render={({ field }) => (
            <FormItem className='flex items-center justify-between rounded-lg border p-4'>
              <div className='space-y-1'>
                <FormLabel>启用 Discord Bot</FormLabel>
                <div className='text-sm text-muted-foreground'>
                  启用后会随服务自动启动。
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
          name='allowed_channel_ids'
          render={({ field }) => (
            <FormItem>
              <FormLabel>允许的 Channel ID</FormLabel>
              <FormControl>
                <Textarea
                  rows={3}
                  placeholder='多个 channel id 用逗号或换行分隔；留空时默认使用 Discord 通知中的 channel_id'
                  {...field}
                />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />

        <FormField
          control={form.control}
          name='system_prompt'
          render={({ field }) => (
            <FormItem>
              <FormLabel>附加系统提示词</FormLabel>
              <FormControl>
                <Textarea
                  rows={6}
                  placeholder='可选，补充机器人行为约束'
                  {...field}
                />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />

        <Button type='submit'>
          <Save className='size-4' />
          保存配置
        </Button>
      </form>
    </Form>
  )
}
