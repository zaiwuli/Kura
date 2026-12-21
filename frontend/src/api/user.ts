import { request } from './request'

export interface User {
  username: string
  access_token: string
}

export interface UpdateCheckInfo {
  current_version: string
  latest_version: string | null
  latest_pushed_at: string | null
  checked_at: string
  has_update: boolean
  comparable: boolean
  docker_hub_url: string
  pull_command: string | null
  error: string | null
  cached: boolean
  release_notes_version: string | null
  release_notes: string[]
  release_notes_url: string | null
  release_metadata_url: string
  release_repository_url: string
  release_metadata_matches_latest: boolean | null
}

export function login(data: { username: string; password: string }) {
  return request<User>({
    url: '/users/login',
    method: 'post',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
    },
    data: data,
  })
}

export function register(params: { username: string; password: string }) {
  return request({
    url: '/users/',
    method: 'post',
    params,
  })
}

export function update_user(params: { username: string; password: string }) {
  return request({
    url: '/users/',
    method: 'put',
    params,
  })
}

export function getResetToken() {
  return request({
    url: '/users/reset-token',
    method: 'get',
  })
}

export function clearUser(token: string) {
  return request({
    url: `/users/reset?token=${token}`,
    method: 'delete',
  })
}

export function getVersion() {
  return request<string>({
    url: `/users/version`,
    method: 'get',
  })
}

export function checkUpdate(forceRefresh = false) {
  return request<UpdateCheckInfo>({
    url: `/users/check-update`,
    method: 'get',
    params: {
      force_refresh: forceRefresh,
    },
  })
}
