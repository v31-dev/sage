import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import { watchState } from '@/lib/updates'
import ClearS3Button from '@/pages/Settings/ClearS3Button.vue'
import {
  clearBackups,
  fetchBackupStatus,
  type AppInfo,
  type BackupStatus,
  type SettingState,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  clearBackups: vi.fn(),
  fetchBackupStatus: vi.fn(),
}))

const status = (clearing: boolean): BackupStatus => ({
  platform_backup_in_progress: false,
  discovery_in_progress: false,
  clear_in_progress: clearing,
})

function setup(state: SettingState | null = 'ok') {
  if (state) useAppStore().info = { settings: { s3: { state } } } as unknown as AppInfo
  const topics = followTopics()
  const wrapper = mount(ClearS3Button, { attachTo: document.body })
  return { wrapper, backups: topics.topic('backup-status') }
}

const trigger = (wrapper: ReturnType<typeof setup>['wrapper']) => wrapper.get('button')
const busy = (wrapper: ReturnType<typeof setup>['wrapper']) =>
  wrapper.find('.animate-spin').exists()
const disabled = (wrapper: ReturnType<typeof setup>['wrapper']) =>
  trigger(wrapper).attributes('disabled') !== undefined
const dialog = () => document.body.querySelector('[role=dialog]')
const confirm = () =>
  [...dialog()!.querySelectorAll('button')].find(
    button => button.textContent?.trim() === 'Clear S3'
  )!

async function confirmWithPhrase(wrapper: ReturnType<typeof setup>['wrapper']) {
  await trigger(wrapper).trigger('click')
  await flushPromises()
  const phrase = document.body.querySelector<HTMLInputElement>('#confirm-phrase')!
  phrase.value = 'DELETE S3'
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

describe('the Clear S3 button', () => {
  it('is available only while S3 is configured', () => {
    expect(disabled(setup('ok').wrapper)).toBe(false)
    expect(disabled(setup('error').wrapper)).toBe(false)
    expect(disabled(setup('not_configured').wrapper)).toBe(true)
    setActivePinia(createPinia())
    expect(disabled(setup(null).wrapper)).toBe(true)
  })

  it('follows the backup status and shows a clear in progress, wherever it was started', async () => {
    const { wrapper, backups } = setup()
    expect(watchState).toHaveBeenCalledWith('backup-status', fetchBackupStatus, expect.anything())

    backups.push(status(true))
    await flushPromises()
    expect([busy(wrapper), disabled(wrapper)]).toEqual([true, true])

    backups.push(status(false))
    await flushPromises()
    expect([busy(wrapper), disabled(wrapper)]).toEqual([false, false])
  })

  it('clears once the phrase is typed, showing the work at once', async () => {
    vi.useFakeTimers()
    const { wrapper } = setup()
    vi.mocked(clearBackups).mockResolvedValue({ task_id: 't1' })

    await confirmWithPhrase(wrapper)

    expect(clearBackups).toHaveBeenCalledOnce()
    expect(toast.success).toHaveBeenCalledWith('Clearing S3 backups')
    expect([busy(wrapper), disabled(wrapper)]).toEqual([true, true])
    expect(dialog()).toBeNull()
  })

  it('gives the button back and says why when the clear is refused', async () => {
    vi.useFakeTimers()
    const { wrapper } = setup()
    vi.mocked(clearBackups).mockRejectedValue(new Error('S3 is not configured.'))

    await confirmWithPhrase(wrapper)

    expect(dialog()!.textContent).toContain('S3 is not configured.')
    expect(toast.success).not.toHaveBeenCalled()
    expect([busy(wrapper), disabled(wrapper)]).toEqual([false, false])
  })

  it('stops following when it goes away', () => {
    const { wrapper, backups } = setup()
    wrapper.unmount()
    expect(backups.stop).toHaveBeenCalledOnce()
  })
})
