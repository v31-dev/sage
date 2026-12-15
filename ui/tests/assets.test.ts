// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

// The manager's CSP allows its own origin only (ui/AGENTS.md › CSP & assets): icons come from @lucide/vue, bundled, and
// nothing is loaded from another site. The shadcn primitives are scanned too, since `shadcn add` writes them and lint
// skips them.
const ROOT = fileURLToPath(new URL('..', import.meta.url))
const LOADED_ELSEWHERE =
  /<(?:script|link|img|source|iframe|video|audio)\b[^>]*\b(?:src|href|srcset)="https?:\/\/[^"]*"|@import\s+(?:url\()?['"]?https?:\/\/|url\(\s*['"]?https?:\/\//g

function files(): string[] {
  const src = join(ROOT, 'src')
  return [
    join(ROOT, 'index.html'),
    ...readdirSync(src, { recursive: true, encoding: 'utf8' })
      .filter(path => /\.(vue|ts|css|html)$/.test(path))
      .map(path => join(src, path)),
  ]
}

describe('the assets of the UI', () => {
  it('bundle their icons from @lucide/vue', () => {
    const found = files().filter(file => readFileSync(file, 'utf8').includes('lucide-vue-next'))

    expect(found.map(file => relative(ROOT, file))).toEqual([])
  })

  it('load nothing from another site', () => {
    const found = files().flatMap(file =>
      [...readFileSync(file, 'utf8').matchAll(LOADED_ELSEWHERE)].map(
        match => `${relative(ROOT, file)}: ${match[0]}`
      )
    )

    expect(found).toEqual([])
  })

  it.each([
    ['<script src="https://cdn.example/x.js"></script>', true],
    ['<img class="a" src="http://example.test/a.png">', true],
    ['<link rel="stylesheet" href="https://fonts.example/css">', true],
    ["@import url('https://fonts.example/css');", true],
    ['background: url(https://example.test/a.png)', true],
    ['<a href="https://github.com/x">', false],
    ['<img src="/logo.svg">', false],
  ])('recognise %s as loaded from another site: %s', (text, expected) => {
    expect(new RegExp(LOADED_ELSEWHERE.source).test(text)).toBe(expected)
  })
})
