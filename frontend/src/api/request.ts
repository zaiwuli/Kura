import type { AxiosRequestConfig } from 'axios'
import { toast } from 'sonner'
import axios from './axios'

interface ApiResponse<T> {
  code: number
  message: string
  data: T
}

export function request<T>({
  showErrorToast = true,
  ...config
}: AxiosRequestConfig & {
  showErrorToast?: boolean
}): Promise<ApiResponse<T>> {
  return axios<ApiResponse<T>>(config).then((response) => {
    const body = response.data

    if (showErrorToast && body.code !== 0) {
      toast.error(body.message)
    }
    return body
  })
}
