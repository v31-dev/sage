<script setup lang="ts">
import { CircleX, ShieldAlert, TriangleAlert } from 'lucide-vue-next'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemMedia,
  ItemTitle,
} from '@/components/ui/item'
import { ScrollArea } from '@/components/ui/scroll-area'
import { TONES } from '@/lib/tone'
import { formatDateStringAgo } from '@/lib/utils'
import type { HomeSummary, Notification } from '@/services/api'

const props = defineProps<{
  notices: HomeSummary['notices']
}>()

function eventIconClass(notificationType: Notification['type']) {
  return notificationType === 'error' ? TONES.error.soft : TONES.warning.soft
}
</script>

<template>
  <Card class="gap-0 pb-0">
    <CardHeader class="border-b">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <ShieldAlert class="size-4 text-muted-foreground" />
          <CardTitle class="text-base">Errors &amp; warnings in the last 24 hours</CardTitle>
        </div>
        <div class="flex flex-wrap gap-1.5">
          <Badge variant="outline" :class="props.notices.error ? TONES.error.chip : ''">
            {{ props.notices.error }} errors
          </Badge>
          <Badge variant="outline" :class="props.notices.warning ? TONES.warning.chip : ''">
            {{ props.notices.warning }} warnings
          </Badge>
        </div>
      </div>
    </CardHeader>
    <CardContent class="px-0">
      <div
        v-if="props.notices.events.length === 0"
        class="flex min-h-48 items-center justify-center px-6 py-12 text-sm text-muted-foreground"
      >
        No errors or warnings recorded in the last 24 hours.
      </div>
      <ScrollArea v-else :class="props.notices.events.length > 6 ? 'h-[420px]' : ''">
        <Item
          v-for="notification in props.notices.events"
          :key="notification.id"
          class="rounded-none border-b border-border px-6 last:border-b-0"
        >
          <ItemMedia variant="icon" :class="eventIconClass(notification.type)">
            <CircleX v-if="notification.type === 'error'" />
            <TriangleAlert v-else />
          </ItemMedia>
          <ItemContent>
            <ItemTitle class="w-full font-normal leading-6 whitespace-normal">
              {{ notification.content }}
            </ItemTitle>
            <ItemDescription>
              {{ formatDateStringAgo(notification.created_at) }}
            </ItemDescription>
          </ItemContent>
          <ItemActions v-if="notification.link">
            <Button
              as="a"
              variant="outline"
              size="sm"
              :href="notification.link"
              target="_blank"
              rel="noreferrer"
            >
              Open
            </Button>
          </ItemActions>
        </Item>
      </ScrollArea>
    </CardContent>
  </Card>
</template>
