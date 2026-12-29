import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import FieldHelp from '@/components/FieldHelp.vue'
import BackupsItem from '@/pages/Backup/BackupsItem.vue'
import {
  deleteBackup,
  downloadBackup,
  fetchAppInfo,
  restoreBackup,
  updateBackupNote,
  type AppInfo,
  type Backup,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { menuStubs } from '../helpers/menus'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  deleteBackup: vi.fn(),
  downloadBackup: vi.fn(),
  fetchAppInfo: vi.fn(),
  restoreBackup: vi.fn(),
  updateBackupNote: vi.fn(),
}))

const backup = (fields: Partial<Backup> = {}) =>
  ({
    id: 'b1',
    type: 'platform',
    s3_path: 'base/backups/platform/20260101_120000_4444444444444444_0.2.0_1.db.enc',
    automatic: true,
    method: null,
    size: null,
    status: 'succeeded',
    deleting: false,
    saving_note: false,
    note: null,
    reason: null,
    created_at: '2026-01-01T12:00:00',
    release: '0.2.0',
    schema_version: 1,
    restore_refusal: null,
    ...fields,
  }) as Backup

function mountItem(fields: Partial<Backup> = {}) {
  const loadBackups = vi.fn(async () => {})
  const wrapper = mount(BackupsItem, {
    props: { backup: backup(fields), loadBackups },
    global: { stubs: menuStubs },
  })
  return { wrapper, loadBackups }
}

type Wrapper = ReturnType<typeof mountItem>['wrapper']
const menuItem = (wrapper: Wrapper, text: string) =>
  wrapper.findAll('[data-menu-item]').find(item => item.text() === text)
const visible = (wrapper: Wrapper, text: string) =>
  wrapper
    .findAll('button:not([data-menu-item]):not([data-confirm])')
    .find(button => button.text() === text)

// Picks the menu item, then confirms its dialog.
async function confirmFromMenu(wrapper: Wrapper, text: string) {
  await menuItem(wrapper, text)!.trigger('click')
  await wrapper.get('[data-confirm]').trigger('click')
  await flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('a platform backup', () => {
  it('says whether the schedule or a request took it, and the release that took it', () => {
    expect(mountItem().wrapper.get('[data-details]').text()).toBe('Scheduled · Sage 0.2.0')
    expect(
      mountItem({ automatic: false, release: null }).wrapper.get('[data-details]').text()
    ).toBe('On request')
    expect(mountItem({ size: 2048 }).wrapper.get('[data-details]').text()).toBe(
      'Scheduled · Sage 0.2.0 · 2.0 KiB'
    )
  })

  it('keeps Download at hand, and Restore in its menu among the destructive actions', () => {
    const { wrapper } = mountItem()

    expect(visible(wrapper, 'Download')).toBeDefined()
    expect(visible(wrapper, 'Restore')).toBeUndefined()
    expect(menuItem(wrapper, 'Restore')!.attributes('data-variant')).toBe('destructive')
  })

  it('that the manager would refuse to restore says why on the row and in the menu, and re-enables once cleared', async () => {
    const { wrapper } = mountItem({
      release: '9.0.0',
      schema_version: 9,
      restore_refusal: "A backup from a later version of Sage can't be restored.",
    })

    const restore = wrapper.get('[data-restore]')
    expect(restore.attributes('disabled')).toBeDefined()
    expect(restore.text()).toContain("A backup from a later version of Sage can't be restored.")
    expect(wrapper.get('[data-restore-refusal]').text()).toBe(
      "A backup from a later version of Sage can't be restored."
    )
    expect(mountItem().wrapper.find('[data-restore-refusal]').exists()).toBe(false)

    await wrapper.setProps({ backup: backup({ restore_refusal: null }) })
    expect(wrapper.get('[data-restore]').attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-restore]').text()).not.toContain("can't be restored")
  })
})

describe('the actions on a platform backup', () => {
  it.each(['Delete', 'Restore'])(
    'blocks an open %s confirmation when deletion starts',
    async action => {
      const wrapper = mount(BackupsItem, {
        props: { backup: backup(), loadBackups: vi.fn() },
        global: { stubs: { ...menuStubs, ConfirmationDialog: false } },
      })
      await menuItem(wrapper, action)!.trigger('click')
      await flushPromises()
      await wrapper.setProps({ backup: backup({ deleting: true }) })
      const dialog = document.body.querySelector('[role=dialog]')!
      expect(dialog.textContent).toContain('This backup is being deleted.')
      const confirm = [...dialog.querySelectorAll('button')].find(
        button => button.textContent?.trim() === action
      )!
      expect(confirm.disabled).toBe(true)
      confirm.click()
      expect(deleteBackup).not.toHaveBeenCalled()
      expect(restoreBackup).not.toHaveBeenCalled()
    }
  )

  it('downloads it, and says why a download failed', async () => {
    vi.mocked(downloadBackup).mockResolvedValueOnce(undefined)
    const { wrapper } = mountItem()

    await visible(wrapper, 'Download')!.trigger('click')
    await flushPromises()
    expect(downloadBackup).toHaveBeenCalledWith('b1')
    expect(toast.error).not.toHaveBeenCalled()

    vi.mocked(downloadBackup).mockRejectedValueOnce(new Error('S3 is unreachable'))
    await visible(wrapper, 'Download')!.trigger('click')
    await flushPromises()
    expect(toast.error).toHaveBeenCalledWith('S3 is unreachable')
  })

  it('saves its note, then lists the backups again', async () => {
    vi.mocked(updateBackupNote).mockResolvedValue({ task_id: 't2' })
    const { wrapper, loadBackups } = mountItem({ note: 'Before v0.3' })

    await menuItem(wrapper, 'Edit note')!.trigger('click')
    await wrapper.get('[data-note-editor] input').setValue('  Updated note  ')
    await wrapper.get('[data-note-editor] form').trigger('submit')
    await flushPromises()

    expect(updateBackupNote).toHaveBeenCalledWith('b1', 'Updated note')
    expect(toast.success).toHaveBeenCalledWith('Saving backup note')
    expect(loadBackups).toHaveBeenCalledOnce()
    expect(wrapper.find('[data-note-editor]').exists()).toBe(false)
  })

  it('deletes it in the background, then lists the backups again', async () => {
    vi.mocked(deleteBackup).mockResolvedValueOnce({ task_id: 't1' })
    const { wrapper, loadBackups } = mountItem()
    await confirmFromMenu(wrapper, 'Delete')
    expect(deleteBackup).toHaveBeenLastCalledWith('b1')
    expect(toast.success).toHaveBeenLastCalledWith('Deleting the backup')
    expect(loadBackups).toHaveBeenCalledOnce()
  })

  it('says why it could not be deleted, and lists nothing again', async () => {
    vi.mocked(deleteBackup).mockRejectedValue(new Error('A restore is in progress'))
    const { wrapper, loadBackups } = mountItem()

    await confirmFromMenu(wrapper, 'Delete')

    expect(toast.error).toHaveBeenCalledWith('A restore is in progress')
    expect(loadBackups).not.toHaveBeenCalled()
  })

  it('restores it once confirmed, showing Sage as restoring at once and reading its state back', async () => {
    vi.mocked(restoreBackup).mockResolvedValue({ task_id: 't1' })
    vi.mocked(fetchAppInfo).mockResolvedValue({ state: 'restoring' } as AppInfo)
    const store = useAppStore()
    store.info = { state: 'running' } as AppInfo
    const refresh = vi.spyOn(store, 'refresh')
    const { wrapper } = mountItem()

    await confirmFromMenu(wrapper, 'Restore')

    expect(restoreBackup).toHaveBeenCalledWith('b1')
    expect(toast.success).toHaveBeenCalledWith('Restoring the backup')
    expect(store.info?.state).toBe('restoring')
    expect(refresh).toHaveBeenCalledOnce()
  })

  it('says why it could not be restored, leaving Sage as it was', async () => {
    vi.mocked(restoreBackup).mockRejectedValue(new Error('Another change is in progress'))
    const store = useAppStore()
    store.info = { state: 'running' } as AppInfo
    const { wrapper } = mountItem()

    await confirmFromMenu(wrapper, 'Restore')

    expect(toast.error).toHaveBeenCalledWith('Another change is in progress')
    expect(store.info?.state).toBe('running')
  })
})

describe('a copy found on a worker', () => {
  it('names its worker and can only be restored, with a word on the Sage it is from', async () => {
    vi.mocked(restoreBackup).mockResolvedValue({ task_id: 't1' })
    const { wrapper } = mountItem({ worker_hostname: 'w1' })
    expect(wrapper.get('[data-details]').text()).toBe('On worker w1 · Sage 0.2.0')
    expect(wrapper.findAll('button').map(button => button.text())).toEqual(['Restore'])

    await wrapper.get('button[data-restore]').trigger('click')
    expect(wrapper.get('[data-confirm]').attributes('data-body')).toContain(
      'previous Sage is stopped for good'
    )
    await wrapper.get('[data-confirm]').trigger('click')
    await flushPromises()
    expect(restoreBackup).toHaveBeenCalledWith('b1')
  })

  it('of S3 too warns of the other Sage while nothing is configured here, and promises no backup first', async () => {
    const body = async (recovering: boolean) => {
      const { wrapper } = mountItem()
      await wrapper.setProps({ recovering })
      await menuItem(wrapper, 'Restore')!.trigger('click')
      return wrapper.get('[data-confirm]').attributes('data-body')
    }
    expect(await body(true)).toContain('previous Sage is stopped for good')
    expect(await body(true)).toContain('A worker may hold a newer backup')
    expect(await body(true)).not.toContain('which is backed up first')
    expect(await body(false)).toContain('which is backed up first')
  })

  it('is disabled, saying why, when the manager would refuse it', () => {
    const { wrapper } = mountItem({ worker_hostname: 'w1', restore_refusal: 'Too new.' })
    expect(wrapper.get('button[data-restore]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-restore-refusal]').text()).toBe('Too new.')
  })
})

it('manages an unknown volume backup without offering a platform restore or treating it as a worker copy', async () => {
  const { wrapper } = mountItem({
    type: 'application',
    source_project_name: 'prod',
    source_application_name: 'db',
    source_volume_name: 'data',
    worker_hostname: 'worker-1',
    release: null,
    method: 'command',
    size: 3 * 1024 ** 3,
  })
  expect(wrapper.get('[data-details]').text()).toBe('prod / db / data · worker-1 · 3.0 GiB')
  expect(wrapper.getComponent(FieldHelp).props('text')).toBe(
    'Scheduled backup of data, taken by its backup command'
  )
  expect(wrapper.text()).not.toContain('Restore')
  expect(menuItem(wrapper, 'Add note')).toBeDefined()
  expect(menuItem(wrapper, 'Delete')).toBeDefined()
  await visible(wrapper, 'Download')!.trigger('click')
  expect(downloadBackup).toHaveBeenCalledWith('b1')
})
