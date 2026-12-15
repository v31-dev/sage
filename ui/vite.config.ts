import path from 'node:path'
import { defineConfig } from 'vite'
import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'

// Libraries in chunks of their own, which a release changing only the app leaves cached: Vue with its router, store and
// utilities, and the UI primitives (reka-ui and components/ui), which the shell and nearly every page use, so a page
// doesn't fetch them as dozens of small shared chunks; and the charts, which only the pages with charts load. Rolldown
// splits the rest by what imports it, so a library that one page uses (markdown-it on Upgrade) loads with that page.
const chunkGroups = [
  { name: 'vue', test: /[\\/]node_modules[\\/](vue|@vue|vue-router|pinia|@vueuse)[\\/]/ },
  { name: 'charts', test: /[\\/]node_modules[\\/](@unovis|d3-[^\\/]+|internmap|@juggle)[\\/]/ },  {
    name: 'ui',
    test: /[\\/](node_modules[\\/](reka-ui|@floating-ui|aria-hidden|@internationalized)|src[\\/]components[\\/]ui)[\\/]/,
  },
]

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src'),
    },
  },
  build: {
    rolldownOptions: {
      output: { codeSplitting: { groups: chunkGroups } },
    },
  },
  server: {
    allowedHosts: true,
  },
})
