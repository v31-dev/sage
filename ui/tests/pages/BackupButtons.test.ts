import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import ActionButton from '@/components/ActionButton.vue'
import CreateBackupButton from '@/pages/Backup/CreateBackupButton.vue'
import DiscoverBackupsButton from '@/pages/Backup/DiscoverBackupsButton.vue'
import { createBackup, discoverBackups, type BackupStatus } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { setS3State } from '../helpers/app'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  createBackup: vi.fn(),
  discoverBackups: vi.fn(),
}))

const status = (backup: boolean, discovery: boolean): BackupStatus => ({
  platform_backup_in_progress: backup,
  discovery_in_progress: discovery,
  clear_in_progress: false,
})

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

// Mounted with the page's backup status, which `push` replaces as the page's would be on each state pushed.
function setup(
  component: typeof CreateBackupButton | typeof DiscoverBackupsButton,
  initial: BackupStatus | null = status(false, false)
) {
  const wrapper = mount(component, { props: { status: initial }, global: { stubs: dialogStubs } })
  const push = (next: BackupStatus) => wrapper.setProps({ status: next })
  return { wrapper, push }
}

const busy = (wrapper: ReturnType<typeof setup>['wrapper']) =>
  wrapper.find('.animate-spin').exists()
const disabled = (wrapper: ReturnType<typeof setup>['wrapper']) =>
  wrapper.get('button').attributes('disabled') !== undefined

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
  ['Discover Backups', DiscoverBackupsButton, 'discovery'],
] as const)('the %s button, as to the backup status of the page', (_name, component, which) => {
  const inProgress = (on: boolean) => (which === 'backup' ? status(on, false) : status(false, on))
  const other = (on: boolean) => (which === 'backup' ? status(false, on) : status(on, false))

  it('shows its own work as running from the first status, and nothing before the status has loaded', () => {
    expect(busy(setup(component, inProgress(true)).wrapper)).toBe(true)
    expect(busy(setup(component, null).wrapper)).toBe(false)
  })

  it('shows its own work while it is in progress, wherever it was started', async () => {
    const { wrapper, push } = setup(component)
    expect([busy(wrapper), disabled(wrapper)]).toEqual([false, false])

    await push(inProgress(true))
    await flushPromises()
    expect([busy(wrapper), disabled(wrapper)]).toEqual([true, true])

    await push(inProgress(false))
    await flushPromises()
    expect([busy(wrapper), disabled(wrapper)]).toEqual([false, false])
  })

  it('does not show the other work as its own', async () => {
    const { wrapper, push } = setup(component)

    await push(other(true))
    await flushPromises()

    expect([busy(wrapper), disabled(wrapper)]).toEqual([false, false])
  })

  it('is disabled while S3 is not configured, as the manager refuses it then', async () => {
    useAppStore().info = null
    const { wrapper } = setup(component)
    expect(disabled(wrapper)).toBe(true)

    setS3State('not_configured')
    await flushPromises()
    expect(disabled(wrapper)).toBe(true)
    expect(wrapper.getComponent(ActionButton).props('reason')).toBe('S3 is not set up.')

    setS3State('ok')
    await flushPromises()
    expect(disabled(wrapper)).toBe(false)
    expect(wrapper.getComponent(ActionButton).props('reason')).toBeUndefined()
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
    expect(disabled(wrapper)).toBe(false)
  })
})

describe('the Discover Backups button', () => {
  it('shows the work at once when clicked, and says it started', async () => {
    const { wrapper } = setup(DiscoverBackupsButton)
    vi.mocked(discoverBackups).mockResolvedValue({ task_id: 't1' })

    await wrapper.get('button').trigger('click')
    await flushPromises()

    expect(discoverBackups).toHaveBeenCalledOnce()
    expect(toast.success).toHaveBeenCalledWith('Looking for backups in S3')
    expect(busy(wrapper)).toBe(true)
  })

  it('gives the button back, saying why, when the search could not be started', async () => {
    const { wrapper } = setup(DiscoverBackupsButton)
    vi.mocked(discoverBackups).mockRejectedValue(new Error('S3 could not be reached.'))

    await wrapper.get('button').trigger('click')
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('S3 could not be reached.')
    expect(disabled(wrapper)).toBe(false)
  })

  it('goes on when a status without the search arrives before the search is queued', async () => {
    const { wrapper, push } = setup(DiscoverBackupsButton)
    vi.mocked(discoverBackups).mockResolvedValue({ task_id: 't1' })
    await wrapper.get('button').trigger('click')
    await flushPromises()

    await push(status(false, true))
    await flushPromises()
    expect(busy(wrapper)).toBe(true)

    await push(status(false, false))
    await flushPromises()
    expect(busy(wrapper)).toBe(false)
  })
})
