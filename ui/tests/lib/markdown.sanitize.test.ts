// @vitest-environment jsdom
// DOMPurify needs a DOM it supports; happy-dom mangles its output, so sanitizing is tested under jsdom.
import { describe, expect, it } from 'vitest'
import { renderMarkdown } from '@/lib/markdown'

describe('renderMarkdown sanitizing', () => {
  it('removes scripts, event handlers and script links, keeping the rest', () => {
    const container = document.createElement('div')
    container.innerHTML = renderMarkdown(
      '<script>alert(1)</script>\n\n<b onclick="x()">bold</b> [link](javascript:alert(3))\n\n> [!WARNING]\n> Kept.'
    )

    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('b')?.getAttribute('onclick')).toBeNull()
    expect(container.querySelector('b')?.textContent).toBe('bold')
    expect(container.querySelector('a[href^="javascript"]')).toBeNull()
    expect(container.querySelector('blockquote.markdown-alert-warning')?.textContent).toContain(
      'Kept.'
    )
  })

  it('strips embedded media, svg and resource-loading attributes while keeping links and details', () => {
    const container = document.createElement('div')
    container.innerHTML = renderMarkdown(
      [
        '![Remote](https://example.test/remote.png) ![Relative](docs/local.png)',
        '<img src="https://example.test/raw.png" srcset="https://example.test/2x.png 2x" onerror="alert(1)">',
        '<picture><source srcset="https://example.test/p.webp"><img src="/logo.svg"></picture>',
        '<video src="https://example.test/v.mp4" poster="https://example.test/p.jpg"><track src="https://example.test/t.vtt"></video>',
        '<audio src="https://example.test/a.mp3"></audio>',
        '<svg><image href="https://example.test/s.png" /></svg>',
        '<input type="image" src="https://example.test/i.png">',
        '<table background="https://example.test/bg.png"><tr><td>Cell</td></tr></table>',
        '<div style="background-image: url(https://example.test/css.png)">Styled</div>',
        '<details><summary><h3 style="display:inline">Technical notes</h3></summary>\n\n[Release](https://github.com/example/sage)\n\n</details>',
      ].join('\n\n')
    )

    expect(container.querySelector('img, picture, source, video, audio, track, svg')).toBeNull()
    expect(container.querySelector('[src], [srcset], [poster], [background], [style]')).toBeNull()
    expect(container.querySelector('details summary h3')?.textContent).toBe('Technical notes')
    const link = container.querySelector('a')
    expect(link?.getAttribute('href')).toBe('https://github.com/example/sage')
    expect(link?.getAttribute('target')).toBe('_blank')
    expect(link?.getAttribute('rel')).toBe('noreferrer')
  })
})
