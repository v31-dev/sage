import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SettingsSection from '@/pages/Settings/SettingsSection.vue'
import {
  fetchAppInfo,
  fetchSetting,
  testSetting,
  updateSetting,
  type AppInfo,
  type SettingSectionStatus,
  type SettingState,
  type SettingsStatus,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { toast } from 'vue-sonner'
import { followTopics } from '../helpers/topics'

vi.mock('vue-router', () => ({ onBeforeRouteLeave: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchAppInfo: vi.fn(),
  fetchSetting: vi.fn(),
  testSetting: vi.fn(),
  updateSetting: vi.fn(),
}))

let topics: ReturnType<typeof followTopics>

const fields = [
  { key: 'bucket', label: 'Bucket' },
  { key: 'endpoint', label: 'Endpoint' },
]

const section = (state: SettingState): SettingSectionStatus => ({
  state,
  message: null,
  task_id: null,
  checked_at: null,
  details: null,
  channels: null,
  testing: false,
})

const info = (s3: SettingState) =>
  ({
    version: '1.0.0',
    state: 'running',
    settings: { s3: section(s3) } as SettingsStatus,
  }) as AppInfo

async function mountSection(saved: Record<string, string | null>) {
  vi.mocked(fetchSetting).mockResolvedValue({ key: 's3', value: saved } as never)
  const wrapper = mount(SettingsSection, {
    props: { title: 'S3', description: 'Backups', section: 's3', fields },
  })
  await flushPromises()
  return wrapper
}

async function save(wrapper: Awaited<ReturnType<typeof mountSection>>, values: string[]) {
  const inputs = wrapper.findAll('input')
  for (const [index, value] of values.entries()) await inputs[index]!.setValue(value)
  vi.mocked(updateSetting).mockResolvedValue({
    key: 's3',
    value: { bucket: values[0] || null, endpoint: values[1] || null },
  } as never)
  await wrapper
    .findAll('button')
    .find(button => button.text() === 'Save changes')!
    .trigger('click')
  await flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(fetchAppInfo).mockReset()
  vi.mocked(testSetting).mockReset()
  vi.mocked(toast.success).mockReset()
  topics = followTopics()
  useAppStore().info = info('ok')
})

const testButton = (wrapper: Awaited<ReturnType<typeof mountSection>>) =>
  wrapper.findAll('button').find(button => button.text() === 'Test')!

const testingIn = (sections: Record<string, boolean>) => {
  const settings = useAppStore().info!.settings!
  for (const [key, testing] of Object.entries(sections))
    settings[key as keyof typeof settings] = { ...section('ok'), testing }
}

it.each(['s3', 'notifications'] as const)(
  'requires a successful read before editing %s',
  async section => {
    const key = section === 's3' ? 'bucket' : 'discord_webhook'
    vi.mocked(fetchSetting)
      .mockRejectedValueOnce(new Error('Read failed'))
      .mockResolvedValueOnce({
        key: section,
        value: { [key]: 'saved' },
        created_at: '',
        updated_at: '',
      })
    const wrapper = mount(SettingsSection, {
      props: { title: section, description: '', section, fields: [{ key, label: key }] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('Read failed')
    expect(wrapper.find('input').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('Save changes')
    expect(wrapper.text()).not.toContain('Test')
    await wrapper
      .findAll('button')
      .find(b => b.text() === 'Retry')!
      .trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('Read failed')
    expect(wrapper.get('input').element.value).toBe('saved')
    expect(wrapper.text()).toContain('Save changes')
    expect(wrapper.text()).toContain('Test')
  }
)

describe('the buttons', () => {
  it("put the form's own on the right, saving last, with Reset only once something changed", async () => {
    vi.mocked(fetchSetting).mockResolvedValue({ key: 's3', value: { bucket: 'b' } } as never)
    const wrapper = mount(SettingsSection, {
      props: { title: 'S3', description: 'Backups', section: 's3', fields },
      slots: { links: '<a data-link>Elsewhere</a>', actions: '<button data-action>More</button>' },
    })
    await flushPromises()
    const formButtons = () =>
      wrapper
        .get('[data-form-actions]')
        .findAll('button')
        .map(b => b.text())

    expect(formButtons()).toEqual(['Test', 'Save changes'])
    await wrapper.findAll('input')[0]!.setValue('other')
    expect(formButtons()).toEqual(['Reset', 'Test', 'Save changes'])
    expect(wrapper.get('[data-form-actions]').find('[data-link]').exists()).toBe(false)
    expect(wrapper.find('[data-slot=card-footer] [data-link]').exists()).toBe(true)
    expect(wrapper.find('[data-slot=card-action] [data-action]').exists()).toBe(true)
  })
})

describe('testing', () => {
  it("is busy while its section's Test is queued or running, and not for another section's", async () => {
    const wrapper = await mountSection({ bucket: 'backups', endpoint: null })
    testingIn({ notifications: true })
    await flushPromises()
    expect(testButton(wrapper).attributes('disabled')).toBeUndefined()
    testingIn({ s3: true })
    await flushPromises()
    expect(testButton(wrapper).attributes('disabled')).toBeDefined()
    testingIn({ s3: false })
    await flushPromises()
    expect(testButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('marks its Test as running once its request is answered, then reconciles via refresh', async () => {
    vi.mocked(testSetting).mockResolvedValue({ task_id: 't1' })
    vi.mocked(fetchAppInfo).mockResolvedValue({
      ...info('ok'),
      settings: { s3: { ...section('ok'), testing: true } } as SettingsStatus,
    })
    const wrapper = await mountSection({ bucket: 'backups', endpoint: null })
    await testButton(wrapper).trigger('click')
    await flushPromises()
    expect(testSetting).toHaveBeenCalledWith('s3', { bucket: 'backups', endpoint: null })
    expect(fetchAppInfo).toHaveBeenCalledOnce()
    expect(useAppStore().info!.settings!.s3.testing).toBe(true)
    expect(testButton(wrapper).attributes('disabled')).toBeDefined()
    testingIn({ s3: false })
    await flushPromises()
    expect(testButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('keeps pushed test completion when the test response arrives late', async () => {
    vi.mocked(fetchAppInfo).mockResolvedValueOnce(info('ok')).mockResolvedValueOnce(info('ok'))
    const store = useAppStore()
    await store.init()
    const infoTopic = topics.topic('info')

    let resolveTest!: (value: { task_id: string }) => void
    vi.mocked(testSetting).mockReturnValue(
      new Promise<{ task_id: string }>(resolve => {
        resolveTest = resolve
      })
    )
    const wrapper = await mountSection({ bucket: 'backups', endpoint: null })
    await testButton(wrapper).trigger('click')

    // Test completes and pushes testing: false before POST /test resolves.
    infoTopic.push(info('ok'))
    resolveTest({ task_id: 't1' })
    await flushPromises()

    expect(store.info?.settings?.s3.testing).toBe(false)
    expect(testButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it("shows the outcome its section's feed pushes: a success as a toast, a failure under the form", async () => {
    const wrapper = await mountSection({ bucket: 'backups', endpoint: null })
    const feed = topics.topic('setting-tests:s3')
    expect(await feed.load()).toEqual([])
    feed.push([{ ok: true, message: 'Bucket reachable and writable.', at: '2026-01-01T12:00:00' }])
    await flushPromises()
    expect(toast.success).toHaveBeenCalledWith('Bucket reachable and writable.')
    feed.push([{ ok: false, message: 'bucket unreachable', at: '2026-01-01T12:01:00' }])
    await flushPromises()
    expect(wrapper.text()).toContain('bucket unreachable')
  })

  it('shows why a Test was refused', async () => {
    vi.mocked(testSetting).mockRejectedValue(
      new Error('A test of this section is already running.')
    )
    const wrapper = await mountSection({ bucket: 'backups', endpoint: null })
    await testButton(wrapper).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('A test of this section is already running.')
    expect(testButton(wrapper).attributes('disabled')).toBeUndefined()
  })
})

describe('saving', () => {
  it('is refused, saying why, until a field differs from what is saved', async () => {
    const wrapper = await mountSection({ bucket: 'backups', endpoint: 'https://s3.example.test' })
    const saveButton = () =>
      wrapper.findAll('button').find(button => button.text() === 'Save changes')!
    const reason = () => saveButton().element.closest('[data-action-reason]')

    expect(saveButton().attributes('disabled')).toBeDefined()
    expect(reason()).not.toBeNull()
    await wrapper.findAll('input')[0]!.setValue('other')
    expect(saveButton().attributes('disabled')).toBeUndefined()
    expect(reason()).toBeNull()
    await wrapper.findAll('input')[0]!.setValue('backups')
    expect(saveButton().attributes('disabled')).toBeDefined()
  })

  it('treats whitespace-only edits as unchanged and never enables Save', async () => {
    const wrapper = await mountSection({ bucket: 'backups', endpoint: 'https://s3.example.test' })
    const saveButton = () =>
      wrapper.findAll('button').find(button => button.text() === 'Save changes')!

    await wrapper.findAll('input')[0]!.setValue('  backups  ')
    expect(saveButton().attributes('disabled')).toBeDefined()
    expect(useAppStore().info?.settings?.s3.state).toBe('ok')
  })

  it('reads the state back from the manager after a save that empties the section', async () => {
    vi.mocked(fetchAppInfo).mockResolvedValue(info('not_configured'))
    const wrapper = await mountSection({ bucket: 'backups', endpoint: 'https://s3.example.test' })

    await save(wrapper, ['', ''])

    expect(fetchAppInfo).toHaveBeenCalledOnce()
    expect(useAppStore().info?.settings?.s3.state).toBe('not_configured')
  })

  it('shows a filled-in section as applying and reconciles via refresh', async () => {
    vi.mocked(fetchAppInfo).mockResolvedValue(info('applying'))
    const wrapper = await mountSection({ bucket: 'backups', endpoint: 'https://s3.example.test' })

    await save(wrapper, ['other', 'https://s3.example.test'])

    expect(fetchAppInfo).toHaveBeenCalledOnce()
    expect(useAppStore().info?.settings?.s3.state).toBe('applying')
  })

  it('keeps pushed final state when the save response arrives late', async () => {
    vi.mocked(fetchAppInfo).mockResolvedValueOnce(info('ok')).mockResolvedValueOnce(info('ok'))
    const store = useAppStore()
    await store.init()
    const infoTopic = topics.topic('info')

    const wrapper = await mountSection({ bucket: 'backups', endpoint: 'https://s3.example.test' })
    await wrapper.findAll('input')[0]!.setValue('other')

    let resolveSave!: (value: unknown) => void
    vi.mocked(updateSetting).mockReturnValue(
      new Promise(resolve => {
        resolveSave = resolve
      }) as never
    )
    await wrapper
      .findAll('button')
      .find(button => button.text() === 'Save changes')!
      .trigger('click')

    // Manager finishes checking and pushes 'ok' before PUT resolves.
    infoTopic.push(info('ok'))
    resolveSave({ key: 's3', value: { bucket: 'other', endpoint: 'https://s3.example.test' } })
    await flushPromises()

    expect(store.info?.settings?.s3.state).toBe('ok')
  })
})
