import js from '@eslint/js'
import pluginVue from 'eslint-plugin-vue'
import { defineConfigWithVueTs, vueTsConfigs } from '@vue/eslint-config-typescript'
import eslintConfigPrettier from 'eslint-config-prettier'
import globals from 'globals'

// Flat config replaces a rule's options per file instead of merging them, so every block that sets
// `no-restricted-imports` lists all that apply to its files, from these.
const API_SUBMODULES = {
  group: ['@/services/api/*'],
  message: "Import API functions and types from '@/services/api'.",
}
const SRC_PATTERNS = [
  API_SUBMODULES,
  { regex: '^\\.\\./', message: "Import from another folder by its '@/' path." },
]
const SRC_PATHS = [
  {
    name: '@/lib/api',
    importNames: ['request'],
    message: "Call the manager through a typed function in '@/services/api'.",
  },
]
const VUE_PATHS = [
  {
    name: '@/lib/updates',
    importNames: ['watchState'],
    message: 'Follow a state topic with useWatchedState from @/composables/useWatchedState.',
  },
]
const LIB_PURE =
  'src/lib/ stays pure: no stores, components, pages, composables, routing or lifecycle hooks.'
const LIB_PATTERNS = [
  {
    group: ['@/stores/*', '@/components/*', '@/pages/*', '@/composables/*', '@/router', '@/router/*'],
    message: LIB_PURE,
  },
]
const LIB_PATHS = [
  { name: 'vue-router', message: LIB_PURE },
  {
    name: 'vue',
    importNames: [
      'onBeforeMount',
      'onMounted',
      'onBeforeUpdate',
      'onUpdated',
      'onBeforeUnmount',
      'onUnmounted',
      'onActivated',
      'onDeactivated',
      'onErrorCaptured',
      'onScopeDispose',
      'provide',
      'inject',
      'getCurrentInstance',
      'useSlots',
      'useAttrs',
      'useTemplateRef',
    ],
    message: LIB_PURE,
  },
]
const API_PURE = 'src/services/api/ calls the manager only: no stores, components, pages, composables or routing.'
const API_PATTERNS = [
  SRC_PATTERNS[1],
  {
    group: ['@/stores/*', '@/components/*', '@/pages/*', '@/composables/*', '@/router', '@/router/*'],
    message: API_PURE,
  },
]
const API_PATHS = [{ name: 'vue-router', message: API_PURE }]
const PARKED_TESTS = ['it', 'test', 'describe', 'suite'].flatMap(object =>
  ['skip', 'only', 'todo', 'skipIf', 'runIf'].map(property => ({
    object,
    property,
    message: 'Fix the test or leave it failing; never park or focus one.',
  }))
)
const PARKED_SYNTAX = [
  {
    selector:
      "MemberExpression[object.type='MemberExpression'][object.object.name=/^(it|test|describe|suite)$/][property.name=/^(skip|only|todo|skipIf|runIf)$/]",
    message: 'Fix the test or leave it failing; never park or focus one.',
  },
  {
    selector:
      "CallExpression[callee.property.name='skip'][callee.object.type='Identifier']:not([callee.object.name=/^(it|test|describe|suite)$/])",
    message: 'Fix the test or leave it failing; never park or focus one.',
  },
]
const TOAST_WORDING = 'Toasts say what happens, never "queued" or "initiated" (ui/AGENTS.md).'
const NO_FETCH = 'Use a typed helper in @/services/api (backed by src/lib/api.ts) instead of fetch.'
const NO_INTERVAL = 'Poll through usePolling (@/composables/usePolling), a single chain of timeouts.'
// `no-restricted-syntax` is set per file by the last block that matches it, so each block spreads every set of
// selectors that applies to its files.
const TOAST_SYNTAX = ['callee.object.name', 'callee.name'].flatMap(callee => [
  {
    selector: `CallExpression[${callee}='toast'] Literal[value=/queued|initiat/i]`,
    message: TOAST_WORDING,
  },
  {
    selector: `CallExpression[${callee}='toast'] TemplateElement[value.raw=/queued|initiat/i]`,
    message: TOAST_WORDING,
  },
])
// Match the read through wrappers like String() but stop at a function boundary such as a computed getter.
const ROUTE_PARAMS = [
  {
    selector:
      "MemberExpression:matches([object.name='route'], [object.callee.name='useRoute'])" +
      ":matches([computed=false][property.name='params'], [property.value='params'])" +
      ':not(:function MemberExpression)',
    message: 'Read route params inside a computed to follow route changes.',
  },
]
// A form's placeholder is an example (ui/AGENTS.md › Forms).
const EXAMPLE_PLACEHOLDERS = [
  {
    selector: "Property[key.name='placeholder'] > Literal[value!=/^e\\.g\\. /]",
    message: 'A placeholder is an example: "e.g. …".',
  },
]
// The router alone loads code lazily (its pages); anywhere else a dynamic import would slip past the import rules.
const DYNAMIC_IMPORTS = [
  { selector: 'ImportExpression', message: "Import statically; only the router loads its pages lazily." },
]
const LOCAL_DATES = [
  {
    selector: "CallExpression[callee.property.name=/^toLocale(Date|Time)String$/]",
    message: 'Show a date through formatDate, formatDateStringAgo or formatTime (src/lib/utils.ts).',
  },
  {
    selector: "NewExpression[callee.object.name='Intl'][callee.property.name='DateTimeFormat']",
    message: 'Show a date through formatDate, formatDateStringAgo or formatTime (src/lib/utils.ts).',
  },
]
const API_DATES = [
  {
    selector: "NewExpression[callee.name='Date'][arguments.length>0]",
    message: 'Read a timestamp with parseDate, which takes one without a zone as UTC.',
  },
  {
    selector: "CallExpression[callee.object.name='Date'][callee.property.name='parse']",
    message: 'Read a timestamp with parseDate, which takes one without a zone as UTC.',
  },
]
const DISABLED_REASON =
  'A disabled action says why, worded from the check that disables it (ui/AGENTS.md › Admission parity).'
const LINK_DISABLED = 'A link cannot be disabled: render a disabled ActionButton with its reason instead.'
// An action that can be disabled and the props by which it says why (a component's own template binds them too).
const REASON_PROPS = {
  ConfirmationButton: ['disabledReason', 'disabled-reason'],
  ActionButton: ['reason'],
  IconButton: ['tooltip'],
}
const attribute = name => `VAttribute[key.argument.rawName='${name}'], VAttribute[key.rawName='${name}']`

export default defineConfigWithVueTs(
  {
    name: 'sage/ignores',
    ignores: ['dist/**', 'coverage/**', 'src/components/ui/**'],
  },

  {
    name: 'sage/language-options',
    languageOptions: {
      globals: {
        ...globals.browser,
        ...globals.node,
      },
    },
  },

  js.configs.recommended,
  ...pluginVue.configs['flat/recommended'],
  vueTsConfigs.recommended,

  {
    name: 'sage/vue-and-ts-rules',
    rules: {
      'vue/block-order': ['error', { order: ['script', 'template', 'style'] }],
      'vue/define-macros-order': [
        'error',
        { order: ['defineOptions', 'defineProps', 'defineEmits', 'defineSlots'] },
      ],
      'vue/define-props-declaration': ['error', 'type-based'],
      'vue/define-emits-declaration': ['error', 'type-based'],
      'vue/multi-word-component-names': 'off',
      'vue/require-default-prop': 'off',
      'vue/attribute-hyphenation': 'off',
      '@typescript-eslint/no-explicit-any': 'error',
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_' },
      ],
      'no-console': ['error', { allow: ['warn', 'error'] }],
    },
  },

  {
    name: 'sage/import-boundaries',
    files: ['src/**/*.{ts,vue}'],
    ignores: ['src/services/api/**', 'src/lib/**'],
    rules: { 'no-restricted-imports': ['error', { patterns: SRC_PATTERNS, paths: SRC_PATHS }] },
  },

  {
    name: 'sage/component-imports',
    files: ['src/**/*.vue'],
    rules: {
      'no-restricted-imports': [
        'error',
        { patterns: SRC_PATTERNS, paths: [...SRC_PATHS, ...VUE_PATHS] },
      ],
    },
  },

  {
    name: 'sage/lib-purity',
    files: ['src/lib/**/*.ts'],
    rules: {
      'no-restricted-imports': [
        'error',
        { patterns: [...SRC_PATTERNS, ...LIB_PATTERNS], paths: [...SRC_PATHS, ...LIB_PATHS] },
      ],
    },
  },

  {
    name: 'sage/tests-import-boundary',
    files: ['tests/**/*.ts'],
    rules: {
      'no-restricted-imports': ['error', { patterns: [API_SUBMODULES] }],
      'no-restricted-properties': ['error', ...PARKED_TESTS],
      'no-restricted-syntax': ['error', ...PARKED_SYNTAX],
    },
  },

  {
    name: 'sage/api-imports',
    files: ['src/services/api/**/*.ts'],
    rules: { 'no-restricted-imports': ['error', { patterns: API_PATTERNS, paths: API_PATHS }] },
  },

  {
    name: 'sage/api-timestamps',
    files: ['src/services/api/**/*.ts'],
    rules: {
      '@typescript-eslint/no-restricted-types': [
        'error',
        { types: { Date: 'Type JSON timestamps as string and read them with parseDate.' } },
      ],
    },
  },

  {
    name: 'sage/toast-wording-and-dates',
    files: ['src/**/*.{ts,vue}'],
    rules: {
      'no-restricted-syntax': [
        'error',
        ...TOAST_SYNTAX,
        ...LOCAL_DATES,
        ...DYNAMIC_IMPORTS,
        ...ROUTE_PARAMS,
        ...EXAMPLE_PLACEHOLDERS,
      ],
    },
  },

  {
    name: 'sage/router',
    files: ['src/router/index.ts'],
    rules: { 'no-restricted-syntax': ['error', ...TOAST_SYNTAX, ...LOCAL_DATES] },
  },

  {
    name: 'sage/api-dates',
    files: ['src/services/api/**/*.ts'],
    rules: {
      'no-restricted-syntax': ['error', ...TOAST_SYNTAX, ...LOCAL_DATES, ...API_DATES, ...DYNAMIC_IMPORTS],
    },
  },

  {
    name: 'sage/date-formatters',
    files: ['src/lib/utils.ts'],
    rules: { 'no-restricted-syntax': ['error', ...TOAST_SYNTAX, ...DYNAMIC_IMPORTS] },
  },

  {
    name: 'sage/disabled-reasons',
    files: ['src/**/*.vue'],
    rules: {
      'vue/no-restricted-syntax': [
        'error',
        ...Object.entries(REASON_PROPS).map(([element, props]) => ({
          selector: `VElement[rawName='${element}'] > VStartTag:has(${attribute('disabled')}):not(:has(${props.map(attribute).join(', ')}))`,
          message: DISABLED_REASON,
        })),
        {
          selector: `VElement[rawName=/^(Input|InputGroupInput|Textarea|CustomInput)$/] > VStartTag:has(VAttribute[key.name='placeholder'][value.value!=/^e\\.g\\. /]):not(:has(VAttribute[key.name='type'][value.value='search']))`,
          message: 'A placeholder is an example: "e.g. …"; a search box says so with type="search".',
        },
        {
          selector: `VElement[rawName=/^(a|RouterLink|router-link)$/] > VStartTag:has(${attribute('disabled')})`,
          message: LINK_DISABLED,
        },
        {
          selector: `VElement[rawName='Button'] > VStartTag:has(VAttribute[key.rawName='as'][value.value='a']):has(${attribute('disabled')})`,
          message: LINK_DISABLED,
        },
      ],
    },
  },

  {
    name: 'sage/no-direct-fetch',
    files: ['src/**/*.{ts,vue}'],
    ignores: ['src/lib/api.ts'],
    rules: {
      'no-restricted-globals': [
        'error',
        { name: 'fetch', message: NO_FETCH },
        { name: 'setInterval', message: NO_INTERVAL },
      ],
      'no-restricted-properties': [
        'error',
        ...['window', 'globalThis', 'self'].flatMap(object => [
          { object, property: 'fetch', message: NO_FETCH },
          { object, property: 'setInterval', message: NO_INTERVAL },
        ]),
      ],
    },
  },

  eslintConfigPrettier
)
