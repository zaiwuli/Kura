import { Separator } from '@/components/ui/separator.tsx'
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from '@/components/ui/tabs.tsx'
import { BarkNotificationForm } from '@/features/settings/notifications/components/bark-form.tsx'
import { DiscordNotificationForm } from '@/features/settings/notifications/components/discord-form.tsx'
import { TelegramNotificationForm } from '@/features/settings/notifications/components/telegram-form.tsx'
import { WechatNotificationForm } from '@/features/settings/notifications/components/wechat-form.tsx'

export function NotificationsForm() {
  return (
    <Tabs defaultValue='wechat' className='w-full'>
      <TabsList>
        <TabsTrigger value='wechat'>企业微信</TabsTrigger>
        <TabsTrigger value='telegram'>Telegram</TabsTrigger>
        <TabsTrigger value='discord'>Discord</TabsTrigger>
        <TabsTrigger value='bark'>Bark</TabsTrigger>
      </TabsList>
      <Separator />
      <TabsContent value='wechat'>
        <WechatNotificationForm />
      </TabsContent>

      <TabsContent value='telegram'>
        <TelegramNotificationForm />
      </TabsContent>

      <TabsContent value='discord'>
        <DiscordNotificationForm />
      </TabsContent>

      <TabsContent value='bark'>
        <BarkNotificationForm />
      </TabsContent>
    </Tabs>
  )
}
