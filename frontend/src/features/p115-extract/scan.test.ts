import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, it } from 'node:test'

const page = readFileSync(new URL('./index.tsx', import.meta.url), 'utf8')
const dialog = readFileSync(
  new URL('./components/scan-dialog.tsx', import.meta.url),
  'utf8'
)
const api = readFileSync(
  new URL('../../api/p115-extract.ts', import.meta.url),
  'utf8'
)

describe('115 scan interface contracts', () => {
  it('opens a confirmation dialog and reuses the 115 directory picker', () => {
    assert.ok(page.includes('onClick={() => setScanOpen(true)}'))
    assert.match(page, /<P115ScanDialog/)
    assert.match(page, /<P115FolderPickerDialog/)
    assert.match(dialog, /<P115FolderPickerDialog/)
    assert.match(dialog, /<DialogContent>/)
    assert.ok(!dialog.includes('bg-background/40'))
    assert.ok(!dialog.includes('DialogOverlay'))
    assert.ok(dialog.includes('open={!picking}'))
  })

  it('offers depths zero through five and sends an explicit selected target', () => {
    assert.ok(dialog.includes('[0, 1, 2, 3, 4, 5]'))
    assert.ok(dialog.includes('cid: directory.cid || undefined'))
    assert.ok(dialog.includes('path: directory.path || undefined'))
    assert.match(dialog, /max_depth: depth/)
    assert.match(dialog, /data.truncated/)
    assert.ok(dialog.includes('await onScanned()'))
    assert.ok(page.includes('defaultDepth={settings.scan_max_depth ?? 3}'))
  })

  it('persists the policy target and allows restoring the mount mapping', () => {
    assert.match(page, /scan_dir: directory/)
    assert.ok(page.includes("scan_dir: { cid: '', name: '', path: '' }"))
    assert.match(page, /scan_max_depth: depth/)
    assert.ok(page.includes("p115_cid || ''"))
    assert.ok(api.includes('scan_dir?: P115DirRef'))
    assert.ok(api.includes('scan_max_depth?: number'))
    assert.ok(api.includes('truncated?: boolean'))
    assert.match(api, /method: 'post', data/)
  })
})
