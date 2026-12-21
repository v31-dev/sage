import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ImportDialog from '@/pages/Applications/ImportDialog.vue'

const inline = { template: '<div><slot /></div>' }

type Fields = { label: string; file: unknown }

async function open(
  onImport: (fields: Fields) => Promise<void> = vi.fn(async () => {}),
  kind: 'project' | 'application' = 'project'
) {
  const wrapper = mount(ImportDialog, {
    props: { open: false, title: 'Import Project', kind, onImport },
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

async function pick(
  wrapper: Awaited<ReturnType<typeof open>>,
  name: string,
  text: string | Promise<string>
) {
  const file = new File([], name, { type: 'application/json' })
  vi.spyOn(file, 'text').mockReturnValue(Promise.resolve(text))
  const input = wrapper.get('[data-import-file]')
  Object.defineProperty(input.element, 'files', {
    value: [file],
    configurable: true,
  })
  await input.trigger('change')
  await flushPromises()
}

const button = (wrapper: Awaited<ReturnType<typeof open>>) =>
  wrapper.findAll('button').find(item => item.text() === 'Import')!

const field = (wrapper: Awaited<ReturnType<typeof open>>, id: string) =>
  wrapper.get<HTMLInputElement>(`#${id}`).element.value

const PROJECT = {
  sage: '0.2.1',
  kind: 'project',
  project: { name: 'shop', label: 'Shop', description: 'The shop', applications: [] },
}

describe.each(['project', 'application'] as const)('%s file selection', kind => {
  const first = JSON.stringify({ [kind]: { label: 'First' } })
  const second = { [kind]: { label: 'Second' } }

  it('cannot submit the previous file while reading its replacement', async () => {
    const onImport = vi.fn(async () => {})
    const wrapper = await open(onImport, kind)
    await pick(wrapper, 'first.json', first)
    let finish!: (text: string) => void
    await pick(wrapper, 'second.json', new Promise<string>(resolve => (finish = resolve)))
    expect(wrapper.text()).toContain('second.json')
    await button(wrapper).trigger('click')
    expect(onImport).not.toHaveBeenCalled()
    expect(field(wrapper, 'import-label')).toBe('')
    expect(wrapper.get('#import-label').attributes('disabled')).toBeDefined()

    finish(JSON.stringify(second))
    await flushPromises()
    expect(wrapper.get('#import-label').attributes('disabled')).toBeUndefined()
    await button(wrapper).trigger('click')
    expect(onImport).toHaveBeenCalledWith({ label: 'Second', file: second })
  })

  it.each([first, 'invalid'])('ignores an earlier read finishing last (%s)', async stale => {
    const onImport = vi.fn(async () => {})
    const wrapper = await open(onImport, kind)
    let finish!: (text: string) => void
    await pick(wrapper, 'first.json', new Promise<string>(resolve => (finish = resolve)))
    await pick(wrapper, 'second.json', JSON.stringify(second))
    finish(stale)
    await flushPromises()
    expect(wrapper.text()).not.toContain("The file isn't JSON.")
    await button(wrapper).trigger('click')
    expect(onImport).toHaveBeenCalledWith({ label: 'Second', file: second })
  })

  it('discards a pending read when the dialog reopens', async () => {
    const wrapper = await open(undefined, kind)
    let finish!: (text: string) => void
    await pick(wrapper, 'first.json', new Promise<string>(resolve => (finish = resolve)))
    await wrapper.setProps({ open: false })
    await wrapper.setProps({ open: true })
    finish(first)
    await flushPromises()
    expect(field(wrapper, 'import-label')).toBe('')
    expect(button(wrapper).attributes('disabled')).toBeDefined()
  })
})

describe('the import dialog', () => {
  it("prefills the label from the file's and sends the file under the label given", async () => {
    const onImport = vi.fn(async () => {})
    const wrapper = await open(onImport)
    await pick(wrapper, 'shop.json', JSON.stringify(PROJECT))

    expect(field(wrapper, 'import-label')).toBe('Shop')
    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(wrapper.text()).toContain('shop.json')

    await wrapper.get('#import-label').setValue('Shop Copy')
    await button(wrapper).trigger('click')
    await flushPromises()

    expect(onImport).toHaveBeenCalledWith({ label: 'Shop Copy', file: PROJECT })
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('prefills nothing from a file of the other kind, and leaves the refusal to the manager', async () => {
    const wrapper = await open(undefined, 'application')
    await pick(wrapper, 'shop.json', JSON.stringify(PROJECT))

    expect(field(wrapper, 'import-label')).toBe('')
    await wrapper.get('#import-label').setValue('Web')
    expect(button(wrapper).attributes('disabled')).toBeUndefined()
  })

  it("refuses a file that isn't JSON", async () => {
    const wrapper = await open()
    await wrapper.get('#import-label').setValue('Shop')
    await pick(wrapper, 'shop.json', 'not json')

    expect(field(wrapper, 'import-label')).toBe('')
    expect(wrapper.text()).toContain("The file isn't JSON.")
    expect(button(wrapper).attributes('disabled')).toBeDefined()
  })

  it('needs a file and a label to import', async () => {
    const wrapper = await open()
    expect(button(wrapper).attributes('disabled')).toBeDefined()
    await pick(wrapper, 'shop.json', JSON.stringify(PROJECT))
    await wrapper.get('#import-label').setValue(' ')
    expect(button(wrapper).attributes('disabled')).toBeDefined()
  })

  it('stays open with the reason when the manager refuses the file', async () => {
    const wrapper = await open(async () => {
      throw new Error("A project named 'shop' already exists.")
    })
    await pick(wrapper, 'shop.json', JSON.stringify(PROJECT))
    await button(wrapper).trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain("A project named 'shop' already exists.")
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })

  it('starts empty when it opens again', async () => {
    const wrapper = await open()
    await pick(wrapper, 'shop.json', JSON.stringify(PROJECT))
    await wrapper.setProps({ open: false })
    await wrapper.setProps({ open: true })

    expect(field(wrapper, 'import-label')).toBe('')
    expect(wrapper.text()).toContain('No file chosen')
  })

  it('says what comes without the file', async () => {
    const wrapper = await open()
    expect(wrapper.text()).toContain(
      'Variables come without their values, files come as written, and volumes start empty.'
    )
  })
})

it('closes on Cancel without importing', async () => {
  const onImport = vi.fn(async () => {})
  const wrapper = await open(onImport)
  await wrapper
    .findAll('button')
    .find(item => item.text() === 'Cancel')!
    .trigger('click')

  expect(wrapper.emitted('update:open')).toEqual([[false]])
  expect(onImport).not.toHaveBeenCalled()
})
