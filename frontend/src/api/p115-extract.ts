import { request } from './request'

export interface P115DirRef {
  cid: string
  name: string
  path: string
}
export interface P115GovernorStatus {
  circuit_open: boolean
  open_until: number
  remaining_seconds: number
  reason: string
  error_code: string
  trip_count: number
  hour_count: number
  hourly_budget: number
  day_count: number
  daily_budget: number
  has_cookie: boolean
  queue_depth: number
  p0_waiting: number
}
export interface P115StorageConfig {
  has_cookie: boolean
  cookie_preview: string
  hourly_budget: number
  daily_budget: number
  mount_mapping: { cd2_root: string; p115_cid: string; p115_path: string }
  default_archive_dir: P115DirRef
  default_failed_dir: P115DirRef
  governor: P115GovernorStatus
}
export interface P115StorageUpdatePayload {
  cookie?: string
  hourly_budget?: number
  daily_budget?: number
  mount_mapping?: { cd2_root: string; p115_cid: string; p115_path: string }
  default_archive_dir?: P115DirRef
  default_failed_dir?: P115DirRef
}
export interface P115FolderItem {
  fid: string
  cid: string
  parent_cid: string
  name: string
}
export interface P115BreadcrumbItem {
  cid: string
  name: string
}
interface P115FolderListResult {
  cid: string
  breadcrumbs: P115BreadcrumbItem[]
  folders: P115FolderItem[]
}
export interface P115ExtractSettings {
  scan_dir?: P115DirRef
  scan_max_depth?: number
  manual_link_auto_extract: boolean
  source_cleanup_policy: 'archive_move' | 'delay_delete' | 'keep'
  delay_delete_days: number
  failure_policy: 'mark_only' | 'move_to_failed'
  flatten_single_dir: boolean
}
export interface P115ExtractTask {
  id: number
  identity: string
  source_type: string
  status: string
  file_name: string
  fid: string
  cid: string
  pickcode: string
  size_bytes: number
  sha1: string
  route_decision: string
  route_reason?: string
  is_encrypted: boolean
  password_attempts: number
  output_cid: string
  output_path: string
  error_code: string
  error_message: string
  next_poll_at: string | null
  create_time: string | null
  update_time: string | null
}
interface P115TaskListResult {
  items: P115ExtractTask[]
  total: number
}
export const fetchP115Storage = () =>
  request<P115StorageConfig>({ url: '/p115-extract/storage', method: 'get' })
export const updateP115Storage = (data: P115StorageUpdatePayload) =>
  request<P115StorageConfig>({
    url: '/p115-extract/storage',
    method: 'put',
    data,
  })
export const testP115Storage = () =>
  request<{ ok: boolean; user_name: string; user_id: string }>({
    url: '/p115-extract/storage/test',
    method: 'post',
  })
export const resetP115Circuit = () =>
  request<P115GovernorStatus>({
    url: '/p115-extract/storage/circuit/reset',
    method: 'post',
  })
export const fetchP115Folders = (cid = '0') =>
  request<P115FolderListResult>({
    url: '/p115-extract/folders',
    method: 'get',
    params: { cid },
  })
export const fetchP115Settings = () =>
  request<P115ExtractSettings>({ url: '/p115-extract/settings', method: 'get' })
export const updateP115Settings = (data: P115ExtractSettings) =>
  request<P115ExtractSettings>({
    url: '/p115-extract/settings',
    method: 'put',
    data,
  })
export const fetchP115Passwords = () =>
  request<string[]>({ url: '/p115-extract/passwords', method: 'get' })
export const addP115Password = (password: string) =>
  request<string[]>({
    url: '/p115-extract/passwords',
    method: 'post',
    data: { password },
  })
export const deleteP115Password = (idx: number) =>
  request<string[]>({ url: '/p115-extract/passwords/' + idx, method: 'delete' })
export const fetchP115Tasks = (params?: {
  status?: string
  page?: number
  page_size?: number
}) =>
  request<P115TaskListResult>({
    url: '/p115-extract/tasks',
    method: 'get',
    params,
  })
export const retryP115Task = (taskId: number, password?: string) =>
  request<{ ok: boolean; status: string }>({
    url: '/p115-extract/tasks/' + taskId + '/retry',
    showErrorToast: false,
    method: 'post',
    data: password ? { password } : {},
  })
export const cancelP115Task = (taskId: number) =>
  request<{ ok: boolean; status: string }>({
    url: '/p115-extract/tasks/' + taskId + '/cancel',
    showErrorToast: false,
    method: 'post',
  })
export const deleteP115Task = (taskId: number, ignore = true) =>
  request<{ deleted: boolean; ignored: boolean }>({
    url: '/p115-extract/tasks/' + taskId,
    method: 'delete',
    showErrorToast: false,
    params: { ignore },
  })
export const triggerP115Scan = (data?: {
  cid?: string
  path?: string
  max_depth?: number
}) =>
  request<{
    scanned_sources: number
    created: number
    ignored: number
    waiting_volumes: number
    truncated?: boolean
    error?: string
  }>({ url: '/p115-extract/scan', method: 'post', data })
