const inline = { template: '<div><slot /></div>' }
// Stand-ins for a ⋯ menu and its confirmations: the menu shows its items as buttons at once, and a confirmation,
// once open, is a button that confirms on a click.
export const menuStubs = {
  DropdownMenu: inline,
  DropdownMenuTrigger: { template: '<span data-menu-trigger><slot /></span>' },
  DropdownMenuContent: { template: '<div data-menu><slot /></div>' },
  DropdownMenuSeparator: { template: '<hr />' },
  DropdownMenuItem: {
    props: ['disabled', 'variant'],
    emits: ['select'],
    template:
      '<button data-menu-item :data-variant="variant" :disabled="disabled" @click="$emit(\'select\')"><slot /></button>',
  },
  ConfirmationDialog: {
    props: ['open', 'onConfirm', 'confirmText', 'body', 'description'],
    template:
      '<button v-if="open" data-confirm :data-body="body" :data-description="description" @click="onConfirm()">{{ confirmText }}</button>',
  },
}
