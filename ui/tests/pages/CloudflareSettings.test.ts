import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, expect, it, vi } from 'vitest'
import CloudflareSettings from '@/pages/Settings/CloudflareSettings.vue'
import type { AppInfo } from '@/services/api'
import { useAppStore } from '@/stores/app'

vi.mock('vue-router', () => ({ onBeforeRouteLeave: vi.fn() }))

beforeEach(() => {
  setActivePinia(createPinia())
})

it('shows independent certificate names, expiries and maintenance errors', () => {
  useAppStore().info = {
    domain: 'example.test',
    name: 'manager',
    settings: {
      cloudflare: {
        state: 'error',
        details: {
          account_id: null,
          tunnel_id: null,
          tunnel_name: 'platform',
          tunnel_status: 'healthy',
          certificates: [
            {
              id: 'manager',
              names: ['manager.core.example.test'],
              valid: true,
              expiry: null,
              error: null,
            },
            {
              id: 'discovery',
              names: ['discovery.int.example.test'],
              valid: false,
              expiry: null,
              error: 'CA unavailable',
            },
            {
              id: 'worker:w1',
              names: ['*.red.int.example.test'],
              valid: true,
              expiry: '2027-02-02T00:00:00+00:00',
              error: null,
            },
            {
              id: 'shared',
              names: [],
              valid: false,
              expiry: null,
              error: null,
            },
            {
              id: 'worker:gone',
              names: [],
              valid: false,
              expiry: null,
              error: 'Revocation failed',
            },
          ],
        },
      },
    },
  } as AppInfo
  const wrapper = mount(CloudflareSettings, {})
  const tile = (id: string) => {
    const found = wrapper.get(`[data-certificate="${id}"]`)
    return {
      text: found.text(),
      names: found.findAll('[data-certificate-names] li').map(name => name.text()),
      error: found.find('[data-certificate-error]'),
    }
  }

  expect(wrapper.text()).not.toContain('Resync Traefik')
  expect(wrapper.text()).toContain('Certificates')
  expect(tile('manager').text).toContain('Manager certificate')
  expect(tile('manager').text).toContain('ready')
  expect(tile('manager').text).toContain('Not issued yet')
  expect(tile('discovery').text).toContain('Discovery certificate')
  expect(tile('discovery').text).toContain('not ready')
  expect(tile('discovery').names).toEqual(['discovery.int.example.test'])
  expect(tile('discovery').error.text()).toBe('CA unavailable')
  expect(tile('worker:w1').text).toContain('Worker w1')
  expect(tile('worker:w1').text).toContain('Expires')
  expect(tile('worker:w1').names).toEqual(['*.red.int.example.test'])
  expect(tile('worker:w1').error.exists()).toBe(false)
  expect(tile('shared').text).toContain('Shared worker certificate')
  expect(tile('shared').text).toContain('retiring')
  expect(tile('shared').text).toContain('Pending retirement')
  expect(tile('shared').names).toEqual([])
  expect(tile('worker:gone').error.text()).toBe('Revocation failed')
})
