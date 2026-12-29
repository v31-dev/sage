import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import WorkerKeptData from '@/pages/Worker/WorkerKeptData.vue'
import { deleteKeptFolder, type KeptFolder, type Worker } from '@/services/api'
import { worker } from '../helpers/workers'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  deleteKeptFolder: vi.fn(async () => ({ task_id: 't1' })),
}))

const folder = (overrides: Partial<KeptFolder> = {}): KeptFolder => ({
  container_id: 'c1',
  path: '/opt/sage/containers/c1',
  application: 'demo-web',
  deleting: false,
  ...overrides,
})

function mountSection(folders: KeptFolder[], overrides: Partial<Worker> = {}) {
  const loadWorkerStatus = vi.fn(async () => {})
  const wrapper = mount(WorkerKeptData, {
    props: { worker: { ...worker('w1'), ...overrides } as Worker, folders, loadWorkerStatus },
    global: {
      stubs: {
        CopyButton: true,
        ConfirmationButton: {
          props: ['body', 'disabled', 'disabledReason', 'onConfirm'],
          template:
            '<button data-delete :disabled="disabled" :data-reason="disabledReason" :data-body="body" @click="onConfirm()" />',
        },
      },
    },
  })
  return { wrapper, loadWorkerStatus }
}

beforeEach(() => vi.mocked(deleteKeptFolder).mockClear())

describe('WorkerKeptData', () => {
  it('lists each folder by its application, with where it is', () => {
    const { wrapper } = mountSection([
      folder(),
      folder({ container_id: 'c2', application: null, path: '/opt/sage/containers/c2' }),
    ])
    const [known, unknown] = wrapper.findAll('[data-kept-folder]')
    expect(known!.text()).toContain('demo-web')
    expect(known!.text()).toContain('/opt/sage/containers/c1')
    expect(known!.get('[data-delete]').attributes('data-body')).toContain('all its volumes')
    expect(unknown!.text()).toContain('Unknown application')
  })

  it('deletes the folder chosen and loads the worker again', async () => {
    const other = folder({ container_id: 'c2', path: '/opt/sage/containers/c2' })
    const { wrapper, loadWorkerStatus } = mountSection([folder(), other])
    await wrapper.findAll('[data-delete]')[1]!.trigger('click')
    await flushPromises()
    expect(deleteKeptFolder).toHaveBeenCalledExactlyOnceWith('w1', 'c2')
    expect(loadWorkerStatus).toHaveBeenCalledOnce()
  })

  it.each([
    ['it is being deleted', folder({ deleting: true }), {}, 'This data is being deleted.'],
    ['the worker is not online', folder(), { setup: null }, 'This worker is not online.'],
  ])('disables Delete while %s', (_, kept, overrides, reason) => {
    const button = mountSection([kept], overrides).wrapper.get('[data-delete]')
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('data-reason')).toBe(reason)
  })
})
