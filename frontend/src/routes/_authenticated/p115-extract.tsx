import { createFileRoute } from '@tanstack/react-router'
import { P115ExtractPage } from '@/features/p115-extract'

export const Route = createFileRoute('/_authenticated/p115-extract')({
  component: P115ExtractPage,
})
