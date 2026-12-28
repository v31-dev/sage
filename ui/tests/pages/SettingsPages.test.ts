import { flushPromises, mount } from '@vue/test-utils'
import CustomInput from '@/components/CustomInput.vue'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import NotificationsSettings from '@/pages/Settings/NotificationsSettings.vue'
import S3Settings from '@/pages/Settings/S3Settings.vue'
import TailscaleSettings from '@/pages/Settings/TailscaleSettings.vue'
import { fetchSetting, type AppInfo } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { followTopics } from '../helpers/topics'

vi.mock('vue-router', () => ({ onBeforeRouteLeave: vi.fn() }))
vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchSetting: vi.fn(),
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
  it('load the Discord webhook as a secret, offering to send a test message', async () => {
    vi.mocked(fetchSetting).mockResolvedValue({
      key: 'notifications',
      value: { discord_webhook: 'https://discord.com/api/webhooks/1' },
    } as never)
    const wrapper = mount(NotificationsSettings)
    await flushPromises()

    expect(fetchSetting).toHaveBeenCalledWith('notifications')
    expect(labels(wrapper)).toEqual(['Discord Webhook'])
    const webhook = wrapper.findComponent(CustomInput)
    expect(webhook.props('secret')).toBe(true)
    expect(webhook.props('modelValue')).toBe('https://discord.com/api/webhooks/1')
    expect(buttons(wrapper)).toContain('Send test message')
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
    expect(wrapper.text()).toContain('<timestamp>.v2.tar.gz.enc')
    expect(wrapper.text()).toContain('<timestamp>.db.enc')
  })
})
