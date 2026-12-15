import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import EditWorkerButton from '@/pages/Worker/EditWorkerButton.vue'
import { updateWorker, type Worker } from '@/services/api'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  updateWorker: vi.fn(),
}))

const inline = { template: '<div><slot /></div>' }
const stubs = {
  Dialog: inline,
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: inline,
  DialogDescription: inline,
  DialogFooter: inline,
}

const worker = (subdomain: string | null, status = 'online', builds = false) =>
  ({ hostname: 'w1', subdomain, builds, view: { status } }) as unknown as Worker

const loadWorkerStatus = vi.fn(async () => {})

async function open(current: Worker) {
  const wrapper = mount(EditWorkerButton, {
    props: { worker: current, loadWorkerStatus },
    global: { stubs },
  })
  await wrapper
    .findAll('button')
    .find(button => button.attributes('aria-label') === 'Edit')!
    .trigger('click')
  return wrapper
}

const save = async (wrapper: Awaited<ReturnType<typeof open>>) => {
  await wrapper
    .findAll('button')
    .find(button => button.text() === 'Save')!
    .trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.mocked(updateWorker).mockReset()
  loadWorkerStatus.mockClear()
})

describe('editing a worker', () => {
  it('is not offered while the worker is being removed, and says so', () => {
    const wrapper = mount(EditWorkerButton, {
      props: { worker: worker('eu1', 'removing'), loadWorkerStatus },
      global: {
        stubs: { ...stubs, TooltipContent: { template: '<div data-tooltip><slot /></div>' } },
      },
    })

    const edit = wrapper
      .findAll('button')
      .find(button => button.attributes('aria-label') === 'Edit')!
    expect(edit.attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-tooltip]').text()).toBe('This worker is being removed.')
  })

  it("opens with the worker's subdomain", async () => {
    const wrapper = await open(worker('eu1'))

    expect((wrapper.get('#worker-edit-subdomain').element as HTMLInputElement).value).toBe('eu1')
  })

  it('sends the subdomain, trimmed, and then has the page load the worker again', async () => {
    vi.mocked(updateWorker).mockResolvedValue(worker('eu2'))
    const wrapper = await open(worker('eu1'))

    await wrapper.get('#worker-edit-subdomain').setValue(' eu2 ')
    await save(wrapper)

    expect(updateWorker).toHaveBeenCalledWith('w1', { subdomain: 'eu2', builds: false })
    expect(loadWorkerStatus).toHaveBeenCalledOnce()
  })

  it('opens with builds as the worker has them, off unless turned on, and sends what is ticked', async () => {
    vi.mocked(updateWorker).mockResolvedValue(worker('eu1'))
    const off = await open(worker('eu1'))
    expect(off.get('#worker-edit-builds').attributes('aria-checked')).toBe('false')
    expect(off.get('[data-builds]').text()).toContain(
      "Builds share the memory of this worker's applications."
    )
    await off.get('#worker-edit-builds').trigger('click')
    await save(off)
    expect(updateWorker).toHaveBeenLastCalledWith('w1', { subdomain: 'eu1', builds: true })

    const on = await open(worker('eu1', 'online', true))
    expect(on.get('#worker-edit-builds').attributes('aria-checked')).toBe('true')
    await on.get('#worker-edit-builds').trigger('click')
    await save(on)
    expect(updateWorker).toHaveBeenLastCalledWith('w1', { subdomain: 'eu1', builds: false })
  })

  it("shows the manager's refusal and leaves the page as it is", async () => {
    vi.mocked(updateWorker).mockRejectedValue(
      new Error('A worker with subdomain eu2 already exists.')
    )
    const wrapper = await open(worker('eu1'))

    await wrapper.get('#worker-edit-subdomain').setValue('eu2')
    await save(wrapper)

    expect(wrapper.text()).toContain('A worker with subdomain eu2 already exists.')
    expect(loadWorkerStatus).not.toHaveBeenCalled()
  })
})
