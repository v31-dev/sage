import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import ActionButton from '@/components/ActionButton.vue'
import FieldHelp from '@/components/FieldHelp.vue'
import { watchState } from '@/lib/updates'
import VolumeRestoreDialog from '@/pages/Application/VolumeRestoreDialog.vue'
import {
  fetchUnknownBackups,
  downloadBackup,
  deleteBackup,
  fetchApplication,
  fetchProjects,
  fetchVolumeBackups,
  restoreVolumeBackup,
  updateBackupNote,
  type Application,
  type Backup,
  type ProjectPage,
  type Volume,
} from '@/services/api'
import { container } from '../helpers/containers'
import { menuStubs } from '../helpers/menus'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchProjects: vi.fn(),
  fetchApplication: vi.fn(),
  fetchVolumeBackups: vi.fn(),
  restoreVolumeBackup: vi.fn(),
  fetchUnknownBackups: vi.fn(),
  downloadBackup: vi.fn(),
  deleteBackup: vi.fn(),
  updateBackupNote: vi.fn(),
}))

const inline = { template: '<div><slot /></div>' }
// Opened as it is mounted, as a click on its trigger would.
const dialog = {
  props: ['open'],
  emits: ['update:open'],
  mounted(this: { $emit: (event: string, value: boolean) => void }) {
    this.$emit('update:open', true)
  },
  template: '<div><slot /></div>',
}
// Chooses its value as it is told to.
const select = {
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div><slot /></div>',
}
const stubs = {
  Dialog: dialog,
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: inline,
  DialogDescription: inline,
  DialogFooter: inline,
  Select: select,
  SelectTrigger: inline,
  SelectContent: inline,
  SelectValue: inline,
  SelectItem: { template: '<div data-option><slot /><slot name="trailing" /></div>' },
  ...menuStubs,
}

const stopped = container({
  id: 'c1',
  view: { headline: 'inactive', config: 'current', reason: null, detail: null },
})
const running = container({ id: 'c2', worker: { hostname: 'w2', subdomain: 'blue' } })

const data = { id: 'v1', name: 'data', backup_command: null, restore_command: null } as Volume
const dump = { id: 'v3', name: 'dump', backup_command: 'pg_dump', restore_command: null } as Volume
const loaded = {
  id: 'v4',
  name: 'loaded',
  backup_command: 'pg_dump',
  restore_command: 'psql',
} as Volume

const application = (containers = [stopped]) =>
  ({
    name: 'web',
    label: 'Web',
    project: { name: 'demo', label: 'Demo' },
    containers,
    volumes: [data, { id: 'v2', name: 'logs' }, dump, loaded],
  }) as unknown as Application

const defaultProjects = [
  {
    name: 'demo',
    label: 'Demo',
    applications: [{ name: 'web', label: 'Web' }],
  },
] as unknown as ProjectPage[]

const backup = (id: string, fields: Partial<Backup> = {}) =>
  ({
    id,
    s3_path: `base/backups/applications/v1/c1/${id}.tar.gz.enc`,
    source_volume_name: 'data',
    worker_hostname: 'w1',
    automatic: true,
    method: 'files',
    size: 1024 ** 2,
    status: 'succeeded',
    deleting: false,
    saving_note: false,
    note: null,
    reason: null,
    created_at: '2026-01-01T12:00:00',
    ...fields,
  }) as Backup

async function mountDialog(
  containers = [stopped],
  backups = [backup('b7')],
  volume = data,
  projects: ProjectPage[] | Error = defaultProjects
) {
  const topics = followTopics()
  if (projects instanceof Error) vi.mocked(fetchProjects).mockRejectedValue(projects)
  else vi.mocked(fetchProjects).mockResolvedValue(projects)
  vi.mocked(fetchVolumeBackups).mockResolvedValue(backups)
  const loadApplication = vi.fn(async () => {})
  const wrapper = mount(VolumeRestoreDialog, {
    props: {
      application: application(containers),
      volume,
      loadApplication,
    },
    global: { stubs },
  })
  await flushPromises()
  const followed = topics.topic(`volume-backups:${volume.id}`)
  followed.push(await followed.load())
  await flushPromises()
  return { wrapper, loadApplication, followed, topics }
}

type Wrapper = Awaited<ReturnType<typeof mountDialog>>['wrapper']

const row = (wrapper: Wrapper, id: string) => wrapper.find(`[data-backup="${id}"]`)
// The row's buttons at hand, then its menu's items.
const buttons = (wrapper: Wrapper, id: string) =>
  row(wrapper, id)
    .findAll('button:not([data-menu-item]):not([data-confirm])')
    .map(button => button.text())
    .filter(Boolean)
const menu = (wrapper: Wrapper, id: string) =>
  row(wrapper, id)
    .findAll('[data-menu-item]')
    .map(item => item.text())
const menuItem = (wrapper: Wrapper, id: string, text: string) =>
  row(wrapper, id)
    .findAll('[data-menu-item]')
    .find(item => item.text() === text)!

async function confirmDelete(wrapper: Wrapper, id: string) {
  await menuItem(wrapper, id, 'Delete').trigger('click')
  await wrapper.get('[data-confirm]').trigger('click')
  await flushPromises()
}
const button = (wrapper: Wrapper, id: string, text: string) =>
  row(wrapper, id)
    .findAll('button')
    .find(found => found.text() === text)!

const restoreAction = (wrapper: Wrapper) =>
  wrapper.findAllComponents(ActionButton).find(action => action.text().includes('Restore here'))!

const picker = (wrapper: Wrapper, which: 'project' | 'application' | 'volume') =>
  wrapper.find('[data-source-picker]').findAllComponents(select)[
    { project: 0, application: 1, volume: 2 }[which]
  ]!

async function openRestore(wrapper: Wrapper, id: string) {
  await button(wrapper, id, 'Restore').trigger('click')
  await flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(fetchProjects).mockReset()
  vi.mocked(fetchUnknownBackups).mockReset()
  vi.mocked(downloadBackup).mockReset()
  vi.mocked(fetchApplication).mockReset()
  vi.mocked(fetchVolumeBackups).mockReset()
  vi.mocked(restoreVolumeBackup).mockReset()
  vi.mocked(deleteBackup).mockReset()
  vi.mocked(toast.success).mockReset()
  vi.mocked(toast.error).mockReset()
})

describe('what the dialog follows', () => {
  it("follows the volume's backups by its id, loaded from their route, and stops when it goes away", async () => {
    const { wrapper, followed } = await mountDialog()

    expect(watchState).toHaveBeenCalledWith(
      'volume-backups:v1',
      expect.any(Function),
      expect.any(Function)
    )
    expect(fetchVolumeBackups).toHaveBeenCalledWith('demo', 'web', 'data')

    wrapper.unmount()
    expect(followed.stop).toHaveBeenCalledOnce()
  })

  it('shows each pushed list, a backup moving on as it is taken', async () => {
    const { wrapper, followed } = await mountDialog(
      [stopped],
      [backup('b8', { status: 'running' })]
    )
    expect(row(wrapper, 'b8').text()).toContain('In progress')

    followed.push([backup('b8')])
    await flushPromises()

    expect(row(wrapper, 'b8').text()).not.toContain('In progress')
    expect(buttons(wrapper, 'b8')).toEqual(['Restore'])
  })

  it('shows the list pushed after a first load that failed', async () => {
    const topics = followTopics({ pending: true })
    vi.mocked(fetchProjects).mockResolvedValue(defaultProjects)
    const wrapper = mount(VolumeRestoreDialog, {
      props: { application: application(), volume: data, loadApplication: vi.fn(async () => {}) },
      global: { stubs },
    })
    await flushPromises()
    const followed = topics.topic('volume-backups:v1')
    followed.failed(new Error('S3 could not be reached.'))
    await flushPromises()
    expect(wrapper.text()).toContain('S3 could not be reached.')

    followed.push([backup('b7')])
    await flushPromises()

    expect(wrapper.text()).not.toContain('S3 could not be reached.')
    expect(row(wrapper, 'b7').exists()).toBe(true)
  })

  it.each([
    ['a deletion', [backup('b8')], 'removed'],
    ['a deletion that runs on', [backup('b7', { deleting: true }), backup('b8')], 'Deleting'],
    ['a note saved', [backup('b7', { saving_note: true }), backup('b8')], 'Saving note'],
  ])('loads the list again after %s, without waiting for a push', async (_name, after, shown) => {
    vi.mocked(deleteBackup).mockResolvedValue({ task_id: 't1' })
    vi.mocked(updateBackupNote).mockResolvedValue({ task_id: 't9' })
    const { wrapper } = await mountDialog([stopped], [backup('b7'), backup('b8')])
    vi.mocked(fetchVolumeBackups).mockResolvedValue(after)

    if (shown === 'Saving note') {
      await menuItem(wrapper, 'b7', 'Add note').trigger('click')
      await row(wrapper, 'b7').get('[data-note-editor] input').setValue('Fixed')
      await row(wrapper, 'b7').get('[data-note-editor] form').trigger('submit')
      await flushPromises()
    } else {
      await confirmDelete(wrapper, 'b7')
    }

    if (shown === 'removed') expect(row(wrapper, 'b7').exists()).toBe(false)
    else expect(row(wrapper, 'b7').text()).toContain(shown)
  })
})

describe('each backup', () => {
  it('shows its worker and size, with its volume and how it was taken in a tooltip', async () => {
    const { wrapper } = await mountDialog([stopped], [backup('b7', { automatic: false })])

    expect(row(wrapper, 'b7').get('[data-details]').text()).toBe('w1 · 1.0 MiB')
    expect(wrapper.getComponent(FieldHelp).props('text')).toBe(
      'Manual backup of data, taken as files'
    )
  })

  it('that was taken keeps Restore at hand, with its note, Download and Delete in its menu', async () => {
    const { wrapper } = await mountDialog()

    expect(buttons(wrapper, 'b7')).toEqual(['Restore'])
    expect(menu(wrapper, 'b7')).toEqual(expect.arrayContaining(['Add note', 'Download', 'Delete']))
    expect(menu(wrapper, 'b7').slice(-1)).toEqual(['Delete'])
  })

  it('shows its note, edits it inline, and closes Restore when Note opens', async () => {
    vi.mocked(updateBackupNote).mockReset()
    vi.mocked(updateBackupNote).mockResolvedValue({ task_id: 't9' })
    const { wrapper } = await mountDialog([stopped], [backup('b7', { note: 'Before fix' })])
    expect(row(wrapper, 'b7').find('[data-note]').text()).toBe('“Before fix”')

    await button(wrapper, 'b7', 'Restore').trigger('click')
    expect(row(wrapper, 'b7').find('[data-restore]').exists()).toBe(true)

    await menuItem(wrapper, 'b7', 'Edit note').trigger('click')
    expect(row(wrapper, 'b7').find('[data-restore]').exists()).toBe(false)
    expect(row(wrapper, 'b7').find('[data-note-editor]').exists()).toBe(true)

    await row(wrapper, 'b7').get('[data-note-editor] input').setValue('Fixed')
    await row(wrapper, 'b7').get('[data-note-editor] form').trigger('submit')
    await flushPromises()

    expect(updateBackupNote).toHaveBeenCalledWith('b7', 'Fixed')
    expect(row(wrapper, 'b7').find('[data-note-editor]').exists()).toBe(false)
  })

  it('shows Saving note and disables Note while saving', async () => {
    const { wrapper } = await mountDialog([stopped], [backup('b7', { saving_note: true })])
    expect(row(wrapper, 'b7').text()).toContain('Saving note')
    expect(row(wrapper, 'b7').get('[data-edit-note]').attributes('disabled')).toBeDefined()
  })

  it('that was not taken says why and can only be deleted', async () => {
    vi.mocked(deleteBackup).mockResolvedValue({ task_id: 't1' })
    const failed = backup('b6', { status: 'failed', reason: "its worker can't be reached" })
    const { wrapper } = await mountDialog([stopped], [failed])

    expect(row(wrapper, 'b6').text()).toContain('Failed')
    expect(row(wrapper, 'b6').find('[data-reason]').text()).toBe("its worker can't be reached")
    expect(buttons(wrapper, 'b6')).toEqual([])
    expect(menu(wrapper, 'b6')).toEqual(['Delete'])

    await confirmDelete(wrapper, 'b6')

    expect(deleteBackup).toHaveBeenCalledWith('b6')
    expect(toast.success).toHaveBeenCalledWith('Deleting the backup')
  })

  it('that is being taken shows so, with no action', async () => {
    const { wrapper } = await mountDialog([stopped], [backup('b5', { status: 'running' })])

    expect(row(wrapper, 'b5').text()).toContain('In progress')
    expect(buttons(wrapper, 'b5')).toEqual([])
  })
})

describe('a backup being deleted', () => {
  it('shows so, with no action', async () => {
    const { wrapper } = await mountDialog([stopped], [backup('b4', { deleting: true })])

    expect(row(wrapper, 'b4').text()).toContain('Deleting')
    expect(buttons(wrapper, 'b4')).toEqual([])
  })

  it('shows so once its deletion is pushed, its open restore closed', async () => {
    vi.mocked(deleteBackup).mockResolvedValue({ task_id: 't1' })
    const { wrapper, followed } = await mountDialog()
    await openRestore(wrapper, 'b7')

    await confirmDelete(wrapper, 'b7')
    expect(toast.success).toHaveBeenCalledWith('Deleting the backup')
    followed.push([backup('b7', { deleting: true })])
    await flushPromises()

    expect(row(wrapper, 'b7').text()).toContain('Deleting')
    expect(row(wrapper, 'b7').find('[data-restore]').exists()).toBe(false)
    expect(buttons(wrapper, 'b7')).toEqual([])
  })
})

describe('a volume restore', () => {
  it('opens on its row, restores into the first container and this volume, then loads the page again', async () => {
    vi.mocked(restoreVolumeBackup).mockResolvedValue({ task_id: 't1' })
    const { wrapper, loadApplication } = await mountDialog()

    await openRestore(wrapper, 'b7')
    await button(wrapper, 'b7', 'Restore here').trigger('click')
    await flushPromises()

    expect(restoreVolumeBackup).toHaveBeenCalledWith('demo', 'web', 'data', 'b7', 'c1', 'data')
    expect(toast.success).toHaveBeenCalledWith('Restoring volume data')
    expect(loadApplication).toHaveBeenCalledOnce()
    expect(wrapper.findComponent(dialog).props('open')).toBe(false)
  })

  it('is open on one row at a time, and its Restore closes it again', async () => {
    const { wrapper } = await mountDialog([stopped], [backup('b7'), backup('b8')])

    await openRestore(wrapper, 'b7')
    await openRestore(wrapper, 'b8')

    expect(row(wrapper, 'b7').find('[data-restore]').exists()).toBe(false)
    expect(row(wrapper, 'b8').find('[data-restore]').exists()).toBe(true)

    await openRestore(wrapper, 'b8')
    expect(row(wrapper, 'b8').find('[data-restore]').exists()).toBe(false)
  })

  it('closes when its backup is no longer one that can be restored', async () => {
    const { wrapper, followed } = await mountDialog()
    await openRestore(wrapper, 'b7')

    followed.push([])
    await flushPromises()
    followed.push([backup('b7')])
    await flushPromises()

    expect(row(wrapper, 'b7').find('[data-restore]').exists()).toBe(false)
  })

  it('needs the chosen container stopped, and says so', async () => {
    const { wrapper } = await mountDialog([running])
    await openRestore(wrapper, 'b7')

    expect(button(wrapper, 'b7', 'Restore here').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('A restore into this volume needs the container stopped.')
  })

  it.each([
    ['running', running],
    ['stopped', stopped],
  ])(
    'into a volume with a backup command goes into a container that is %s',
    async (_name, chosen) => {
      const { wrapper } = await mountDialog([chosen], [backup('b7')], dump)
      await openRestore(wrapper, 'b7')

      expect(button(wrapper, 'b7', 'Restore here').attributes('disabled')).toBeUndefined()
      expect(wrapper.text()).not.toContain('needs the container')
    }
  )

  it.each([
    [
      'a Delete waits',
      { queued: [{ operation: 'delete' as const, task_id: 't1', after: null }] },
      'This container is being deleted.',
    ],
    ['a Stop runs', { live: 'stop' as const }, 'This container is being stopped.'],
    [
      'Sage recovers it',
      {
        view: {
          headline: 'recovering' as const,
          config: 'current' as const,
          reason: null,
          detail: null,
        },
      },
      'This container is being recovered.',
    ],
  ])(
    'into a container that refuses it while %s says why, in its text and tooltip',
    async (_name, fields, said) => {
      const { wrapper } = await mountDialog([container({ ...stopped, ...fields })])
      await openRestore(wrapper, 'b7')

      expect(button(wrapper, 'b7', 'Restore here').attributes('disabled')).toBeDefined()
      expect(wrapper.get('[data-restore-reason]').text()).toBe(said)
      expect(restoreAction(wrapper).props('reason')).toBe(said)
    }
  )

  it('with no containers says there is none to restore into', async () => {
    const { wrapper } = await mountDialog([])
    await openRestore(wrapper, 'b7')

    expect(button(wrapper, 'b7', 'Restore here').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-restore-reason]').text()).toBe('No containers to restore into.')
    expect(restoreAction(wrapper).props('reason')).toBe('No containers to restore into.')
  })

  it('into a volume with a backup command needs the container running or stopped, and says so', async () => {
    const failed = container({
      view: { headline: 'error', config: 'current', reason: 'failed', detail: null },
    })
    const { wrapper } = await mountDialog([failed], [backup('b7')], dump)
    await openRestore(wrapper, 'b7')

    expect(button(wrapper, 'b7', 'Restore here').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain(
      'A restore into this volume needs the container running or stopped.'
    )
  })

  it('into a volume with a restore command needs the container running, and says so', async () => {
    const { wrapper } = await mountDialog([stopped], [backup('b7')], loaded)
    await openRestore(wrapper, 'b7')

    expect(button(wrapper, 'b7', 'Restore here').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('A restore into this volume needs the container running.')
  })

  it('follows the volume chosen, not the one whose backups it shows', async () => {
    const { wrapper } = await mountDialog([stopped])
    await openRestore(wrapper, 'b7')

    wrapper
      .find('[data-restore]')
      .findAllComponents(select)[1]!
      .vm.$emit('update:modelValue', 'loaded')
    await flushPromises()

    expect(button(wrapper, 'b7', 'Restore here').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('A restore into this volume needs the container running.')
  })

  it('into a volume with a restore command goes into a running container while an automatic backup runs', async () => {
    const backingUp = container({ id: 'c2', live: 'backup_automatic' })
    vi.mocked(restoreVolumeBackup).mockResolvedValue({ task_id: 't1' })
    const { wrapper } = await mountDialog([backingUp], [backup('b7')], loaded)

    await openRestore(wrapper, 'b7')
    await button(wrapper, 'b7', 'Restore here').trigger('click')
    await flushPromises()

    expect(restoreVolumeBackup).toHaveBeenCalledWith('demo', 'web', 'loaded', 'b7', 'c2', 'loaded')
  })

  it('that is refused says why, and loads nothing', async () => {
    vi.mocked(restoreVolumeBackup).mockRejectedValue(
      new Error('This container is busy with another action.')
    )
    const { wrapper, loadApplication } = await mountDialog()

    await openRestore(wrapper, 'b7')
    await button(wrapper, 'b7', 'Restore here').trigger('click')
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('This container is busy with another action.')
    expect(loadApplication).not.toHaveBeenCalled()
  })
})

describe('picking another volume', () => {
  const twoProjects = [
    {
      name: 'demo',
      label: 'Demo',
      applications: [{ name: 'web', label: 'Web' }],
    },
    {
      name: 'ops',
      label: 'Ops',
      applications: [
        { name: 'postgres', label: 'Postgres' },
        { name: 'stateless', label: 'Stateless' },
      ],
    },
  ] as unknown as ProjectPage[]

  it('defaults to this project, application and volume', async () => {
    const { wrapper } = await mountDialog([stopped], [backup('b7')], data, twoProjects)

    expect(picker(wrapper, 'project').props('modelValue')).toBe('demo')
    expect(picker(wrapper, 'application').props('modelValue')).toBe('web')
    expect(picker(wrapper, 'volume').props('modelValue')).toBe('data')
  })

  it('switches to another volume of the same application and restores, downloads and deletes from it', async () => {
    vi.mocked(restoreVolumeBackup).mockResolvedValue({ task_id: 't1' })
    vi.mocked(deleteBackup).mockResolvedValue({ task_id: 't1' })
    const { wrapper, followed, topics } = await mountDialog(
      [stopped],
      [backup('b7')],
      data,
      twoProjects
    )
    const logsBackup = backup('b8', { source_volume_name: 'logs' })
    vi.mocked(fetchVolumeBackups).mockResolvedValue([logsBackup])

    picker(wrapper, 'volume').vm.$emit('update:modelValue', 'logs')
    await flushPromises()
    const next = topics.topic('volume-backups:v2')
    next.push(await next.load())
    await flushPromises()

    expect(followed.stop).toHaveBeenCalledOnce()
    expect(fetchVolumeBackups).toHaveBeenLastCalledWith('demo', 'web', 'logs')

    await menuItem(wrapper, 'b8', 'Download').trigger('click')
    expect(downloadBackup).toHaveBeenCalledWith('b8')

    await confirmDelete(wrapper, 'b8')
    expect(deleteBackup).toHaveBeenCalledWith('b8')

    await openRestore(wrapper, 'b8')
    await button(wrapper, 'b8', 'Restore here').trigger('click')
    await flushPromises()

    expect(restoreVolumeBackup).toHaveBeenCalledWith('demo', 'web', 'data', 'b8', 'c1', 'data')
  })

  it('switches to another project and application, lists its volume backups and restores into this application', async () => {
    vi.mocked(restoreVolumeBackup).mockResolvedValue({ task_id: 't1' })
    vi.mocked(fetchApplication).mockResolvedValue({
      name: 'postgres',
      volumes: [{ id: 'v9', name: 'pgdata' }],
    } as unknown as Application)
    const { wrapper, followed, topics } = await mountDialog(
      [stopped],
      [backup('b7')],
      data,
      twoProjects
    )
    const pgBackup = backup('b9', { source_volume_name: 'pgdata' })
    vi.mocked(fetchVolumeBackups).mockResolvedValue([pgBackup])

    picker(wrapper, 'project').vm.$emit('update:modelValue', 'ops')
    await flushPromises()
    const next = topics.topic('volume-backups:v9')
    next.push(await next.load())
    await flushPromises()

    expect(followed.stop).toHaveBeenCalledOnce()
    expect(fetchApplication).toHaveBeenCalledWith('ops', 'postgres')
    expect(fetchVolumeBackups).toHaveBeenLastCalledWith('ops', 'postgres', 'pgdata')

    await openRestore(wrapper, 'b9')
    await button(wrapper, 'b9', 'Restore here').trigger('click')
    await flushPromises()

    expect(restoreVolumeBackup).toHaveBeenCalledWith('demo', 'web', 'data', 'b9', 'c1', 'data')
  })

  it('edits the note of a backup listed from another volume', async () => {
    vi.mocked(updateBackupNote).mockReset()
    vi.mocked(updateBackupNote).mockResolvedValue({ task_id: 't10' })
    vi.mocked(fetchApplication).mockResolvedValue({
      name: 'postgres',
      volumes: [{ id: 'v9', name: 'pgdata' }],
    } as unknown as Application)
    const { wrapper, topics } = await mountDialog([stopped], [backup('b7')], data, twoProjects)

    picker(wrapper, 'project').vm.$emit('update:modelValue', 'ops')
    await flushPromises()
    topics.topic('volume-backups:v9').push([backup('b9', { source_volume_name: 'pgdata' })])
    await flushPromises()

    await menuItem(wrapper, 'b9', 'Add note').trigger('click')
    await row(wrapper, 'b9').get('[data-note-editor] input').setValue('From postgres')
    await row(wrapper, 'b9').get('[data-note-editor] form').trigger('submit')
    await flushPromises()

    expect(updateBackupNote).toHaveBeenCalledWith('b9', 'From postgres')
  })

  it('says so when the chosen application has no volumes', async () => {
    vi.mocked(fetchApplication).mockResolvedValue({
      name: 'stateless',
      volumes: [],
    } as unknown as Application)
    const { wrapper, followed } = await mountDialog([stopped], [backup('b7')], data, twoProjects)

    picker(wrapper, 'project').vm.$emit('update:modelValue', 'ops')
    await flushPromises()
    picker(wrapper, 'application').vm.$emit('update:modelValue', 'stateless')
    await flushPromises()

    expect(followed.stop).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('This application has no volumes.')
  })

  it('ignores a late volume list when the user switches back before it arrives', async () => {
    let resolveSlow!: (value: Application) => void
    vi.mocked(fetchApplication).mockReturnValue(
      new Promise<Application>(resolve => {
        resolveSlow = resolve
      })
    )
    const { wrapper, topics } = await mountDialog([stopped], [backup('b7')], data, twoProjects)

    picker(wrapper, 'project').vm.$emit('update:modelValue', 'ops')
    await flushPromises()
    picker(wrapper, 'project').vm.$emit('update:modelValue', 'demo')
    await flushPromises()
    const back = topics.followed[topics.followed.length - 1]!
    expect(back.topic).toBe('volume-backups:v1')
    back.push(await back.load())
    await flushPromises()

    resolveSlow({
      name: 'postgres',
      volumes: [{ id: 'v9', name: 'pgdata' }],
    } as unknown as Application)
    await flushPromises()

    expect(picker(wrapper, 'volume').props('modelValue')).toBe('data')
    expect(row(wrapper, 'b7').exists()).toBe(true)
  })
})

describe('volumes no longer configured', () => {
  const lost = (id: string, project: string, app: string, volume: string, fields = {}) =>
    backup(id, {
      source_project_name: project,
      source_application_name: app,
      source_volume_name: volume,
      source_volume_id: `${volume}-id`,
      ...fields,
    })
  const options = (wrapper: Wrapper, which: Parameters<typeof picker>[1]) =>
    picker(wrapper, which)
      .findAll('[data-option]')
      .map((option: { text(): string }) => option.text())
  const pick = async (wrapper: Wrapper, which: Parameters<typeof picker>[1], value: string) => {
    picker(wrapper, which).vm.$emit('update:modelValue', value)
    await flushPromises()
  }

  // The stubbed dialog opens as it is mounted, so the topic is followed twice; the last one is live.
  const live = (topics: Awaited<ReturnType<typeof mountDialog>>['topics']) =>
    topics.followed.filter(entry => entry.topic === 'unknown-backups').pop()!

  async function mountWithUnknown(unknown: Backup[]) {
    const mounted = await mountDialog()
    vi.mocked(fetchUnknownBackups).mockResolvedValue(unknown)
    const topic = live(mounted.topics)
    topic.push(await topic.load())
    await flushPromises()
    return { ...mounted, unknown: topic }
  }

  it('are picked by their recorded names, marked unknown where nothing configured has them', async () => {
    const { wrapper } = await mountWithUnknown([
      lost('b1', 'demo', 'web', 'data'),
      lost('b2', 'demo', 'web', 'data'),
      lost('b3', 'demo', 'gone', 'cache'),
      lost('b4', 'prod', 'postgres', 'dump'),
      lost('b5', 'broken', 'app', 'data', { status: 'corrupted' }),
    ])
    expect(options(wrapper, 'project')).toEqual(['Demo', 'prod (unknown)'])
    expect(options(wrapper, 'application')).toEqual(['Web', 'gone (unknown)'])
    expect(options(wrapper, 'volume')).toEqual([
      'data',
      'logs',
      'dump',
      'loaded',
      'data (unknown)ID: data-id',
    ])
    expect(picker(wrapper, 'volume').props('modelValue')).toBe('data')
    expect(row(wrapper, 'b7').exists()).toBe(true)
    expect(row(wrapper, 'b1').exists()).toBe(false)

    await pick(wrapper, 'volume', 'unknown:data-id')
    expect(['b7', 'b1', 'b2', 'b3'].map(id => row(wrapper, id).exists())).toEqual([
      false,
      true,
      true,
      false,
    ])
    await pick(wrapper, 'application', 'gone')
    expect(picker(wrapper, 'volume').props('modelValue')).toBe('unknown:cache-id')
    expect(row(wrapper, 'b3').exists()).toBe(true)
    expect(fetchApplication).not.toHaveBeenCalled()
  })

  it('are apart though they had the same name, each with all its backups', async () => {
    const { wrapper } = await mountWithUnknown([
      lost('b1', 'demo', 'web', 'uploads', { source_volume_id: 'new' }),
      lost('b2', 'demo', 'web', 'uploads', { source_volume_id: 'old' }),
      lost('b3', 'demo', 'web', 'media', { source_volume_id: 'new' }),
    ])
    expect(options(wrapper, 'volume').slice(4)).toEqual([
      'uploads (unknown)ID: new',
      'uploads (unknown)ID: old',
    ])
    const shown = () => ['b1', 'b2', 'b3'].filter(id => row(wrapper, id).exists())

    await pick(wrapper, 'volume', 'unknown:new')
    expect(shown()).toEqual(['b1', 'b3'])
    expect(wrapper.get('[data-id]').text()).toBe('new')
    await pick(wrapper, 'volume', 'unknown:old')
    expect(shown()).toEqual(['b2'])
    expect(wrapper.get('[data-id]').text()).toBe('old')
  })

  it('are not named while the projects that could have them are not loaded', async () => {
    const { wrapper, topics } = await mountDialog([stopped], [backup('b7')], data, [])
    live(topics).push([lost('b4', 'prod', 'postgres', 'dump')])
    await flushPromises()
    expect(options(wrapper, 'project')).toEqual(['Demo'])
  })

  it('are listed whatever became of the volumes of their application', async () => {
    let settle!: { resolve: (value: Application) => void; reject: (err: Error) => void }
    vi.mocked(fetchApplication).mockImplementation(
      () => new Promise((resolve, reject) => (settle = { resolve, reject }))
    )
    const ops = { name: 'ops', label: 'Ops', applications: [{ name: 'db', label: 'Db' }] }
    const { wrapper, topics } = await mountDialog([stopped], [backup('b7')], data, [
      ...defaultProjects,
      ops as unknown as ProjectPage,
    ])
    live(topics).push([lost('b1', 'ops', 'db', 'old')])
    await flushPromises()

    await pick(wrapper, 'project', 'ops')
    settle.reject(new Error('Application not found.'))
    await flushPromises()
    expect(wrapper.text()).toContain('Application not found.')
    await pick(wrapper, 'volume', 'unknown:old-id')
    expect(wrapper.text()).not.toContain('Application not found.')
    expect(row(wrapper, 'b1').exists()).toBe(true)

    await pick(wrapper, 'application', 'db')
    await pick(wrapper, 'volume', 'unknown:old-id')
    expect(row(wrapper, 'b1').exists()).toBe(true)
    settle.resolve({ volumes: [{ id: 'v9', name: 'new' }] } as unknown as Application)
    await flushPromises()
    expect(picker(wrapper, 'volume').props('modelValue')).toBe('unknown:old-id')
  })

  it('say so when the projects cannot be loaded', async () => {
    const { wrapper } = await mountDialog([stopped], [backup('b7')], data, new Error('Timed out.'))
    expect(wrapper.text()).toContain('Other projects could not be loaded: Timed out.')
    expect(row(wrapper, 'b7').exists()).toBe(true)
  })

  it('restore into this application, and leave the list once corrupted', async () => {
    vi.mocked(restoreVolumeBackup).mockResolvedValue({ task_id: 't1' })
    const archived = lost('lost', 'prod', 'postgres', 'dump')
    const { wrapper, unknown } = await mountWithUnknown([archived])
    await pick(wrapper, 'project', 'prod')
    await menuItem(wrapper, 'lost', 'Download').trigger('click')
    expect(downloadBackup).toHaveBeenCalledWith('lost')
    await openRestore(wrapper, 'lost')
    expect(wrapper.find('[data-restore]').exists()).toBe(true)

    unknown.push([{ ...archived, status: 'corrupted', reason: 'Missing metadata file.' }])
    await flushPromises()
    expect(row(wrapper, 'lost').exists()).toBe(false)

    unknown.push([archived])
    await flushPromises()
    expect(wrapper.find('[data-restore]').exists()).toBe(false)
    await openRestore(wrapper, 'lost')
    await button(wrapper, 'lost', 'Restore here').trigger('click')
    await flushPromises()
    expect(restoreVolumeBackup).toHaveBeenCalledWith('demo', 'web', 'data', 'lost', 'c1', 'data')
    expect(unknown.stop).toHaveBeenCalledOnce()
  })
})

it('names a corrupted archive without recorded names by its path when deleting it', async () => {
  const corrupted = backup('b7', {
    status: 'corrupted',
    reason: 'Missing metadata file.',
    source_volume_name: null,
    worker_hostname: null,
    s3_path: 'sage/backups/applications/v1/c1/archive',
  })
  const { wrapper } = await mountDialog([stopped], [corrupted])
  expect(menu(wrapper, 'b7')).toEqual(['Copy S3 path', 'Delete'])
  await menuItem(wrapper, 'b7', 'Delete').trigger('click')
  expect(wrapper.get('[data-confirm]').attributes('data-description')).toBe(
    'sage/backups/applications/v1/c1/archive'
  )
})
