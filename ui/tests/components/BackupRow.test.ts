import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import BackupRow from '@/components/BackupRow.vue'
import FieldHelp from '@/components/FieldHelp.vue'
import type { AppInfo, Backup } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { itWhileBlocked } from '../helpers/admission'
import { menuStubs } from '../helpers/menus'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const copy = vi.fn(async () => {})
vi.mock('@vueuse/core', async importOriginal => ({
  ...(await importOriginal<typeof import('@vueuse/core')>()),
  useClipboard: () => ({ copy, isSupported: { value: true } }),
}))

const backup = (fields: Partial<Backup> = {}) =>
  ({
    id: 'b1',
    s3_path: 'base/backups/platform/b1.db.enc',
    status: 'succeeded',
    deleting: false,
    saving_note: false,
    note: null,
    reason: null,
    created_at: '2026-01-01T12:00:00',
    ...fields,
  }) as Backup

function shown(fields: Partial<Backup> = {}) {
  const onDelete = vi.fn(async () => {})
  const onSaveNote = vi.fn(async () => {})
  const wrapper = mount(BackupRow, {
    props: {
      backup: backup(fields),
      details: 'On request · Sage 0.3.0',
      deleteDescription: 'Platform backup',
      onDelete,
      onSaveNote,
      'onUpdate:editingNote': (open: boolean) => wrapper.setProps({ editingNote: open }),
    },
    slots: {
      action: '<button data-action>Download</button>',
      menu: '<button data-menu-item>Extra</button>',
      danger: '<button data-menu-item>Restore</button>',
    },
    global: { stubs: menuStubs },
  })
  return { wrapper, onDelete, onSaveNote }
}

type Wrapper = ReturnType<typeof shown>['wrapper']
const menu = (wrapper: Wrapper) => wrapper.findAll('[data-menu-item]').map(item => item.text())
const menuItem = (wrapper: Wrapper, text: string) =>
  wrapper.findAll('[data-menu-item]').find(item => item.text() === text)!

beforeEach(() => {
  setActivePinia(createPinia())
  copy.mockClear()
  vi.mocked(toast.success).mockReset()
})

describe('a backup row', () => {
  it('gives the time with a labelled status, its details and its note as a quote', () => {
    const { wrapper } = shown({ note: 'Before upgrading' })

    expect(wrapper.text()).toContain('Completed')
    expect(wrapper.get('[data-details]').text()).toBe('On request · Sage 0.3.0')
    expect(wrapper.get('[data-note]').text()).toBe('“Before upgrading”')
  })

  it('keeps how it was taken in a tooltip, and leaves it out with the details of one that was not', async () => {
    const { wrapper } = shown()
    expect(wrapper.findComponent(FieldHelp).exists()).toBe(false)
    await wrapper.setProps({ hint: 'Manual backup of data, taken as files' })
    expect(wrapper.getComponent(FieldHelp).props('text')).toBe(
      'Manual backup of data, taken as files'
    )
    await wrapper.setProps({ backup: backup({ status: 'corrupted', reason: 'Missing.' }) })
    expect(wrapper.findComponent(FieldHelp).exists()).toBe(false)
  })

  it('says why a backup was not taken in place of its details', () => {
    const { wrapper } = shown({ status: 'failed', reason: 'S3 upload timed out' })

    expect(wrapper.text()).toContain('Failed')
    expect(wrapper.get('[data-reason]').text()).toBe('S3 upload timed out')
    expect(wrapper.find('[data-details]').exists()).toBe(false)
  })

  it('keeps the list action at hand and the rest in the menu, Delete last and in red', () => {
    const { wrapper } = shown()

    expect(wrapper.find('[data-action]').exists()).toBe(true)
    expect(menu(wrapper)).toEqual(['Add note', 'Extra', 'Copy S3 path', 'Restore', 'Delete'])
    expect(menuItem(wrapper, 'Delete').attributes('data-variant')).toBe('destructive')
    expect(shown({ note: 'n' }).wrapper.find('[data-edit-note]').text()).toBe('Edit note')
  })

  it('offers only Delete on a backup that was not taken', () => {
    const { wrapper } = shown({ status: 'interrupted', reason: 'the manager stopped' })

    expect(wrapper.find('[data-action]').exists()).toBe(false)
    expect(menu(wrapper)).toEqual(['Delete'])
  })

  it.each([
    ['being taken', { status: 'running' as const }, 'In progress'],
    ['being deleted', { deleting: true }, 'Deleting'],
  ])('offers nothing on a backup %s, and says so', (_name, fields, label) => {
    const { wrapper } = shown(fields)

    expect(wrapper.text()).toContain(label)
    expect(wrapper.findAll('button')).toEqual([])
  })

  it('copies its S3 path', async () => {
    const { wrapper } = shown()

    await menuItem(wrapper, 'Copy S3 path').trigger('click')
    await flushPromises()

    expect(copy).toHaveBeenCalledWith('base/backups/platform/b1.db.enc')
    expect(toast.success).toHaveBeenCalledWith('S3 path copied')
  })

  it('deletes a taken backup once confirmed, naming the configured S3 store', async () => {
    const { wrapper, onDelete } = shown()
    expect(wrapper.find('[data-confirm]').exists()).toBe(false)

    await menuItem(wrapper, 'Delete').trigger('click')
    const confirm = wrapper.get('[data-confirm]')
    expect(confirm.attributes('data-body')).toContain('configured S3 store')
    expect(confirm.attributes('data-description')).toBe('Platform backup')
    await confirm.trigger('click')

    expect(onDelete).toHaveBeenCalledOnce()
  })

  it('describes deleting a failed backup as removing the entry and anything it left in S3', async () => {
    const { wrapper } = shown({ status: 'failed', reason: 'S3 upload timed out' })

    await menuItem(wrapper, 'Delete').trigger('click')
    const body = wrapper.get('[data-confirm]').attributes('data-body')
    expect(body).toContain('This entry is removed, with anything the backup left')
    expect(menu(wrapper)).toEqual(['Delete'])
  })

  it('edits its note below the row, and closes the editor once the backup is being deleted', async () => {
    const { wrapper } = shown()

    await menuItem(wrapper, 'Add note').trigger('click')
    expect(wrapper.find('[data-note-editor]').exists()).toBe(true)

    await wrapper.setProps({ backup: backup({ deleting: true }) })
    expect(wrapper.find('[data-note-editor]').exists()).toBe(false)
  })

  it('shows Saving note and explains why editing is disabled until it finishes', async () => {
    const { wrapper } = shown({ saving_note: true })

    expect(wrapper.text()).toContain('Saving note')
    expect(wrapper.get('[data-edit-note]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-edit-note]').text()).toContain('Saving note')

    await wrapper.setProps({ backup: backup({ saving_note: false }) })
    expect(wrapper.get('[data-edit-note]').attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-edit-note]').text()).not.toContain('Saving note')
  })

  itWhileBlocked(
    'disables Edit note, Delete, and an open note editor while %s, while keeping Copy S3 path available',
    async state => {
      const store = useAppStore()
      store.info = { state: 'running' } as AppInfo
      const { wrapper, onSaveNote } = shown()

      await menuItem(wrapper, 'Add note').trigger('click')
      expect(wrapper.find('[data-note-editor]').exists()).toBe(true)

      store.setState(state)
      await flushPromises()

      expect(wrapper.get('[data-edit-note]').attributes('disabled')).toBeDefined()
      expect(wrapper.get('[data-edit-note]').text()).toContain(`Sage is ${state}.`)
      expect(wrapper.get('[data-delete]').attributes('disabled')).toBeDefined()
      expect(wrapper.get('[data-delete]').text()).toContain(`Sage is ${state}.`)
      expect(wrapper.get('[data-copy-path]').attributes('disabled')).toBeUndefined()

      const editor = wrapper.get('[data-note-editor]')
      expect(editor.get('input').attributes('disabled')).toBeDefined()
      expect(editor.get('button[type="submit"]').attributes('disabled')).toBeDefined()
      expect(editor.text()).toContain(`Sage is ${state}.`)
      await editor.get('form').trigger('submit')
      expect(onSaveNote).not.toHaveBeenCalled()
      store.setState('running')
      await flushPromises()
      for (const selector of [
        '[data-edit-note]',
        '[data-delete]',
        '[data-note-editor] input',
        '[data-note-editor] button[type="submit"]',
      ]) {
        expect(wrapper.get(selector).attributes('disabled')).toBeUndefined()
      }
    }
  )
})

it('only offers its S3 path and deletion on a corrupted archive and shows the reason', async () => {
  const { wrapper } = shown({ status: 'corrupted', reason: 'Missing metadata file.' })
  expect(wrapper.text()).toContain('Corrupted')
  expect(wrapper.get('[data-reason]').text()).toBe('Missing metadata file.')
  expect(wrapper.find('[data-action]').exists()).toBe(false)
  expect(menu(wrapper)).toEqual(['Copy S3 path', 'Delete'])
  await menuItem(wrapper, 'Delete').trigger('click')
  expect(wrapper.get('[data-confirm]').attributes('data-body')).toContain('configured S3 store')
})
