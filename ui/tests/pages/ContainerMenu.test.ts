import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import ContainerMenu from '@/pages/Application/ContainerMenu.vue'
import CodeBlock from '@/components/CodeBlock.vue'
import type { Container, Runtime } from '@/services/api'
import { container } from '../helpers/containers'

const inline = { template: '<div><slot /></div>' }

function mountMenu(overrides: Partial<Container> = {}) {
  return mount(ContainerMenu, {
    props: { container: container(overrides) },
    global: {
      stubs: {
        DropdownMenu: inline,
        DropdownMenuTrigger: inline,
        DropdownMenuContent: inline,
        DropdownMenuItem: {
          props: ['disabled'],
          emits: ['select'],
          template: '<button :disabled="disabled" @click="$emit(\'select\')"><slot /></button>',
        },
        Dialog: { props: ['open'], template: '<div v-if="open" data-dialog><slot /></div>' },
        DialogContent: inline,
        DialogHeader: inline,
        DialogTitle: inline,
        DialogDescription: inline,
        CopyButton: true,
      },
    },
  })
}

const reading = container().runtime.reading!

describe('the container’s shell', () => {
  it('opens a dialog with the container’s command and what to know about the shell', async () => {
    const wrapper = mountMenu()
    const item = wrapper.get('[data-shell]')
    expect(item.attributes('disabled')).toBeUndefined()
    expect(item.text()).toBe('Open a shell')
    expect(wrapper.find('[data-dialog]').exists()).toBe(false)

    await item.trigger('click')

    const dialog = wrapper.get('[data-dialog]')
    expect(dialog.text()).toContain('Worker: w1')
    expect(dialog.getComponent(CodeBlock).props('code')).toBe(container().shell_command)
    expect(dialog.findAll('[data-shell-notes] li')).toHaveLength(4)
  })

  it.each<[string, Runtime]>([
    ['stopped', { knowledge: 'known', reading: { ...reading, state: 'exited', exit_code: 0 } }],
    ['not on its worker', { knowledge: 'known', reading: { ...reading, state: 'absent' } }],
    ['last seen running, no longer current', { knowledge: 'stale', reading }],
    ['on a worker that can’t be reached', { knowledge: 'unreachable', reading }],
    ['not observed yet', { knowledge: 'unobserved', reading: null }],
  ])('is unavailable for a container %s, and says why', (_, runtime) => {
    const item = mountMenu({ runtime }).get('[data-shell]')

    expect(item.attributes('disabled')).toBeDefined()
    expect(item.text()).toBe('Open a shell Only while the container runs')
  })

  it('follows the container when the manager pushes that it stopped', async () => {
    const wrapper = mountMenu()

    await wrapper.setProps({
      container: container({
        runtime: { knowledge: 'known', reading: { ...reading, state: 'exited' } },
      }),
    })

    expect(wrapper.get('[data-shell]').attributes('disabled')).toBeDefined()
  })
})
