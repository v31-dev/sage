import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AddContainerButton from '@/pages/Application/AddContainerButton.vue'
import { createContainer, type Application, type WorkerListItem } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { worker } from '../helpers/workers'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  createContainer: vi.fn(async () => ({})),
}))

const inline = { template: '<div><slot /></div>' }
const select = {
  props: ['modelValue', 'disabled'],
  emits: ['update:modelValue'],
  template: '<div data-select :data-value="modelValue"><slot /></div>',
}
const stubs = {
  Dialog: inline,
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: inline,
  DialogDescription: inline,
  DialogFooter: inline,
  SelectTrigger: inline,
  SelectContent: inline,
  Select: select,
  SelectItem: { props: ['value'], template: '<div data-option>{{ value }}</div>' },
  SelectValue: { props: ['placeholder'], template: '<span>{{ placeholder }}</span>' },
}

const application = (hostnames: string[]) =>
  ({
    name: 'web',
    project: { name: 'demo' },
    containers: hostnames.map(hostname => ({ worker: { hostname } })),
  }) as unknown as Application

function setup(workers: WorkerListItem[] | null, onWorkers: string[] = []) {
  const loadApplication = vi.fn(async () => {})
  const wrapper = mount(AddContainerButton, {
    props: { application: application(onWorkers), loadApplication } as never,
    global: { stubs },
  })
  useAppStore().workers = workers
  return { wrapper, loadApplication }
}

async function open(wrapper: ReturnType<typeof setup>['wrapper']) {
  await wrapper
    .findAll('button')
    .find(button => button.text().includes('Add Container'))!
    .trigger('click')
  await flushPromises()
}

const offered = (wrapper: ReturnType<typeof setup>['wrapper']) =>
  wrapper.findAll('[data-option]').map(option => option.text())
const chosen = (wrapper: ReturnType<typeof setup>['wrapper']) =>
  wrapper.get('[data-select]').attributes('data-value')

const addButton = (wrapper: ReturnType<typeof setup>['wrapper']) =>
  wrapper.findAll('button').find(button => button.text() === 'Add')!

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(createContainer).mockClear()
})

describe('the workers it offers', () => {
  it('are the workers of the app store that hold no container of the application, the first chosen', async () => {
    const { wrapper } = setup([worker('w1'), worker('w2'), worker('w3')], ['w2'])

    await open(wrapper)

    expect(offered(wrapper)).toEqual(['w1', 'w3'])
    expect(chosen(wrapper)).toBe('w1')
  })

  it('leave out a worker being removed', async () => {
    const { wrapper } = setup([worker('w1', 'removing'), worker('w2')])

    await open(wrapper)

    expect(offered(wrapper)).toEqual(['w2'])
    expect(chosen(wrapper)).toBe('w2')
  })

  it('are none when every worker holds one, or before the list has loaded', async () => {
    const full = setup([worker('w1')], ['w1'])
    await open(full.wrapper)
    expect(offered(full.wrapper)).toEqual([])
    expect(full.wrapper.text()).toContain('No workers available')

    const before = setup(null)
    await open(before.wrapper)
    expect(offered(before.wrapper)).toEqual([])
  })

  it('says so when the app store could not load the workers', async () => {
    const { wrapper } = setup(null)
    useAppStore().workersError = 'Failed to fetch workers'

    await open(wrapper)

    expect(wrapper.text()).toContain('Failed to load available workers')
  })
})

describe('adding', () => {
  it('adds a container on the chosen worker and loads the application again', async () => {
    const { wrapper, loadApplication } = setup([worker('w1'), worker('w3')])
    await open(wrapper)
    wrapper.findComponent(select).vm.$emit('update:modelValue', 'w3')

    await addButton(wrapper).trigger('click')
    await flushPromises()

    expect(createContainer).toHaveBeenCalledWith('demo', 'web', { worker: 'w3' })
    expect(loadApplication).toHaveBeenCalledOnce()
  })

  it('blocks submission when a push removes, marks removing, or attaches the selected worker until eligible again', async () => {
    const { wrapper } = setup([worker('w1'), worker('w2')])
    await open(wrapper)
    expect(chosen(wrapper)).toBe('w1')
    expect(addButton(wrapper).attributes('disabled')).toBeUndefined()

    // Worker removed by a push.
    useAppStore().workers = [worker('w2')]
    await flushPromises()
    expect(chosen(wrapper)).toBe('')
    expect(addButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('The selected worker is no longer available.')
    await addButton(wrapper).trigger('click')
    await flushPromises()
    expect(createContainer).not.toHaveBeenCalled()

    // Worker returns as removing — still ineligible.
    useAppStore().workers = [worker('w1', 'removing'), worker('w2')]
    await flushPromises()
    expect(addButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('The selected worker is no longer available.')

    // Worker becomes eligible again — selection recovers and submission works.
    useAppStore().workers = [worker('w1'), worker('w2')]
    await flushPromises()
    expect(chosen(wrapper)).toBe('w1')
    expect(addButton(wrapper).attributes('disabled')).toBeUndefined()
    expect(wrapper.text()).not.toContain('The selected worker is no longer available.')

    // Another tab attaches the application to w1.
    await wrapper.setProps({ application: application(['w1']) })
    await flushPromises()
    expect(chosen(wrapper)).toBe('')
    expect(addButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('The selected worker is no longer available.')
    await addButton(wrapper).trigger('click')
    await flushPromises()
    expect(createContainer).not.toHaveBeenCalled()

    // Picking an eligible worker clears the error and submits that worker.
    wrapper.findComponent(select).vm.$emit('update:modelValue', 'w2')
    await flushPromises()
    expect(chosen(wrapper)).toBe('w2')
    expect(addButton(wrapper).attributes('disabled')).toBeUndefined()
    await addButton(wrapper).trigger('click')
    await flushPromises()
    expect(createContainer).toHaveBeenCalledWith('demo', 'web', { worker: 'w2' })
  })
})
