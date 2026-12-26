import { useEffect } from 'react'
import * as z from 'zod'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Save } from 'lucide-react'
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
import { Input } from '@/components/ui/input'

const formScheme = z.object({
  TRAWL_URL: z.string(),
  PROXY: z.string(),
})

type formValues = z.infer<typeof formScheme>
const CONFIG_KEY = 'SystemConfig'
const CONFIG_QUERY_KEY = [CONFIG_KEY] as const

const DEFAULT_VALUES: formValues = {
  TRAWL_URL: '',
  PROXY: '',
}

export function SystemConfigForm() {
  const queryClient = useQueryClient()
  const form = useForm<formValues>({
    resolver: zodResolver(formScheme),
    defaultValues: DEFAULT_VALUES,
  })

  const { data } = useQuery({
    queryKey: CONFIG_QUERY_KEY,
    queryFn: async () => {
      const res = await getConfig<Record<string, unknown>>(CONFIG_KEY)
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  const handleSubmit = async (values: formValues) => {
    const merged = { ...(data ?? {}), ...values }
    const res = await postConfig(CONFIG_KEY, merged as never)
    await queryClient.invalidateQueries({
      queryKey: CONFIG_QUERY_KEY,
      exact: true,
    })
    if (res.code === 0) {
      toast.success(res.message)
    }
  }

  useEffect(() => {
    if (data) {
      form.reset({
        TRAWL_URL: String(data.TRAWL_URL ?? ''),
        PROXY: String(data.PROXY ?? ''),
      })
    }
  }, [data, form])

  return (
    <Form {...form}>
      <form
        onSubmit={form.handleSubmit(handleSubmit)}
        className='max-w-md space-y-4'
      >
        <FormField
          control={form.control}
          name='TRAWL_URL'
          render={({ field }) => (
            <FormItem>
              <FormLabel>TRAWL</FormLabel>
              <FormControl>
                <Input placeholder='输入 TRAWL 地址' {...field} />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
        <FormField
          control={form.control}
          name='PROXY'
          render={({ field }) => (
            <FormItem>
              <FormLabel>代理地址</FormLabel>
              <FormControl>
                <Input placeholder='输入代理地址' {...field} />
              </FormControl>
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
