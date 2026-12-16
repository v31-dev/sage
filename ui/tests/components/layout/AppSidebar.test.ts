import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive, ref } from 'vue'
import AppSidebar from '@/components/layout/AppSidebar.vue'
import type { AppInfo, SettingSection, SettingState } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { worker } from '../../helpers/workers'

const route = reactive({ path: '/' })
const sidebar = { isMobile: ref(false), state: ref('expanded'), setOpenMobile: vi.fn() }
const mode = ref('light')

vi.mock('vue-router', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => route,
}))
vi.mock('@vueuse/core', async importOriginal => ({
  ...(await importOriginal<typeof import('@vueuse/core')>()),
  useColorMode: () => mode,
}))
// The shadcn sidebar primitives, as plain slots: what the sidebar puts in them is what is tested.
vi.mock('@/components/ui/sidebar', () => {
  const slot = { template: '<div><slot /></div>' }
  return {
    Sidebar: slot,
    SidebarContent: slot,
    SidebarFooter: slot,
    SidebarHeader: slot,
    SidebarMenu: slot,
    SidebarMenuItem: slot,
    SidebarGroup: { template: '<section data-group><slot /></section>' },
    SidebarGroupLabel: { template: '<h3><slot /></h3>' },
    SidebarMenuButton: {
      props: ['tooltip', 'isActive'],
      template: '<div data-item :data-tooltip="tooltip" :data-active="isActive"><slot /></div>',
    },
    useSidebar: () => sidebar,
  }
})

const stubs = {
  RouterLink: RouterLinkStub,
  ManagerLink: { props: ['name'], template: '<div data-manager>{{ name }}</div>' },
  StateIndicator: {
    props: { label: String, dot: Boolean },
    template: "<span :data-indicator=\"dot ? 'dot' : 'badge'\">{{ label }}</span>",
  },
}

function settings(states: Partial<Record<SettingSection, SettingState>>) {
  return Object.fromEntries(
    Object.entries(states).map(([section, state]) => [section, { state }])
  ) as AppInfo['settings']
}

function mountSidebar(info: Partial<AppInfo> = {}) {
  useAppStore().info = {
    name: 'manager',
    version: '1.0.0',
    latest_version: null,
    settings: null,
    ...info,
  } as AppInfo
  return mount(AppSidebar, { global: { stubs } })
}

type Sidebar = ReturnType<typeof mountSidebar>

const items = (wrapper: Sidebar) =>
  wrapper.findAll('[data-item]').map(item => ({
    name: item.text(),
    to: item.findComponent(RouterLinkStub).props('to'),
    active: item.attributes('data-active') === 'true',
    tooltip: item.attributes('data-tooltip'),
  }))

beforeEach(() => {
  setActivePinia(createPinia())
  route.path = '/'
  sidebar.isMobile.value = false
  sidebar.state.value = 'expanded'
  sidebar.setOpenMobile.mockReset()
  mode.value = 'light'
})

describe('the sidebar', () => {
  it('names the manager at its top', () => {
    expect(mountSidebar().get('[data-manager]').text()).toBe('manager')
  })

  it('lists each page under its group, linking to its address', () => {
    const wrapper = mountSidebar()

    expect(wrapper.findAll('h3').map(label => label.text())).toEqual(['Platform', 'Settings'])
    expect(items(wrapper).map(item => [item.name, item.to])).toEqual([
      ['Home', '/'],
      ['Applications', '/applications'],
      ['Domains', '/domains'],
      ['Requests', '/requests'],
      ['Workers', '/workers'],
      ['System', '/system'],
      ['Tasks', '/tasks'],
      ['Backups', '/backups'],
      ['Tailscale', '/tailscale'],
      ['Cloudflare', '/cloudflare'],
      ['S3', '/s3'],
      ['Notifications', '/notifications'],
    ])
  })

  it.each([
    ['/', ['Home']],
    ['/workers', ['Workers']],
    ['/workers/w1/metrics', ['Workers']],
    ['/applications/demo/web', ['Applications']],
    ['/upgrade', []],
  ])('marks the page open at %s, and its section for a page under it', (path, active) => {
    route.path = path
    const wrapper = mountSidebar()

    expect(
      items(wrapper)
        .filter(item => item.active)
        .map(item => item.name)
    ).toEqual(active)
  })

  it("shows the workers' and the settings' states beside their names, and in their tooltips", () => {
    useAppStore().workers = [worker('w1', 'online'), worker('w2', 'offline')]
    const wrapper = mountSidebar({ settings: settings({ tailscale: 'ok', s3: 'not_configured' }) })

    const tooltips = Object.fromEntries(items(wrapper).map(item => [item.to, item.tooltip]))
    expect(tooltips).toMatchObject({
      '/': 'Home',
      '/workers': 'Workers: 1 of 2 online',
      '/tailscale': 'Tailscale: OK',
      '/s3': 'S3: Not configured',
      '/cloudflare': 'Cloudflare',
    })
    expect(wrapper.findAll('[data-indicator="badge"]').map(badge => badge.text())).toContain(
      '1 of 2 online'
    )
    expect(wrapper.findAll('[data-indicator="dot"]')).toHaveLength(0)
  })

  it('shows the states as dots on the icons once collapsed', async () => {
    useAppStore().workers = [worker('w1', 'online')]
    sidebar.state.value = 'collapsed'
    const wrapper = mountSidebar({ settings: settings({ s3: 'error' }) })
    await flushPromises()

    expect(wrapper.findAll('[data-indicator="dot"]').map(dot => dot.text())).toEqual([
      '1 of 1 online',
      'Error',
    ])
  })

  it('closes on a phone when another page opens, and stays open on a wider window', async () => {
    sidebar.isMobile.value = true
    mountSidebar()
    route.path = '/workers'
    await flushPromises()
    expect(sidebar.setOpenMobile).toHaveBeenCalledExactlyOnceWith(false)

    sidebar.setOpenMobile.mockReset()
    sidebar.isMobile.value = false
    route.path = '/tasks'
    await flushPromises()
    expect(sidebar.setOpenMobile).not.toHaveBeenCalled()
  })
})

describe('the sidebar foot', () => {
  const version = (wrapper: Sidebar) => {
    const links = wrapper.findAllComponents(RouterLinkStub)
    return links[links.length - 1]!
  }

  it('gives the version, opening the Upgrade page', () => {
    const link = version(mountSidebar({ version: '1.0.0', latest_version: '1.0.0' }))

    expect(link.props('to')).toBe('/upgrade')
    expect(link.attributes('aria-label')).toBe('Sage v1.0.0')
    expect(link.text()).toBe('v1.0.0')
  })

  it('gives the newer version instead when an update is out', () => {
    const link = version(mountSidebar({ version: '1.0.0', latest_version: '1.2.0' }))

    expect(link.attributes('aria-label')).toBe('Update available: v1.2.0')
    expect(link.text()).toBe('v1.2.0')
  })

  it("links Sage's repository in a new tab", () => {
    const link = mountSidebar().get('a[aria-label="Sage on GitHub"]')

    expect(link.attributes()).toMatchObject({
      href: 'https://github.com/v31-dev/sage',
      target: '_blank',
      rel: 'noopener noreferrer',
    })
  })

  it('switches between light and dark, naming the mode it switches to', async () => {
    const wrapper = mountSidebar()
    const toggle = () => wrapper.get('button[aria-label^="Switch to"]')
    expect(toggle().attributes('aria-label')).toBe('Switch to dark mode')

    await toggle().trigger('click')
    expect(mode.value).toBe('dark')
    expect(toggle().attributes('aria-label')).toBe('Switch to light mode')

    await toggle().trigger('click')
    expect(mode.value).toBe('light')
  })

  it.each([
    ['1.0.0', false],
    ['1.2.0', true],
  ])(
    'keeps only an available update once collapsed to icons (latest %s)',
    (latest_version, shown) => {
      const wrapper = mountSidebar({ version: '1.0.0', latest_version })
      const collapsedHidden = (selector: string) =>
        wrapper.get(selector).classes('group-data-[collapsible=icon]:hidden')

      expect(collapsedHidden('[data-sidebar-about]')).toBe(!shown)
      expect(collapsedHidden('[data-sidebar-links]')).toBe(true)
    }
  )
})
