import { createFileRoute, redirect } from '@tanstack/react-router'

export const Route = createFileRoute('/_authenticated/settings/storage')({
  beforeLoad: () => {
    throw redirect({
      to: '/settings/downloader',
      search: { tab: 'p115' },
      replace: true,
    })
  },
})
