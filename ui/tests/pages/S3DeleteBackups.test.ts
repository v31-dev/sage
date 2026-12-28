import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import { watchState } from '@/lib/updates'
import S3ActionsMenu from '@/pages/Settings/S3ActionsMenu.vue'
import S3Settings from '@/pages/Settings/S3Settings.vue'
import {
  clearBackups,
  fetchBackupStatus,
  fetchSetting,
  type AppInfo,
  type BackupStatus,
  type SettingState,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { followTopics } from '../helpers/topics'

vi.mock('vue-router', () => ({ onBeforeRouteLeave: vi.fn() }))
vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  clearBackups: vi.fn(),
  fetchBackupStatus: vi.fn(),
  fetchSetting: vi.fn(),
}))

// The menu opens at once: its item is a button that selects on click, disabled as the real one.
const stubs = {
  DropdownMenu: { template: '<div><slot /></div>' },
  DropdownMenuTrigger: { template: '<div data-menu-trigger><slot /></div>' },
  DropdownMenuContent: { template: '<div><slot /></div>' },
  DropdownMenuItem: {
    props: ['disabled'],
    emits: ['select'],
    template: '<button :disabled="disabled" @click="$emit(\'select\')"><slot /></button>',
  },
}

const status = (clearing: boolean): BackupStatus => ({
  platform_backup_in_progress: false,
  discovery_in_progress: false,
  worker_discovery_in_progress: false,
  clear_in_progress: clearing,
  configured: true,
})

const target = { endpoint: 'https://storage.test', bucket: 'sage-backups', path: '/sage/' }

async function setup(
  state: SettingState | null = 'ok',
  saved: Record<string, string> | null = target
) {
  if (state) useAppStore().info = { settings: { s3: { state } } } as unknown as AppInfo
  const topics = followTopics()
  vi.mocked(fetchSetting).mockResolvedValue({ key: 's3', value: saved } as never)
  const wrapper = mount(S3Settings, { attachTo: document.body, global: { stubs } })
  await flushPromises()
  return { wrapper, backups: topics.topic('backup-status') }
}

type Wrapper = Awaited<ReturnType<typeof setup>>['wrapper']
const item = (wrapper: Wrapper) => wrapper.get('[data-delete-backups]')
const available = (wrapper: Wrapper) => item(wrapper).attributes('disabled') === undefined
const clearingShown = (wrapper: Wrapper) => wrapper.find('[data-clearing]').exists()
const dialog = () => document.body.querySelector('[role=dialog]')
const confirm = () =>
  [...dialog()!.querySelectorAll('button')].find(
    button => button.textContent?.trim() === 'Delete all backups'
  )!

async function confirmWithPhrase(wrapper: Wrapper) {
  await item(wrapper).trigger('click')
  await flushPromises()
  await typeAndConfirm()
}

async function typeAndConfirm() {
  const phrase = document.body.querySelector<HTMLInputElement>('#confirm-phrase')!
  phrase.value = 'delete all backups'
  phrase.dispatchEvent(new Event('input'))
  await flushPromises()
  confirm().click()
  await flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(clearBackups).mockReset()
  vi.mocked(fetchBackupStatus).mockReset()
  vi.mocked(toast.success).mockReset()
})

describe('deleting all backups', () => {
  it('sits in the more-actions menu of the section header, not among the form buttons', async () => {
    const { wrapper } = await setup()

    expect(wrapper.find('[data-slot=card-action] [data-delete-backups]').exists()).toBe(true)
    expect(wrapper.get('[data-form-actions]').text()).not.toContain('Delete all backups')
    expect(item(wrapper).text()).toBe('Delete all backups')
  })

  it('names where the backups are deleted from: the saved bucket and base path', async () => {
    const { wrapper } = await setup()

    await item(wrapper).trigger('click')
    await flushPromises()

    expect(dialog()!.textContent).toContain(target.endpoint)
    expect(dialog()!.textContent).toContain('s3://sage-backups/sage/backups/')
    expect(dialog()!.textContent).toContain('Your S3 settings stay.')
  })

  it('names the bucket root when there is no base path', async () => {
    const { wrapper } = await setup('ok', { ...target, path: '/' })

    await item(wrapper).trigger('click')
    await flushPromises()

    expect(dialog()!.textContent).toContain('s3://sage-backups/backups/')
  })

  it('cannot open before settings arrive or after a failed read', async () => {
    let fail!: (error: Error) => void
    vi.mocked(fetchSetting).mockReturnValueOnce(new Promise((_, reject) => (fail = reject)))
    const { wrapper } = await setup()
    expect(available(wrapper)).toBe(false)
    expect(item(wrapper).text()).toContain('The saved S3 location is unavailable.')
    fail(new Error('Unavailable'))
    await flushPromises()
    expect(available(wrapper)).toBe(false)
    expect(item(wrapper).text()).toContain('The saved S3 location is unavailable.')
    await item(wrapper).trigger('click')
    expect(dialog()).toBeNull()
  })

  it('is available only while S3 is configured', async () => {
    expect(available((await setup('ok')).wrapper)).toBe(true)
    expect(available((await setup('error')).wrapper)).toBe(true)
    const unconfigured = (await setup('not_configured')).wrapper
    expect(available(unconfigured)).toBe(false)
    expect(item(unconfigured).text()).toContain('S3 is not configured.')
    setActivePinia(createPinia())
    const unloaded = (await setup(null)).wrapper
    expect(available(unloaded)).toBe(false)
    expect(item(unloaded).text()).toContain('S3 is not configured.')
  })

  it('follows the backup status and shows a clear in progress, wherever it was started', async () => {
    const { wrapper, backups } = await setup()
    expect(watchState).toHaveBeenCalledWith('backup-status', fetchBackupStatus, expect.anything())

    backups.push(status(true))
    await flushPromises()
    expect([clearingShown(wrapper), available(wrapper)]).toEqual([true, false])
    expect(item(wrapper).text()).toContain('Backups are being deleted.')

    backups.push(status(false))
    await flushPromises()
    expect([clearingShown(wrapper), available(wrapper)]).toEqual([false, true])
    expect(item(wrapper).text()).toBe('Delete all backups')
  })

  it('blocks an open confirmation while another clear runs', async () => {
    const { wrapper, backups } = await setup()
    await item(wrapper).trigger('click')
    await flushPromises()
    backups.push(status(true))
    await flushPromises()
    await typeAndConfirm()
    expect(clearBackups).not.toHaveBeenCalled()
    expect(dialog()!.textContent).toContain('Backups are being deleted.')
    backups.push(status(false))
    await flushPromises()
    expect(confirm().disabled).toBe(false)
  })

  it('keeps the displayed and submitted store fixed while the dialog is open', async () => {
    const onClear = vi.fn().mockResolvedValue(undefined)
    const wrapper = mount(S3ActionsMenu, {
      props: {
        saved: { ...target, secret_key: 'secret' },
        configured: true,
        clearing: false,
        onClear,
      },
      attachTo: document.body,
      global: { stubs },
    })
    await wrapper.get('[data-delete-backups]').trigger('click')
    await flushPromises()
    await wrapper.setProps({ saved: { ...target, endpoint: 'https://other.test' } })
    expect(dialog()!.textContent).toContain(target.endpoint)
    await typeAndConfirm()
    expect(onClear).toHaveBeenCalledExactlyOnceWith(target)
  })

  it('clears once the phrase is typed, showing the work at once', async () => {
    const { wrapper } = await setup()
    vi.mocked(clearBackups).mockResolvedValue({ task_id: 't1' })

    await confirmWithPhrase(wrapper)

    expect(clearBackups).toHaveBeenCalledExactlyOnceWith(target)
    expect(toast.success).toHaveBeenCalledWith('Deleting all backups')
    expect([clearingShown(wrapper), available(wrapper)]).toEqual([true, false])
    expect(dialog()).toBeNull()
  })

  it('gives the action back and says why when the clear is refused', async () => {
    const { wrapper } = await setup()
    vi.mocked(clearBackups).mockRejectedValue(new Error('S3 is not configured.'))

    await confirmWithPhrase(wrapper)

    expect(dialog()!.textContent).toContain('S3 is not configured.')
    expect(toast.success).not.toHaveBeenCalled()
    expect([clearingShown(wrapper), available(wrapper)]).toEqual([false, true])
  })

  it('stops following when it goes away', async () => {
    const { wrapper, backups } = await setup()
    wrapper.unmount()
    expect(backups.stop).toHaveBeenCalledOnce()
  })
})
