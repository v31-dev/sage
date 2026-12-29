import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import ActionButton from '@/components/ActionButton.vue'
import IconButton from '@/components/IconButton.vue'
import BackupsMenu from '@/pages/Backup/BackupsMenu.vue'
import CreateBackupButton from '@/pages/Backup/CreateBackupButton.vue'
import {
  createBackup,
  discoverBackups,
  discoverWorkerBackups,
  type BackupStatus,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { setS3State } from '../helpers/app'
import { menuStubs } from '../helpers/menus'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  createBackup: vi.fn(),
  discoverBackups: vi.fn(),
  discoverWorkerBackups: vi.fn(),
}))

const status = (backup: boolean, discovery: boolean): BackupStatus => ({
  platform_backup_in_progress: backup,
  discovery_in_progress: discovery,
  worker_discovery_in_progress: false,
  clear_in_progress: false,
  configured: true,
})

const inline = { template: '<div><slot /></div>' }
const stubs = {
  ...menuStubs,
  Dialog: inline,
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: inline,
  DialogDescription: inline,
  DialogFooter: inline,
}

// Mounted with the page's backup status, which `push` replaces as the page's would be on each state pushed.
function setup(
  component: typeof CreateBackupButton | typeof BackupsMenu,
  initial: BackupStatus | null = status(false, false)
) {
  const wrapper = mount(component, { props: { status: initial }, global: { stubs } })
  const push = (next: BackupStatus) => wrapper.setProps({ status: next })
  return { wrapper, push }
}

const action = (wrapper: ReturnType<typeof setup>['wrapper'], which: 'backup' | 'discovery') =>
  wrapper.get(which === 'backup' ? 'button' : '[data-discover-backups]')
const busy = (wrapper: ReturnType<typeof setup>['wrapper']) =>
  wrapper.find('.animate-spin').exists()
const disabled = (wrapper: ReturnType<typeof setup>['wrapper'], which: 'backup' | 'discovery') =>
  action(wrapper, which).attributes('disabled') !== undefined

beforeEach(() => {
  setActivePinia(createPinia())
  setS3State('ok')
  vi.mocked(createBackup).mockReset()
  vi.mocked(discoverBackups).mockReset()
  vi.mocked(toast.success).mockReset()
  vi.mocked(toast.error).mockReset()
})

describe.each([
  ['Create Backup', CreateBackupButton, 'backup'],
  ['Discover backups', BackupsMenu, 'discovery'],
] as const)('the %s action, as to the backup status of the page', (_name, component, which) => {
  const inProgress = (on: boolean) => (which === 'backup' ? status(on, false) : status(false, on))
  const other = (on: boolean) => (which === 'backup' ? status(false, on) : status(on, false))

  it('shows its own work as running from the first status, and nothing before the status has loaded', () => {
    expect(busy(setup(component, inProgress(true)).wrapper)).toBe(true)
    expect(busy(setup(component, null).wrapper)).toBe(false)
  })

  it('shows its own work while it is in progress, with an explanation until it finishes', async () => {
    const { wrapper, push } = setup(component)
    expect([busy(wrapper), disabled(wrapper, which)]).toEqual([false, false])

    await push(inProgress(true))
    await flushPromises()
    expect([busy(wrapper), disabled(wrapper, which)]).toEqual([true, true])
    if (which === 'backup') {
      expect(wrapper.getComponent(ActionButton).props('reason')).toBe(
        'A backup is already running.'
      )
    } else {
      expect(action(wrapper, which).text()).toContain('Looking for backups in S3.')
    }

    await push(inProgress(false))
    await flushPromises()
    expect([busy(wrapper), disabled(wrapper, which)]).toEqual([false, false])
    if (which === 'backup') {
      expect(wrapper.getComponent(ActionButton).props('reason')).toBeUndefined()
    } else {
      expect(action(wrapper, which).text()).not.toContain('Looking for backups in S3.')
    }
  })

  it('does not show the other work as its own', async () => {
    const { wrapper, push } = setup(component)

    await push(other(true))
    await flushPromises()

    expect([busy(wrapper), disabled(wrapper, which)]).toEqual([false, false])
  })

  it('is disabled while S3 is not configured, as the manager refuses it then', async () => {
    useAppStore().info = null
    const { wrapper } = setup(component)
    expect(disabled(wrapper, which)).toBe(true)

    setS3State('not_configured')
    await flushPromises()
    expect(disabled(wrapper, which)).toBe(true)
    if (which === 'backup') {
      expect(wrapper.getComponent(ActionButton).props('reason')).toBe('S3 is not set up.')
    } else {
      expect(action(wrapper, which).text()).toContain('S3 is not set up.')
    }

    setS3State('ok')
    await flushPromises()
    expect(disabled(wrapper, which)).toBe(false)
    if (which === 'backup') {
      expect(wrapper.getComponent(ActionButton).props('reason')).toBeUndefined()
    } else {
      expect(action(wrapper, which).text()).not.toContain('S3 is not set up.')
    }
  })
})

describe('the Create Backup button', () => {
  it('submits without a note, shows the work at once, and says it started', async () => {
    const { wrapper } = setup(CreateBackupButton)
    vi.mocked(createBackup).mockResolvedValue({ task_id: 't1' })

    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(createBackup).toHaveBeenCalledWith(undefined)
    expect(toast.success).toHaveBeenCalledWith('Creating a backup')
    expect(busy(wrapper)).toBe(true)
  })

  it('passes a trimmed note when entered in the dialog', async () => {
    const { wrapper } = setup(CreateBackupButton)
    vi.mocked(createBackup).mockResolvedValue({ task_id: 't1' })

    await wrapper.get('input').setValue('  Before upgrade  ')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(createBackup).toHaveBeenCalledWith('Before upgrade')
  })

  it('gives the button back, saying why, when the backup could not be started', async () => {
    const { wrapper } = setup(CreateBackupButton)
    vi.mocked(createBackup).mockRejectedValue(new Error('S3 could not be reached.'))

    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('S3 could not be reached.')
    expect(disabled(wrapper, 'backup')).toBe(false)
  })
})

describe('the Backups overflow menu', () => {
  it('shows the work at once on the trigger and menu item when clicked, and says it started', async () => {
    const { wrapper } = setup(BackupsMenu)
    vi.mocked(discoverBackups).mockResolvedValue({ task_id: 't1' })

    await action(wrapper, 'discovery').trigger('click')
    await flushPromises()

    expect(discoverBackups).toHaveBeenCalledOnce()
    expect(toast.success).toHaveBeenCalledWith('Looking for backups in S3')
    expect(busy(wrapper)).toBe(true)
    expect(wrapper.getComponent(IconButton).props('loading')).toBe(true)
    expect(wrapper.getComponent(IconButton).props('tooltip')).toBe('Looking for backups in S3…')
  })

  it('gives the action back, saying why, when the search could not be started', async () => {
    const { wrapper } = setup(BackupsMenu)
    vi.mocked(discoverBackups).mockRejectedValue(new Error('S3 could not be reached.'))

    await action(wrapper, 'discovery').trigger('click')
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('S3 could not be reached.')
    expect(disabled(wrapper, 'discovery')).toBe(false)
    expect(wrapper.getComponent(IconButton).props('loading')).toBe(false)
  })

  it('goes on when a status without the search arrives before the search is queued', async () => {
    const { wrapper, push } = setup(BackupsMenu)
    vi.mocked(discoverBackups).mockResolvedValue({ task_id: 't1' })
    await action(wrapper, 'discovery').trigger('click')
    await flushPromises()

    await push(status(false, true))
    await flushPromises()
    expect(busy(wrapper)).toBe(true)

    await push(status(false, false))
    await flushPromises()
    expect(busy(wrapper)).toBe(false)
  })
})

describe('Look on workers', () => {
  const empty = { ...status(false, false), configured: false }
  const look = (wrapper: ReturnType<typeof setup>['wrapper']) =>
    wrapper.find('[data-look-on-workers]')

  it('is offered only once it is known that nothing is configured, also without S3', () => {
    setS3State('not_configured')
    expect(look(setup(BackupsMenu, null).wrapper).exists()).toBe(false)
    expect(look(setup(BackupsMenu).wrapper).exists()).toBe(false)
    expect(look(setup(BackupsMenu, empty).wrapper).attributes('disabled')).toBeUndefined()
  })

  it('shows the work from the click until the status says it ended', async () => {
    vi.mocked(discoverWorkerBackups).mockResolvedValue({ task_id: 't1' })
    const { wrapper, push } = setup(BackupsMenu, empty)

    await look(wrapper).trigger('click')
    await flushPromises()
    expect(toast.success).toHaveBeenCalledWith('Looking for backups on workers')
    expect(look(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.getComponent(IconButton).props('tooltip')).toBe(
      'Looking for backups on workers…'
    )

    await push({ ...empty, worker_discovery_in_progress: true })
    expect(look(wrapper).attributes('disabled')).toBeDefined()
    await push({ ...empty })
    expect(look(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('gives the action back, saying why, when it could not be started', async () => {
    vi.mocked(discoverWorkerBackups).mockRejectedValue(new Error('Not known yet.'))
    const { wrapper } = setup(BackupsMenu, empty)

    await look(wrapper).trigger('click')
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('Not known yet.')
    expect(look(wrapper).attributes('disabled')).toBeUndefined()
  })
})
