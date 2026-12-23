import { useEffect, useState } from 'react'
import * as z from 'zod'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, PlugZap, Save } from 'lucide-react'
import { toast } from 'sonner'
import { getConfig, postConfig, testMetaTubeConfig } from '@/api/config.ts'
import { Button } from '@/components/ui/button.tsx'
import {
  Form,
  FormControl,
  FormDescription,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form.tsx'
import { Input } from '@/components/ui/input'

const DEFAULT_MOSTWANTED_FALLBACK_URL =
  'https://mostwanted.gentlewind2391.workers.dev/mostwanted'

const formScheme = z.object({
  FLARE_SOLVERR_URL: z.string(),
  PROXY: z.string(),
  JAVDB_WEB_HOST: z.string(),
  LIBRARY_MOSTWANTED_FALLBACK_URL: z
    .string()
    .trim()
    .refine(
      (val) => val === '' || /^https?:\/\/.+/i.test(val),
      '请输入以 http:// 或 https:// 开头的地址，或留空关闭'
    ),
  METATUBE_URL: z.string(),
  METATUBE_TOKEN: z.string(),
})

type formValues = z.infer<typeof formScheme>
const CONFIG_KEY = 'SystemConfig'
const CONFIG_QUERY_KEY = [CONFIG_KEY] as const

const DEFAULT_VALUES: formValues = {
  FLARE_SOLVERR_URL: '',
  PROXY: '',
  JAVDB_WEB_HOST: '',
  LIBRARY_MOSTWANTED_FALLBACK_URL: DEFAULT_MOSTWANTED_FALLBACK_URL,
  METATUBE_URL: '',
  METATUBE_TOKEN: '',
}

export function SystemConfigForm() {
  const queryClient = useQueryClient()
  const [isTesting, setIsTesting] = useState(false)
  const form = useForm<formValues>({
    resolver: zodResolver(formScheme),
    defaultValues: DEFAULT_VALUES,
  })

  const handleSubmit = async (data: formValues) => {
    const res = await postConfig(CONFIG_KEY, data as never)
    await queryClient.invalidateQueries({
      queryKey: CONFIG_QUERY_KEY,
      exact: true,
    })
    if (res.code === 0) {
      toast.success(res.message)
    }
  }

  const handleTestMetaTube = async () => {
    const { METATUBE_URL, METATUBE_TOKEN } = form.getValues()
    setIsTesting(true)
    try {
      const res = await testMetaTubeConfig({
        url: METATUBE_URL,
        token: METATUBE_TOKEN,
      })
      if (res.code === 0) {
        const app = res.data?.app || 'metatube'
        const rawVersion = res.data?.version || ''
        const version = rawVersion
          ? ` ${rawVersion.startsWith('v') ? rawVersion : `v${rawVersion}`}`
          : ''
        toast.success(res.message || `连接成功：${app}${version}`)
      }
    } finally {
      setIsTesting(false)
    }
  }

  const { data } = useQuery({
    queryKey: CONFIG_QUERY_KEY,
    queryFn: async () => {
      const res = await getConfig<Partial<formValues>>(CONFIG_KEY)
      return res.data
    },
    staleTime: 5 * 60 * 1000,
  })

  useEffect(() => {
    if (data) {
      const hasFallbackKey =
        Object.prototype.hasOwnProperty.call(
          data,
          'LIBRARY_MOSTWANTED_FALLBACK_URL'
        ) && data.LIBRARY_MOSTWANTED_FALLBACK_URL !== null
      form.reset({
        ...DEFAULT_VALUES,
        ...data,
        JAVDB_WEB_HOST: data.JAVDB_WEB_HOST ?? '',
        LIBRARY_MOSTWANTED_FALLBACK_URL: hasFallbackKey
          ? (data.LIBRARY_MOSTWANTED_FALLBACK_URL ?? '')
          : DEFAULT_MOSTWANTED_FALLBACK_URL,
        METATUBE_URL: data.METATUBE_URL ?? '',
        METATUBE_TOKEN: data.METATUBE_TOKEN ?? '',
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
          name='FLARE_SOLVERR_URL'
          render={({ field }) => (
            <FormItem>
              <FormLabel>FlareSolverr</FormLabel>
              <FormControl>
                <Input placeholder='输入 FlareSolverr 地址' {...field} />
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
        <FormField
          control={form.control}
          name='JAVDB_WEB_HOST'
          render={({ field }) => (
            <FormItem>
              <FormLabel>JavDB 网页地址</FormLabel>
              <FormControl>
                <Input
                  placeholder='默认 https://javdb.com（换域名/镜像时填写）'
                  {...field}
                />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
        <FormField
          control={form.control}
          name='LIBRARY_MOSTWANTED_FALLBACK_URL'
          render={({ field }) => (
            <FormItem>
              <FormLabel>JavLibrary 最想要榜兜底地址</FormLabel>
              <FormControl>
                <Input
                  placeholder={DEFAULT_MOSTWANTED_FALLBACK_URL}
                  {...field}
                />
              </FormControl>
              <FormDescription>
                仅在 FlareSolverr / Byparr 抓取最想要榜失败时兜底，留空关闭
              </FormDescription>
              <FormMessage />
            </FormItem>
          )}
        />
        <FormField
          control={form.control}
          name='METATUBE_URL'
          render={({ field }) => (
            <FormItem>
              <FormLabel>MetaTube Server 地址</FormLabel>
              <FormControl>
                <Input
                  placeholder='如 http://127.0.0.1:8080（留空不启用）'
                  {...field}
                />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
        <FormField
          control={form.control}
          name='METATUBE_TOKEN'
          render={({ field }) => (
            <FormItem>
              <FormLabel>MetaTube Token</FormLabel>
              <FormControl>
                <Input
                  type='password'
                  placeholder='可选，无密码可留空'
                  {...field}
                />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
        <div className='flex items-center gap-2'>
          <Button type='submit'>
            <Save />
            保存配置
          </Button>
          <Button
            type='button'
            variant='outline'
            disabled={isTesting}
            onClick={handleTestMetaTube}
          >
            {isTesting ? <Loader2 className='animate-spin' /> : <PlugZap />}
            测试连接
          </Button>
        </div>
      </form>
    </Form>
  )
}
