import { createFileRoute } from '@tanstack/react-router'
import { SettingsAvdb } from '@/features/settings/avdb'

export const Route = createFileRoute('/_authenticated/settings/avdb')({
  component: SettingsAvdb,
})
