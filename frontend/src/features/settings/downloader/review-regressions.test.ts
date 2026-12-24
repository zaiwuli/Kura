import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, it } from 'node:test'

describe('reviewed settings and extraction contracts', () => {
  it('keeps the per-directory auto_extract flag in the save-path schema', () => {
    const source = readFileSync(
      new URL('./cloudnas.tsx', import.meta.url),
      'utf8'
    )
    assert.match(source, /auto_extract:\s*z\.boolean\(\)\.optional\(\)/)
  })

  it('uses non-submit buttons for save-path editing and help', () => {
    const source = readFileSync(
      new URL('./path-input-list.tsx', import.meta.url),
      'utf8'
    )
    const buttons = source.match(
      /<(?:Button|button)\b[^>]*?(?=\s(?:size|className|variant)=)/g
    )
    assert.equal(buttons?.length, 3)
    for (const button of buttons ?? []) {
      assert.match(button, /type='button'/)
    }
    assert.doesNotMatch(source, /bg-background\/20|backdrop-blur-lg/)
  })

  it('refreshes active tasks with the active filter and guards nested storage fields', () => {
    const source = readFileSync(
      new URL('../../p115-extract/index.tsx', import.meta.url),
      'utf8'
    )
    assert.match(source, /status: filter === 'active' \? 'active' : filter/)
    assert.doesNotMatch(source, /storage\?\.(?:governor|mount_mapping)\./)
    assert.match(source, /storage\?\.governor\?\.circuit_open/)
    assert.match(source, /storage\?\.mount_mapping\?\.p115_path/)
  })
})
