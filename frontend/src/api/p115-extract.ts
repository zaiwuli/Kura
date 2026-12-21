import { request } from './request'

export interface P115DirRef {
  cid: string
  name: string
  path: string
}

export interface P115ManagedSource {
  id: string
  label: string
  cid: string
  path: string
  cd2_path?: string
  bark_prefix?: string
  origin?: string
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
  managed_sources: P115ManagedSource[]
  default_output_dir: P115DirRef
  default_archive_dir: P115DirRef
  default_failed_dir: P115DirRef
  local_temp_dir: string
  governor: P115GovernorStatus
}

export interface P115StorageUpdatePayload {
  cookie?: string
  hourly_budget?: number
  daily_budget?: number
  managed_sources?: P115ManagedSource[]
  default_output_dir?: P115DirRef
  default_archive_dir?: P115DirRef
  default_failed_dir?: P115DirRef
  local_temp_dir?: string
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

export interface P115FolderListResult {
  cid: string
  breadcrumbs: P115BreadcrumbItem[]
  folders: P115FolderItem[]
}

export interface Cd2SavePathItem {
  label: string
  path: string
}

export type P115FailurePolicy = 'confirm_local' | 'auto_local' | 'move_failed'
export type P115SourcePolicy = 'archive' | 'keep' | 'delete'

export interface P115ExtractSettings {
  enabled_source_ids: string[]
  source_output_overrides: Record<string, P115DirRef>
  use_date_subdir: boolean
  failure_policy: P115FailurePolicy
  source_policy: P115SourcePolicy
  max_cloud_size_gb?: number
  cloud_password_limit?: number
  max_dict_mb?: number
  max_staging_gb?: number
  flatten_enabled?: boolean
  cleanup_extensions?: string[]
  delete_approved?: boolean
  delete_delay_hours?: number
  bark_window_seconds?: number
  bark_forward_url?: string
  handoff_retention_days?: number
  bark_device_key?: string
  bark_webhook_path?: string
}

export interface P115HandoffManifestSummary {
  manifest_id: string
  schema: string
  created_at: string
  task_id: number
  file_name: string
  route_decision: string
  output_cid: string
  output_path: string
  file_count: number
  renamed_count: number
  status: string
}

export interface P115HandoffManifestDetail {
  schema: string
  manifest_id: string
  created_at: string
  task_id: number
  identity: string
  source_type: string
  file_name: string
  route_decision: string
  output: {
    cid: string
    path: string
    work_ref?: string
  }
  files: string[]
  name_mapping: Record<string, string>
  postprocess?: Record<string, unknown>
  status: string
}

export interface P115ZipEntryInfo {
  name: string
  size: number
  compressed_size: number
  is_dir: boolean
  encrypted: boolean
}

export interface P115PeekResult {
  file_name: string
  supported: boolean
  total_size: number
  entry_count: number
  entries: P115ZipEntryInfo[]
  is_encrypted: boolean
  non_utf8: boolean
  total_uncompressed_bytes: number
  bytes_read: number
  reason: string
  route_decision: string
  route_reason: string
}

export interface P115PeekPayload {
  task_id?: number
  pickcode?: string
  fid?: string
  file_name?: string
  size_bytes?: number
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
  name_mapping?: Record<string, string>
  is_encrypted: boolean
  non_utf8: boolean
  password_attempts: number
  cloud_retries: number
  output_cid: string
  output_path: string
  error_code: string
  error_message: string
  next_poll_at: string | null
  create_time: string | null
  update_time: string | null
}

export interface P115TaskListResult {
  items: P115ExtractTask[]
  total: number
}

export function fetchP115Storage() {
  return request<P115StorageConfig>({
    url: '/p115-extract/storage',
    method: 'get',
  })
}

export function updateP115Storage(data: P115StorageUpdatePayload) {
  return request<P115StorageConfig>({
    url: '/p115-extract/storage',
    method: 'put',
    data,
  })
}

export function testP115Storage() {
  return request<{ ok: boolean; user_name: string; user_id: string }>({
    url: '/p115-extract/storage/test',
    method: 'post',
  })
}

export function resetP115Circuit() {
  return request<P115GovernorStatus>({
    url: '/p115-extract/storage/circuit/reset',
    method: 'post',
  })
}

export function fetchP115Folders(cid: string = '0') {
  return request<P115FolderListResult>({
    url: '/p115-extract/folders',
    method: 'get',
    params: { cid },
  })
}

export function fetchCd2SavePaths() {
  return request<Cd2SavePathItem[]>({
    url: '/p115-extract/storage/cd2-paths',
    method: 'get',
  })
}

export function fetchP115Settings() {
  return request<P115ExtractSettings>({
    url: '/p115-extract/settings',
    method: 'get',
  })
}

export function updateP115Settings(data: P115ExtractSettings) {
  return request<P115ExtractSettings>({
    url: '/p115-extract/settings',
    method: 'put',
    data,
  })
}

export function fetchP115Passwords() {
  return request<string[]>({
    url: '/p115-extract/passwords',
    method: 'get',
  })
}

export function addP115Password(password: string) {
  return request<string[]>({
    url: '/p115-extract/passwords',
    method: 'post',
    data: { password },
  })
}

export function deleteP115Password(idx: number) {
  return request<string[]>({
    url: `/p115-extract/passwords/${idx}`,
    method: 'delete',
  })
}

export function fetchP115Tasks(params?: {
  status?: string
  page?: number
  page_size?: number
}) {
  return request<P115TaskListResult>({
    url: '/p115-extract/tasks',
    method: 'get',
    params,
  })
}

export function retryP115Task(taskId: number) {
  return request<{ ok: boolean; status: string }>({
    url: `/p115-extract/tasks/${taskId}/retry`,
    method: 'post',
  })
}

export function cancelP115Task(taskId: number) {
  return request<{ ok: boolean; status: string }>({
    url: `/p115-extract/tasks/${taskId}/cancel`,
    method: 'post',
  })
}

export function deleteP115Task(taskId: number, ignore: boolean = true) {
  return request<{ deleted: boolean; ignored: boolean }>({
    url: `/p115-extract/tasks/${taskId}`,
    method: 'delete',
    params: { ignore },
  })
}

export function confirmLocalExtract(taskId: number) {
  return request<{ ok: boolean; status: string; route_decision: string }>({
    url: `/p115-extract/tasks/${taskId}/confirm-local`,
    method: 'post',
  })
}

export function peekArchive(data: P115PeekPayload) {
  return request<P115PeekResult>({
    url: '/p115-extract/peek',
    method: 'post',
    data,
  })
}

export function triggerP115Scan() {
  return request<{
    scanned_sources: number
    created: number
    ignored: number
    waiting_volumes: number
  }>({
    url: '/p115-extract/scan',
    method: 'post',
  })
}

export function rotateP115BarkKey() {
  return request<{ bark_device_key: string; bark_webhook_path: string }>({
    url: '/p115-extract/bark/rotate-key',
    method: 'post',
  })
}

export function fetchP115HandoffManifests(limit: number = 50) {
  return request<{ items: P115HandoffManifestSummary[]; total: number }>({
    url: '/p115-extract/handoff/manifests',
    method: 'get',
    params: { limit },
  })
}

export function fetchP115HandoffManifest(manifestId: string) {
  return request<P115HandoffManifestDetail>({
    url: `/p115-extract/handoff/manifests/${encodeURIComponent(manifestId)}`,
    method: 'get',
  })
}
