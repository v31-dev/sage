import { mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import ContainerStatus from '@/components/ContainerStatus.vue'
import { type Container, type RuntimeReading } from '@/services/api'
import { container } from '../helpers/containers'

function mountStatus(overrides: Partial<Container> = {}) {
  return mount(ContainerStatus, {
    props: { container: container(overrides) },
    global: { stubs: { RouterLink: RouterLinkStub } },
  })
}

const reading = (overrides: Partial<RuntimeReading> = {}): RuntimeReading => ({
  state: 'running',
  deployment_id: 'd1',
  health: null,
  exit_code: null,
  oom_killed: false,
  failing_streak: null,
  ...overrides,
})

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('the state', () => {
  it('shows the headline the manager decided', () => {
    const wrapper = mountStatus({
      view: { headline: 'deploying', config: 'current', reason: null, detail: null },
    })

    expect(wrapper.text()).toContain('deploying')
    expect(wrapper.find('[data-tooltip]').exists()).toBe(false)
  })

  it.each([
    ['dirty', 'Configuration changed'],
    ['not_deployed', 'Not deployed'],
    ['current', null],
    ['unknown', null],
  ] as const)('says when its configuration is %s', (config, shown) => {
    const badge = mountStatus({
      view: { headline: 'active', config, reason: null, detail: null },
    }).find('[data-config]')

    expect(badge.exists() ? badge.text() : null).toBe(shown)
  })

  it.each([
    ['error', 'failed', 'boom', 'failed', 'The last operation failed: boom'],
    ['error', 'unreachable', null, 'unreachable', "Its worker can't be reached."],
    [
      'error',
      'unexpected_deployment',
      'd9',
      'wrong deployment',
      'It is running a deployment it was not deployed with.',
    ],
    [
      'recovering',
      'interrupted',
      null,
      'recovering',
      'Its last action was cut off, so it is being stopped.',
    ],
    ['error', 'something_new', null, 'error', 'something_new'],
  ] as const)(
    'labels its badge by the reason %s/%s and gives it in full in the tooltip',
    async (headline, reason, detail, label, tooltip) => {
      const wrapper = mount(ContainerStatus, {
        props: {
          container: container({ view: { headline, config: 'current', reason, detail } }),
        },
        attachTo: document.body,
      })
      const trigger = wrapper.get('[data-tooltip]')

      expect(trigger.text()).toBe(label)
      await trigger.trigger('focus')
      await wrapper.vm.$nextTick()
      expect(document.body.querySelector('[role="tooltip"]')?.textContent?.trim()).toBe(tooltip)
      wrapper.unmount()
      document.body.innerHTML = ''
    }
  )
})

describe('the runtime', () => {
  it.each([
    ['known', reading(), 'active', null],
    [
      'known',
      reading({ state: 'exited', exit_code: 137, oom_killed: true }),
      'error',
      'Docker: exited (137, out of memory)',
    ],
    ['known', reading({ state: 'absent' }), 'error', 'Docker: not on its worker'],
    ['known', reading({ state: 'absent' }), 'recovering', null],
    ['stale', reading(), 'checking', null],
    ['unreachable', reading({ state: 'exited', exit_code: 0 }), 'error', null],
    ['unreachable', null, 'error', null],
    ['unobserved', null, 'checking', null],
  ] as const)(
    'when it is %s and the headline %s says Docker’s state only when current and in error',
    (knowledge, read, headline, shown) => {
      const badge = mountStatus({
        view: { headline, config: 'current', reason: null, detail: null },
        runtime: { knowledge, reading: read },
      }).find('[data-runtime]')

      expect(badge.exists() ? badge.text() : null).toBe(shown)
    }
  )

  it.each(['healthy', 'starting', 'unhealthy'])(
    'shows no badge of its own for health %s',
    health => {
      const wrapper = mountStatus({ runtime: { knowledge: 'known', reading: reading({ health }) } })

      expect(wrapper.text()).toBe('active')
    }
  )

  it('labels an unhealthy container by its reason', () => {
    const wrapper = mountStatus({
      view: { headline: 'error', config: 'current', reason: 'unhealthy', detail: null },
      runtime: { knowledge: 'known', reading: reading({ health: 'unhealthy' }) },
    })

    expect(wrapper.get('[data-tooltip]').text()).toBe('unhealthy')
    expect(wrapper.text()).toContain('Docker: running')
  })

  it('says when it was deployed, from its record', () => {
    const recorded = mountStatus({
      target: {
        kind: 'present',
        record: {
          applied: { deployment_id: 'd1', config_hash: 'h', committed_at: '2026-01-01T00:00:00' },
        },
      },
    })

    expect(recorded.text()).toContain('Deployed')
    expect(mountStatus().text()).not.toContain('Deployed')
  })
})

describe('the requests waiting their turn', () => {
  it('lists each in its turn, with nothing to act on', () => {
    const wrapper = mountStatus({
      queued: [
        { operation: 'deploy', task_id: 't1', after: 'b1' },
        { operation: 'backup_automatic', task_id: 't2', after: null },
      ],
    })
    const rows = wrapper.findAll('[data-queued]')

    expect(rows.map(row => [row.text().replace(/\s+/g, ' '), row.find('button').exists()])).toEqual(
      [
        ['Deploy waiting for its build', false],
        ['Automatic backup waiting', false],
      ]
    )
    expect(wrapper.getComponent<typeof RouterLinkStub>('[data-waiting-build]').props('to')).toEqual(
      {
        path: '/applications/demo/web/builds',
        query: { build: 'b1' },
      }
    )
  })
})
