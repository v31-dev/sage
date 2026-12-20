import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import ApplicationMenu from '@/pages/Application/ApplicationMenu.vue'
import {
  cloneApplication,
  exportApplication,
  fetchProjects,
  type Application,
} from '@/services/api'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchProjects: vi.fn(),
  exportApplication: vi.fn(),
  cloneApplication: vi.fn(),
}))

const sampleApplication = {
  name: 'web',
  label: 'Web',
  project: { name: 'demo', label: 'Demo' },
} as unknown as Application

const menuStubs = {
  DropdownMenu: { template: '<div><slot /></div>' },
  DropdownMenuTrigger: { template: '<div><slot /></div>' },
  DropdownMenuContent: { template: '<div><slot /></div>' },
  DropdownMenuItem: {
    emits: ['select'],
    template: '<button data-menu-item @click="$emit(\'select\')"><slot /></button>',
  },
  ExportDialog: {
    props: ['open', 'onExport'],
    template: '<button data-export @click="onExport()">Export</button>',
  },
  CloneDialog: {
    props: ['open', 'projects', 'onClone'],
    template:
      '<button data-clone :data-open="open" @click="onClone({ label: \'Web Copy\', project: \'other\' })">Clone</button>',
  },
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('ApplicationMenu', () => {
  it('exports the application and clones it into a chosen project', async () => {
    vi.mocked(exportApplication).mockResolvedValue({} as never)
    vi.mocked(cloneApplication).mockResolvedValue({} as never)
    vi.mocked(fetchProjects).mockResolvedValue([
      { name: 'demo', label: 'Demo' },
      { name: 'other', label: 'Other' },
    ] as never)

    const wrapper = mount(ApplicationMenu, {
      props: { application: sampleApplication },
      global: { stubs: menuStubs },
    })

    await wrapper.get('[data-export]').trigger('click')
    expect(exportApplication).toHaveBeenCalledWith('demo', 'web')

    const cloneMenuItem = wrapper
      .findAll('[data-menu-item]')
      .find(b => b.text().trim() === 'Clone')!
    await cloneMenuItem.trigger('click')
    await flushPromises()
    expect(fetchProjects).toHaveBeenCalledOnce()
    expect(wrapper.get('[data-clone]').attributes('data-open')).toBe('true')

    await wrapper.get('[data-clone]').trigger('click')
    await flushPromises()
    expect(cloneApplication).toHaveBeenCalledWith('demo', 'web', {
      label: 'Web Copy',
      project: 'other',
    })
    expect(toast.success).toHaveBeenCalledWith('Application cloned')
  })

  it('allows only one pending Clone request so dismissal is final', async () => {
    let finish!: () => void
    vi.mocked(fetchProjects).mockImplementation(
      () =>
        new Promise(resolve => {
          finish = () => resolve([])
        })
    )
    const wrapper = mount(ApplicationMenu, {
      props: { application: sampleApplication },
      global: { stubs: menuStubs },
    })
    const clone = wrapper.findAll('[data-menu-item]').find(b => b.text() === 'Clone')!
    await clone.trigger('click')
    expect(clone.attributes('disabled')).toBeDefined()
    await clone.trigger('click')
    expect(fetchProjects).toHaveBeenCalledOnce()
    finish()
    await flushPromises()
    expect(clone.attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-clone]').attributes('data-open')).toBe('true')
    wrapper.getComponent(menuStubs.CloneDialog).vm.$emit('update:open', false)
    await flushPromises()
    expect(wrapper.get('[data-clone]').attributes('data-open')).toBe('false')
  })

  it('toasts an error when loading projects for clone fails', async () => {
    vi.mocked(fetchProjects).mockRejectedValueOnce(new Error('Network error'))
    const wrapper = mount(ApplicationMenu, {
      props: { application: sampleApplication },
      global: { stubs: menuStubs },
    })

    const cloneMenuItem = wrapper
      .findAll('[data-menu-item]')
      .find(b => b.text().trim() === 'Clone')!
    await cloneMenuItem.trigger('click')
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('Network error')
  })
})
