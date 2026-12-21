import { request } from '@/api/request.ts'

export interface SqlExecutePayload {
  sql: string
  max_rows?: number
}

export interface SqlExecuteResult {
  columns?: string[]
  rows?: Array<Record<string, unknown>>
  row_count?: number
  truncated?: boolean
  statement_type?: 'query' | 'non_query'
}

export interface SqlSchemaSyncPayload {
  apply?: boolean
}

export interface SqlSchemaDriftItem {
  kind: string
  table: string
  name: string
  detail?: string
  sql?: string | null
  applied?: boolean
}

export function executeSql(payload: SqlExecutePayload) {
  return request<SqlExecuteResult>({
    url: '/sql/execute',
    method: 'post',
    data: payload,
  })
}

export function syncSqlSchema(payload: SqlSchemaSyncPayload = {}) {
  return request<SqlSchemaDriftItem[]>({
    url: '/sql/schema-sync',
    method: 'post',
    data: payload,
  })
}

export function fetchSqlTables() {
  return request<string[]>({
    url: '/sql/tables',
    method: 'get',
  })
}

export function dropSqlTable(tableName: string, cascade = true) {
  return request({
    url: `/sql/tables/${tableName}`,
    method: 'delete',
    params: { cascade },
  })
}
