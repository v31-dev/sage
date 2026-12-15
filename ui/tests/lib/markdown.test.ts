import { describe, expect, it, vi } from 'vitest'
import { renderMarkdown } from '@/lib/markdown'

// DOMPurify mangles markup under happy-dom (it drops blockquotes and keeps event handlers), so these tests check Sage's
// own rendering rules with it passing the HTML through; sanitizing is tested under jsdom (markdown.sanitize.test.ts).
vi.mock('dompurify', () => ({ default: { sanitize: (html: string) => html } }))

// The rendered HTML as a document fragment, to read by selector.
function rendered(body: string) {
  const container = document.createElement('div')
  container.innerHTML = renderMarkdown(body)
  return container
}

describe('renderMarkdown', () => {
  it('renders nothing for an empty body', () => {
    expect(renderMarkdown('')).toBe('')
  })

  it('opens every link in a new tab, bare addresses included', () => {
    const links = [
      ...rendered('[notes](https://example.test/a) and https://example.test/b').querySelectorAll(
        'a'
      ),
    ]

    expect(links.map(link => [link.href, link.target, link.rel])).toEqual([
      ['https://example.test/a', '_blank', 'noreferrer'],
      ['https://example.test/b', '_blank', 'noreferrer'],
    ])
  })

  it('keeps the raw HTML release notes use, such as a collapsible block', () => {
    const details = rendered(
      '<details><summary>Technical notes</summary>\n\nMore\n\n</details>'
    ).querySelector('details')

    expect(details?.querySelector('summary')?.textContent).toBe('Technical notes')
    expect(details?.textContent).toContain('More')
  })

  it('turns a GitHub alert into a titled, classed quote without its marker', () => {
    const quote = rendered('> [!WARNING]\n> Take a backup first.').querySelector('blockquote')!

    expect(quote.className).toBe('markdown-alert markdown-alert-warning')
    expect(quote.querySelector('.markdown-alert-title')?.textContent).toBe('Warning')
    expect(quote.textContent).not.toContain('[!WARNING]')
    expect(quote.textContent).toContain('Take a backup first.')
  })

  it('keeps the text of an alert written on the marker line', () => {
    const quote = rendered('> [!note] Read this.').querySelector('blockquote')!

    expect(quote.querySelector('.markdown-alert-title')?.textContent).toBe('Note')
    expect(quote.textContent).toContain('Read this.')
  })

  it('leaves an ordinary quote alone', () => {
    const quote = rendered('> Just a quote.').querySelector('blockquote')!

    expect(quote.className).toBe('')
    expect(quote.querySelector('.markdown-alert-title')).toBeNull()
  })
})
