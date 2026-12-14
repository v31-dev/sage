<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { Card, CardContent } from '@/components/ui/card'
import { Spinner } from '@/components/ui/spinner'
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useDesktop } from '@/composables/useDesktop'
import { useFeedList } from '@/composables/useFeedList'
import { formatDate, levelClass } from '@/lib/utils'
import { fetchTaskLogs, type TaskLogLine } from '@/services/api'

// Every line of a task, oldest first, followed as they are written. `compact` omits the level and logger columns for
// build output where lines come from one logger at one level, tinting warnings and errors instead.
const props = withDefaults(defineProps<{ taskId: string; compact?: boolean }>(), {
  compact: false,
})

function rowClass(level: string): string {
  if (!props.compact) return 'align-top hover:bg-muted/30'
  const upper = level.toUpperCase()
  if (upper.startsWith('ERROR') || upper.startsWith('CRIT'))
    return 'align-top bg-destructive/5 hover:bg-destructive/10'
  if (upper.startsWith('WARN')) return 'align-top bg-warning/5 hover:bg-warning/10'
  return 'align-top hover:bg-muted/30'
}

function showCompactLevel(level: string): boolean {
  const upper = level.toUpperCase()
  return upper.startsWith('ERROR') || upper.startsWith('CRIT') || upper.startsWith('WARN')
}

const desktop = useDesktop()
const viewport = ref<HTMLElement | null>(null)

const {
  rows: lines,
  loading,
  error,
} = useFeedList<TaskLogLine>({
  topic: () => `task-logs:${props.taskId}`,
  order: (a, b) => a.id - b.id,
  newestFirst: false,
  key: line => line.id,
  load: async (_query, newest) => ({
    rows: (await fetchTaskLogs(props.taskId, newest?.id ?? 0)).lines,
  }),
})

function atBottom() {
  const view = viewport.value
  return !view || view.scrollHeight - (view.scrollTop + view.clientHeight) <= 50
}

// The view follows new lines while it is at the bottom (measured before they are shown).
watch(
  () => lines.value[lines.value.length - 1]?.id,
  async () => {
    if (!atBottom() || !viewport.value) return
    await nextTick()
    if (viewport.value) viewport.value.scrollTop = viewport.value.scrollHeight
  }
)
</script>

<template>
  <div class="flex flex-col min-h-0 gap-2">
    <p v-if="error" class="text-sm text-destructive">{{ error }}</p>
    <div v-if="loading" class="flex justify-center py-12">
      <Spinner class="animate-spin" />
    </div>
    <Card v-else-if="!lines.length">
      <CardContent class="flex items-center justify-center py-12">
        <p class="text-muted-foreground">No logs found</p>
      </CardContent>
    </Card>
    <div
      v-else
      ref="viewport"
      tabindex="0"
      aria-label="Task logs"
      class="min-h-0 overflow-y-auto md:border md:rounded-lg md:bg-card"
    >
      <table v-if="desktop" class="w-full caption-bottom text-sm table-fixed">
        <TableHeader class="sticky top-0 z-10 bg-muted">
          <TableRow class="hover:bg-muted">
            <TableHead class="pl-4 text-xs w-40">Timestamp</TableHead>
            <TableHead v-if="!props.compact" class="text-xs w-20">Level</TableHead>
            <TableHead v-if="!props.compact" class="text-xs w-44">Logger</TableHead>
            <TableHead class="text-xs">Message</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          <TableRow v-for="line in lines" :key="line.id" :class="rowClass(line.level)">
            <TableCell class="pl-4 text-xs font-mono text-muted-foreground whitespace-nowrap">
              {{ formatDate(line.ts) }}
            </TableCell>
            <TableCell v-if="!props.compact" :class="['text-xs font-mono', levelClass(line.level)]">
              {{ line.level }}
            </TableCell>
            <TableCell
              v-if="!props.compact"
              class="text-xs font-mono text-muted-foreground truncate"
              :title="line.logger"
            >
              {{ line.logger }}
            </TableCell>
            <TableCell class="text-xs">
              <pre
                :class="[
                  'font-mono break-all whitespace-pre-wrap',
                  props.compact && showCompactLevel(line.level) ? levelClass(line.level) : '',
                ]"
                >{{ line.message }}</pre>
            </TableCell>
          </TableRow>
        </TableBody>
      </table>

      <div v-else class="space-y-2">
        <Card v-for="line in lines" :key="line.id" class="py-0">
          <CardContent class="px-3 py-2 space-y-1 text-xs">
            <div class="flex flex-wrap gap-x-3 font-mono text-muted-foreground">
              <span>{{ formatDate(line.ts) }}</span>
              <span
                v-if="!props.compact || showCompactLevel(line.level)"
                :class="levelClass(line.level)"
                >{{ line.level }}</span
              >
              <span v-if="!props.compact" class="truncate">{{ line.logger }}</span>
            </div>
            <pre class="font-mono break-all whitespace-pre-wrap leading-relaxed">{{
              line.message
            }}</pre>
          </CardContent>
        </Card>
      </div>
    </div>
  </div>
</template>
