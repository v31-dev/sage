import type { ClassValue } from 'clsx'
import { clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'
import { TONES } from './tone'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export const colors = [
  '#3b82f6',
  '#ef4444',
  '#10b981',
  '#f59e0b',
  '#8b5cf6',
  '#ec4899',
  '#06b6d4',
  '#14b8a6',
  '#f97316',
  '#6366f1',
  '#84cc16',
  '#eab308',
  '#a855f7',
  '#d946ef',
  '#0891b2',
  '#059669',
  '#dc2626',
  '#ea580c',
  '#7c3aed',
  '#db2777',
]

const _tsFormatter = new Intl.DateTimeFormat(undefined, {
  month: 'short',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: true,
})

const _timeFormatter = new Intl.DateTimeFormat(undefined, {
  hour: '2-digit',
  minute: '2-digit',
  hour12: true,
})

// Backend timestamps without a timezone are UTC; ones with `Z` or an offset
// ('2027-01-13T09:10:59+00:00') are read as given.
// A time a datetime-local field holds (`2026-01-01T12:00`, local time), as UTC in ISO form; '' for none.
export function localTimeToUTC(local: string): string {
  return local ? new Date(local).toISOString() : ''
}

// A time as a datetime-local field holds it: local time, to the minute.
export function toLocalTime(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function parseDate(value: string | Date): Date {
  if (typeof value !== 'string') return value
  return new Date(/([zZ]|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`)
}

// dateObj like '2026-03-19T16:12:42.759325367Z' or Date object
export function formatDate(dateObj: string | Date): string {
  try {
    return _tsFormatter.format(parseDate(dateObj)).replace(',', '')
  } catch {
    return typeof dateObj === 'string' ? dateObj : String(dateObj)
  }
}

// The time of day alone, as a chart's time axis labels it: `04:05 PM`.
export function formatTime(date: Date | number): string {
  return _timeFormatter.format(date)
}

// A count with its noun, singular for one: `plural(2, 'image')` is "2 images".
export function plural(count: number, singular: string, pluralWord = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : pluralWord}`
}

// A duration in milliseconds, shown in ms below 1s and seconds with two decimals from 1s on.
export function formatDurationMs(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} s`
}

// A byte count in binary units (B, KiB, MiB, GiB).
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KiB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`
  return `${(bytes / 1024 ** 3).toFixed(1)} GiB`
}

export function levelClass(level: string): string {
  const l = level.toUpperCase()
  if (l.startsWith('ERROR') || l.startsWith('CRIT')) return `${TONES.error.text} font-semibold`
  if (l.startsWith('WARN')) return `${TONES.warning.text} font-semibold`
  if (l.startsWith('DEBUG')) return TONES.neutral.text
  return TONES.info.text
}

export function formatDateStringAgo(dateObj: string | Date): string {
  const now = new Date()
  const date = parseDate(dateObj)
  const diffMs = now.getTime() - date.getTime()
  const diffMins = Math.floor(diffMs / 60000)
  const diffHours = Math.floor(diffMs / 3600000)
  const diffDays = Math.floor(diffMs / 86400000)

  const dateStr = formatDate(date)

  if (diffMins < 1) return `just now (${dateStr})`
  if (diffMins < 60) return `${diffMins}m ago (${dateStr})`
  if (diffHours < 24) return `${diffHours}h ago (${dateStr})`
  if (diffDays < 7) return `${diffDays}d ago (${dateStr})`

  return dateStr
}

// Starts a browser download of a link.
export function startDownload(url: string) {
  const link = document.createElement('a')
  link.href = url
  link.target = '_blank'
  link.rel = 'noopener'
  link.click()
}

// Saves `data` in the browser's downloads as a JSON file named `name`.
export function saveJson(name: string, data: unknown) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  )
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url))
}
