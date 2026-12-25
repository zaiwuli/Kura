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
import { SignUpForm } from './components/sign-up-form'

export function SignUp() {
  const isSimple = useUIStore((s) => s.routeNamingMode === 'simple')

  return (
    <AuthLayout>
      <Card className={authCardClassName}>
        <CardHeader className={authCardHeaderClassName}>
          <CardTitle className={authCardTitleClassName}>
            {isSimple ? '创建账号' : '设立身份'}
          </CardTitle>
          <CardDescription className={authCardDescriptionClassName}>
            {isSimple
              ? '注册新账号，完成后可返回登录页进入控制台。'
              : '设立新的宗门身份，完成后可返回登入页进入洞府。'}
          </CardDescription>
        </CardHeader>
        <CardContent className={authCardContentClassName}>
          <SignUpForm />
        </CardContent>
      </Card>
    </AuthLayout>
  )
}
