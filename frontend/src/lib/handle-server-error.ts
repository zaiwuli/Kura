import { AxiosError } from 'axios'
import { toast } from 'sonner'

export function extractServerErrorMessage(error: unknown): string {
  let errMsg = 'Something went wrong!'

  if (
    error &&
    typeof error === 'object' &&
    'status' in error &&
    Number(error.status) === 204
  ) {
    errMsg = 'Content not found.'
  }

  if (error instanceof AxiosError) {
    const data = error.response?.data as
      { message?: unknown; detail?: unknown } | undefined
    const serverMsg =
      typeof data?.message === 'string' && data.message
        ? data.message
        : typeof data?.detail === 'string' && data.detail
          ? data.detail
          : error.message
    if (serverMsg) {
      errMsg = serverMsg
    }
  }

  return errMsg
}

export function handleServerError(error: unknown) {
  // eslint-disable-next-line no-console
  console.log(error)

  toast.error(extractServerErrorMessage(error))
}
