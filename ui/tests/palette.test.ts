// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

// Colours come from the theme tokens through tones (`lib/tone.ts`), so light and dark follow the theme: a raw Tailwind
// palette class (`text-red-600`, `dark:bg-green-500/20`) anywhere outside the shadcn primitives is one that doesn't.
const ROOT = fileURLToPath(new URL('..', import.meta.url))
const UTILITIES =
  'text|bg|border(?:-[xytrblse])?|ring(?:-offset)?|inset-ring|inset-shadow|outline|fill|stroke|from|via|to|decoration|divide|shadow|accent|caret|placeholder'
const COLOURS =
  'red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|slate|gray|zinc|neutral|stone'
// A palette shade, white or black, or a colour written out: an arbitrary `[#…]` value or a colour function.
const PALETTE = new RegExp(
  `(?<![\\w-])(?:${UTILITIES})-(?:(?:${COLOURS})-\\d{2,3}|white|black)\\b|\\[#[0-9a-fA-F]{3,8}\\]|\\b(?:oklch|rgba?|hsla?)\\(`,
  'g'
)
// The theme's tokens and the charts' series colours are where colours are written out.
const OWNERS = [join('src', 'style.css'), join('src', 'lib', 'utils.ts')]

function sources(dir: string): string[] {
  return readdirSync(dir, { recursive: true, encoding: 'utf8' })
    .filter(path => /\.(vue|ts|css)$/.test(path) && !path.startsWith(join('components', 'ui')))
    .map(path => join(dir, path))
}

describe('the colours of the UI', () => {
  it('come from tones and theme tokens, never raw palette classes', () => {
    const found = sources(join(ROOT, 'src'))
      .filter(file => !OWNERS.includes(relative(ROOT, file)))
      .flatMap(file =>
        [...readFileSync(file, 'utf8').matchAll(PALETTE)].map(
          match => `${relative(ROOT, file)}: ${match[0]}`
        )
      )

    expect(found).toEqual([])
  })

  it.each([
    ['text-red-600', true],
    ['dark:bg-green-500/20', true],
    ['border-l-amber-400', true],
    ['hover:ring-offset-sky-300', true],
    ['text-destructive', false],
    ['bg-muted', false],
    ['text-2xl', false],
    ['context-red-500', false],
    ['text-white', true],
    ['bg-black/50', true],
    ['border-s-red-500', true],
    ['inset-ring-blue-400', true],
    ['bg-[#ef4444]', true],
    ['color: oklch(0.6 0.2 25)', true],
    ['<template #add>', false],
    ['text-whitespace', false],
  ])('recognise %s as a palette class: %s', (cls, expected) => {
    expect(new RegExp(PALETTE.source).test(cls)).toBe(expected)
  })
})
