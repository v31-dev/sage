// @vitest-environment jsdom
// DOMPurify needs a DOM it supports; happy-dom mangles its output, so sanitizing is tested under jsdom.
import { describe, expect, it } from 'vitest'
import { renderMarkdown } from '@/lib/markdown'

describe('renderMarkdown sanitizing', () => {
  it('removes scripts, event handlers and script links, keeping the rest', () => {
    const container = document.createElement('div')
    container.innerHTML = renderMarkdown(
      '<script>alert(1)</script>\n\n<img src="x" onerror="alert(2)"> <b onclick="x()">bold</b> [link](javascript:alert(3))\n\n> [!WARNING]\n> Kept.'
    )

    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('img')?.getAttribute('onerror')).toBeNull()
    expect(container.querySelector('b')?.getAttribute('onclick')).toBeNull()
    expect(container.querySelector('b')?.textContent).toBe('bold')
    expect(container.querySelector('a[href^="javascript"]')).toBeNull()
    expect(container.querySelector('blockquote.markdown-alert-warning')?.textContent).toContain(
      'Kept.'
    )
  })
})
