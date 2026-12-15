<script setup lang="ts">
import { computed } from 'vue'
import { renderMarkdown } from '@/lib/markdown'

const props = defineProps<{ body: string }>()

const html = computed(() => renderMarkdown(props.body))
</script>

<template>
  <!-- eslint-disable-next-line vue/no-v-html -- sanitized by renderMarkdown -->
  <div class="release-notes text-sm text-muted-foreground" v-html="html" />
</template>

<style scoped>
.release-notes :deep(h1),
.release-notes :deep(h2),
.release-notes :deep(h3),
.release-notes :deep(h4) {
  margin: 0.75rem 0 0.35rem;
  font-weight: 600;
  color: var(--foreground);
}
.release-notes :deep(h1) {
  font-size: 1rem;
}
.release-notes :deep(h2) {
  font-size: 0.95rem;
}
.release-notes :deep(h3) {
  font-size: 0.9rem;
}
.release-notes :deep(h4) {
  font-size: 0.85rem;
}
.release-notes :deep(details) {
  margin-top: 0.75rem;
}

.release-notes :deep(ul),
.release-notes :deep(ol) {
  margin: 0.35rem 0;
  padding-left: 1.25rem;
  list-style: disc;
}
.release-notes :deep(ol) {
  list-style: decimal;
}
.release-notes :deep(li) {
  margin: 0.15rem 0;
}
.release-notes :deep(p) {
  margin: 0.4rem 0;
}
.release-notes :deep(a) {
  color: var(--primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}
.release-notes :deep(code) {
  overflow-wrap: anywhere;
  padding: 0.1rem 0.3rem;
  border-radius: 0.25rem;
  background: var(--muted);
  font-size: 0.85em;
}
.release-notes :deep(pre) {
  margin: 0.5rem 0;
  padding: 0.6rem;
  border-radius: 0.375rem;
  background: var(--muted);
  overflow-x: auto;
}
.release-notes :deep(pre code) {
  padding: 0;
  background: transparent;
}
.release-notes :deep(summary) {
  cursor: pointer;
  font-weight: 600;
  color: var(--foreground);
}
.release-notes :deep(summary h3) {
  display: inline;
  margin: 0;
}
.release-notes :deep(blockquote) {
  margin: 0.5rem 0;
  padding: 0.1rem 0.75rem;
  border-left: 3px solid var(--border);
}
.release-notes :deep(.markdown-alert) {
  --alert: var(--info);
  border-left-color: var(--alert);
  border-radius: 0 0.375rem 0.375rem 0;
  background: color-mix(in oklab, var(--alert) 10%, transparent);
}
.release-notes :deep(.markdown-alert-tip) {
  --alert: var(--success);
}
.release-notes :deep(.markdown-alert-important),
.release-notes :deep(.markdown-alert-warning) {
  --alert: var(--warning);
}
.release-notes :deep(.markdown-alert-caution) {
  --alert: var(--destructive);
}
.release-notes :deep(.markdown-alert-title) {
  margin: 0.3rem 0 0;
  font-weight: 600;
  color: var(--alert);
}
.release-notes :deep(hr) {
  margin: 0.75rem 0;
  border-color: var(--border);
}
</style>
