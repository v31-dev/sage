import { flushPromises, mount } from '@vue/test-utils'
import CustomInput from '@/components/CustomInput.vue'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import NotificationsSettings from '@/pages/Settings/NotificationsSettings.vue'
import S3Settings from '@/pages/Settings/S3Settings.vue'
import TailscaleSettings from '@/pages/Settings/TailscaleSettings.vue'
import { fetchSetting, updateSetting, type AppInfo } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { followTopics } from '../helpers/topics'

vi.mock('vue-router', () => ({ onBeforeRouteLeave: vi.fn() }))
vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchSetting: vi.fn(),
  updateSetting: vi.fn(),
}))

const global = {
  stubs: { S3ActionsMenu: { template: '<button data-s3-actions>More actions</button>' } },
}

// The label of each field, top to bottom.
const labels = (wrapper: ReturnType<typeof mount>) =>
  wrapper.findAll('label').map(label => label.text())

const buttons = (wrapper: ReturnType<typeof mount>) =>
  wrapper.findAll('button, a').map(button => button.text().trim())

beforeEach(() => {
  setActivePinia(createPinia())
  followTopics()
  vi.mocked(fetchSetting).mockReset()
  useAppStore().info = { name: 'sage', ip: '100.64.0.1', settings: null } as AppInfo
})

describe('the Tailscale settings', () => {
  it("show the manager's tailnet name and IP read-only, with a link to it in Tailscale", () => {
    const wrapper = mount(TailscaleSettings)

    expect(labels(wrapper)).toEqual(['This Manager'])
    const input = wrapper.get('input')
    expect(input.element.value).toBe('sage (100.64.0.1)')
    expect(input.attributes('readonly')).toBeDefined()
    expect(wrapper.get('a').attributes('href')).toBe(
      'https://console.tailscale.com/admin/machines/100.64.0.1'
    )
    expect(fetchSetting).not.toHaveBeenCalled()
  })
})

describe('the Notifications settings', () => {
  it('loads and saves independent thresholds without a webhook', async () => {
    const value = {
      discord_webhook: null,
      slack_webhook: null,
      heartbeat_url: null,
      disk_percent: '82',
      memory_percent: '70',
      container_memory_percent: '90',
      load_percent: '75',
      cpu_percent: '80',
    }
    vi.mocked(fetchSetting).mockResolvedValue({ key: 'notifications', value } as never)
    const changed = { ...value, disk_percent: '90' }
    vi.mocked(updateSetting).mockResolvedValue({ key: 'notifications', value: changed } as never)
    vi.spyOn(useAppStore(), 'refresh').mockResolvedValue(undefined)
    const wrapper = mount(NotificationsSettings)
    await flushPromises()
    const section = wrapper.findAll('fieldset:has(legend)')[1]!
    expect(section.get('legend').text()).toBe('Alert thresholds')
    expect(section.find('#notifications-discord-webhook').exists()).toBe(false)
    const inputs = section.findAll('input[type="number"]')
    expect(inputs.map(input => (input.element as HTMLInputElement).value)).toEqual([
      '82',
      '70',
      '90',
      '75',
      '80',
    ])
    const applying = vi.spyOn(useAppStore(), 'setSettingApplying')
    await wrapper.get('#notifications-disk-percent').setValue('90')
    await wrapper
      .findAll('button')
      .find(button => button.text().trim() === 'Save changes')!
      .trigger('click')
    await flushPromises()
    expect(updateSetting).toHaveBeenCalledWith('notifications', changed)
    expect(applying).not.toHaveBeenCalled()
    expect(buttons(wrapper)).not.toContain('Reset')
  })

  it.each([
    ['slack_webhook', 'https://hooks.slack.com/services/T1/B2/token', 0],
    ['discord_webhook', 'https://discord.com/api/webhooks/1/x', 1],
    ['heartbeat_url', 'https://hc-ping.com/abc', 0],
  ])('shows a saved %s as applying only if the save checks it', async (key, url, times) => {
    const value = { discord_webhook: null, slack_webhook: null }
    vi.mocked(fetchSetting).mockResolvedValue({ key: 'notifications', value } as never)
    const saved = { ...value, [key]: url }
    vi.mocked(updateSetting).mockResolvedValue({ key: 'notifications', value: saved } as never)
    vi.spyOn(useAppStore(), 'refresh').mockResolvedValue(undefined)
    const applying = vi.spyOn(useAppStore(), 'setSettingApplying')
    const wrapper = mount(NotificationsSettings)
    await flushPromises()
    await wrapper.get(`#notifications-${key.replace('_', '-')}`).setValue(url)
    await wrapper
      .findAll('button')
      .find(button => button.text().trim() === 'Save changes')!
      .trigger('click')
    await flushPromises()
    expect(updateSetting).toHaveBeenCalledWith('notifications', expect.objectContaining(saved))
    expect(applying).toHaveBeenCalledTimes(times)
  })

  it('loads Discord and Slack webhooks as secrets, offering to send a test message', async () => {
    vi.mocked(fetchSetting).mockResolvedValue({
      key: 'notifications',
      value: {
        discord_webhook: 'https://discord.com/api/webhooks/1',
        slack_webhook: 'https://hooks.slack.com/services/T1/B2/token',
      },
    } as never)
    const wrapper = mount(NotificationsSettings)
    await flushPromises()

    expect(fetchSetting).toHaveBeenCalledWith('notifications')
    expect(labels(wrapper)).toEqual([
      'Discord Webhook',
      'Slack Webhook',
      'Heartbeat URL',
      'Disk usage (%)',
      'Memory usage (%)',
      'Container memory usage (%)',
      'Worker load (%)',
      'Manager CPU usage (%)',
    ])
    expect(
      wrapper
        .findAllComponents(CustomInput)
        .map(input => [input.props('secret'), input.props('modelValue')])
    ).toEqual([
      [true, 'https://discord.com/api/webhooks/1'],
      [true, 'https://hooks.slack.com/services/T1/B2/token'],
      [true, ''],
    ])
    expect(buttons(wrapper)).toContain('Send test message')
  })
})

describe('the heartbeat', () => {
  async function mountWith(heartbeat: { at: string; error: string | null } | null) {
    vi.mocked(fetchSetting).mockResolvedValue({ key: 'notifications', value: {} } as never)
    useAppStore().info = { settings: { notifications: { heartbeat } } } as AppInfo
    const wrapper = mount(NotificationsSettings)
    await flushPromises()
    return wrapper.findAll('fieldset:has(legend)')[0]!
  }

  it('shows when it was last sent', async () => {
    const section = await mountWith({ at: new Date().toISOString(), error: null })
    expect(section.text()).toContain('Last sent just now')
    expect(section.find('[role="alert"]').exists()).toBe(false)
  })

  it('shows why the last one failed', async () => {
    const section = await mountWith({
      at: new Date().toISOString(),
      error: 'the address answered HTTP 404',
    })
    expect(section.get('[role="alert"]').text()).toMatch(
      /^Last tried just now .*: the address answered HTTP 404\.$/
    )
    expect(section.text()).not.toContain('Last sent')
  })

  it('shows neither before the first', async () => {
    expect((await mountWith(null)).text()).not.toContain('Last')
  })
})

describe('the S3 settings', () => {
  it('load the S3 fields, with the secret key hidden and a menu of more actions', async () => {
    vi.mocked(fetchSetting).mockResolvedValue({ key: 's3', value: { bucket: 'backups' } } as never)
    const wrapper = mount(S3Settings, { global })
    await flushPromises()

    expect(fetchSetting).toHaveBeenCalledWith('s3')
    expect(labels(wrapper)).toEqual(['Access Key', 'Secret Key', 'Bucket', 'Endpoint', 'Base Path'])
    expect(wrapper.findAllComponents(CustomInput).map(input => input.props('secret'))).toEqual([
      true,
    ])
    expect((wrapper.get('#s3-bucket').element as HTMLInputElement).value).toBe('backups')
    expect(wrapper.find('[data-s3-actions]').exists()).toBe(true)
  })

  it('explain how to decrypt each kind of backup by hand, under its own title', async () => {
    vi.mocked(fetchSetting).mockResolvedValue({ key: 's3', value: null } as never)
    const wrapper = mount(S3Settings, { global })
    await flushPromises()

    expect(wrapper.text()).toContain('Decrypting backups')
    expect(wrapper.text()).toContain("export ENCRYPTION_KEY='<key>'")
    expect(wrapper.text()).toContain('<timestamp>.tar.gz.enc')
    expect(wrapper.text()).toContain('<timestamp>.db.enc')
  })
})
