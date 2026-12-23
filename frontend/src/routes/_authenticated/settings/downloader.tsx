import { createFileRoute } from '@tanstack/react-router'
import { SettingsDownloader } from '@/features/settings/downloader'

export const Route = createFileRoute('/_authenticated/settings/downloader')({
  validateSearch: (search: Record<string, unknown>): { tab?: string } => ({
    tab: typeof search.tab === 'string' ? search.tab : undefined,
  }),
  component: SettingsDownloader,
})
