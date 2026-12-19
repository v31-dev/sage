import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ExportDialog from '@/components/ExportDialog.vue'

const inline = { template: '<div><slot /></div>' }
const applications = [
  { name: 'api', label: 'API' },
  { name: 'web', label: 'Web' },
]

async function open(props: {
  applications?: { name: string; label: string }[]
  onExport?: (applications: string[]) => Promise<void>
}) {
  const wrapper = mount(ExportDialog, {
    props: {
      open: false,
      title: 'Export Project',
      description: 'demo',
      onExport: vi.fn(async () => {}),
      ...props,
    },
    global: {
      stubs: {
        Dialog: inline,
        DialogContent: inline,
        DialogHeader: inline,
        DialogTitle: inline,
        DialogDescription: inline,
        DialogFooter: inline,
      },
    },
  })
  await wrapper.setProps({ open: true })
  await flushPromises()
  return wrapper
}

const exportButton = (wrapper: Awaited<ReturnType<typeof open>>) =>
  wrapper.findAll('button').find(button => button.text() === 'Export')!

const checkboxes = (wrapper: Awaited<ReturnType<typeof open>>) => wrapper.findAll('[role=checkbox]')

describe('the export dialog', () => {
  it("exports the project's applications left checked, all of them at first", async () => {
    const onExport = vi.fn(async () => {})
    const wrapper = await open({ applications, onExport })
    expect(checkboxes(wrapper).map(box => box.attributes('data-state'))).toEqual([
      'checked',
      'checked',
    ])

    await checkboxes(wrapper)[0]!.trigger('click')
    await exportButton(wrapper).trigger('click')
    await flushPromises()

    expect(onExport).toHaveBeenCalledWith(['web'])
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('refuses to export a project with applications when none is checked', async () => {
    const wrapper = await open({ applications })
    for (const box of checkboxes(wrapper)) await box.trigger('click')

    expect(exportButton(wrapper).attributes('disabled')).toBeDefined()
  })

  it('checks every application again when it opens again', async () => {
    const wrapper = await open({ applications })
    await checkboxes(wrapper)[0]!.trigger('click')
    await wrapper.setProps({ open: false })
    await wrapper.setProps({ open: true })

    expect(checkboxes(wrapper).map(box => box.attributes('data-state'))).toEqual([
      'checked',
      'checked',
    ])
  })

  it('exports an application, or a project without applications, with no list to choose from', async () => {
    const onExport = vi.fn(async () => {})
    const wrapper = await open({ onExport })
    expect(checkboxes(wrapper)).toEqual([])

    await exportButton(wrapper).trigger('click')
    await flushPromises()

    expect(onExport).toHaveBeenCalledWith([])
  })

  it('says what is left out of the file', async () => {
    const wrapper = await open({})
    expect(wrapper.text()).toContain(
      "Variables, build arguments and build secrets are exported as names only, leaving out everything after the =, references too. Files are exported as written. Volume data isn't included."
    )
  })

  it('stays open with the reason when the export fails', async () => {
    const wrapper = await open({
      onExport: async () => {
        throw new Error('Application not found.')
      },
    })

    await exportButton(wrapper).trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Application not found.')
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })
})

it('closes on Cancel without exporting', async () => {
  const onExport = vi.fn(async () => {})
  const wrapper = await open({ onExport })
  await wrapper
    .findAll('button')
    .find(item => item.text() === 'Cancel')!
    .trigger('click')

  expect(wrapper.emitted('update:open')).toEqual([[false]])
  expect(onExport).not.toHaveBeenCalled()
})
