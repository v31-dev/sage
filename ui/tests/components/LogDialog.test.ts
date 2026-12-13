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
  CopyButton: { props: ['text'], template: '<button data-copy :data-text="text" />' },
}

describe('LogDialog', () => {
  it('renders title, status indicator, copyable ID, info card, controls, and body in order', () => {
    const wrapper = mount(LogDialog, {
      props: {
        open: true,
        title: 'deploy_container',
        copyId: 'task-123',
        copyIdLabel: 'Task',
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
    expect(wrapper.get('[data-log-dialog-id]').text()).toContain('Task:')
    expect(wrapper.get('[data-log-dialog-id]').text()).toContain('task-123')
    expect(wrapper.get('[data-copy]').attributes('data-text')).toBe('task-123')
    expect(wrapper.get('[data-log-dialog-info]').text()).toContain('Meta info')
    expect(wrapper.get('[data-log-dialog-controls]').text()).toContain('Picker')
    expect(wrapper.get('[data-log-dialog-body]').text()).toContain('Log lines')
  })

  it('omits optional ID pill, info card, and controls when not provided', () => {
    const wrapper = mount(LogDialog, {
      props: { open: true, title: 'Migration Logs' },
      slots: {
        trigger: '<button>Open</button>',
        default: '<span>Empty</span>',
      },
      global: { stubs },
    })

    expect(wrapper.find('[data-log-dialog-id]').exists()).toBe(false)
    expect(wrapper.find('[data-log-dialog-info]').exists()).toBe(false)
    expect(wrapper.find('[data-log-dialog-controls]').exists()).toBe(false)
    expect(wrapper.get('[data-desc]').classes()).toContain('sr-only')
  })
})
