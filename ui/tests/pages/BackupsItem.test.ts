import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import BackupsItem from '@/pages/Backup/BackupsItem.vue'
import { deleteBackup, updateBackupNote, type Backup } from '@/services/api'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  deleteBackup: vi.fn(),
  updateBackupNote: vi.fn(),
}))

// Confirmed as soon as it is clicked.
const confirmation = {
  props: ['triggerText', 'onConfirm', 'disabled'],
  template: '<button :disabled="disabled" @click="onConfirm()">{{ triggerText }}</button>',
}

const backup = (fields: Partial<Backup> = {}) =>
  ({
    id: 'b1',
    type: 'platform',
    s3_path: 'base/backups/platform/20260101_120000_4444444444444444_0.2.0_1.db.enc',
    automatic: true,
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
    global: { stubs: { ConfirmationButton: confirmation } },
  })
  return { wrapper, loadBackups }
}

const buttons = (wrapper: ReturnType<typeof mountItem>['wrapper']) =>
  wrapper.findAll('button').map(button => button.text())

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(deleteBackup).mockReset()
  vi.mocked(updateBackupNote).mockReset()
  vi.mocked(toast.success).mockReset()
  vi.mocked(toast.error).mockReset()
})

describe('a platform backup', () => {
  it('that was taken can have its note edited, be downloaded, restored and deleted', () => {
    expect(buttons(mountItem().wrapper)).toEqual(['Note', 'Download', 'Restore', 'Delete'])
  })

  it('shows its note and lets the user edit or clear it inline', async () => {
    vi.mocked(updateBackupNote).mockResolvedValue({ task_id: 't2' })
    const { wrapper, loadBackups } = mountItem({ note: 'Before v0.3' })
    expect(wrapper.find('[data-note]').text()).toBe('Before v0.3')

    await wrapper
      .findAll('button')
      .find(b => b.text() === 'Note')!
      .trigger('click')
    const input = wrapper.get('[data-note-editor] input')
    expect((input.element as HTMLInputElement).value).toBe('Before v0.3')

    await input.setValue('  Updated note  ')
    await wrapper.get('[data-note-editor] form').trigger('submit')
    await flushPromises()

    expect(updateBackupNote).toHaveBeenCalledWith('b1', 'Updated note')
    expect(toast.success).toHaveBeenCalledWith('Saving backup note')
    expect(loadBackups).toHaveBeenCalledOnce()
    expect(wrapper.find('[data-note-editor]').exists()).toBe(false)

    await wrapper
      .findAll('button')
      .find(b => b.text() === 'Note')!
      .trigger('click')
    await wrapper.get('[data-note-editor] input').setValue('   ')
    await wrapper.get('[data-note-editor] form').trigger('submit')
    await flushPromises()

    expect(updateBackupNote).toHaveBeenLastCalledWith('b1', null)
    expect(toast.success).toHaveBeenLastCalledWith('Clearing backup note')
  })

  it('shows Saving note and disables the Note button while its note is saving', () => {
    const { wrapper } = mountItem({ saving_note: true })
    expect(wrapper.text()).toContain('Saving note')
    const noteBtn = wrapper.findAll('button').find(b => b.text() === 'Note')
    expect(noteBtn?.attributes('disabled')).toBeDefined()
  })

  it('names the release that took it', () => {
    expect(mountItem().wrapper.text()).toContain('Sage 0.2.0')
  })

  it('that the manager would refuse to restore says why and cannot be restored', () => {
    const { wrapper } = mountItem({
      release: '9.0.0',
      schema_version: 9,
      restore_refusal: "A backup from a later version of Sage can't be restored.",
    })
    const restore = wrapper.findAll('button').find(button => button.text() === 'Restore')
    expect(restore?.attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-restore-refusal]').text()).toBe(
      "A backup from a later version of Sage can't be restored."
    )
    expect(mountItem().wrapper.find('[data-restore-refusal]').exists()).toBe(false)
  })

  it('that was not taken says why and can only be deleted, at once', async () => {
    vi.mocked(deleteBackup).mockResolvedValue({ task_id: null })
    const { wrapper, loadBackups } = mountItem({
      status: 'interrupted',
      reason: 'the manager stopped',
    })

    expect(wrapper.text()).toContain('Interrupted')
    expect(wrapper.find('[data-reason]').text()).toBe('the manager stopped')
    expect(buttons(wrapper)).toEqual(['Delete'])

    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(toast.success).toHaveBeenCalledWith('Backup deleted')
    expect(loadBackups).toHaveBeenCalledOnce()
  })

  it('that is being taken shows so, with no action', () => {
    const { wrapper } = mountItem({ status: 'running' })
    expect(wrapper.text()).toContain('In progress')
    expect(buttons(wrapper)).toEqual([])
  })

  it('that is being deleted shows so, with no action', () => {
    const { wrapper } = mountItem({ deleting: true })
    expect(wrapper.text()).toContain('Deleting')
    expect(buttons(wrapper)).toEqual([])
  })

  it('says whether the schedule or a request took it', () => {
    expect(mountItem({ automatic: false }).wrapper.text()).toContain('On request')
    expect(mountItem().wrapper.text()).toContain('Scheduled')
  })
})
