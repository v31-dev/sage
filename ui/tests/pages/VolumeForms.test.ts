import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import AddVolumeButton from '@/pages/Application/AddVolumeButton.vue'
import VolumeCard from '@/pages/Application/VolumeCard.vue'
import {
  addBackVolume,
  createVolume,
  updateVolume,
  type Application,
  type Volume,
} from '@/services/api'
import { setS3State } from '../helpers/app'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  addBackVolume: vi.fn(),
  createVolume: vi.fn(),
  updateVolume: vi.fn(),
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
  FieldLabelHelp: { props: ['for', 'help'], template: '<label :for="$props.for"><slot /></label>' },
  BackupScheduleField: true,
  VolumeBackupButton: true,
  VolumeRestoreDialog: true,
  ConfirmationButton: true,
  IconButton: { props: ['label'], template: '<button data-edit>{{ label }}</button>' },
}

const application = {
  name: 'web',
  project: { name: 'demo' },
  containers: [],
} as unknown as Application
const volume = (fields: Partial<Volume> = {}) =>
  ({
    id: 'v2',
    name: 'dump',
    path: '/dump',
    backup_schedule: null,
    backup_command: null,
    restore_command: null,
    ...fields,
  }) as Volume

const click = async (wrapper: ReturnType<typeof mount>, text: string) => {
  await wrapper
    .findAll('button')
    .find(button => button.text().trim() === text)!
    .trigger('click')
  await flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(createVolume).mockReset()
  vi.mocked(updateVolume).mockReset()
})

it('shows the ID of a volume', () => {
  const wrapper = mount(VolumeCard, {
    props: { application, volume: volume(), loadApplication: async () => {} },
    global: { stubs },
  })
  expect(wrapper.get('[data-id]').text()).toBe('v2')
})

describe('adding a volume back', () => {
  const mountKept = (name: string | null, path: string | null, deleting = false) =>
    mount(AddVolumeButton, {
      props: {
        application,
        kept: { id: 'v1', name, path, folders: [], deleting },
        loadApplication: vi.fn(async () => {}),
      },
      global: { stubs },
    })

  it('starts from what is known of it, which can be changed, and keeps its id', async () => {
    vi.mocked(createVolume).mockClear()
    vi.mocked(addBackVolume).mockResolvedValue(volume())
    const wrapper = mountKept('data', '/data')
    await click(wrapper, 'Add back')
    expect(wrapper.find<HTMLInputElement>('#volume-name').element.value).toBe('data')
    expect(wrapper.text()).toContain('Where it was mounted before.')
    await wrapper.find('#volume-path').setValue('/uploads')

    await click(wrapper, 'Add')

    expect(addBackVolume).toHaveBeenCalledWith('demo', 'web', 'v1', {
      name: 'data',
      path: '/uploads',
      backup_schedule: null,
      backup_command: null,
      restore_command: null,
    })
    expect(createVolume).not.toHaveBeenCalled()
  })

  it('says so when where it was mounted is not known', async () => {
    const wrapper = mountKept(null, null)
    await click(wrapper, 'Add back')
    expect(wrapper.find<HTMLInputElement>('#volume-path').element.value).toBe('')
    expect(wrapper.text()).toContain("Sage doesn't know where it was mounted.")
  })

  it('refuses to be sent once a deletion starts while it is open', async () => {
    vi.mocked(addBackVolume).mockClear()
    const wrapper = mountKept('data', '/data')
    await click(wrapper, 'Add back')
    await wrapper.setProps({
      kept: { id: 'v1', name: 'data', path: '/data', folders: [], deleting: true },
    })
    await click(wrapper, 'Add')
    expect(addBackVolume).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('This data is being deleted.')
  })

  it('is disabled while its data is being deleted', () => {
    const button = mountKept('data', '/data', true)
      .findAll('button')
      .find(found => found.text().trim() === 'Add back')!
    expect(button.attributes('disabled')).toBeDefined()
  })
})

describe('adding a volume', () => {
  function mountAdd() {
    const wrapper = mount(AddVolumeButton, {
      props: { application, loadApplication: vi.fn(async () => {}) },
      global: { stubs },
    })
    return wrapper
  }

  it('sends its commands, several lines kept, and blank ones as none', async () => {
    vi.mocked(createVolume).mockResolvedValue(volume())
    const wrapper = mountAdd()
    await click(wrapper, 'Add Volume')
    await wrapper.find('#volume-name').setValue('dump')
    await wrapper.find('#volume-path').setValue('/dump')
    await wrapper.find('#volume-backup-command').setValue('pg_dump -f /dump/db.sql\nsync')

    await click(wrapper, 'Add')

    expect(createVolume).toHaveBeenCalledWith('demo', 'web', {
      name: 'dump',
      path: '/dump',
      backup_schedule: null,
      backup_command: 'pg_dump -f /dump/db.sql\nsync',
      restore_command: null,
    })
  })

  it('stays open and busy until the page has loaded the new volume', async () => {
    vi.mocked(createVolume).mockResolvedValue(volume())
    let loaded!: () => void
    const loadApplication = vi.fn(() => new Promise<void>(resolve => (loaded = resolve)))
    const wrapper = mount(AddVolumeButton, {
      props: { application, loadApplication },
      global: {
        stubs: {
          ...stubs,
          Dialog: { props: ['open'], template: '<div :data-open="open"><slot /></div>' },
        },
      },
    })
    await click(wrapper, 'Add Volume')
    await wrapper.find('#volume-name').setValue('dump')
    await wrapper.find('#volume-path').setValue('/dump')

    await click(wrapper, 'Add')
    expect(wrapper.get('[data-open]').attributes('data-open')).toBe('true')
    expect(
      wrapper
        .findAll('button')
        .find(b => b.text().trim() === 'Add')!
        .attributes('disabled')
    ).toBeDefined()

    loaded()
    await flushPromises()
    expect(wrapper.get('[data-open]').attributes('data-open')).toBe('false')
  })

  it("shows the manager's refusal of a restore command without a backup command", async () => {
    vi.mocked(createVolume).mockRejectedValue(
      new Error('A restore command needs a backup command.')
    )
    const wrapper = mountAdd()
    await click(wrapper, 'Add Volume')
    await wrapper.find('#volume-name').setValue('dump')
    await wrapper.find('#volume-path').setValue('/dump')
    await wrapper.find('#volume-restore-command').setValue('psql -f /dump/db.sql')

    await click(wrapper, 'Add')

    expect(createVolume).toHaveBeenCalledWith(
      'demo',
      'web',
      expect.objectContaining({ backup_command: null, restore_command: 'psql -f /dump/db.sql' })
    )
    expect(wrapper.text()).toContain('A restore command needs a backup command.')
  })
})

describe('a volume card', () => {
  const mountCard = (shown: Volume) =>
    mount(VolumeCard, {
      props: { application, volume: shown, loadApplication: vi.fn(async () => {}) },
      global: { stubs },
    })

  it.each([
    [
      'with a backup command',
      'pg_dump',
      'Live',
      'Backed up while the container runs, by its command',
    ],
    [
      'without one',
      null,
      'Stops container',
      'Backed up with the container stopped; a scheduled backup pauses it',
    ],
  ])(
    '%s says how it is backed up, explained in its tooltip',
    (_name, backup_command, label, explained) => {
      const kind = mountCard(volume({ backup_command })).get('[data-backup-kind]')
      expect(kind.text()).toBe(label)
      expect(kind.attributes('data-explained')).toBe(explained)
    }
  )

  it('shows its path under its name and its schedule on one line', () => {
    const wrapper = mountCard(volume())
    expect(wrapper.get('[data-volume-path]').text()).toBe('/dump')
    expect(wrapper.get('[data-schedule]').text()).toBe('Not scheduled')
  })

  it('edits its commands, prefilled, and sends a cleared one as none', async () => {
    vi.mocked(updateVolume).mockResolvedValue(volume())
    const wrapper = mountCard(volume({ backup_command: 'pg_dump', restore_command: 'psql' }))
    await click(wrapper, 'Edit')
    const restore = wrapper.find<HTMLTextAreaElement>('#edit-volume-v2-restore-command')
    expect(restore.element.value).toBe('psql')

    await restore.setValue('')
    await click(wrapper, 'Save')

    expect(updateVolume).toHaveBeenCalledWith('demo', 'web', 'dump', {
      name: 'dump',
      path: '/dump',
      backup_schedule: null,
      backup_command: 'pg_dump',
      restore_command: null,
    })
  })

  it('labels its path field as the path', () => {
    const label = mountCard(volume()).find('label[for="edit-volume-path"]')
    expect(label.text()).toBe('Path')
  })

  it('explains volume deletion refusals as container state changes, then re-enables', async () => {
    const withContainers = (
      containers: Array<{
        view: { headline: string }
        queued: Array<{ operation: string }>
        restore_incident?: string
      }>
    ) => ({ ...application, containers }) as unknown as Application
    const wrapper = mount(VolumeCard, {
      props: {
        application: withContainers([{ view: { headline: 'active' }, queued: [] }]),
        volume: volume(),
        loadApplication: vi.fn(async () => {}),
      },
      global: { stubs },
    })

    const confirm = () => wrapper.getComponent(ConfirmationButton)
    expect(confirm().props('disabled')).toBe(true)
    expect(confirm().props('disabledReason')).toBe(
      'Deleting a volume needs every container stopped.'
    )

    await wrapper.setProps({
      application: withContainers([
        { view: { headline: 'active' }, queued: [] },
        { view: { headline: 'stopping' }, queued: [{ operation: 'stop' }], restore_incident: 'r1' },
      ]),
    })
    expect(confirm().props('disabled')).toBe(true)
    expect(confirm().props('disabledReason')).toBe(
      "Volumes can't be deleted while a container has an unacknowledged restore."
    )

    await wrapper.setProps({
      application: withContainers([
        { view: { headline: 'inactive' }, queued: [{ operation: 'deploy' }] },
      ]),
    })
    expect(confirm().props('disabled')).toBe(true)
    expect(confirm().props('disabledReason')).toBe('A container has a pending action.')

    await wrapper.setProps({
      application: withContainers([{ view: { headline: 'inactive' }, queued: [] }]),
    })
    expect(confirm().props('disabled')).toBe(false)
    expect(confirm().props('disabledReason')).toBeUndefined()
  })

  it('scopes the volume deletion prompt to the configured S3 store when present, and notes archives stay untouched otherwise', async () => {
    setS3State('not_configured')
    const wrapper = mountCard(volume())
    const confirm = () => wrapper.getComponent(ConfirmationButton)

    expect(confirm().props('body')).toContain('No S3 store is configured')
    expect(confirm().props('body')).not.toContain('all its backups')

    setS3State('ok')
    await flushPromises()
    expect(confirm().props('body')).toContain('configured S3 store')
    expect(confirm().props('body')).not.toContain('all its backups')
  })
})
