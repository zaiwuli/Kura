import { request } from './request'

interface User {
  username: string
  access_token: string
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

export function register(data: { username: string; password: string }) {
  return request({
    url: '/users/',
    method: 'post',
    data,
  })
}

export function update_user(data: { username: string; password: string }) {
  return request({
    url: '/users/',
    method: 'put',
    data,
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
    url: '/users/reset',
    method: 'delete',
    params: { token },
  })
}
