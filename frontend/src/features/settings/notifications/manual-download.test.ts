import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, it } from 'node:test'

const readSource = (file: string) =>
  readFileSync(new URL(`./components/${file}`, import.meta.url), 'utf8')

describe('manual link download notification contracts', () => {
  it('documents the independent event, settings and all payload variables', () => {
    const docs = readSource('template-docs.tsx')
    for (const fragment of [
      "| 'manual_download'",
      'manual_download_enable',
      'manual_download_template',
      'manual_download: {',
    ]) {
      assert.ok(docs.includes(fragment), `missing ${fragment}`)
    }
    for (const key of [
      'manual_link_name',
      'manual_link',
      'manual_link_preview',
      'download_client',
      'download_save_path',
      'auto_extract_enabled',
      'message',
    ]) {
      assert.ok(
        docs.includes(`key: '${key}'`),
        `missing documentation for ${key}`
      )
    }
    const template = docs.match(
      /export const manualDownloadTemplate = `([^`]+)`/
    )?.[1]
    assert.ok(template)
    for (const variable of [
      'manual_link_name',
      'manual_link_preview or manual_link',
      'download_client',
      'download_save_path',
      'auto_extract_enabled',
    ]) {
      assert.ok(template.includes(`{{ ${variable} }}`))
    }
    assert.ok(!template.includes('article_'))
    assert.ok(
      docs.includes('网页手动输入链接、iOS 快捷指令离线导入或 TG Bot 直发链接')
    )
  })

  for (const file of ['telegram-form.tsx', 'wechat-form.tsx']) {
    describe(file, () => {
      it('validates and persists independent settings with enabled defaults', () => {
        const source = readSource(file)
        for (const fragment of [
          'manual_download_enable: z.boolean()',
          'manual_download_template: z.string()',
          'manual_download_enable: true',
          'manual_download_template: manualDownloadTemplate',
          "name='manual_download_enable'",
          "name='manual_download_template'",
          'form.reset({ ...DEFAULT_VALUES, ...data })',
          'postConfig(CONFIG_KEY, values as never)',
        ]) {
          assert.ok(source.includes(fragment), `missing ${fragment}`)
        }
      })

      it('provides event documentation and restores its own default template', () => {
        const source = readSource(file)
        for (const fragment of [
          "title='手动链接下载推送'",
          "eventName='manual_download'",
          "active={activeTemplateDoc === 'manual_download'}",
          'NotificationTemplateDocsPopoverContent eventName={eventName}',
          'NotificationTemplateDocsPanel eventName={activeTemplateDoc}',
        ]) {
          assert.ok(source.includes(fragment), `missing ${fragment}`)
        }
        const compact = source
          .split(String.fromCharCode(10))
          .map((line) => line.trim())
          .join('')
        assert.ok(
          compact.includes(
            "handleResetTemplate('manual_download_template','手动链接下载模板')"
          )
        )
        assert.ok(
          compact.includes(
            'const DEFAULT_TEMPLATES = {manual_download_template: manualDownloadTemplate,'
          )
        )
      })
    })
  }
})
