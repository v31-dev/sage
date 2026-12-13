<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { History, TriangleAlert } from 'lucide-vue-next'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import LogDialog from '@/components/LogDialog.vue'
import { formatDate, levelClass } from '@/lib/utils'
import { fetchMigrations, type MigrationRun } from '@/services/api'

// `run` is the run to show first, the newest when it is not listed; with `open` the dialog opens on it at once.
const props = defineProps<{ run?: string; open?: boolean }>()

const TRIGGERS: Record<MigrationRun['trigger'], string> = {
  boot: 'At start',
  restore: 'Platform restore',
}

const isOpen = ref(false)
const loading = ref(false)
const error = ref('')
const runs = ref<MigrationRun[]>([])
const selected = ref('')
// Only the newest load's answer is shown.
let loads = 0

const selectedRun = computed(() => runs.value.find(candidate => candidate.run === selected.value))

function label(candidate: MigrationRun) {
  return `${formatDate(candidate.at)} · Sage ${candidate.release} · ${TRIGGERS[candidate.trigger]}${candidate.refused ? ' · Refused' : ''}`
}

async function load() {
  const current = ++loads
  loading.value = true
  error.value = ''
  try {
    const answer = await fetchMigrations()
    if (current !== loads) return
    runs.value = answer
    selected.value =
      answer.find(candidate => candidate.run === props.run)?.run ?? answer[0]?.run ?? ''
  } catch (err) {
    if (current !== loads) return
    error.value = err instanceof Error ? err.message : 'Failed to load the migration logs'
  } finally {
    if (current === loads) loading.value = false
  }
}

watch(
  () => props.open,
  shown => {
    if (shown) {
      isOpen.value = true
      load()
    }
  },
  { immediate: true }
)
</script>

<template>
  <LogDialog
    v-model:open="isOpen"
    title="Migration Logs"
    :copy-id="selectedRun?.run ?? null"
    copy-id-label="Run"
  >
    <template #trigger>
      <Button variant="outline" size="sm" @click="load"><History />Migration logs</Button>
    </template>

    <template v-if="selectedRun" #info>
      <dl
        class="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1 sm:grid-cols-2 sm:gap-x-8"
      >
        <div
          class="contents sm:grid sm:grid-cols-[max-content_minmax(0,1fr)] sm:content-start sm:gap-x-4 sm:gap-y-1"
        >
          <dt class="text-muted-foreground">Release</dt>
          <dd>Sage {{ selectedRun.release }}</dd>
          <dt class="text-muted-foreground">Trigger</dt>
          <dd>{{ TRIGGERS[selectedRun.trigger] }}</dd>
        </div>
        <div
          class="contents sm:grid sm:grid-cols-[max-content_minmax(0,1fr)] sm:content-start sm:gap-x-4 sm:gap-y-1"
        >
          <dt class="text-muted-foreground">Recorded</dt>
          <dd>{{ formatDate(selectedRun.at) }}</dd>
          <dt class="text-muted-foreground">Outcome</dt>
          <dd>{{ selectedRun.refused ? 'Refused' : 'Applied' }}</dd>
        </div>
      </dl>
    </template>

    <template v-if="!loading && !error && runs.length > 0" #controls>
      <Select v-model="selected">
        <SelectTrigger id="migration-run" class="w-full" aria-label="Select migration run">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem v-for="candidate in runs" :key="candidate.run" :value="candidate.run">
            {{ label(candidate) }}
          </SelectItem>
        </SelectContent>
      </Select>
      <Alert v-if="selectedRun?.actions" variant="destructive" data-actions-note>
        <TriangleAlert />
        <AlertDescription>
          This run left {{ selectedRun.actions }}
          {{ selectedRun.actions === 1 ? 'step' : 'steps' }} to do manually, in the exact order
          shown. They're the lines marked CRITICAL at the end of the log.
        </AlertDescription>
      </Alert>
    </template>

    <div v-if="loading" class="flex justify-center py-8"><Spinner class="animate-spin" /></div>
    <p v-else-if="error" class="text-sm text-destructive" data-error>{{ error }}</p>
    <p
      v-else-if="runs.length === 0"
      class="py-8 text-center text-sm text-muted-foreground"
      data-empty
    >
      No migrations yet.
    </p>
    <div
      v-else-if="selectedRun"
      class="min-h-0 flex-1 overflow-y-auto md:border md:rounded-lg md:bg-card"
    >
      <!-- Desktop table (md+) -->
      <table class="hidden md:table w-full caption-bottom text-sm table-fixed">
        <TableHeader class="sticky top-0 z-10 bg-muted">
          <TableRow class="hover:bg-muted">
            <TableHead class="pl-4 text-xs w-40">Timestamp</TableHead>
            <TableHead class="text-xs w-24">Level</TableHead>
            <TableHead class="text-xs">Message</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          <TableRow
            v-for="(line, index) in selectedRun.lines"
            :key="index"
            class="align-top hover:bg-muted/30"
            data-line
          >
            <TableCell class="pl-4 text-xs font-mono text-muted-foreground whitespace-nowrap">
              {{ formatDate(line.ts) }}
            </TableCell>
            <TableCell :class="['text-xs font-mono', levelClass(line.level)]">
              {{ line.level }}
            </TableCell>
            <TableCell class="text-xs">
              <pre class="font-mono break-all whitespace-pre-wrap">{{ line.message }}</pre>
            </TableCell>
          </TableRow>
        </TableBody>
      </table>

      <!-- Mobile cards (< md) -->
      <div class="md:hidden space-y-2">
        <Card v-for="(line, index) in selectedRun.lines" :key="index">
          <CardContent class="px-3 py-2 space-y-1 text-xs">
            <div class="flex flex-wrap gap-x-3 font-mono text-muted-foreground">
              <span>{{ formatDate(line.ts) }}</span>
              <span :class="levelClass(line.level)">{{ line.level }}</span>
            </div>
            <pre class="font-mono break-all whitespace-pre-wrap leading-relaxed">{{
              line.message
            }}</pre>
          </CardContent>
        </Card>
      </div>
    </div>
  </LogDialog>
</template>
