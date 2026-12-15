import { formatDate, parseDate } from '@/lib/utils'
import type { TaskRunTimes } from '@/services/api'

// Seconds under a minute, minutes and seconds from one.
export function duration(from: string, to: string) {
  const seconds = Math.round((parseDate(to).getTime() - parseDate(from).getTime()) / 1000)
  const minutes = Math.floor(seconds / 60)
  return seconds < 60
    ? `${seconds} ${seconds === 1 ? 'sec' : 'secs'}`
    : `${minutes}:${String(seconds % 60).padStart(2, '0')} ${minutes === 1 ? 'min' : 'mins'}`
}

// A task's times on one line in the order they happened, leaving out those it does not have yet (or never had, for a
// task cancelled before it started).
export function taskTimeline({ queued_at, started_at, finished_at }: TaskRunTimes): string {
  const parts = [`Queued ${formatDate(queued_at)}`]
  if (started_at)
    parts.push(`waited ${duration(queued_at, started_at)}`, `started ${formatDate(started_at)}`)
  if (started_at && finished_at) parts.push(`ran ${duration(started_at, finished_at)}`)
  if (finished_at) parts.push(`finished ${formatDate(finished_at)}`)
  return parts.join(' · ')
}

// A task for people: its name in words, then what it acts on (its labels' values), e.g. "Deploy container · shop / web".
export function taskSummary({
  name,
  labels,
}: {
  name: string
  labels: Record<string, string>
}): string {
  const words = name.replace(/_/g, ' ')
  return [`${words[0]?.toUpperCase() ?? ''}${words.slice(1)}`, ...Object.values(labels)].join(' · ')
}
