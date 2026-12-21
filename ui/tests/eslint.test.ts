// @vitest-environment node
import { fileURLToPath } from 'node:url'
import { ESLint } from 'eslint'
import { describe, expect, it } from 'vitest'

// The boundaries `eslint.config.js` draws, linted as snippets at the paths they would live at: a block that sets a rule
// replaces, not adds to, an earlier block's options for the same files, so each boundary is checked where it overlaps.
const eslint = new ESLint({ cwd: fileURLToPath(new URL('..', import.meta.url)) })

async function restricted(filePath: string, code: string) {
  const [result] = await eslint.lintText(`${code}\n`, { filePath })
  return result!.messages
    .map(message => message.ruleId)
    .filter((rule): rule is string => !!rule && /(^|\/)no-restricted-/.test(rule))
}

describe('the lint boundaries', () => {
  it.each([
    [
      'a page',
      'src/pages/X/a.ts',
      "import { a } from '@/services/api/workers'\nexport const b = a",
    ],
    ['src/lib/', 'src/lib/a.ts', "import { a } from '@/services/api/workers'\nexport const b = a"],
    ['a test', 'tests/a.test.ts', "import { a } from '@/services/api/workers'\nexport const b = a"],
    [
      'a page, relative',
      'src/pages/X/a.ts',
      "import { a } from '../../services/api/workers'\nexport const b = a",
    ],
    [
      'a page, request',
      'src/pages/X/a.ts',
      "import { request } from '@/lib/api'\nexport const b = request",
    ],
    [
      'src/lib/, request',
      'src/lib/a.ts',
      "import { request } from '@/lib/api'\nexport const b = request",
    ],
  ])('refuse an API sub-module or the raw request in %s', async (_name, file, code) => {
    expect(await restricted(file, code)).toEqual(['no-restricted-imports'])
  })

  it.each([
    ["Vue's lifecycle", "import { onMounted } from 'vue'\nexport const b = onMounted"],
    ["Vue's injection", "import { inject } from 'vue'\nexport const b = inject"],
    ['routing', "import { useRoute } from 'vue-router'\nexport const b = useRoute"],
    ['a store', "import { useAppStore } from '@/stores/app'\nexport const b = useAppStore"],
    [
      'a store, relative',
      "import { useAppStore } from '../stores/app'\nexport const b = useAppStore",
    ],
    [
      'a composable',
      "import { usePolling } from '@/composables/usePolling'\nexport const b = usePolling",
    ],
    ['a component', "import C from '@/components/PageShell.vue'\nexport const b = C"],
  ])('keep src/lib/ free of %s', async (_name, code) => {
    expect(await restricted('src/lib/a.ts', code)).toEqual(['no-restricted-imports'])
  })

  it.each([
    ['watchState', "import { watchState } from '@/lib/updates'\nexport const b = watchState"],
    ['an API sub-module', "import { a } from '@/services/api/workers'\nexport const b = a"],
    ['a relative path', "import { a } from '../../lib/utils'\nexport const b = a"],
    ['the raw request', "import { request } from '@/lib/api'\nexport const b = request"],
  ])('refuse %s in a component', async (_name, code) => {
    const sfc = `<script setup lang="ts">\n${code}\n</script>\n\n<template><div>{{ b }}</div></template>`
    expect(await restricted('src/pages/X/A.vue', sfc)).toEqual(['no-restricted-imports'])
  })

  it.each([
    ['fetch', 'no-restricted-globals'],
    ['window.fetch', 'no-restricted-properties'],
    ['globalThis.fetch', 'no-restricted-properties'],
    ['self.fetch', 'no-restricted-properties'],
  ])('refuse %s outside the API client', async (call, rule) => {
    expect(await restricted('src/pages/X/a.ts', `export const b = () => ${call}('/api')`)).toEqual([
      rule,
    ])
  })

  it.each([
    'it.skip',
    'it.only',
    'test.todo',
    'describe.skip',
    'describe.only',
    'it.skipIf(true)',
    'test.runIf(false)',
  ])('refuse %s in a test', async call => {
    expect(await restricted('tests/a.test.ts', `${call}('x', () => {})`)).toEqual([
      'no-restricted-properties',
    ])
  })

  it.each([
    ['ConfirmationButton', '<ConfirmationButton :disabled="true" :onConfirm="go" />'],
    ['ActionButton', '<ActionButton disabled>Go</ActionButton>'],
    ['IconButton', '<IconButton :disabled="true" label="Edit" />'],
    ['a link', '<a href="/x" :disabled="true">Go</a>'],
    ['a RouterLink', '<RouterLink to="/x" :disabled="true">Go</RouterLink>'],
    ['a Button rendered as a link', '<Button as="a" href="/x" :disabled="true">Go</Button>'],
    [
      'ActionButton whose reason is only on a nested child',
      '<ActionButton :disabled="true"><ActionButton reason="Nested">Go</ActionButton></ActionButton>',
    ],
  ])('refuse a disabled %s that does not say why', async (_name, template) => {
    const code = `<script setup lang="ts">\nconst go = async () => {}\n</script>\n\n<template>${template}</template>`
    expect(await restricted('src/pages/X/A.vue', code)).toEqual(['vue/no-restricted-syntax'])
  })

  it.each([
    [
      'a timestamp read with new Date in the API layer',
      'src/services/api/a.ts',
      'export const at = (value: string) => new Date(value)',
    ],
    [
      'a timestamp read with Date.parse in the API layer',
      'src/services/api/a.ts',
      'export const at = (value: string) => Date.parse(value)',
    ],
    [
      'a date shown with toLocaleDateString',
      'src/pages/X/a.ts',
      'export const at = (value: Date) => value.toLocaleDateString()',
    ],
    [
      'a date shown with Intl.DateTimeFormat',
      'src/pages/X/a.ts',
      'export const at = new Intl.DateTimeFormat()',
    ],
    [
      'a date shown with toLocaleTimeString in the API layer',
      'src/services/api/a.ts',
      'export const at = (value: { toLocaleTimeString(): string }) => value.toLocaleTimeString()',
    ],
    [
      'a toast saying queued in the API layer',
      'src/services/api/a.ts',
      "import { toast } from 'vue-sonner'\nexport const b = () => toast.success('Backup queued')",
    ],
    [
      'a toast saying queued beside the date formatters',
      'src/lib/utils.ts',
      "import { toast } from 'vue-sonner'\nexport const b = () => toast.success('Backup queued')",
    ],
  ])('refuse %s', async (_name, file, code) => {
    expect(await restricted(file, code)).toEqual(['no-restricted-syntax'])
  })

  it.each([
    [
      'a store in the API layer',
      'src/services/api/a.ts',
      "import { useAppStore } from '@/stores/app'\nexport const b = useAppStore",
      'no-restricted-imports',
    ],
    [
      'a relative import in the API layer',
      'src/services/api/a.ts',
      "import { a } from '../lib/a'\nexport const b = a",
      'no-restricted-imports',
    ],
    [
      'routing in src/lib/',
      'src/lib/a.ts',
      "import router from '@/router'\nexport const b = router",
      'no-restricted-imports',
    ],
    [
      "Vue's onScopeDispose in src/lib/",
      'src/lib/a.ts',
      "import { onScopeDispose } from 'vue'\nexport const b = onScopeDispose",
      'no-restricted-imports',
    ],
    [
      'a dynamic import in src/lib/',
      'src/lib/a.ts',
      "export const b = () => import('@/stores/app')",
      'no-restricted-syntax',
    ],
    [
      'a dynamic import in a page',
      'src/pages/X/a.ts',
      "export const b = () => import('@/pages/Y.vue')",
      'no-restricted-syntax',
    ],
    [
      'a bare toast saying queued',
      'src/pages/X/a.ts',
      "import { toast } from 'vue-sonner'\nexport const b = () => toast('Backup queued')",
      'no-restricted-syntax',
    ],
    [
      'a timer of its own',
      'src/pages/X/a.ts',
      'export const b = () => setInterval(() => {}, 1000)',
      'no-restricted-globals',
    ],
    [
      "the window's timer",
      'src/pages/X/a.ts',
      'export const b = () => window.setInterval(() => {}, 1000)',
      'no-restricted-properties',
    ],
    [
      'a placeholder that is no example',
      'src/pages/X/A.vue',
      '<script setup lang="ts">\nimport { Input } from \'@/components/ui/input\'\n</script>\n\n<template><Input placeholder="Name" /></template>',
      'vue/no-restricted-syntax',
    ],
    [
      'a placeholder that is no example even with a nested search child',
      'src/pages/X/A.vue',
      '<script setup lang="ts">\nimport { Input } from \'@/components/ui/input\'\n</script>\n\n<template><Input placeholder="Name"><Input type="search" /></Input></template>',
      'vue/no-restricted-syntax',
    ],
    [
      "a field's placeholder that is no example",
      'src/pages/X/a.ts',
      "export const fields = [{ key: 'a', placeholder: 'Name' }]",
      'no-restricted-syntax',
    ],
    [
      'a chained skip',
      'tests/a.test.ts',
      "it.concurrent.skip('x', () => {})",
      'no-restricted-syntax',
    ],
    [
      "a test context's skip",
      'tests/a.test.ts',
      "it('x', ctx => {\n  ctx.skip()\n})",
      'no-restricted-syntax',
    ],
  ])('refuse %s', async (_name, file, code, rule) => {
    expect(await restricted(file, code)).toEqual([rule])
  })

  it.each([
    'route.params',
    'route.params.id',
    'String(route.params.hostname)',
    'ref(String(route.params.hostname))',
    'String(useRoute().params.id)',
    "route['params'].id ?? ''",
  ])('refuse a route parameter read at setup in %s', async expression => {
    const code = `<script setup lang="ts">
import { ref } from 'vue'
import { useRoute } from 'vue-router'
const route = useRoute()
const id = ${expression}
</script>
<template><div>{{ id }}</div></template>`
    expect(await restricted('src/pages/X/A.vue', code)).toEqual(['no-restricted-syntax'])
  })

  it('refuse Date in the API layer, whose JSON timestamps are strings', async () => {
    expect(
      await restricted('src/services/api/a.ts', 'export interface A {\n  at: Date\n}')
    ).toEqual(['@typescript-eslint/no-restricted-types'])
  })

  it.each([
    ["toast.success('Backup queued')"],
    ["toast.error(err instanceof Error ? err.message : 'Failed to initiate backup')"],
    ['toast.success(`Initiated ${name}`)'],
  ])('refuse internal wording in a toast: %s', async call => {
    const code = `import { toast } from 'vue-sonner'\nconst name = 'x'\nconst err: unknown = null\nexport const b = () => ${call}`
    expect(await restricted('src/pages/X/a.ts', code)).toEqual(['no-restricted-syntax'])
  })

  it.each([
    [
      'src/lib/ using reactive state',
      'src/lib/a.ts',
      "import { reactive, ref, computed } from 'vue'\nexport const b = [reactive, ref, computed]",
    ],
    [
      'src/lib/ importing a sibling',
      'src/lib/a.ts',
      "import { parseDate } from './utils'\nexport const b = parseDate",
    ],
    [
      'a page importing the API types of the client',
      'src/pages/X/a.ts',
      "import type { APIError } from '@/lib/api'\nexport type B = APIError",
    ],
    [
      'the API layer calling request',
      'src/services/api/a.ts',
      "import { request } from '@/lib/api'\nexport const b = request",
    ],
    [
      'a test importing a helper and request',
      'tests/lib/a.test.ts',
      "import { request } from '@/lib/api'\nimport { followTopics } from '../helpers/topics'\nexport const b = [request, followTopics]",
    ],
    [
      'a composable following a topic',
      'src/composables/a.ts',
      "import { watchState } from '@/lib/updates'\nexport const b = watchState",
    ],
    [
      'a component following a feed',
      'src/pages/X/A.vue',
      '<script setup lang="ts">\nimport { watchFeed } from \'@/lib/updates\'\nconst b = watchFeed\n</script>\n\n<template><div>{{ b }}</div></template>',
    ],
    [
      'a plain test',
      'tests/a.test.ts',
      "it('x', () => {})\ndescribe('y', () => {})\ntest.each([1])('z %s', () => {})",
    ],
    ['a Date outside the API layer', 'src/lib/a.ts', 'export const at = (value: Date) => value'],
    [
      'a toast saying what happens',
      'src/pages/X/a.ts',
      "import { toast } from 'vue-sonner'\nexport const b = () => toast.success('Backing up volume data')",
    ],
    [
      'the API client calling fetch',
      'src/lib/api.ts',
      "export const b = () => window.fetch('/api')",
    ],
    [
      'the router loading its pages lazily',
      'src/router/index.ts',
      "export const Home = () => import('@/pages/Home/index.vue')",
    ],
    [
      'route params read in a computed',
      'src/pages/X/A.vue',
      "<script setup lang=\"ts\">\nimport { computed } from 'vue'\nimport { useRoute } from 'vue-router'\nconst route = useRoute()\nconst id = computed(() => String(route.params.id))\n</script>\n\n<template><div>{{ id }}</div></template>",
    ],
    [
      'task params at setup',
      'src/pages/X/A.vue',
      '<script setup lang="ts">\nconst task = { params: { id: 1 } }\nconst id = task.params.id\n</script>\n\n<template><div>{{ id }}</div></template>',
    ],
    [
      'an example placeholder and a search box',
      'src/pages/X/A.vue',
      '<script setup lang="ts">\nimport { Input } from \'@/components/ui/input\'\n</script>\n\n<template><Input placeholder="e.g. shop" /><Input type="search" placeholder="Search" /></template>',
    ],
    [
      'the date formatters formatting dates',
      'src/lib/utils.ts',
      'export const at = (value: Date) => value.toLocaleDateString()',
    ],
    [
      'the time now in the API layer',
      'src/services/api/a.ts',
      'export const now = () => new Date()',
    ],
    [
      'the time zone read from Intl',
      'src/pages/X/a.ts',
      'export const zone = Intl.DateTimeFormat().resolvedOptions().timeZone',
    ],
    [
      'a disabled action saying why',
      'src/pages/X/A.vue',
      '<script setup lang="ts">\nimport ActionButton from \'@/components/ActionButton.vue\'\n</script>\n\n<template><ActionButton :disabled="true" reason="Not now.">Go</ActionButton></template>',
    ],
    [
      'a link wrapping a disabled child action',
      'src/pages/X/A.vue',
      '<script setup lang="ts">\nimport ActionButton from \'@/components/ActionButton.vue\'\n</script>\n\n<template><a href="/x"><ActionButton :disabled="true" reason="Not now.">Go</ActionButton></a></template>',
    ],
  ])('allow %s', async (_name, file, code) => {
    expect(await restricted(file, code)).toEqual([])
  })
})
