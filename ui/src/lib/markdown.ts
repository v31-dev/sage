import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'

const md = new MarkdownIt({ html: true, linkify: true, breaks: false })
md.renderer.rules.link_open = (tokens, idx, options, _env, self) => {
  const token = tokens[idx]
  token?.attrSet('target', '_blank')
  token?.attrSet('rel', 'noreferrer')
  return self.renderToken(tokens, idx, options)
}

// GitHub alerts: a quote that starts with [!NOTE], [!TIP], [!IMPORTANT], [!WARNING] or [!CAUTION].
const ALERT_MARKER = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*/i
md.core.ruler.after('inline', 'github-alerts', state => {
  const tokens = state.tokens
  for (let i = 0; i + 2 < tokens.length; i++) {
    if (tokens[i]?.type !== 'blockquote_open' || tokens[i + 1]?.type !== 'paragraph_open') continue
    const children = tokens[i + 2]?.children
    const first = children?.[0]
    const match = first?.type === 'text' ? ALERT_MARKER.exec(first.content) : null
    if (!children || !first || !match) continue
    const kind = match[1]!.toLowerCase()
    first.content = first.content.slice(match[0].length)
    if (!first.content) children.splice(0, children[1]?.type === 'softbreak' ? 2 : 1)
    tokens[i]!.attrJoin('class', `markdown-alert markdown-alert-${kind}`)
    const title = new state.Token('html_block', '', 0)
    title.content = `<p class="markdown-alert-title">${kind[0]!.toUpperCase()}${kind.slice(1)}</p>\n`
    tokens.splice(i + 1, 0, title)
  }
})

const SANITIZE_CONFIG = {
  USE_PROFILES: { html: true },
  FORBID_TAGS: ['img', 'picture', 'source', 'video', 'audio', 'track'],
  FORBID_ATTR: ['src', 'srcset', 'poster', 'background', 'style'],
  ADD_ATTR: ['target'],
}

// Markdown as GitHub writes release notes (raw HTML allowed, GitHub alerts), as sanitized HTML whose links open in a
// new tab without embedded media or external resource loads.
export function renderMarkdown(body: string): string {
  return DOMPurify.sanitize(md.render(body), SANITIZE_CONFIG)
}
