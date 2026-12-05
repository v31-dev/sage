<script setup lang="ts">
import { computed, ref } from 'vue'
import { Ellipsis, SquareTerminal } from 'lucide-vue-next'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import CodeBlock from '@/components/CodeBlock.vue'
import IconButton from '@/components/IconButton.vue'
import { type Container } from '@/services/api'

const props = defineProps<{ container: Container }>()

const shellOpen = ref(false)

// The shell opens in the container's process, so only a current reading that it runs makes it available.
const running = computed(
  () =>
    props.container.runtime.knowledge === 'known' &&
    props.container.runtime.reading?.state === 'running'
)
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton :icon="Ellipsis" label="More actions" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem :disabled="!running" data-shell @select="shellOpen = true">
        <SquareTerminal />
        <div>
          <div>Open a shell</div>
          <div v-if="!running" class="text-xs text-muted-foreground">
            Only while the container runs
          </div>
        </div>
      </DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
  <Dialog v-model:open="shellOpen">
    <DialogContent class="sm:max-w-[640px]">
      <DialogHeader>
        <DialogTitle>Open a Shell</DialogTitle>
        <DialogDescription>Worker: {{ props.container.worker.hostname }}</DialogDescription>
      </DialogHeader>
      <p class="text-sm">Run this in your own terminal to open a shell in the running container.</p>
      <CodeBlock :code="props.container.shell_command" />
      <ul class="list-disc space-y-1 pl-5 text-sm text-muted-foreground" data-shell-notes>
        <li>The shell runs as the application's user, with its variables.</li>
        <li>
          It closes by itself when left idle, and whenever the container is deployed, stopped or
          deleted.
        </li>
        <li>Changes outside the volumes are lost at the next deploy.</li>
        <li>Your device must be allowed to SSH into the workers by your tailnet policy.</li>
      </ul>
    </DialogContent>
  </Dialog>
</template>
