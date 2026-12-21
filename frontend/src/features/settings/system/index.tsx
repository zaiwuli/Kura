import { Bot, Cog, Database, RefreshCw } from 'lucide-react'
import { useUIStore } from '@/stores/ui-store'
import { UpdateCheckPanel } from '@/features/settings/account/update-check-panel'
import { ContentSection } from '@/features/settings/components/content-section.tsx'
import { DiscordBotConfigForm } from '@/features/settings/system/discord-bot-config-form.tsx'
import { PageAgentConfigForm } from '@/features/settings/system/page-agent-config-form.tsx'
import { RouteNamingForm } from '@/features/settings/system/route-naming-form.tsx'
import { SqlExecutor } from '@/features/settings/system/sql-executor.tsx'
import { SystemConfigForm } from '@/features/settings/system/system-config-form.tsx'
import { TGBotConfigForm } from '@/features/settings/system/tg-bot-config-form.tsx'
import { WeComBotConfigForm } from '@/features/settings/system/wecom-bot-config-form.tsx'

export function SettingsSystem() {
  const routeNamingMode = useUIStore((s) => s.routeNamingMode)
  const isSimple = routeNamingMode === 'simple'

  return (
    <div className='space-y-4'>
      <ContentSection
        title={isSimple ? '系统配置' : '天道细则'}
        desc={isSimple ? '配置系统全局设置。' : '统筹洞府全局法则与运行约束。'}
        icon={<Cog className='h-5 w-5 text-primary' />}
      >
        <SystemConfigForm />
      </ContentSection>

      <RouteNamingForm />

      <ContentSection
        title='版本更新'
        desc='检查 Docker Hub 上的最新镜像版本。'
        icon={<RefreshCw className='h-5 w-5 text-primary' />}
      >
        <UpdateCheckPanel />
      </ContentSection>

      <ContentSection
        title={isSimple ? '页面 AI 设置' : '页面灵识'}
        desc={
          isSimple
            ? '配置页面 AI Agent 的大模型设置。'
            : '配置页面 Agent 与 TG / Discord AI Bot 共用的大模型灵识。页面开关仅控制前端入口。'
        }
        icon={<Bot className='h-5 w-5 text-primary' />}
      >
        <PageAgentConfigForm />
      </ContentSection>

      <ContentSection
        title={isSimple ? 'Telegram Bot' : 'Telegram 灵讯使'}
        desc={isSimple ? '配置 Telegram Bot 访问控制。' : '配置 Telegram 访问控制与 AI 交互参数。'}
        icon={<Bot className='h-5 w-5 text-primary' />}
      >
        <TGBotConfigForm />
      </ContentSection>

      <ContentSection
        title={isSimple ? 'Discord Bot' : 'Discord 灵讯使'}
        desc={isSimple ? '配置 Discord Bot 访问控制。' : '配置 Discord 访问控制与 AI 交互参数。'}
        icon={<Bot className='h-5 w-5 text-primary' />}
      >
        <DiscordBotConfigForm />
      </ContentSection>

      <ContentSection
        title={isSimple ? '企业微信 Bot' : '企业微信灵讯使'}
        desc={isSimple ? '配置企业微信 Bot 访问控制。' : '配置企业微信访问控制与 AI 交互参数。'}
        icon={<Bot className='h-5 w-5 text-primary' />}
      >
        <WeComBotConfigForm />
      </ContentSection>

      <ContentSection
        title={isSimple ? 'SQL 执行器' : 'SQL 术台'}
        desc={isSimple ? '直接执行 SQL 语句。' : '直接施展 SQL 术式，谨慎使用。'}
        icon={<Database className='h-5 w-5 text-primary' />}
      >
        <SqlExecutor />
      </ContentSection>
    </div>
  )
}
