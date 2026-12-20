import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import CloneDialog from '@/components/CloneDialog.vue'

const inline = { template: '<div><slot /></div>' }

type Fields = { label: string; applications: string[]; project: string }

async function open(props: {
  applications?: { name: string; label: string }[]
  projects?: { name: string; label: string }[]
  project?: string
  onClone?: (fields: Fields) => Promise<void>
}) {
  const wrapper = mount(CloneDialog, {
    props: {
      open: false,
      title: 'Clone',
      description: 'demo',
      label: 'Shop',
      onClone: vi.fn(async () => {}),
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
  return wrapper
}

const button = (wrapper: Awaited<ReturnType<typeof open>>) =>
  wrapper.findAll('button').find(item => item.text() === 'Clone')!

const label = (wrapper: Awaited<ReturnType<typeof open>>) =>
  wrapper.get<HTMLInputElement>('#clone-label')

async function clone(wrapper: Awaited<ReturnType<typeof open>>) {
  await button(wrapper).trigger('click')
  await flushPromises()
}

const applications = [
  { name: 'api', label: 'API' },
  { name: 'web', label: 'Web' },
]

describe('the clone dialog', () => {
  it("starts with the source's label and every application, and sends those left checked", async () => {
    const onClone = vi.fn(async () => {})
    const wrapper = await open({ applications, onClone })
    expect(label(wrapper).element.value).toBe('Shop')

    await label(wrapper).setValue('Shop Copy')
    await wrapper.findAll('[role=checkbox]')[1]!.trigger('click')
    await clone(wrapper)

    expect(onClone).toHaveBeenCalledWith({ label: 'Shop Copy', applications: ['api'], project: '' })
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('sends an application into its own project unless another is chosen', async () => {
    const onClone = vi.fn(async () => {})
    const wrapper = await open({
      projects: [
        { name: 'demo', label: 'Demo' },
        { name: 'other', label: 'Other' },
      ],
      project: 'demo',
      onClone,
    })
    expect(wrapper.find('#clone-project').exists()).toBe(true)
    expect(wrapper.findAll('[role=checkbox]')).toEqual([])

    await clone(wrapper)

    expect(onClone).toHaveBeenCalledWith({ label: 'Shop', applications: [], project: 'demo' })
  })

  it('needs a label, and an application of a project that has any', async () => {
    const wrapper = await open({ applications })
    await label(wrapper).setValue(' ')
    expect(button(wrapper).attributes('disabled')).toBeDefined()

    await label(wrapper).setValue('Copy')
    for (const box of wrapper.findAll('[role=checkbox]')) await box.trigger('click')
    expect(button(wrapper).attributes('disabled')).toBeDefined()
  })

  it('stays open with the reason when the manager refuses', async () => {
    const wrapper = await open({
      onClone: async () => {
        throw new Error("A project named 'shop' already exists.")
      },
    })
    await clone(wrapper)

    expect(wrapper.text()).toContain("A project named 'shop' already exists.")
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })

  it("starts again from the source's label when it opens again", async () => {
    const wrapper = await open({ applications })
    await label(wrapper).setValue('Other')
    await wrapper.setProps({ open: false })
    await wrapper.setProps({ open: true })

    expect(label(wrapper).element.value).toBe('Shop')
  })

  it('says what comes without the copy', async () => {
    const wrapper = await open({})
    expect(wrapper.text()).toContain(
      'Variables come without their values, files come as written, and volumes start empty.'
    )
  })
})

it('closes on Cancel without cloning', async () => {
  const onClone = vi.fn(async () => {})
  const wrapper = await open({ onClone })
  await wrapper
    .findAll('button')
    .find(item => item.text() === 'Cancel')!
    .trigger('click')

  expect(wrapper.emitted('update:open')).toEqual([[false]])
  expect(onClone).not.toHaveBeenCalled()
})
