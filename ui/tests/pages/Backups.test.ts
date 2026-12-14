import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { watchState } from '@/lib/updates'
import Backups from '@/pages/Backup/index.vue'
import CreateBackupButton from '@/pages/Backup/CreateBackupButton.vue'
import DiscoverBackupsButton from '@/pages/Backup/DiscoverBackupsButton.vue'
import { fetchBackups, fetchBackupStatus, type Backup, type BackupStatus } from '@/services/api'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchBackups: vi.fn(),
  fetchBackupStatus: vi.fn(),
}))

const item = {
  props: ['backup', 'loadBackups'],
  template: '<button data-backup @click="loadBackups()">{{ backup.s3_path }}</button>',
}

const backup = (id: number) =>
  ({ id: `b${id}`, type: 'platform', s3_path: `b${id}` }) as unknown as Backup

async function mountPage() {
  const topics = followTopics({ pending: true })
  const wrapper = mount(Backups, {
    global: {
      stubs: {
        BackupsItem: item,
        CreateBackupButton: true,
        DiscoverBackupsButton: true,
        SectionTitle: true,
      },
    },
  })
  await flushPromises()
  return { wrapper, topics, backups: topics.topic('backups') }
}

const listed = (wrapper: Awaited<ReturnType<typeof mountPage>>['wrapper']) =>
  wrapper.findAll('[data-backup]').map(found => found.text())

beforeEach(() => {
  vi.mocked(fetchBackups).mockReset()
})

describe('what the page follows', () => {
  it('follows the backups, loaded from their route, and stops when it goes away', async () => {
    const { wrapper, backups } = await mountPage()
    expect(watchState).toHaveBeenCalledWith('backups', expect.any(Function), expect.any(Function))
    vi.mocked(fetchBackups).mockResolvedValue([backup(1)])
    await backups.load()
    expect(fetchBackups).toHaveBeenCalledOnce()

    wrapper.unmount()

    expect(backups.stop).toHaveBeenCalledOnce()
  })

  it('follows the backup status once, for both buttons, and stops it when it goes away', async () => {
    const { wrapper, topics, backups } = await mountPage()
    backups.push([backup(1)])
    backups.loaded()
    await flushPromises()
    const status = topics.topic('backup-status')
    expect(status.load).toBe(fetchBackupStatus)

    const running: BackupStatus = {
      platform_backup_in_progress: true,
      discovery_in_progress: false,
      clear_in_progress: false,
    }
    status.push(running)
    await flushPromises()
    expect([
      wrapper.findComponent(CreateBackupButton).props('status'),
      wrapper.findComponent(DiscoverBackupsButton).props('status'),
    ]).toEqual([running, running])

    wrapper.unmount()
    expect(status.stop).toHaveBeenCalledOnce()
  })

  it('logs a backup status that could not be loaded, and keeps the page', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    const { wrapper, topics, backups } = await mountPage()
    backups.push([backup(1)])
    backups.loaded()

    topics.topic('backup-status').failed(new Error('down'))
    await flushPromises()

    expect(error).toHaveBeenCalledWith('Error checking backup status:', expect.any(Error))
    expect(listed(wrapper)).toEqual(['b1'])
  })
})

describe('loading', () => {
  it('shows a spinner until the backups have loaded, then them, newest first', async () => {
    const { wrapper, backups } = await mountPage()
    expect(wrapper.text()).toContain('Loading backups...')

    backups.push([backup(2), backup(1)])
    backups.loaded()
    await flushPromises()

    expect(wrapper.text()).not.toContain('Loading backups...')
    expect(listed(wrapper)).toEqual(['b2', 'b1'])
  })

  it('says why when they could not be loaded, and does not say there are none', async () => {
    const { wrapper, backups } = await mountPage()

    backups.failed(new Error('S3 could not be reached.'))
    await flushPromises()

    expect(wrapper.text()).toContain('Failed to load backups')
    expect(wrapper.text()).toContain('S3 could not be reached.')
    expect(wrapper.text()).not.toContain('No backups listed')
    expect(wrapper.text()).not.toContain('Loading backups...')
  })

  it('shows the list pushed after a first load that failed', async () => {
    const { wrapper, backups } = await mountPage()
    backups.failed(new Error('down'))
    await flushPromises()

    backups.push([backup(1)])
    await flushPromises()

    expect(wrapper.text()).not.toContain('Failed to load backups')
    expect(listed(wrapper)).toEqual(['b1'])
  })
})

describe('what the manager pushes', () => {
  it('shows each pushed list, newest first, without the spinner', async () => {
    const { wrapper, backups } = await mountPage()
    backups.push([backup(1)])
    backups.loaded()
    await flushPromises()

    backups.push([backup(3), backup(2), backup(1)])
    await flushPromises()

    expect(listed(wrapper)).toEqual(['b3', 'b2', 'b1'])
    expect(wrapper.text()).not.toContain('Loading backups...')
  })

  it('loads the list again at once after a backup is deleted here, without waiting for the push', async () => {
    const { wrapper, backups } = await mountPage()
    backups.push([backup(2), backup(1)])
    backups.loaded()
    await flushPromises()
    vi.mocked(fetchBackups).mockResolvedValue([backup(1)])

    await wrapper.find('[data-backup]').trigger('click')
    await flushPromises()

    expect(listed(wrapper)).toEqual(['b1'])
  })
})
