import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import VolumeBackupButton from '@/pages/Application/VolumeBackupButton.vue'
import { createVolumeBackup, type Application, type Container, type Volume } from '@/services/api'
import { container } from '../helpers/containers'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  createVolumeBackup: vi.fn(),
}))

const running = container()
const stopped = container({
  id: 'c2',
  view: { headline: 'inactive', config: 'current', reason: null, detail: null },
})
const data = { id: 'v1', name: 'data', backup_command: null, restore_command: null } as Volume
const dump = { id: 'v2', name: 'dump', backup_command: 'pg_dump', restore_command: null } as Volume

const inline = { template: '<div><slot /></div>' }
const dialogStubs = {
  Dialog: inline,
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: inline,
  DialogDescription: inline,
  DialogFooter: inline,
}

function mountButton(volume: Volume, containers: Container[]) {
  const application = {
    name: 'web',
    label: 'Web',
    project: { name: 'demo' },
    containers,
  } as unknown as Application
  return mount(VolumeBackupButton, {
    props: { application, volume, loadApplication: vi.fn(async () => {}) },
    global: { stubs: dialogStubs },
  })
}

const disabled = (wrapper: ReturnType<typeof mountButton>) =>
  wrapper.find('button').attributes('disabled') !== undefined

beforeEach(() => vi.mocked(createVolumeBackup).mockReset())

describe('the Backup button of a volume', () => {
  it.each([
    ['without a backup command, every container stopped', false, data, [stopped]],
    ['without a backup command, a container running', true, data, [stopped, running]],
    ['with a backup command, every container running', false, dump, [running]],
    ['with a backup command, a container stopped', true, dump, [running, stopped]],
    [
      'with a backup command, a container being stopped',
      true,
      dump,
      [container({ queued: [{ operation: 'stop', task_id: 't1', after: null }] })],
    ],
    [
      'with a backup command, an automatic backup running',
      false,
      dump,
      [container({ live: 'backup_automatic' })],
    ],
    ['with a backup command, no containers', true, dump, []],
  ])('%s: disabled %s', (_name, expected, volume, containers) => {
    expect(disabled(mountButton(volume, containers))).toBe(expected)
  })

  it("of a volume with a backup command asks for the volume's backup, with an optional note", async () => {
    vi.mocked(createVolumeBackup).mockResolvedValue({ task_ids: ['t1'] })
    const wrapper = mountButton(dump, [running])

    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(createVolumeBackup).toHaveBeenCalledWith('demo', 'web', 'dump', undefined)

    await wrapper.get('input').setValue('  Before migration  ')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(createVolumeBackup).toHaveBeenLastCalledWith('demo', 'web', 'dump', 'Before migration')
  })
})
