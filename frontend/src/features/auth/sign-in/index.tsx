import { useSearch } from '@tanstack/react-router'
import { useUIStore } from '@/stores/ui-store'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { AuthLayout } from '../auth-layout'
import {
  authCardClassName,
  authCardContentClassName,
  authCardDescriptionClassName,
  authCardHeaderClassName,
  authCardTitleClassName,
} from '../auth-ui'
import { UserAuthForm } from './components/user-auth-form'

export function SignIn() {
  const { redirect } = useSearch({ from: '/(auth)/sign-in' })
  const isSimple = useUIStore((s) => s.routeNamingMode === 'simple')

  return (
    <AuthLayout>
      <Card className={authCardClassName}>
        <CardHeader className={authCardHeaderClassName}>
          <CardTitle className={authCardTitleClassName}>
            {isSimple ? '账号登录' : '洞府登入'}
          </CardTitle>
          <CardDescription className={authCardDescriptionClassName}>
            {isSimple
              ? '输入账号与密码登录控制台，管理订阅与定时任务。'
              : '以宗门令鉴定身份后，进入洞府继续调度任务。'}
          </CardDescription>
        </CardHeader>
        <CardContent className={authCardContentClassName}>
          <UserAuthForm redirectTo={redirect} />
        </CardContent>
      </Card>
    </AuthLayout>
  )
}
