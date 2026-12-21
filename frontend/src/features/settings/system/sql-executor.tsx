import { useMemo, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Database, Play, RefreshCw, Search, Trash2, Wrench } from 'lucide-react'
import { toast } from 'sonner'
import {
  dropSqlTable,
  executeSql,
  fetchSqlTables,
  syncSqlSchema,
  type SqlExecuteResult,
  type SqlSchemaDriftItem,
} from '@/api/sql.ts'
import { Badge } from '@/components/ui/badge.tsx'
import { Button } from '@/components/ui/button.tsx'
import { Input } from '@/components/ui/input.tsx'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select.tsx'
import { Textarea } from '@/components/ui/textarea.tsx'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table.tsx'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/alert-dialog.tsx'

function getDriftBadgeVariant(item: SqlSchemaDriftItem): 'default' | 'secondary' | 'destructive' | 'outline' {
  if (item.applied) return 'default'
  if (item.kind.includes('mismatch') || item.kind.startsWith('extra_')) return 'destructive'
  if (item.kind.startsWith('missing_')) return 'secondary'
  return 'outline'
}

export function SqlExecutor() {
  const [sql, setSql] = useState('')
  const [maxRows, setMaxRows] = useState('200')
  const [selectedTable, setSelectedTable] = useState('')
  const [result, setResult] = useState<SqlExecuteResult | null>(null)
  const [schemaDrift, setSchemaDrift] = useState<SqlSchemaDriftItem[] | null>(null)

  const { data: tableData, refetch: refetchTables, isFetching: tablesLoading } = useQuery({
    queryKey: ['sql-tables'],
    queryFn: async () => {
      const res = await fetchSqlTables()
      return res.data
    },
  })

  const executeMutation = useMutation({
    mutationFn: async () => {
      const trimmed = sql.trim()
      if (!trimmed) {
        throw new Error('请输入 SQL 语句')
      }

      const maxRowsValue = Number(maxRows)
      return executeSql({
        sql: trimmed,
        max_rows: Number.isNaN(maxRowsValue) ? undefined : maxRowsValue,
      })
    },
    onSuccess: (res) => {
      if (res.code !== 0) return
      setResult(res.data)
      toast.success(res.message || 'SQL 执行成功')
    },
    onError: (error: Error) => {
      toast.error(error.message || 'SQL 执行失败')
    },
  })

  const schemaCheckMutation = useMutation({
    mutationFn: async () => syncSqlSchema({ apply: false }),
    onSuccess: (res) => {
      if (res.code !== 0) return
      setSchemaDrift(res.data || [])
      toast.success(res.message || '数据库结构检查完成')
    },
    onError: (error: Error) => {
      toast.error(error.message || '数据库结构检查失败')
    },
  })

  const schemaApplyMutation = useMutation({
    mutationFn: async () => syncSqlSchema({ apply: true }),
    onSuccess: async (res) => {
      if (res.code !== 0) return
      setSchemaDrift(res.data || [])
      toast.success(res.message || '数据库结构修复完成')
      await refetchTables()
    },
    onError: (error: Error) => {
      toast.error(error.message || '数据库结构修复失败')
    },
  })

  const dropMutation = useMutation({
    mutationFn: async () => {
      if (!selectedTable) {
        throw new Error('请选择需要删除的表')
      }
      return dropSqlTable(selectedTable, true)
    },
    onSuccess: async (res) => {
      if (res.code !== 0) return
      toast.success(res.message || '表已删除')
      setSelectedTable('')
      await refetchTables()
    },
    onError: (error: Error) => {
      toast.error(error.message || '删除失败')
    },
  })

  // eslint-disable-next-line react-hooks/preserve-manual-memoization
  const columns = useMemo(() => {
    if (result?.columns?.length) return result.columns
    if (result?.rows?.length) return Object.keys(result.rows[0] ?? {})
    return []
  }, [result?.columns, result?.rows])

  const rows = result?.rows ?? []
  const hasRows = rows.length > 0

  const schemaSummary = useMemo(() => {
    const items = schemaDrift || []
    return {
      total: items.length,
      applied: items.filter((item) => item.applied).length,
      missing: items.filter((item) => item.kind.startsWith('missing_')).length,
      mismatch: items.filter((item) => item.kind.includes('mismatch')).length,
      extra: items.filter((item) => item.kind.startsWith('extra_')).length,
    }
  }, [schemaDrift])

  return (
    <div className='space-y-4'>
      <div className='flex flex-wrap items-end gap-3'>
        <div className='w-full sm:flex-1'>
          <label className='text-sm font-medium'>SQL 语句</label>
          <Textarea
            value={sql}
            onChange={(event) => setSql(event.target.value)}
            placeholder='例如：SELECT * FROM movie LIMIT 10;'
            className='mt-2 min-h-35'
          />
        </div>
        <div className='w-full sm:w-40'>
          <label className='text-sm font-medium'>返回行数</label>
          <Input
            type='number'
            min={1}
            max={1000}
            value={maxRows}
            onChange={(event) => setMaxRows(event.target.value)}
            className='mt-2'
          />
        </div>
        <Button
          type='button'
          onClick={() => executeMutation.mutate()}
          disabled={executeMutation.isPending}
        >
          <Play />
          执行 SQL
        </Button>
      </div>

      <div className='space-y-3 rounded-lg border p-4'>
        <div className='flex flex-wrap items-center justify-between gap-3'>
          <div className='space-y-1'>
            <div className='flex items-center gap-2 text-sm font-medium'>
              <Wrench className='h-4 w-4 text-primary' />
              结构检查与修复
            </div>
            <p className='text-xs text-muted-foreground'>
              基于当前 SQLAlchemy model 检查数据库结构漂移。修复模式只会自动补齐缺失表、缺失字段、缺失索引和命名唯一约束。
            </p>
          </div>
          <div className='flex flex-wrap gap-2'>
            <Button
              type='button'
              variant='outline'
              onClick={() => schemaCheckMutation.mutate()}
              disabled={schemaCheckMutation.isPending || schemaApplyMutation.isPending}
            >
              <Search />
              检查结构
            </Button>
            <Button
              type='button'
              onClick={() => schemaApplyMutation.mutate()}
              disabled={schemaCheckMutation.isPending || schemaApplyMutation.isPending}
            >
              <Wrench />
              执行修复
            </Button>
          </div>
        </div>

        {schemaDrift ? (
          <div className='space-y-3'>
            <div className='flex flex-wrap gap-2'>
              <Badge variant='outline'>共 {schemaSummary.total} 项</Badge>
              <Badge variant='default'>已应用 {schemaSummary.applied}</Badge>
              <Badge variant='secondary'>缺失 {schemaSummary.missing}</Badge>
              <Badge variant='destructive'>不一致 {schemaSummary.mismatch + schemaSummary.extra}</Badge>
            </div>

            {schemaDrift.length > 0 ? (
              <div className='rounded-md border'>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className='w-28'>状态</TableHead>
                      <TableHead className='w-48'>类型</TableHead>
                      <TableHead className='w-56'>对象</TableHead>
                      <TableHead>详情</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {schemaDrift.map((item, index) => (
                      <TableRow key={`${item.kind}-${item.table}-${item.name}-${index}`}>
                        <TableCell>
                          <Badge variant={getDriftBadgeVariant(item)}>
                            {item.applied ? '已执行' : '已发现'}
                          </Badge>
                        </TableCell>
                        <TableCell className='font-mono text-xs'>{item.kind}</TableCell>
                        <TableCell className='font-mono text-xs'>{item.table}.{item.name}</TableCell>
                        <TableCell>
                          <div className='space-y-1'>
                            {item.detail ? (
                              <div className='text-xs text-muted-foreground'>{item.detail}</div>
                            ) : null}
                            {item.sql ? (
                              <pre className='overflow-x-auto rounded bg-muted/40 p-2 text-[11px] whitespace-pre-wrap break-all'>
                                {item.sql}
                              </pre>
                            ) : null}
                          </div>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            ) : (
              <div className='rounded-md border border-dashed p-4 text-sm text-muted-foreground'>
                未发现结构漂移。
              </div>
            )}
          </div>
        ) : null}
      </div>

      <div className='rounded-lg border p-4 space-y-3'>
        <div className='flex flex-wrap items-center gap-3'>
          <div className='flex items-center gap-2 text-sm font-medium'>
            <Database className='h-4 w-4 text-primary' />
            快捷删表
          </div>
          <Button
            type='button'
            variant='outline'
            size='sm'
            onClick={() => refetchTables()}
            disabled={tablesLoading}
          >
            <RefreshCw />
            刷新列表
          </Button>
        </div>

        <div className='flex flex-wrap items-center gap-3'>
          <Select
            value={selectedTable || 'none'}
            onValueChange={(value) =>
              setSelectedTable(value === 'none' ? '' : value)
            }
          >
            <SelectTrigger className='w-64'>
              <SelectValue placeholder='选择要删除的表' />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value='none'>请选择表</SelectItem>
              {(tableData || []).map((tableName) => (
                <SelectItem key={tableName} value={tableName}>
                  {tableName}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <AlertDialog>
            <AlertDialogTrigger asChild>
              <Button
                type='button'
                variant='destructive'
                disabled={!selectedTable || dropMutation.isPending}
              >
                <Trash2 />
                删除表
              </Button>
            </AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>确认删除表</AlertDialogTitle>
                <AlertDialogDescription>
                  将永久删除表 {selectedTable || ''} 及其数据，且不可恢复。系统会按当前 model 自动重建缺失表结构，但不会恢复历史数据。
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>取消</AlertDialogCancel>
                <AlertDialogAction onClick={() => dropMutation.mutate()}>
                  确认删除
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </div>
      </div>

      {result ? (
        <div className='space-y-2'>
          <div className='text-sm text-muted-foreground'>
            {result.statement_type === 'query'
              ? `已返回 ${result.row_count ?? 0} 行${result.truncated ? '（已截断）' : ''}`
              : `影响行数：${result.row_count ?? 0}`}
          </div>
          {hasRows && columns.length > 0 ? (
            <Table>
              <TableHeader>
                <TableRow>
                  {columns.map((column) => (
                    <TableHead key={column}>{column}</TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((row, rowIndex) => (
                  <TableRow key={rowIndex}>
                    {columns.map((column) => (
                      <TableCell key={`${rowIndex}-${column}`}>
                        {String(row[column] ?? '')}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
