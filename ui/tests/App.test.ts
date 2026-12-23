import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import App from '@/App.vue'
import { fetchAppInfo, type AppInfo } from '@/services/api'
import { followTopics } from './helpers/topics'

const pageTitle = ref('')

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchAppInfo: vi.fn(),
  fetchWorkers: vi.fn(),
}))
vi.mock('vue-router', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => ({}),
}))
vi.mock('@/router', () => ({ resolvePageTitle: () => pageTitle.value }))
vi.mock('@vueuse/core', async importOriginal => ({
  ...(await importOriginal<typeof import('@vueuse/core')>()),
  useColorMode: () => ref('light'),
}))

const slot = { template: '<div><slot /></div>' }
const stubs = {
  SidebarProvider: slot,
  SidebarInset: slot,
  AppSidebar: { template: '<nav data-shell />' },
  Header: true,
  DatabaseBanner: true,
  PausedBanner: true,
  RestoreOverlay: { template: '<div data-restore-overlay />' },
  MigrationNotice: true,
  Toaster: true,
  RouterView: { template: '<main data-page />' },
  AlertDialog: {
    props: { open: Boolean },
    template: '<div v-if="open" role="alertdialog"><slot /></div>',
  },
  AlertDialogContent: slot,
  AlertDialogHeader: slot,
  AlertDialogTitle: slot,
  AlertDialogDescription: slot,
  AlertDialogAction: { template: '<button><slot /></button>' },
}

const info = (fields: Partial<AppInfo> = {}) =>
  ({ name: 'manager', state: 'running', ...fields }) as AppInfo

function mountApp() {
  const topics = followTopics({ pending: true })
  const wrapper = mount(App, { global: { stubs } })
  return { wrapper, info: topics.topic('info') }
}

beforeEach(() => {
  setActivePinia(createPinia())
  pageTitle.value = ''
  vi.mocked(fetchAppInfo).mockReset()
})

describe('the app', () => {
  it("shows that it is loading until the manager's state has loaded, then the app", async () => {
    const { wrapper, info: topic } = mountApp()
    await flushPromises()
    expect(wrapper.text()).toContain('Loading application...')
    expect(wrapper.find('[data-shell]').exists()).toBe(false)

    topic.push(info())
    topic.loaded()
    await flushPromises()

    expect(wrapper.text()).not.toContain('Loading application...')
    expect(wrapper.find('[data-shell]').exists()).toBe(true)
    expect(wrapper.find('[data-page]').exists()).toBe(true)
    expect(wrapper.find('[data-restore-overlay]').exists()).toBe(true)
  })

  it("says why when the manager's state can't be loaded, and reloads on request", async () => {
    const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => {})
    const { wrapper, info: topic } = mountApp()

    topic.failed(new Error('Manager unavailable'))
    await flushPromises()

    const dialog = wrapper.get('[role="alertdialog"]')
    expect(dialog.text()).toContain('Error Loading Application')
    expect(dialog.text()).toContain('Manager unavailable')
    expect(wrapper.text()).not.toContain('Loading application...')
    expect(wrapper.find('[data-shell]').exists()).toBe(false)

    await dialog.get('button').trigger('click')
    expect(reload).toHaveBeenCalledOnce()
  })

  it('names the tab after the page and the manager, or the manager alone on Home', async () => {
    const { info: topic } = mountApp()
    topic.push(info({ name: 'sage-1' }))
    topic.loaded()
    pageTitle.value = 'Workers'
    await flushPromises()
    expect(document.title).toBe('Workers · sage-1')

    pageTitle.value = ''
    await flushPromises()
    expect(document.title).toBe('sage-1')
  })

  it("names the tab 'sage' before the manager's name is known", async () => {
    pageTitle.value = 'Tasks'
    mountApp()
    await flushPromises()

    expect(document.title).toBe('Tasks · sage')
  })
})
