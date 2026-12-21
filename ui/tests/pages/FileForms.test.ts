import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import AddFileButton from '@/pages/Application/AddFileButton.vue'
import FileCard from '@/pages/Application/FileCard.vue'
import {
  createApplicationFile,
  deleteApplicationFile,
  updateApplicationFile,
  type Application,
  type ApplicationFile,
} from '@/services/api'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  createApplicationFile: vi.fn(),
  updateApplicationFile: vi.fn(),
  deleteApplicationFile: vi.fn(),
}))

const inline = { template: '<div><slot /></div>' }
const stubs = {
  Dialog: { props: ['open'], template: '<div :data-open="open"><slot /></div>' },
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: inline,
  DialogDescription: inline,
  DialogFooter: inline,
  FieldLabelHelp: { props: ['for', 'help'], template: '<label :for="$props.for"><slot /></label>' },
  SectionTitle: { props: ['title'], template: '<span data-title>{{ title }}</span>' },
  ConfirmationButton: {
    props: ['onConfirm'],
    template: '<button data-delete @click="onConfirm()">Delete</button>',
  },
  IconButton: { props: ['label'], template: '<button>{{ label }}</button>' },
}

const application = { name: 'web', project: { name: 'demo' } } as unknown as Application
const file = (fields: Partial<ApplicationFile> = {}) =>
  ({
    id: 'f1',
    path: '/etc/nginx/conf.d/default.conf',
    content: 'listen ${app.PORT};\n',
    created_at: '2026-12-16T10:00:00',
    updated_at: '2026-12-16T10:00:00',
    ...fields,
  }) as ApplicationFile

const button = (wrapper: ReturnType<typeof mount>, text: string) =>
  wrapper.findAll('button').find(b => b.text().trim() === text)!

const click = async (wrapper: ReturnType<typeof mount>, text: string) => {
  await button(wrapper, text).trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.mocked(createApplicationFile).mockReset()
  vi.mocked(updateApplicationFile).mockReset()
  vi.mocked(deleteApplicationFile).mockReset()
  vi.mocked(toast.success).mockReset()
})

describe('adding a file', () => {
  const mountAdd = (loadApplication = vi.fn(async () => {})) =>
    mount(AddFileButton, { props: { application, loadApplication }, global: { stubs } })

  it('sends its path and its content as written, whitespace and references kept', async () => {
    vi.mocked(createApplicationFile).mockResolvedValue(file())
    const wrapper = mountAdd()
    await click(wrapper, 'Add File')
    await wrapper.find('#file-path').setValue('/etc/app.conf')
    await wrapper.find('#file-content').setValue('  port: ${app.PORT}\n\n')

    await click(wrapper, 'Add')

    expect(createApplicationFile).toHaveBeenCalledWith('demo', 'web', {
      path: '/etc/app.conf',
      content: '  port: ${app.PORT}\n\n',
    })
    expect(toast.success).toHaveBeenCalledWith('File added')
  })

  it('needs a path', async () => {
    const wrapper = mountAdd()
    await click(wrapper, 'Add File')
    await wrapper.find('#file-content').setValue('a')
    expect(button(wrapper, 'Add').attributes('disabled')).toBeDefined()
  })

  it('stays open and busy until the page has loaded the new file, then closes', async () => {
    vi.mocked(createApplicationFile).mockResolvedValue(file())
    let loaded!: () => void
    const wrapper = mountAdd(vi.fn(() => new Promise<void>(resolve => (loaded = resolve))))
    await click(wrapper, 'Add File')
    await wrapper.find('#file-path').setValue('/etc/app.conf')

    await click(wrapper, 'Add')
    expect(wrapper.get('[data-open]').attributes('data-open')).toBe('true')
    expect(button(wrapper, 'Add').attributes('disabled')).toBeDefined()

    loaded()
    await flushPromises()
    expect(wrapper.get('[data-open]').attributes('data-open')).toBe('false')
  })

  it("shows the manager's refusal and stays open", async () => {
    vi.mocked(createApplicationFile).mockRejectedValue(
      new Error("A file and a volume can't both be mounted at /data.")
    )
    const wrapper = mountAdd()
    await click(wrapper, 'Add File')
    await wrapper.find('#file-path').setValue('/data')

    await click(wrapper, 'Add')

    expect(wrapper.text()).toContain("A file and a volume can't both be mounted at /data.")
    expect(wrapper.get('[data-open]').attributes('data-open')).toBe('true')
  })

  it('starts empty each time it opens', async () => {
    const wrapper = mountAdd()
    await click(wrapper, 'Add File')
    await wrapper.find('#file-path').setValue('/etc/app.conf')
    await click(wrapper, 'Cancel')
    await click(wrapper, 'Add File')
    expect((wrapper.find('#file-path').element as HTMLInputElement).value).toBe('')
  })
})

describe('a file card', () => {
  const mountCard = (
    fields: Partial<ApplicationFile> = {},
    loadApplication = vi.fn(async () => {})
  ) =>
    mount(FileCard, {
      props: { application, file: file(fields), loadApplication },
      global: { stubs },
    })

  it('names the file, shows its path and its content', () => {
    const wrapper = mountCard()
    expect(wrapper.get('[data-title]').text()).toBe('default.conf')
    expect(wrapper.get('[data-file-path]').text()).toBe('/etc/nginx/conf.d/default.conf')
    expect(wrapper.get('[data-file-content]').text()).toBe('listen ${app.PORT};')
  })

  it('says when the file is empty', () => {
    const wrapper = mountCard({ content: '' })
    expect(wrapper.find('[data-file-content]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Empty')
  })

  it('blocks reopening the file editor while the card refreshes', async () => {
    vi.mocked(updateApplicationFile).mockResolvedValue(file())
    let loaded!: () => void
    const wrapper = mountCard(
      {},
      vi.fn(() => new Promise<void>(resolve => (loaded = resolve)))
    )
    await click(wrapper, 'Edit')
    await click(wrapper, 'Save')
    expect(button(wrapper, 'Edit').attributes('disabled')).toBeDefined()
    loaded()
    await flushPromises()
    expect(button(wrapper, 'Edit').attributes('disabled')).toBeUndefined()
  })

  it('edits the file from what it holds, by its id', async () => {
    vi.mocked(updateApplicationFile).mockResolvedValue(file())
    const wrapper = mountCard()
    await click(wrapper, 'Edit')
    const content = wrapper.find('#edit-file-f1-content')
    expect((content.element as HTMLTextAreaElement).value).toBe('listen ${app.PORT};\n')
    await content.setValue('listen 80;\n')

    await click(wrapper, 'Save')

    expect(updateApplicationFile).toHaveBeenCalledWith('demo', 'web', 'f1', {
      path: '/etc/nginx/conf.d/default.conf',
      content: 'listen 80;\n',
    })
    expect(toast.success).toHaveBeenCalledWith('File updated')
  })

  it('deletes the file by its id and reloads the page', async () => {
    vi.mocked(deleteApplicationFile).mockResolvedValue(undefined)
    const loadApplication = vi.fn(async () => {})
    const wrapper = mountCard({}, loadApplication)

    await wrapper.get('[data-delete]').trigger('click')
    await flushPromises()

    expect(deleteApplicationFile).toHaveBeenCalledWith('demo', 'web', 'f1')
    expect(loadApplication).toHaveBeenCalledOnce()
    expect(toast.success).toHaveBeenCalledWith('File deleted')
  })
})
