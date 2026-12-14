import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ActionButton from '@/components/ActionButton.vue'
import VolumeBackupButton from '@/pages/Application/VolumeBackupButton.vue'
import { createVolumeBackup, type Application, type Container, type Volume } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { setS3State } from '../helpers/app'
import { container, deployedTarget } from '../helpers/containers'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  createVolumeBackup: vi.fn(),
}))

const running = container({ target: deployedTarget('running') })
const stopped = container({
  id: 'c2',
  view: { headline: 'inactive', config: 'current', reason: null, detail: null },
  target: deployedTarget('stopped'),
})
// Added and never deployed: inactive, with no record on its worker.
const neverDeployed = container({
  id: 'c3',
  view: { headline: 'inactive', config: 'not_deployed', reason: null, detail: null },
  target: { kind: 'absent', record: null },
})
// Restored into before its first Deploy: still not deployed, but its record has the restore's outcome.
const restoredFirst = container({
  id: 'c4',
  view: { headline: 'inactive', config: 'not_deployed', reason: null, detail: null },
  target: {
    kind: 'present',
    record: {
      applied: null,
      settled: {
        runtime_goal: 'stopped',
        result: 'succeeded',
        committed_at: '2026-01-01T00:00:00',
      },
    },
  },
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

beforeEach(() => {
  setActivePinia(createPinia())
  setS3State('ok')
  vi.mocked(createVolumeBackup).mockReset()
})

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
      [
        container({
          target: deployedTarget('running'),
          queued: [{ operation: 'stop', task_id: 't1', after: null }],
        }),
      ],
    ],
    [
      'with a backup command, an automatic backup running',
      false,
      dump,
      [container({ target: deployedTarget('running'), live: 'backup_automatic' })],
    ],
    ['with a backup command, no containers', true, dump, []],
    ['without a backup command, a container never deployed', true, data, [neverDeployed]],
    [
      'without a backup command, one container stopped and one never deployed',
      true,
      data,
      [stopped, neverDeployed],
    ],
    [
      'without a backup command, a container restored before its first Deploy',
      false,
      data,
      [restoredFirst],
    ],
  ])('%s: disabled %s', (_name, expected, volume, containers) => {
    expect(disabled(mountButton(volume, containers))).toBe(expected)
  })

  it.each([
    ['not configured', 'not_configured'],
    ['not loaded yet', null],
  ] as const)('is disabled while S3 is %s', (_name, state) => {
    if (state) setS3State(state)
    else useAppStore().info = null

    expect(disabled(mountButton(data, [stopped]))).toBe(true)
  })

  it.each([
    ['S3 is not set up', data, [stopped], 'S3 is not set up.', false],
    ['no containers', data, [], 'No containers to back up.', true],
    ['a container never deployed', data, [neverDeployed], 'A container was never deployed.', true],
    ['a container running', data, [stopped, running], 'Every container must be stopped.', true],
    ['a container stopped', dump, [running, stopped], 'Every container must be running.', true],
    ['every container stopped', data, [stopped], '', true],
  ] as const)('says why it is disabled: %s', (_name, volume, containers, said, s3) => {
    if (!s3) setS3State('not_configured')

    const reason = mountButton(volume, [...containers])
      .getComponent(ActionButton)
      .props('reason')

    expect(reason).toBe(said)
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
