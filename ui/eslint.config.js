import js from '@eslint/js'
import pluginVue from 'eslint-plugin-vue'
import { defineConfigWithVueTs, vueTsConfigs } from '@vue/eslint-config-typescript'
import eslintConfigPrettier from 'eslint-config-prettier'
import globals from 'globals'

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
    name: 'sage/api-import-boundary',
    files: ['src/**/*.{ts,vue}', 'tests/**/*.ts'],
    ignores: ['src/services/api/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['@/services/api/*'],
              message: "Import API functions and types from '@/services/api'.",
            },
          ],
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
        {
          name: 'fetch',
          message: 'Use a typed helper in @/services/api (backed by src/lib/api.ts) instead of fetch.',
        },
      ],
    },
  },

  {
    name: 'sage/lib-purity',
    files: ['src/lib/**/*.ts'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['@/stores/*', '@/components/*', '@/pages/*'],
              message: 'src/lib/ must stay pure and must not import stores, components, or pages.',
            },
          ],
        },
      ],
    },
  },

  eslintConfigPrettier
)
