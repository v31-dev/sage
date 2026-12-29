import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import KeptVolumeCard from '@/pages/Application/KeptVolumeCard.vue'
import {
  deleteKeptVolume,
  type Application,
  type KeptVolume,
  type WorkerListItem,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { worker } from '../helpers/workers'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  deleteKeptVolume: vi.fn(async () => ({ task_ids: ['t1'] })),
}))

const kept = (overrides: Partial<KeptVolume> = {}): KeptVolume => ({
  id: 'v1',
  name: null,
  path: null,
  folders: ['w1', 'w2'].map(name => ({
    worker: name,
    container_id: `on-${name}`,
    path: `/opt/sage/containers/on-${name}/volumes/v1`,
  })),
  deleting: false,
  ...overrides,
})

function mountCard(volume = kept(), workers: WorkerListItem[] = [worker('w1'), worker('w2')]) {
  useAppStore().workers = workers
  const loadApplication = vi.fn(async () => {})
  const application = { name: 'web', project: { name: 'demo' } } as Application
  const wrapper = mount(KeptVolumeCard, {
    props: { application, volume, loadApplication },
    global: {
      stubs: {
        CopyButton: true,
        AddVolumeButton: true,
        ConfirmationButton: {
          props: ['body', 'disabled', 'disabledReason', 'onConfirm'],
          template:
            '<button data-delete :disabled="disabled" :data-reason="disabledReason" :data-body="body" @click="onConfirm()" />',
        },
      },
    },
  })
  return { wrapper, button: wrapper.get('[data-delete]'), loadApplication }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(deleteKeptVolume).mockClear()
})

describe('KeptVolumeCard', () => {
  it('shows where the data is, and names every worker it is deleted from', () => {
    const { wrapper, button } = mountCard()
    expect(wrapper.findAll('[data-kept-volume-folder]').map(found => found.text())).toEqual([
      expect.stringContaining('/opt/sage/containers/on-w1/volumes/v1'),
      expect.stringContaining('/opt/sage/containers/on-w2/volumes/v1'),
    ])
    expect(wrapper.get('[data-id]').text()).toBe('v1')
    expect(button.attributes('data-body')).toContain('deleted from w1, w2.')
  })

  it.each([
    ['uploads', '/app/uploads', ['Name: uploads', 'Path: /app/uploads']],
    [null, '/app/uploads', ['Path: /app/uploads']],
    [null, null, []],
  ])('names it by what is still known: %s, %s', (name, path, known) => {
    const { wrapper } = mountCard(kept({ name, path }))
    expect(wrapper.findAll('[data-known]').map(line => line.text())).toEqual(known)
  })

  it('deletes it and loads the application again', async () => {
    const { button, loadApplication } = mountCard()
    await button.trigger('click')
    await flushPromises()
    expect(deleteKeptVolume).toHaveBeenCalledExactlyOnceWith('demo', 'web', 'v1', [
      'on-w1',
      'on-w2',
    ])
    expect(loadApplication).toHaveBeenCalledOnce()
  })

  it.each([
    ['it is being deleted', kept({ deleting: true }), undefined, 'This data is being deleted.'],
    [
      'one of its workers is not online',
      kept(),
      [worker('w1'), worker('w2', 'offline', { ssh: 'unreachable' })],
      'Worker w2 is not online.',
    ],
  ])('disables Delete while %s', (_, volume, workers, reason) => {
    const { button } = mountCard(volume, workers)
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('data-reason')).toBe(reason)
  })
})
