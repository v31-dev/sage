// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

// A form's own buttons stack full-width on a phone, the primary on top (ui/AGENTS.md › Conventions): a right-aligned
// row of two or more buttons is laid out as `DialogFooter` lays its out, `flex-col-reverse` until `sm:flex-row`.
const ROOT = fileURLToPath(new URL('..', import.meta.url))
const ROW = /<div\b[^>]*\bclass="([^"]*\bjustify-end\b[^"]*)"[^>]*>/g
const BUTTON = /<(?:Button|ActionButton|ConfirmationButton)\b/g

function components(dir: string): string[] {
  return readdirSync(dir, { recursive: true, encoding: 'utf8' })
    .filter(path => path.endsWith('.vue') && !path.startsWith(join('components', 'ui')))
    .map(path => join(dir, path))
}

// The markup inside the `<div>` that opens at `start`, up to its own closing tag.
function inside(source: string, start: number): string {
  let depth = 1
  let at = start
  while (depth > 0) {
    const open = source.indexOf('<div', at)
    const close = source.indexOf('</div>', at)
    if (close === -1) return source.slice(start)
    if (open !== -1 && open < close) {
      depth++
      at = open + 4
    } else {
      depth--
      at = close + 6
    }
  }
  return source.slice(start, at)
}

describe('form button rows', () => {
  it('stack full-width on a phone, the primary on top', () => {
    const found = components(join(ROOT, 'src')).flatMap(file => {
      const source = readFileSync(file, 'utf8')
      return [...source.matchAll(ROW)]
        .filter(row => [...inside(source, row.index + row[0].length).matchAll(BUTTON)].length >= 2)
        .filter(row => !/\bflex-col-reverse\b/.test(row[1]!) || !/\bsm:flex-row\b/.test(row[1]!))
        .map(row => `${relative(ROOT, file)}: ${row[0]}`)
    })

    expect(found).toEqual([])
  })
})
