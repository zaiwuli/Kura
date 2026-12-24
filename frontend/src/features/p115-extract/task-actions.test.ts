import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, it } from 'node:test'

const page = readFileSync(new URL('./index.tsx', import.meta.url), 'utf8')
const row = page
  .slice(page.indexOf('<article'), page.indexOf('</article>'))
  .replace(/\s+/g, '')
const handler = page.slice(
  page.indexOf('const runTaskAction'),
  page.indexOf('const saveSettings')
)

describe('115 extraction task row', () => {
  it('only offers cancel on nonterminal tasks', () => {
    assert.ok(
      row.includes(
        "{!['completed','failed','cancelled'].includes(task.status)&&(<Button"
      )
    )
    assert.ok(
      row.includes(
        "runTaskAction('取消',()=>cancelP115Task(task.id))}>×</Button>)}"
      )
    )
    assert.equal(row.match(/title='取消'/g)?.length, 1)
  })

  it('retries failed and cancelled tasks and keeps the separate password input', () => {
    assert.ok(
      row.includes("{['failed','cancelled'].includes(task.status)&&(<Button")
    )
    assert.ok(
      row.includes(
        "runTaskAction('重试',()=>retryP115Task(task.id))}>重试</Button>)}"
      )
    )
    assert.ok(row.includes("task.status==='need_password'?"))
    assert.ok(
      row.includes(
        "runTaskAction('重试',()=>retryP115Task(task.id,taskPasswords[task.id]))"
      )
    )
  })

  it('reports action results once and refreshes the list on success', () => {
    assert.ok(row.includes("runTaskAction('删除',()=>deleteP115Task(task.id))"))
    assert.match(
      handler,
      /if \(r.code === 0\) \{\s*toast.success\(r.message \|\| .*\)\s*await refreshTasks\(\)/
    )
    assert.match(handler, /else \{\s*toast.error\(r.message \|\|/)
    assert.match(handler, /catch \{\s*toast.error\(/)
    const api = readFileSync(
      new URL('../../api/p115-extract.ts', import.meta.url),
      'utf8'
    )
    const actions = api.slice(
      api.indexOf('export const retryP115Task'),
      api.indexOf('export const triggerP115Scan')
    )
    assert.equal(actions.match(/showErrorToast: false/g)?.length, 3)
  })
})
