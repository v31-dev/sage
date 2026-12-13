<script setup lang="ts">
import { computed, type Component } from 'vue'
import { RouterLink } from 'vue-router'
import { AlertCircle, SearchX } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Spinner } from '@/components/ui/spinner'
import { TONES } from '@/lib/tone'

const props = defineProps<{
  kind: 'loading' | 'error' | 'notFound' | 'empty'
  title?: string
  description?: string
  icon?: Component
  actionLabel?: string
  actionTo?: string
}>()

const emit = defineEmits<{
  action: []
}>()

const resolvedIcon = computed<Component | undefined>(() => {
  if (props.icon) return props.icon
  if (props.kind === 'error') return AlertCircle
  if (props.kind === 'notFound') return SearchX
  return undefined
})
</script>

<template>
  <div
    v-if="props.kind === 'loading'"
    class="flex flex-1 flex-col items-center justify-center gap-3 py-12"
    data-page-state="loading"
  >
    <Spinner />
    <p class="text-sm text-muted-foreground">{{ props.title || 'Loading...' }}</p>
  </div>

  <Card v-else :data-page-state="props.kind">
    <CardContent class="flex flex-col items-center justify-center gap-2 py-12 text-center">
      <component
        :is="resolvedIcon"
        v-if="resolvedIcon"
        :class="['size-6', props.kind === 'error' ? TONES.error.text : 'text-muted-foreground']"
      />
      <p v-if="props.title" class="text-base font-medium text-foreground">
        {{ props.title }}
      </p>
      <p v-if="props.description" class="max-w-md text-sm text-muted-foreground">
        {{ props.description }}
      </p>
      <div v-if="props.actionLabel || $slots.action" class="pt-2">
        <slot name="action">
          <Button v-if="props.actionTo" as-child size="sm" variant="outline">
            <RouterLink :to="props.actionTo">{{ props.actionLabel }}</RouterLink>
          </Button>
          <Button v-else size="sm" variant="outline" @click="emit('action')">
            {{ props.actionLabel }}
          </Button>
        </slot>
      </div>
    </CardContent>
  </Card>
</template>
