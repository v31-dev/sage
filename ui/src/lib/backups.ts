import { formatBytes } from '@/lib/utils'
import type { Backup } from '@/services/api'

// The recorded origin of a volume's backup. Corrupt metadata may leave only its archive path.
export function backupOrigin(backup: Backup) {
  const names = [
    backup.source_project_name,
    backup.source_application_name,
    backup.source_volume_name,
  ]
  return (
    [names.filter(Boolean).join(' / '), backup.worker_hostname].filter(Boolean).join(' · ') ||
    backup.s3_path
  )
}

// A backup's line of details: `parts` that are known, then its size.
export const backupDetails = (backup: Backup, ...parts: (string | null | false)[]) =>
  [...parts, backup.size !== null && formatBytes(backup.size)].filter(Boolean).join(' · ')

// How a volume's backup was taken, for the tooltip beside its details.
export function backupHint(backup: Backup) {
  if (!backup.method) return undefined
  const kind = backup.automatic ? 'Scheduled' : 'Manual'
  const method = backup.method === 'command' ? 'by its backup command' : 'as files'
  return `${kind} backup of ${backup.source_volume_name}, taken ${method}`
}
