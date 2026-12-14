import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AddApplicationButton from '@/pages/Applications/AddApplicationButton.vue'
import AddProjectButton from '@/pages/Applications/AddProjectButton.vue'
import DeleteProjectButton from '@/pages/Applications/DeleteProjectButton.vue'
import EditProjectButton from '@/pages/Applications/EditProjectButton.vue'
import ProjectMenu from '@/pages/Applications/ProjectMenu.vue'
import ProjectsMenu from '@/pages/Applications/ProjectsMenu.vue'
import {
  cloneProject,
  createApplication,
  createProject,
  deleteProject,
  exportProject,
  importApplication,
  importProject,
  updateProject,
  type ProjectPage,
} from '@/services/api'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  createProject: vi.fn(),
  createApplication: vi.fn(),
  updateProject: vi.fn(),
  deleteProject: vi.fn(),
  importProject: vi.fn(),
  importApplication: vi.fn(),
  cloneProject: vi.fn(),
  exportProject: vi.fn(),
}))

const sampleProject: ProjectPage = {
  name: 'shop',
  label: 'Shop',
  description: 'Storefront apps',
  env: 'FOO=bar',
  application_count: 0,
  created_at: '2026-01-01T12:00:00',
  updated_at: '2026-01-01T12:00:00',
  applications: [],
}

const dialogStubs = {
  Dialog: { props: ['open'], template: '<div><slot /></div>' },
  DialogTrigger: { template: '<div><slot /></div>' },
  DialogContent: { template: '<div><slot /></div>' },
  DialogHeader: { template: '<div><slot /></div>' },
  DialogTitle: { template: '<div><slot /></div>' },
  DialogFooter: { template: '<div><slot /></div>' },
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('AddProjectButton', () => {
  it('validates label, creates a project, and emits changed', async () => {
    vi.mocked(createProject).mockResolvedValue({} as never)
    const wrapper = mount(AddProjectButton, { global: { stubs: dialogStubs } })

    await wrapper.find('button').trigger('click')
    const submit = wrapper.findAll('button').find(b => b.text().includes('Create Project'))!
    await submit.trigger('click')
    expect(wrapper.text()).toContain('Project label is required')
    expect(createProject).not.toHaveBeenCalled()

    await wrapper.get('#create-project-label').setValue('  Storefront  ')
    await wrapper.get('#create-project-description').setValue('Public apps')
    await submit.trigger('click')
    await flushPromises()

    expect(createProject).toHaveBeenCalledWith({ label: 'Storefront', description: 'Public apps' })
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it('shows API error message when creation fails', async () => {
    vi.mocked(createProject).mockRejectedValueOnce(new Error('Already exists'))
    const wrapper = mount(AddProjectButton, { global: { stubs: dialogStubs } })

    await wrapper.find('button').trigger('click')
    await wrapper.get('#create-project-label').setValue('Shop')
    await wrapper
      .findAll('button')
      .find(b => b.text().includes('Create Project'))!
      .trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Already exists')
    expect(wrapper.emitted('changed')).toBeUndefined()
  })
})

describe('AddApplicationButton', () => {
  it('validates label, creates an application, and emits changed', async () => {
    vi.mocked(createApplication).mockResolvedValue({} as never)
    const wrapper = mount(AddApplicationButton, {
      props: { project: sampleProject },
      global: { stubs: dialogStubs },
    })

    await wrapper.find('button[aria-label="New Application"]').trigger('click')
    const submit = wrapper.findAll('button').find(b => b.text().trim() === 'Create')!
    await submit.trigger('click')
    expect(wrapper.text()).toContain('Application label is required')

    await wrapper.get('#add-app-label-shop').setValue('Web API')
    await wrapper.get('#add-app-description-shop').setValue('Main API')
    await submit.trigger('click')
    await flushPromises()

    expect(createApplication).toHaveBeenCalledWith('shop', {
      label: 'Web API',
      description: 'Main API',
    })
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })
})

describe('EditProjectButton', () => {
  it('prefills current project fields, updates, and emits changed', async () => {
    vi.mocked(updateProject).mockResolvedValue({} as never)
    const wrapper = mount(EditProjectButton, {
      props: { project: sampleProject },
      global: { stubs: dialogStubs },
    })

    await wrapper.find('button[aria-label="Edit"]').trigger('click')
    expect((wrapper.get('#edit-project-label-shop').element as HTMLInputElement).value).toBe('Shop')

    await wrapper.get('#edit-project-label-shop').setValue('  Shop v2  ')
    await wrapper
      .findAll('button')
      .find(b => b.text().trim() === 'Save')!
      .trigger('click')
    await flushPromises()

    expect(updateProject).toHaveBeenCalledWith('shop', {
      label: 'Shop v2',
      description: 'Storefront apps',
      env: 'FOO=bar',
    })
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it.each(['', '   '])('requires a label, as the manager does: %j', async label => {
    const wrapper = mount(EditProjectButton, {
      props: { project: sampleProject },
      global: { stubs: dialogStubs },
    })

    await wrapper.find('button[aria-label="Edit"]').trigger('click')
    expect(wrapper.get('label[for="edit-project-label-shop"]').text()).toBe('Label')
    await wrapper.get('#edit-project-label-shop').setValue(label)
    await wrapper
      .findAll('button')
      .find(b => b.text().trim() === 'Save')!
      .trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Project label is required')
    expect(updateProject).not.toHaveBeenCalled()
  })

  it('shows error on update failure', async () => {
    vi.mocked(updateProject).mockRejectedValueOnce(new Error('Invalid env'))
    const wrapper = mount(EditProjectButton, {
      props: { project: sampleProject },
      global: { stubs: dialogStubs },
    })

    await wrapper.find('button[aria-label="Edit"]').trigger('click')
    await wrapper
      .findAll('button')
      .find(b => b.text().trim() === 'Save')!
      .trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Invalid env')
    expect(wrapper.emitted('changed')).toBeUndefined()
  })
})

describe('DeleteProjectButton', () => {
  it('deletes the project and emits changed on confirmation', async () => {
    vi.mocked(deleteProject).mockResolvedValue(undefined)
    const wrapper = mount(DeleteProjectButton, {
      props: { project: sampleProject },
      global: {
        stubs: {
          ConfirmationButton: {
            props: ['onConfirm', 'disabled'],
            template: '<button :disabled="disabled" @click="onConfirm">Confirm</button>',
          },
        },
      },
    })

    await wrapper.get('button').trigger('click')
    await flushPromises()

    expect(deleteProject).toHaveBeenCalledWith('shop')
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })
})

describe('ProjectsMenu and ProjectMenu', () => {
  it('imports a project via ProjectsMenu and emits changed', async () => {
    vi.mocked(importProject).mockResolvedValue({} as never)
    const wrapper = mount(ProjectsMenu, {
      global: {
        stubs: {
          ImportDialog: {
            props: ['onImport'],
            template:
              '<button data-import @click="onImport({ label: \'Imported\', file: {} })">Import</button>',
          },
        },
      },
    })

    await wrapper.get('[data-import]').trigger('click')
    await flushPromises()

    expect(importProject).toHaveBeenCalledWith({ label: 'Imported', file: {} })
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it('clones, imports an application, and exports via ProjectMenu', async () => {
    vi.mocked(cloneProject).mockResolvedValue({} as never)
    vi.mocked(importApplication).mockResolvedValue({} as never)
    vi.mocked(exportProject).mockResolvedValue({} as never)
    const wrapper = mount(ProjectMenu, {
      props: { project: sampleProject },
      global: {
        stubs: {
          ExportDialog: {
            props: ['onExport'],
            template: '<button data-export @click="onExport([\'web\'])">Export</button>',
          },
          CloneDialog: {
            props: ['onClone'],
            template:
              "<button data-clone @click=\"onClone({ label: 'Copy', applications: ['web'] })\">Clone</button>",
          },
          ImportDialog: {
            props: ['onImport'],
            template:
              '<button data-import @click="onImport({ label: \'App\', file: {} })">Import</button>',
          },
        },
      },
    })

    await wrapper.get('[data-export]').trigger('click')
    await wrapper.get('[data-clone]').trigger('click')
    await wrapper.get('[data-import]').trigger('click')
    await flushPromises()

    expect(exportProject).toHaveBeenCalledWith('shop', ['web'])
    expect(cloneProject).toHaveBeenCalledWith('shop', { label: 'Copy', applications: ['web'] })
    expect(importApplication).toHaveBeenCalledWith('shop', { label: 'App', file: {} })
    expect(wrapper.emitted('changed')).toHaveLength(2)
  })
})
