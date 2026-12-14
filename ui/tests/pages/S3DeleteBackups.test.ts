import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import { watchState } from '@/lib/updates'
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
  clear_in_progress: clearing,
})

async function setup(
  state: SettingState | null = 'ok',
  saved: Record<string, string> | null = null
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
  const phrase = document.body.querySelector<HTMLInputElement>('#confirm-phrase')!
  phrase.value = 'delete all backups'
  phrase.dispatchEvent(new Event('input'))
  await flushPromises()
  confirm().click()
  await vi.advanceTimersByTimeAsync(1000)
  await flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(clearBackups).mockReset()
  vi.mocked(fetchBackupStatus).mockReset()
  vi.mocked(toast.success).mockReset()
})

afterEach(() => {
  document.body.innerHTML = ''
  vi.useRealTimers()
})

describe('deleting all backups', () => {
  it('sits in the more-actions menu of the section header, not among the form buttons', async () => {
    const { wrapper } = await setup()

    expect(wrapper.find('[data-slot=card-action] [data-delete-backups]').exists()).toBe(true)
    expect(wrapper.get('[data-form-actions]').text()).not.toContain('Delete all backups')
    expect(item(wrapper).text()).toBe('Delete all backups')
  })

  it('names where the backups are deleted from: the saved bucket and base path', async () => {
    const { wrapper } = await setup('ok', { bucket: 'sage-backups', path: '/sage/' })

    await item(wrapper).trigger('click')
    await flushPromises()

    expect(dialog()!.textContent).toContain('s3://sage-backups/sage/backups/')
    expect(dialog()!.textContent).toContain('Your S3 settings stay.')
  })

  it('names the bucket root when there is no base path', async () => {
    const { wrapper } = await setup('ok', { bucket: 'sage-backups', path: '' })

    await item(wrapper).trigger('click')
    await flushPromises()

    expect(dialog()!.textContent).toContain('s3://sage-backups/backups/')
  })

  it('is available only while S3 is configured', async () => {
    expect(available((await setup('ok')).wrapper)).toBe(true)
    expect(available((await setup('error')).wrapper)).toBe(true)
    expect(available((await setup('not_configured')).wrapper)).toBe(false)
    setActivePinia(createPinia())
    expect(available((await setup(null)).wrapper)).toBe(false)
  })

  it('follows the backup status and shows a clear in progress, wherever it was started', async () => {
    const { wrapper, backups } = await setup()
    expect(watchState).toHaveBeenCalledWith('backup-status', fetchBackupStatus, expect.anything())

    backups.push(status(true))
    await flushPromises()
    expect([clearingShown(wrapper), available(wrapper)]).toEqual([true, false])

    backups.push(status(false))
    await flushPromises()
    expect([clearingShown(wrapper), available(wrapper)]).toEqual([false, true])
  })

  it('clears once the phrase is typed, showing the work at once', async () => {
    vi.useFakeTimers()
    const { wrapper } = await setup()
    vi.mocked(clearBackups).mockResolvedValue({ task_id: 't1' })

    await confirmWithPhrase(wrapper)

    expect(clearBackups).toHaveBeenCalledOnce()
    expect(toast.success).toHaveBeenCalledWith('Deleting all backups')
    expect([clearingShown(wrapper), available(wrapper)]).toEqual([true, false])
    expect(dialog()).toBeNull()
  })

  it('gives the action back and says why when the clear is refused', async () => {
    vi.useFakeTimers()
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
