import { mount, RouterLinkStub } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import Header from '@/components/layout/Header.vue'
import type { BreadcrumbEntry } from '@/router'

const crumbs = ref<BreadcrumbEntry[]>([])
const mode = ref('light')

vi.mock('vue-router', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => ({}),
}))
vi.mock('@/router', () => ({ resolveBreadcrumbs: () => crumbs.value }))
vi.mock('@vueuse/core', async importOriginal => ({
  ...(await importOriginal<typeof import('@vueuse/core')>()),
  useColorMode: () => mode,
}))

const stubs = { RouterLink: RouterLinkStub, NotificationsList: true, SidebarTrigger: true }

function mountHeader() {
  return mount(Header, { global: { stubs } })
}

const themeToggle = (wrapper: ReturnType<typeof mountHeader>) =>
  wrapper.get('button[aria-label^="Switch to"]')

beforeEach(() => {
  crumbs.value = []
  mode.value = 'light'
})

describe('the header', () => {
  it("shows the page's breadcrumbs, each but the page itself a link", () => {
    crumbs.value = [
      { label: 'Applications', to: '/applications' },
      { label: 'demo', to: { path: '/applications', query: { project: 'demo' } } },
      { label: 'web', to: '/applications/demo/web' },
      { label: 'Builds' },
    ]
    const wrapper = mountHeader()

    const links = wrapper.findAllComponents(RouterLinkStub)
    expect(links.map(link => [link.text(), link.props('to')])).toEqual([
      ['Applications', '/applications'],
      ['demo', { path: '/applications', query: { project: 'demo' } }],
      ['web', '/applications/demo/web'],
    ])
    expect(wrapper.get('[aria-current="page"]').text()).toBe('Builds')
    expect(wrapper.get('h1').text()).toBe('Builds')
  })

  it('keeps only the parent and the page on a phone, and every crumb from md up', () => {
    crumbs.value = [
      { label: 'Applications', to: '/applications' },
      { label: 'demo', to: '/applications?project=demo' },
      { label: 'web', to: '/applications/demo/web' },
      { label: 'Builds' },
    ]
    const items = mountHeader().findAll('[data-slot="breadcrumb-item"]')

    expect(items.map(item => [item.text(), item.classes('max-md:hidden')])).toEqual([
      ['Applications', true],
      ['demo', true],
      ['web', false],
      ['Builds', false],
    ])
  })

  it('shows a breadcrumb with nowhere to go as plain text', () => {
    crumbs.value = [{ label: 'Settings' }, { label: 'S3' }]
    const wrapper = mountHeader()

    expect(wrapper.findAllComponents(RouterLinkStub)).toHaveLength(0)
    expect(wrapper.text()).toContain('Settings')
    expect(wrapper.get('[aria-current="page"]').text()).toBe('S3')
  })

  it('switches between light and dark, naming the mode it switches to', async () => {
    const wrapper = mountHeader()
    expect(themeToggle(wrapper).attributes('aria-label')).toBe('Switch to dark mode')

    await themeToggle(wrapper).trigger('click')
    expect(mode.value).toBe('dark')
    expect(themeToggle(wrapper).attributes('aria-label')).toBe('Switch to light mode')

    await themeToggle(wrapper).trigger('click')
    expect(mode.value).toBe('light')
  })
})
