import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import LogDialog from '@/components/LogDialog.vue'

const inline = { template: '<div><slot /></div>' }
const stubs = {
  Dialog: {
    props: ['open'],
    emits: ['update:open'],
    template: '<div><slot /></div>',
  },
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: { template: '<h2 data-title><slot /></h2>' },
  DialogDescription: { template: '<p data-desc><slot /></p>' },
}

describe('LogDialog', () => {
  it('renders title and status, the run and its times beneath, then controls, info card, and body in order', () => {
    const wrapper = mount(LogDialog, {
      props: {
        open: true,
        title: 'deploy_container',
        runId: 'task-123',
        runTimes: 'Queued today',
        indicator: { state: 'busy', label: 'running' },
        monoTitle: true,
      },
      slots: {
        trigger: '<button>Open</button>',
        info: '<span>Meta info</span>',
        controls: '<span>Picker</span>',
        default: '<span>Log lines</span>',
      },
      global: { stubs },
    })

    expect(wrapper.get('[data-title]').text()).toBe('deploy_container')
    expect(wrapper.get('[data-title]').classes()).toContain('font-mono')
    expect(wrapper.text()).toContain('running')
    expect(wrapper.get('[data-log-dialog-run]').text().replace(/\s+/g, ' ')).toBe(
      'Task task-123 · Queued today'
    )
    expect(wrapper.get('[data-log-dialog-id]').classes()).toContain('font-mono')
    expect(wrapper.get('[data-log-dialog-info]').text()).toContain('Meta info')
    expect(wrapper.get('[data-log-dialog-controls]').text()).toContain('Picker')
    expect(wrapper.get('[data-log-dialog-body]').text()).toContain('Log lines')
    const order = wrapper
      .findAll('[data-log-dialog-controls], [data-log-dialog-info], [data-log-dialog-body]')
      .map(section => section.text())
    expect(order).toEqual(['Picker', 'Meta info', 'Log lines'])
  })

  it('omits the run subtitle, info card, and controls when not provided', () => {
    const wrapper = mount(LogDialog, {
      props: { open: true, title: 'Migration Logs' },
      slots: {
        trigger: '<button>Open</button>',
        default: '<span>Empty</span>',
      },
      global: { stubs },
    })

    expect(wrapper.find('[data-log-dialog-run]').exists()).toBe(false)
    expect(wrapper.find('[data-log-dialog-info]').exists()).toBe(false)
    expect(wrapper.find('[data-log-dialog-controls]').exists()).toBe(false)
    expect(wrapper.get('[data-desc]').classes()).toContain('sr-only')
  })
  it('names a run by its own label and shows it alone when it has no times', () => {
    const wrapper = mount(LogDialog, {
      props: { open: true, title: 'Migration Logs', runId: 'r1', runLabel: 'Run' },
      slots: { trigger: '<button>Open</button>' },
      global: { stubs },
    })

    expect(wrapper.get('[data-log-dialog-run]').text().replace(/\s+/g, ' ')).toBe('Run r1')
  })
})
