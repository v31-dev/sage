import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ManagerLink from '@/components/layout/ManagerLink.vue'
import { connection } from '@/lib/updates'

function mountLink(options: { attachTo?: HTMLElement } = {}) {
  return mount(ManagerLink, {
    props: { name: 'manager' },
    global: { stubs: { RouterLink: RouterLinkStub } },
    ...options,
  })
}

function label() {
  return mountLink().get('[role="img"]').attributes('aria-label')
}

beforeEach(() => {
  Object.assign(connection, { state: 'connecting', transport: null, heartbeatAt: null })
})

describe("the manager's name", () => {
  it('links home', () => {
    const link = mountLink().getComponent(RouterLinkStub)

    expect([link.props('to'), link.text()]).toEqual(['/', 'manager'])
  })
})

describe('the live updates indicator', () => {
  it('says it is connecting while it connects', () => {
    expect(label()).toBe('Connecting to the manager')
  })

  it('says live updates are on once connected over a WebSocket', () => {
    Object.assign(connection, { state: 'connected', transport: 'websocket' })
    expect(label()).toBe('Live updates are on')
  })

  it('says so when it is connected over the slower fallback', () => {
    Object.assign(connection, { state: 'connected', transport: 'polling' })
    expect(label()).toBe('Live updates are on, over a slower connection')
  })

  it('says it is not connected when it is not', () => {
    Object.assign(connection, { state: 'disconnected' })
    expect(label()).toBe('Not connected to the manager, trying again')
  })

  it('pulses for a heartbeat only while connected', async () => {
    const wrapper = mountLink()
    expect(wrapper.find('[data-pulse]').exists()).toBe(false)

    Object.assign(connection, { state: 'connected', transport: 'websocket', heartbeatAt: 1 })
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-pulse]').exists()).toBe(true)

    Object.assign(connection, { state: 'disconnected' })
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-pulse]').exists()).toBe(false)
  })

  describe('the tooltip', () => {
    async function tooltipText() {
      const wrapper = mountLink({ attachTo: document.body })
      await wrapper.get('span.relative').trigger('focus')
      await flushPromises()
      const text = document.body.textContent ?? ''
      wrapper.unmount()
      return text
    }

    afterEach(() => {
      document.body.innerHTML = ''
      vi.useRealTimers()
    })

    it('names the manager and says what the state is, with nothing else before the first heartbeat', async () => {
      Object.assign(connection, { state: 'connected', transport: 'websocket' })
      expect(await tooltipText()).toContain('manager: Live updates are on')
      expect(await tooltipText()).not.toContain('heartbeat')
    })

    it('says when the last heartbeat was, as a sentence', async () => {
      vi.useFakeTimers()
      vi.setSystemTime(new Date('2026-10-28T10:00:10Z'))
      Object.assign(connection, {
        state: 'connected',
        transport: 'websocket',
        heartbeatAt: new Date('2026-10-28T10:00:08Z').getTime(),
      })
      expect(await tooltipText()).toMatch(/Live updates are on\. Last heartbeat just now \(/)
    })
  })
})
