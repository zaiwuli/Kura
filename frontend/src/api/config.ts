import { request } from './request'

export interface SavePath {
  path: string
  label: string
  auto_extract?: boolean
}

interface Downloader {
  id: string
  save_paths: SavePath[]
}

export function getConfig<T>(key: string) {
  return request<T>({
    url: `/config/${key}`,
    method: 'get',
  })
}

export function deleteConfig(key: string) {
  return request({
    url: `/config/${key}`,
    method: 'delete',
  })
}

export function postConfig(key: string, data: never) {
  return request({
    url: `/config/`,
    method: 'post',
    data: {
      key: key,
      payload: data,
    },
  })
}

export function fetchDownloaderList() {
  return request<Downloader[]>({
    url: `/config/downloaders`,
    method: 'get',
  })
}

export interface AvdbSidecarConfig {
  api_url: string
  db_url: string
  trigger_remote_update: boolean
  auto_ota_enabled: boolean
  r18_cover_enabled: boolean
  clear_avdb_articles_after_sync: boolean
  sync_proxy: boolean
  proxy_override: string
  github_token: string
  websites: string[]
  lookback_hours: number
  poll_timeout_seconds: number
  username: string
  password: string
  has_password: boolean
  auto_managed: boolean
  effective_api_url: string
  effective_db_hint: string
  last_ota_checked_at?: string
  last_ota_version?: string
}

export interface AvdbSidecarSavePayload {
  api_url?: string
  db_url?: string
  trigger_remote_update?: boolean
  auto_ota_enabled?: boolean
  r18_cover_enabled?: boolean
  clear_avdb_articles_after_sync?: boolean
  sync_proxy?: boolean
  proxy_override?: string
  github_token?: string
  websites?: string[]
  lookback_hours?: number
  poll_timeout_seconds?: number
  username?: string
  password?: string
  clear_password?: boolean
}

export interface AvdbR18SyncResult {
  r18: {
    triggered: boolean
    already_running?: boolean
    mode: string
    message: string
  }
  config: AvdbSidecarConfig
}

export interface AvdbOtaResult {
  ota: {
    checked: boolean
    has_update: boolean
    can_apply: boolean
    requires_image_update: boolean
    applied: boolean
    restarted: boolean
    current_version: string
    latest_version: string
    message: string
  }
  config: AvdbSidecarConfig
}

export interface AvdbSidecarTestResult {
  api: {
    connected: boolean
    bootstrapped: boolean
    auto_managed: boolean
    warnings: string[]
    error: string
  }
  db: {
    connected: boolean
    db_kind: string
    db_target: string
    site_counts: Record<string, number>
    total_articles: number
    r18_count?: number
    error: string
  }
  config: AvdbSidecarConfig
}

export function getAvdbSidecarConfig() {
  return request<AvdbSidecarConfig>({
    url: '/config/avdb-sidecar',
    method: 'get',
  })
}

export interface AvdbSidecarCredentials {
  username: string
  password: string
  auto_managed: boolean
}

export function getAvdbSidecarCredentials() {
  return request<AvdbSidecarCredentials>({
    url: '/config/avdb-sidecar/credentials',
    method: 'get',
  })
}

export function saveAvdbSidecarConfig(data: AvdbSidecarSavePayload) {
  return request<AvdbSidecarConfig>({
    url: '/config/avdb-sidecar',
    method: 'post',
    data,
  })
}

export function testAvdbSidecarConfig(data?: AvdbSidecarSavePayload) {
  return request<AvdbSidecarTestResult>({
    url: '/config/avdb-sidecar/test',
    method: 'post',
    data: data ?? {},
  })
}

export function triggerAvdbSidecarOta(data?: AvdbSidecarSavePayload) {
  return request<AvdbOtaResult>({
    url: '/config/avdb-sidecar/ota',
    method: 'post',
    data: data ?? {},
  })
}

export function triggerAvdbSidecarR18Sync(data?: AvdbSidecarSavePayload) {
  return request<AvdbR18SyncResult>({
    url: '/config/avdb-sidecar/r18-sync',
    method: 'post',
    data: data ?? {},
  })
}
